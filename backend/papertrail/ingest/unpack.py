"""Unpack downloads by content (magic bytes), not by file name. Zip extraction is guarded against path
traversal ("zip slip") and decompression bombs."""

from __future__ import annotations

import gzip
import shutil
import zipfile
from pathlib import Path

MAX_TOTAL_BYTES = 4 * 1024**3   # 4 GiB uncompressed
MAX_FILES = 20_000


class UnsafeArchiveError(RuntimeError):
    pass


def sniff(path: Path) -> str:
    with path.open("rb") as fh:
        head = fh.read(4)
    if head[:2] == b"\x1f\x8b":
        return "gzip"
    if head == b"PK\x03\x04":
        return "zip"
    return "plain"


def gunzip(src: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with gzip.open(src, "rb") as fin, dest.open("wb") as fout:
        while chunk := fin.read(1024 * 1024):
            written += len(chunk)
            if written > MAX_TOTAL_BYTES:
                raise UnsafeArchiveError(f"{src.name} expands beyond {MAX_TOTAL_BYTES} bytes")
            fout.write(chunk)
    return dest


def safe_unzip(src: Path, dest_dir: Path) -> list[Path]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    root = dest_dir.resolve()
    out: list[Path] = []
    with zipfile.ZipFile(src) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES:
            raise UnsafeArchiveError(f"{src.name} has {len(infos)} files (limit {MAX_FILES})")
        if sum(i.file_size for i in infos) > MAX_TOTAL_BYTES:
            raise UnsafeArchiveError(f"{src.name} expands beyond {MAX_TOTAL_BYTES} bytes")
        for info in infos:
            name = info.filename.replace("\\", "/")
            target = (root / name).resolve()
            if name.startswith("/") or not target.is_relative_to(root):
                raise UnsafeArchiveError(f"Refusing path outside target dir: {info.filename!r}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise UnsafeArchiveError(f"Refusing symlink in archive: {info.filename!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as fin, target.open("wb") as fout:
                shutil.copyfileobj(fin, fout)
            out.append(target)
    return out
