"""Tests of ctich_prepare on a small synthetic archive shaped like the PhysioNet zip (no real data)."""
import hashlib
import zipfile
from pathlib import Path

import pytest

import ctich_prepare as prep

FILES = {
    "ct_scans/054.nii": b"ct 054",
    "ct_scans/070.nii": b"ct 070",
    "masks/054.nii": b"mask 054",
    "Read_me.txt": b"readme",
}


def sums(files: dict[str, bytes]) -> bytes:
    return "".join(f"{hashlib.sha256(data).hexdigest()} {name}\r\n" for name, data in files.items()).encode()


def make_zip(path: Path, files=FILES, sum_files=None, extra=()) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("CT-ICH-PhysioNet/", b"")
        zf.writestr("CT-ICH-PhysioNet/SHA256SUMS.txt", sums(sum_files if sum_files is not None else files))
        for name, data in files.items():
            zf.writestr(f"CT-ICH-PhysioNet/{name}", data)
        zf.writestr("CT-ICH-PhysioNet/.DS_Store", b"mac")
        zf.writestr("__MACOSX/CT-ICH-PhysioNet/._Read_me.txt", b"mac")
        for name, data in extra:
            zf.writestr(name, data)
    return path


def test_extract_checks_every_file_and_skips_macos_metadata(tmp_path):
    archive = make_zip(tmp_path / "ct.zip")
    assert prep.extract(archive, tmp_path / "out") == len(FILES)
    root = tmp_path / "out" / "CT-ICH-PhysioNet"
    assert (root / "ct_scans" / "070.nii").read_bytes() == b"ct 070"
    assert not (root / ".DS_Store").exists()
    assert not (tmp_path / "out" / "__MACOSX").exists()


def test_extract_again_keeps_good_files(tmp_path):
    archive = make_zip(tmp_path / "ct.zip")
    prep.extract(archive, tmp_path / "out")
    target = tmp_path / "out" / "CT-ICH-PhysioNet" / "ct_scans" / "054.nii"
    before = target.stat().st_mtime_ns
    assert prep.extract(archive, tmp_path / "out") == len(FILES)
    assert target.stat().st_mtime_ns == before


def test_extract_rejects_a_corrupt_file(tmp_path):
    archive = make_zip(tmp_path / "ct.zip", sum_files={**FILES, "ct_scans/070.nii": b"something else"})
    with pytest.raises(prep.DatasetError, match="do not match"):
        prep.extract(archive, tmp_path / "out")


def test_extract_rejects_a_missing_file(tmp_path):
    archive = make_zip(tmp_path / "ct.zip", sum_files={**FILES, "ct_scans/071.nii": b"absent"})
    with pytest.raises(prep.DatasetError, match="missing"):
        prep.extract(archive, tmp_path / "out")


def test_extract_rejects_paths_leaving_the_folder(tmp_path):
    archive = make_zip(tmp_path / "ct.zip", extra=[("CT-ICH-PhysioNet/../evil.txt", b"x")])
    with pytest.raises(prep.DatasetError, match="unsafe path"):
        prep.extract(archive, tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()


def test_extract_needs_the_checksum_file(tmp_path):
    archive = tmp_path / "other.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("CT-ICH-PhysioNet/ct_scans/054.nii", b"ct")
    with pytest.raises(prep.DatasetError, match="SHA256SUMS"):
        prep.extract(archive, tmp_path / "out")


def test_list_prints_the_volumes_of_one_set(tmp_path):
    prep.extract(make_zip(tmp_path / "ct.zip"), tmp_path / "out")
    data = tmp_path / "out" / "CT-ICH-PhysioNet"
    split = {"054": "clinical", "070": "research"}
    assert prep.volumes(data, split, "clinical") == [data / "ct_scans" / "054.nii"]


def test_list_reports_volumes_not_extracted(tmp_path):
    with pytest.raises(prep.DatasetError, match="run extract first"):
        prep.volumes(tmp_path, {"054": "clinical"}, "clinical")


def test_committed_split_has_every_case_once():
    split = prep.read_split()
    assert len(split) == 75
    assert sum(name == "clinical" for name in split.values()) == 15
    assert {"054", "070", "078"} <= {case for case, name in split.items() if name == "clinical"}
    assert set(split.values()) == {"clinical", "research"}
