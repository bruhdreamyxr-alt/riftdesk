"""Recreate the audited dependency set from a standalone RiftDesk release."""
from pathlib import Path
from zipfile import ZipFile
import argparse
import hashlib
import shutil


def inventory():
    table = Path(__file__).with_name("dependencies.sha256").read_text(encoding="utf-8-sig")
    files = {}
    for row in table.splitlines():
        sha, length, name = row.split("\t")
        if Path(name).is_absolute() or ".." in Path(name).parts or name in files:
            raise ValueError("Unexpected dependency path")
        files[name] = (sha, int(length))
    return files


def stage(exe, dest):
    dest.mkdir(parents=True, exist_ok=False)
    with ZipFile(exe) as archive:
        for name, (sha, length) in inventory().items():
            entry = archive.getinfo(name)
            if entry.file_size != length:
                raise ValueError("Unexpected dependency size: " + name)
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            with target.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                    raise ValueError("Unexpected dependency hash: " + name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    stage(args.exe, args.destination)
