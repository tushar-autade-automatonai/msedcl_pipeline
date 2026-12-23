"""Module 2a: classify each image as front / close / top.

Order of evidence:
  1. DJI gimbal pitch + focal length (deterministic, highest trust)
  2. trained image classifier (models/view_classifier.pt), if present
  3. the VLM, if enabled
  4. otherwise 'unknown' -> manual review
"""
from __future__ import annotations

from datetime import datetime

import logging
from pathlib import Path

from ..config import Settings
from ..project import Project

log = logging.getLogger(__name__)
VIEWS = ("front", "close", "top")
PAIR_GAP_S = 30
MIN_ZOOM_STEP = 1.05


def classify_by_metadata(img: dict, s: Settings) -> tuple[str, float] | None:
    pitch = img.get("pitch")
    if pitch is None:
        return None
    if pitch <= s.top_pitch_deg:
        # Field data: "top" shots range from about -77 to -90; obliques stop near -70.
        return "top", 0.99 if pitch <= s.top_pitch_deg - 8 else 0.80
    focal, zoom = img.get("focal35"), img.get("zoom") or 1.0
    if (focal and focal >= s.close_focal35_mm) or zoom >= s.close_digital_zoom:
        return "close", 0.95
    return "front", 0.90 if pitch > s.top_pitch_deg + 3 else 0.60


def _magnification(img: dict) -> float:
    return (img.get("focal35") or 1.0) * (img.get("zoom") or 1.0)


def _same_shoot(a: dict, b: dict) -> bool:
    """Two obliques that belong to one hover: seconds apart, same height, same heading."""
    if not (a.get("captured_at") and b.get("captured_at")):
        return False
    if abs((datetime.fromisoformat(b["captured_at"]) - datetime.fromisoformat(a["captured_at"])).total_seconds()) > PAIR_GAP_S:
        return False
    if a.get("rel_alt") is not None and b.get("rel_alt") is not None and abs(a["rel_alt"] - b["rel_alt"]) > 1.5:
        return False
    if a.get("yaw") is not None and b.get("yaw") is not None and abs((a["yaw"] - b["yaw"] + 180) % 360 - 180) > 20:
        return False
    return True


def pair_front_close(images: list[dict], s: Settings) -> dict[str, tuple[str, float]]:
    """Front vs close is relative: the close shot of a pole is the more magnified one, whatever the lens.

    Takes images with gimbal metadata; returns {image id: (view, confidence)} for consecutive oblique pairs.
    Equal magnification falls back to capture order (front is flown first).
    """
    ordered = sorted((i for i in images if i.get("captured_at")), key=lambda i: (i["captured_at"], i["original_name"]))
    out, n = {}, 0
    while n < len(ordered) - 1:
        a, b = ordered[n], ordered[n + 1]
        oblique = all(i.get("pitch") is not None and i["pitch"] > s.top_pitch_deg for i in (a, b))
        if not (oblique and _same_shoot(a, b)):
            n += 1
            continue
        ratio = _magnification(b) / _magnification(a)
        front, close = (b, a) if ratio < 1 / MIN_ZOOM_STEP else (a, b)
        confidence = 0.95 if not 1 / MIN_ZOOM_STEP <= ratio <= MIN_ZOOM_STEP else 0.75
        out[front["id"]], out[close["id"]] = ("front", confidence), ("close", confidence)
        n += 2
    return out


class ImageClassifier:
    """Optional Ultralytics classification model (see training/)."""

    def __init__(self, path: str):
        self.model = None
        if Path(path).is_file():
            try:
                from ultralytics import YOLO
                self.model = YOLO(path)
            except ImportError:
                log.warning("%s found but ultralytics is not installed (requirements-train.txt)", path)

    def predict(self, image_path: str) -> tuple[str, float] | None:
        if self.model is None:
            return None
        probs = self.model.predict(image_path, verbose=False)[0].probs
        name = self.model.names[int(probs.top1)].lower()
        return (name, float(probs.top1conf)) if name in VIEWS else None


def classify_images(project: Project, vlm_client=None) -> dict:
    db, s = project.db, project.settings
    db.clear_errors("segregation")
    model = ImageClassifier(s.view_model_path)
    counts = dict.fromkeys((*VIEWS, "unknown"), 0)
    rows = db.query("SELECT * FROM images WHERE corrupt IS NULL")
    pairs = pair_front_close(rows, s)
    for img in rows:
        if img["manual_view"]:
            counts[img["view"] or "unknown"] += 1
            continue
        view, conf, method = "unknown", 0.0, "none"
        meta = classify_by_metadata(img, s)
        if img["id"] in pairs:
            view, conf, method = *pairs[img["id"]], "gimbal+pair"
        elif meta:
            view, conf, method = *meta, "gimbal+focal"
        else:
            seen = model.predict(img["path"])
            if seen:
                view, conf, method = *seen, "image-model"
            elif vlm_client is not None:
                try:
                    seen = vlm_client.classify_view(img["path"])
                    if seen:
                        view, conf, method = *seen, "vlm"
                except Exception as exc:
                    db.log_error("segregation", f"VLM view classification failed: {exc}", image_id=img["id"])
        if view == "unknown" or conf < s.min_view_confidence:
            db.log_error("segregation", f"{img['original_name']}: view '{view}' confidence {conf:.2f} "
                         f"({method}) - needs manual check", image_id=img["id"], severity="warning")
        db.update("images", "id", img["id"], view=view, view_conf=conf, view_method=method)
        counts[view] += 1
    log.info("Segregation: %s", counts)
    return counts
