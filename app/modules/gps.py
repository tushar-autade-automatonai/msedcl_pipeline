"""Module 3: build MSEDCL_PROJECT/POLE_xxx folders and transfer the Top-view GPS to Front/Close.

Only copies are modified; the uploaded originals keep their own drone position.
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

from ..project import Project
from .grouping import pole_images
from .metadata import read_metadata, write_gps

log = logging.getLogger(__name__)
TOLERANCE_DEG = 1e-6  # about 0.1 m


def _copy_to_pole_folder(project: Project, pole_id: str, images: dict[str, dict]) -> dict[str, Path]:
    folder = project.poles_dir / pole_id
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    paths = {}
    for view, img in images.items():
        ext = ".png" if img["path"].lower().endswith(".png") else ".jpg"
        paths[view] = folder / f"{view.capitalize()}{ext}"
        shutil.copy2(img["path"], paths[view])
    return paths


def assign_gps(project: Project) -> dict:
    db = project.db
    db.clear_errors("gps")
    db.execute("UPDATE images SET processed_path=NULL, gps_status=NULL, assigned_lat=NULL, assigned_lon=NULL")
    wanted = {r["pole_id"] for r in db.query("SELECT pole_id FROM poles")}
    for stale in project.poles_dir.iterdir():
        if stale.is_dir() and stale.name not in wanted:
            shutil.rmtree(stale, ignore_errors=True)

    stats = {"updated": 0, "failed": 0, "no_top_gps": 0}
    for pole_id in sorted(wanted):
        images = pole_images(db, pole_id)
        try:
            paths = _copy_to_pole_folder(project, pole_id, images)
        except OSError as exc:
            db.log_error("gps", f"Could not create pole folder: {exc}", pole_id=pole_id)
            stats["failed"] += 1
            continue
        top = images.get("top")
        lat, lon = (top["lat"], top["lon"]) if top else (None, None)
        db.update("poles", "pole_id", pole_id, lat=lat, lon=lon)
        for view, img in images.items():
            path = paths[view]
            status, new_lat, new_lon = "Missing Top GPS", None, None
            if lat is None:
                stats["no_top_gps"] += 1
                db.log_error("gps", "No Top view GPS; coordinates not assigned",
                             image_id=img["id"], pole_id=pole_id)
            else:
                try:
                    if view != "top":
                        write_gps(path, lat, lon)
                    check = read_metadata(path)
                    new_lat, new_lon = check["lat"], check["lon"]
                    if (new_lat is None or abs(new_lat - lat) > TOLERANCE_DEG
                            or abs(new_lon - lon) > TOLERANCE_DEG):
                        raise RuntimeError(f"verification mismatch: {new_lat},{new_lon} != {lat},{lon}")
                    status = "Source (Top)" if view == "top" else "Assigned & Verified"
                    stats["updated"] += view != "top"
                except Exception as exc:
                    status = "Write Failed"
                    stats["failed"] += 1
                    db.log_error("gps", str(exc), image_id=img["id"], pole_id=pole_id)
            db.update("images", "id", img["id"], processed_path=str(path), gps_status=status,
                      assigned_lat=new_lat, assigned_lon=new_lon)
    log.info("GPS assignment: %s", stats)
    return stats
