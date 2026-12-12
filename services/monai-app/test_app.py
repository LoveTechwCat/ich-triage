"""Self-checks of the MONAI Label app, run in its image:

docker build -t medical-ai/monai-label:0.8.8 services/monai-app
docker run --rm -e PYTHONDONTWRITEBYTECODE=1 -v "$PWD/services/monai-app/test_app.py:/test_app.py:ro" \
  --entrypoint python medical-ai/monai-label:0.8.8 /test_app.py
"""
import os
import sys
import tempfile

import nibabel as nib
import numpy as np
import torch

sys.path.insert(0, "/app")
from lib.hemorrhage import HemorrhageInfer, network  # noqa: E402
from lib.registry import Registry  # noqa: E402


def test_mask_keeps_the_input_grid():
    # Same axis layout as the gateway's series_to_nifti output for an axial head CT: x flipped, y flipped.
    affine = np.array([[-0.45, 0, 0, 115.0], [0, -0.45, 0, 100.0], [0, 0, 5.0, -20.0], [0, 0, 0, 1]])
    volume = np.random.default_rng(0).integers(-1000, 100, size=(128, 120, 12)).astype(np.int16)
    with tempfile.TemporaryDirectory() as tmp:
        image_path = os.path.join(tmp, "ct.nii.gz")
        nib.save(nib.Nifti1Image(volume, affine), image_path)
        model_path = os.path.join(tmp, "model.pt")
        torch.save(network().state_dict(), model_path)

        task = HemorrhageInfer(paths=lambda: [model_path], version=lambda: "v-test", description="")
        result_file, _ = task({"image": image_path, "device": "cpu"})
        mask = nib.load(result_file)

        assert mask.shape == volume.shape, mask.shape
        assert np.allclose(mask.affine, affine, atol=1e-3), mask.affine
        assert mask.get_data_dtype() == np.uint8
        assert set(np.unique(np.asanyarray(mask.dataobj))) <= {0, 1}
        assert mask.header["descrip"].item().decode() == "hemorrhage v-test"
        assert task.info()["version"] == "v-test"


def test_registry_serves_only_the_approved_version():
    with tempfile.TemporaryDirectory() as tmp:
        registry = Registry(tmp)
        model = os.path.join(tmp, "trained.pt")
        open(model, "wb").write(b"weights")
        assert registry.approved_model() is None
        assert registry.publish(model, {"dataset": "d1"}) == "v1"
        assert registry.publish(model, {"dataset": "d2"}) == "v2"
        assert registry.approved_model() is None
        registry.approve("v1")
        assert registry.approved_model() == os.path.join(tmp, "hemorrhage", "v1", "model.pt")
        assert registry.versions() == ["v1", "v2"]


class FakeSession:
    """Answers the research Orthanc's /tools/find for CT series with the given labels."""

    def __init__(self, labels):
        self.labels = labels

    def request(self, method, url, **kwargs):
        series = [{"MainDicomTags": {"SeriesInstanceUID": uid}, "Labels": sorted(labels)}
                  for uid, labels in self.labels.items()]

        class Response:
            headers = {"content-type": "application/json"}

            def raise_for_status(self):
                pass

            def json(self):
                return series
        return Response()


def test_the_annotation_queue_puts_missed_hemorrhages_first():
    from lib.research import Orthanc, Priority
    orthanc = Orthanc("http://research", FakeSession({"1.1": set(), "1.2": {"needs-annotation"},
                                                    "1.3": {"no-hemorrhage", "unreviewed"}, "1.4": set()}))

    class Datastore:
        def __init__(self):
            self.orthanc = orthanc

        def get_unlabeled_images(self, label_tag=None, labels=None):
            return ["1.4", "1.1", "1.2"]

    assert orthanc.ct_labels()["1.3"] == {"no-hemorrhage", "unreviewed"}
    from lib.research import negative_cases
    assert negative_cases({"1.3": {"no-hemorrhage", "unreviewed"}, "1.5": {"no-hemorrhage", "draft"},
                           "1.2": {"needs-annotation"}}) == {"1.3"}, "a confirmed negative stays a draft to label"
    assert Priority()({}, Datastore()) == {"id": "1.2"}
    Datastore.get_unlabeled_images = lambda self, label_tag=None, labels=None: ["1.4", "1.1"]
    assert Priority()({}, Datastore()) == {"id": "1.1"}


def click_case(tmp):
    """Brain at 35 HU with skull at 1000 HU, blood the draft has (A) and blood the AI missed (B), both at 70 HU."""
    affine = np.diag([0.5, 0.5, 5.0, 1.0])
    volume = np.full((120, 120, 20), 35, dtype=np.int16)
    volume[:5], volume[-5:], volume[:, :5], volume[:, -5:] = 1000, 1000, 1000, 1000
    volume[20:30, 20:30, 8:11] = 70
    volume[70:84, 60:74, 9:12] = 70
    draft = np.zeros(volume.shape, dtype=np.uint8)
    draft[20:30, 20:30, 8:11] = 1
    image_path, draft_path = os.path.join(tmp, "ct.nii.gz"), os.path.join(tmp, "draft.nii.gz")
    nib.save(nib.Nifti1Image(volume, affine), image_path)
    nib.save(nib.Nifti1Image(draft, affine), draft_path)
    return image_path, draft_path


