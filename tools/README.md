# Tools

## Purpose

Simulators and data loaders for testing without hospital systems:

| Tool | Stands in for | What it does |
|---|---|---|
| CT-ICH preparation | Patient data | Unpacks and checks the CT-ICH (PhysioNet) zip; lists the cases of the clinical or research set |
| NIfTI loader | CT scanner | Loads CT-ICH volumes into the PACS as DICOM, one after another with `--interval` |
| Mock AI | MONAI server | Returns the ground-truth mask of a known volume, to check geometry end to end |
| HIS simulator | HIS/RIS | Sends HL7 ORM orders to the PACS worklist |
| Synthetic CT | Patient data | Generates head CTs, with or without a 72 HU lesion |

The clinical path has no CT scanner: the NIfTI loader stores CT-ICH volumes to the PACS instead, so the scanner simulator is not needed.

## CT-ICH dataset

[CT-ICH](https://physionet.org/content/ct-ich/) has 75 head CT volumes (about 30 axial slices of 5 mm) with binary hemorrhage masks. It is under the PhysioNet Restricted Health Data License: keep it outside the repository, never commit it or anything derived from its labels, and use it on test systems only.

[`ctich_split.csv`](ctich_split.csv) splits the cases in two sets. The 15 **clinical** cases (8 with hemorrhage, 7 without, including 054, 070 and 078) go through the PACS for demos and end-to-end tests and are never used for training. The 60 **research** cases are for the research side. The file holds case numbers only.

```powershell
python tools\ctich_prepare.py extract --zip $HOME\Downloads\CT-ICH-PhysioNet.zip --out D:\data
python tools\ctich_prepare.py list --data D:\data\CT-ICH-PhysioNet --set clinical
```

`extract` skips the macOS metadata in the zip (`__MACOSX/`, `.DS_Store`), refuses paths that leave the dataset folder, and checks every file against the dataset's `SHA256SUMS.txt`; running it again keeps the files that already match. `list` prints the CT volumes of one set, ready for the loader. Loading them into the PACS is described in [`deploy/staging/README.md`](../deploy/staging/README.md#loading-a-nifti-dataset).

Tests use a small synthetic archive, not the dataset:

```powershell
cd tools
python -m pytest
```

## Status

- CT-ICH preparation: `ctich_prepare.py` and `ctich_split.csv` here.
- NIfTI loader and mock AI: [`deploy/staging/tools/load_nifti.py`](../deploy/staging/tools/load_nifti.py) and [`mock_ai.py`](../deploy/staging/tools/mock_ai.py), built into the staging tools image. The mock AI already answers the MONAI Label `/infer` call, so the AI worker switches between it and MONAI with `AI_SEGMENT_URL` alone.
- HIS simulator, synthetic CT: not started.

## Next steps

- Move the NIfTI loader and the mock AI here, as one Python package with a small CLI, and keep the staging image building from it.
