"""Prepare the CT-ICH dataset (PhysioNet) for the clinical path, which uses it instead of a CT scanner.

extract: unpack the PhysioNet zip, skipping macOS metadata, and check every file against SHA256SUMS.txt.
list:    print the CT volumes of one set of tools/ctich_split.csv, to pass to the NIfTI loader.

CT-ICH is under the PhysioNet Restricted Health Data License: keep it outside the repository and never commit it.

Usage:
  ctich_prepare.py extract --zip CT-ICH-PhysioNet.zip --out D:/data
  ctich_prepare.py list --data D:/data/CT-ICH-PhysioNet --set clinical
"""
import argparse
import csv
import hashlib
import sys
import zipfile
from pathlib import Path, PurePosixPath

DATASET_DIR = "CT-ICH-PhysioNet"
SUMS_FILE = "SHA256SUMS.txt"
SPLIT_FILE = Path(__file__).with_name("ctich_split.csv")
CHUNK = 1 << 20


class DatasetError(Exception):
    """The archive or the extracted files are not the dataset we expect."""


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(CHUNK):
            digest.update(block)
    return digest.hexdigest()


def wanted(name: str) -> PurePosixPath | None:
    """Path of a member inside the dataset folder, or None for folders and macOS metadata."""
    path = PurePosixPath(name)
    if name.endswith("/") or not path.parts or path.parts[0] != DATASET_DIR:
        return None
    if path.is_absolute() or ".." in path.parts:
        raise DatasetError(f"unsafe path in archive: {name}")
    if any(part.startswith(".") for part in path.parts):  # .DS_Store, AppleDouble files
        return None
    return path


def read_sums(text: str) -> dict[str, str]:
    sums = {}
    for line in text.splitlines():
        if line.strip():
            digest, name = line.strip().split(maxsplit=1)
            sums[name.lstrip("*")] = digest.lower()
    return sums


def extract(archive: Path, out: Path) -> int:
    """Unpack the dataset into out/CT-ICH-PhysioNet and return the number of files checked.

    A file already present with the right checksum is kept, so running again is cheap.
    """
    with zipfile.ZipFile(archive) as zf:
        members = {path: name for name in zf.namelist() if (path := wanted(name))}
        sums_member = PurePosixPath(DATASET_DIR, SUMS_FILE)
        if sums_member not in members:
            raise DatasetError(f"{SUMS_FILE} not found under {DATASET_DIR}/ in {archive}")
        sums = read_sums(zf.read(members[sums_member]).decode("utf-8"))
        root = out / DATASET_DIR
        for path, name in sorted(members.items()):
            target = out.joinpath(*path.parts)
            relative = PurePosixPath(*path.parts[1:]).as_posix()
            if target.exists() and relative in sums and sha256(target) == sums[relative]:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(name) as source, target.open("wb") as sink:
                while block := source.read(CHUNK):
                    sink.write(block)
    missing = [name for name in sums if not (root / name).is_file()]
    if missing:
        raise DatasetError(f"{len(missing)} files listed in {SUMS_FILE} are missing, first: {missing[0]}")
    bad = [name for name, digest in sums.items() if sha256(root / name) != digest]
    if bad:
        raise DatasetError(f"{len(bad)} files do not match {SUMS_FILE}, first: {bad[0]}")
    return len(sums)


def read_split(path: Path = SPLIT_FILE) -> dict[str, str]:
    with path.open(newline="", encoding="utf-8") as stream:
        return {row["case"]: row["set"] for row in csv.DictReader(stream)}


def volumes(data: Path, split: dict[str, str], wanted_set: str) -> list[Path]:
    cases = sorted(case for case, name in split.items() if name == wanted_set)
    if not cases:
        raise DatasetError(f"no case in set {wanted_set!r}")
    paths = [data / "ct_scans" / f"{case}.nii" for case in cases]
    missing = [path for path in paths if not path.is_file()]
    if missing:
        raise DatasetError(f"{len(missing)} volumes missing, first: {missing[0]}; run extract first")
    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    unpack = commands.add_parser("extract", help="unpack and check the PhysioNet zip")
    unpack.add_argument("--zip", type=Path, required=True)
    unpack.add_argument("--out", type=Path, required=True)
    listing = commands.add_parser("list", help="print the CT volumes of one set")
    listing.add_argument("--data", type=Path, required=True, help="the extracted CT-ICH-PhysioNet folder")
    listing.add_argument("--set", default="clinical", choices=["clinical", "research"])
    listing.add_argument("--split", type=Path, default=SPLIT_FILE)
    args = parser.parse_args(argv)
    try:
        if args.command == "extract":
            count = extract(args.zip, args.out)
            print(f"{count} files match {SUMS_FILE} in {args.out / DATASET_DIR}")
        else:
            for path in volumes(args.data, read_split(args.split), args.set):
                print(path)
    except (DatasetError, zipfile.BadZipFile, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
