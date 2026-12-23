"""Module 4: decide which pole groups may go to the VLM.

Blocking flags stop automatic extraction until an operator confirms the pole.
"""
from __future__ import annotations

import json
import logging

from ..project import Project
from .geo import distance_m
from .grouping import pointing_error, pole_images

log = logging.getLogger(__name__)


def check_pole(images: dict[str, dict], settings) -> tuple[list[str], list[str]]:
    """Returns (blocking, warnings)."""
    blocking, warnings = [], []
    for view in ("front", "close", "top"):
        if view not in images:
            blocking.append(f"missing {view} view")
    for view, img in images.items():
        long_side = max(img["width"] or 0, img["height"] or 0)
        if long_side < settings.min_long_side_px:
            blocking.append(f"{view}: low resolution {img['width']}x{img['height']}")
        if (img["sharpness"] or 0) < settings.blur_threshold:
            blocking.append(f"{view}: blurred (sharpness {img['sharpness']:.0f})")
        if img["brightness"] is not None and not 30 <= img["brightness"] <= 225:
            warnings.append(f"{view}: poor exposure (brightness {img['brightness']:.0f})")
        if not img["manual_view"] and (img["view_conf"] or 0) < settings.min_view_confidence:
            blocking.append(f"{view}: low classification confidence {img['view_conf'] or 0:.2f}")
        if img["gps_status"] in ("Write Failed", "Missing Top GPS"):
            blocking.append(f"{view}: GPS {img['gps_status']}")
    for view, img in images.items():
        if img.get("ambiguous"):
            warnings.append(f"{view}: also fits a neighbouring pole - check the grouping")
    top = images.get("top")
    for view in ("front", "close"):
        img = images.get(view)
        if not (img and top and img["lat"] is not None and top["lat"] is not None):
            continue
        dist = distance_m(img["lat"], img["lon"], top["lat"], top["lon"])
        if dist > settings.max_group_dist_m:
            blocking.append(f"{view}: taken {dist:.0f} m from top view - possibly a different pole")
        err = pointing_error(img, top)
        if err is not None and err > 60:
            warnings.append(f"{view}: camera points {err:.0f} deg away from the pole position")
    return blocking, warnings


def validate_poles(project: Project) -> dict:
    db = project.db
    db.clear_errors("validation")
    stats = {"ready": 0, "blocked": 0}
    for pole in db.query("SELECT * FROM poles ORDER BY pole_id"):
        pole_id = pole["pole_id"]
        blocking, warnings = check_pole(pole_images(db, pole_id), project.settings)
        ready = not blocking or bool(pole["confirmed"])
        for message in blocking:
            db.log_error("validation", message, pole_id=pole_id, severity="warning" if ready else "error")
        for message in warnings:
            db.log_error("validation", message, pole_id=pole_id, severity="warning")
        db.update("poles", "pole_id", pole_id, status="ready" if ready else "blocked",
                  flags=json.dumps(blocking + warnings))
        stats["ready" if ready else "blocked"] += 1
    log.info("Validation: %s", stats)
    return stats
