"""Module 1: bulk upload. Originals are copied byte-for-byte and never modified."""
from __future__ import annotations

import hashlib
import logging
import shutil
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path, PurePosixPath

import cv2
import numpy as np
from PIL import Image

from ..project import Project
from .metadata import read_metadata

log = logging.getLogger(__name__)
ALLOWED = {".jpg", ".jpeg", ".png"}
Image.MAX_IMAGE_PIXELS = 200_000_000


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def analyse_pixels(path: Path) -> dict:
    """Decode fully (catches truncated files) and measure sharpness, brightness and a perceptual hash."""
    try:
        with Image.open(path) as im:
            width, height, fmt = *im.size, im.format
            if fmt not in ("JPEG", "PNG", "MPO"):
                raise ValueError(f"not a JPEG/PNG image ({fmt})")
            im.draft("L", (width // 2, height // 2))
            gray = np.asarray(im.convert("L"))
    except Exception as exc:
        return {"corrupt": str(exc)[:200]}
    h, w = gray.shape
    centre = gray[h // 5: h - h // 5, w // 5: w - w // 5]
    scale = 1600 / max(centre.shape)
    if scale < 1:
        centre = cv2.resize(centre, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    bits = "".join("1" if b else "0" for b in (small[:, 1:] > small[:, :-1]).flatten())
    return {"width": width, "height": height, "corrupt": None,
            "sharpness": float(cv2.Laplacian(centre, cv2.CV_64F).var()),
            "brightness": float(gray.mean()), "phash": f"{int(bits, 2):016x}"}


def _ingest_one(project: Project, source: Path, original_name: str, rel_dir: str) -> str:
    """Returns 'added' | 'duplicate' | 'skipped' | 'failed'."""
    db = project.db
    ext = Path(original_name).suffix.lower()
    if ext not in ALLOWED:
        return "skipped"
    try:
        digest = _sha256(source)
        existing = db.one("SELECT id, original_name FROM images WHERE sha256=?", (digest,))
        if existing:
            db.log_error("upload", f"Exact duplicate of {existing['original_name']} ignored: "
                         f"{rel_dir}/{original_name}", image_id=existing["id"], severity="warning")
            return "duplicate"
        image_id = "IMG_" + uuid.uuid4().hex[:12].upper()
        dest = project.originals / f"{image_id}{ext}"
        shutil.copy2(source, dest)
        info = analyse_pixels(dest)
        if not info["corrupt"]:
            info.update(read_metadata(dest))
        else:
            db.log_error("upload", f"Corrupted image {original_name}: {info['corrupt']}", image_id=image_id)
        row = {"id": image_id, "sha256": digest, "original_name": original_name, "rel_dir": rel_dir,
               "path": str(dest), "size": dest.stat().st_size,
               "uploaded_at": datetime.now().isoformat(timespec="seconds"), **info}
        db.upsert("images", row, ("id",))
        return "added"
    except Exception as exc:  # one bad file must never stop a batch
        log.exception("Failed to ingest %s", original_name)
        db.log_error("upload", f"{original_name}: {exc}")
        return "failed"


def ingest_files(project: Project, files: list[tuple[Path, str, str]], workers: int = 4) -> dict:
    """files: (source_path, original_name, relative_folder)."""
    counts = {"added": 0, "duplicate": 0, "skipped": 0, "failed": 0}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(lambda f: _ingest_one(project, *f), files):
            counts[result] += 1
    log.info("Ingest: %s", counts)
    return counts


def ingest_folder(project: Project, folder: str | Path) -> dict:
    folder = Path(folder).expanduser().resolve()
    if not folder.is_dir():
        raise FileNotFoundError(f"Not a folder: {folder}")
    files = [(p, p.name, p.parent.relative_to(folder).as_posix())
             for p in sorted(folder.rglob("*")) if p.is_file() and p.suffix.lower() in ALLOWED]
    return ingest_files(project, files)


def ingest_zip(project: Project, zip_path: Path, workdir: Path) -> dict:
    """Extract images only; entry names are flattened to random files (no path traversal)."""
    files = []
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            name = PurePosixPath(info.filename.replace("\\", "/"))
            if info.is_dir() or name.suffix.lower() not in ALLOWED or name.name.startswith("._"):
                continue
            if info.file_size > 200_000_000:
                project.db.log_error("upload", f"Zip entry too large, skipped: {name.name}")
                continue
            target = workdir / f"{uuid.uuid4().hex}{name.suffix.lower()}"
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            files.append((target, name.name, str(name.parent)))
    return ingest_files(project, files)