def test_a_click_adds_the_missed_blood_to_the_draft():
    from lib.click import HemorrhageClick
    with tempfile.TemporaryDirectory() as tmp:
        image_path, draft_path = click_case(tmp)
        task = HemorrhageClick(draft_label=lambda image_id: draft_path if image_id == "1.2" else None)
        result_file, result = task({"image": image_path, "image_id": "1.2", "foreground": [[77, 66, 10]],
                                    "background": []})
        mask = np.asanyarray(nib.load(result_file).dataobj)

        assert mask[20:30, 20:30, 8:11].all(), "the draft stays, since the client replaces the whole segment"
        assert mask[70:84, 60:74, 9:12].all(), "the clicked blood is added"
        assert mask.sum() == 10 * 10 * 3 + 14 * 14 * 3, "brain and skull stay out"
        assert result["label_names"] == {"hemorrhage": 1}
        assert task.info()["type"] == "deepgrow"


def test_a_background_click_removes_the_blood_around_it():
    from lib.click import HemorrhageClick
    with tempfile.TemporaryDirectory() as tmp:
        image_path, draft_path = click_case(tmp)
        task = HemorrhageClick(draft_label=lambda image_id: None)
        result_file, _ = task({"image": image_path, "image_id": "1.2", "foreground": [[77, 66, 10], [25, 25, 9]],
                               "background": [[25, 25, 9]]})
        mask = np.asanyarray(nib.load(result_file).dataobj)

        assert not mask[20:30, 20:30, 8:11].any()
        assert mask[70:84, 60:74, 9:12].all()


def test_a_click_off_the_blood_snaps_to_the_nearest_blood_voxel():
    from lib.click import HemorrhageClick
    with tempfile.TemporaryDirectory() as tmp:
        image_path, _ = click_case(tmp)
        task = HemorrhageClick(draft_label=lambda image_id: None)
        result_file, _ = task({"image": image_path, "image_id": "1.2", "foreground": [[68, 66, 10]],
                               "background": []})
        assert np.asanyarray(nib.load(result_file).dataobj)[70:84, 60:74, 9:12].all()


def test_training_does_not_need_mlflow():
    from monailabel.config import settings
    assert not settings.MONAI_LABEL_TRACKING_ENABLED, "MLflow is not installed, so its tracking handler must stay off"


def test_training_without_reviewed_labels_says_so():
    from lib.hemorrhage import HemorrhageTrain

    class Datastore:
        def freeze_reviewed(self, dataset_dir):
            return []

    with tempfile.TemporaryDirectory() as tmp:
        task = HemorrhageTrain(model_dir=tmp, publish_path=os.path.join(tmp, "dev.pt"), registry=Registry(tmp),
                               datasets_root=tmp, description="")
        try:
            task.pre_process({}, Datastore())
        except ValueError as error:
            assert "no reviewed label" in str(error), error
        else:
            raise AssertionError("training started without data")


def test_the_strategies_are_the_ones_that_work_on_this_datastore():
    from types import SimpleNamespace
    from main import DEV, MyApp
    assert set(MyApp.init_strategies(SimpleNamespace(models=[DEV]))) == {"priority", "first"}


def test_an_empty_save_files_the_ct_as_a_case_without_hemorrhage():
    from lib.research import NO_HEMORRHAGE, UNREVIEWED, ResearchDatastore
    from monailabel.interfaces.datastore import DefaultLabelTag

    class FakeOrthanc:
        def __init__(self):
            self.marked = []

        def mark(self, uid, status, *labels, **metadata):
            self.marked.append((uid, status, labels, metadata))

    datastore = ResearchDatastore.__new__(ResearchDatastore)
    datastore.orthanc = FakeOrthanc()
    with tempfile.TemporaryDirectory() as tmp:
        label = os.path.join(tmp, "label.nii.gz")
        nib.save(nib.Nifti1Image(np.zeros((8, 8, 4), np.uint8), np.eye(4)), label)
        assert datastore.save_label("1.2", label, DefaultLabelTag.FINAL, {"author": "ann"}) == "1.2"
    assert datastore.orthanc.marked == [("1.2", UNREVIEWED, (NO_HEMORRHAGE,), {"Author": "ann", "Role": "annotator"})]


def noisy(volume, seed=0):
    return (volume + np.random.default_rng(seed).normal(0, 8, volume.shape)).astype(np.int16)


def test_a_click_on_parenchyma_adds_nothing():
    from lib.click import HemorrhageClick
    with tempfile.TemporaryDirectory() as tmp:
        image_path, _ = click_case(tmp)
        image = nib.load(image_path)
        nib.save(nib.Nifti1Image(noisy(np.asanyarray(image.dataobj)), image.affine), image_path)
        task = HemorrhageClick(draft_label=lambda image_id: None)
        result_file, _ = task({"image": image_path, "image_id": "1.2", "foreground": [[50, 100, 10]],
                               "background": []})
        assert not np.asanyarray(nib.load(result_file).dataobj).any(), "noise in brain tissue is not blood"


def test_a_click_on_noisy_blood_still_grows_it():
    from lib.click import HemorrhageClick
    with tempfile.TemporaryDirectory() as tmp:
        image_path, _ = click_case(tmp)
        image = nib.load(image_path)
        nib.save(nib.Nifti1Image(noisy(np.asanyarray(image.dataobj)), image.affine), image_path)
        task = HemorrhageClick(draft_label=lambda image_id: None)
        result_file, _ = task({"image": image_path, "image_id": "1.2", "foreground": [[77, 66, 10]],
                               "background": []})
        assert np.asanyarray(nib.load(result_file).dataobj)[70:84, 60:74, 9:12].mean() > 0.9


if __name__ == "__main__":
    for name, check in list(globals().items()):
        if name.startswith("test_"):
            check()
            print(f"ok  {name}")
