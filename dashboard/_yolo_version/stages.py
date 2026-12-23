"""The processors behind each stage. All results come from the files; nothing is simulated."""
from __future__ import annotations

import os
import shutil
import threading
import uuid
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from app.modules.ingest import analyse_pixels
from app.modules.metadata import read_metadata
from dashboard.srt import match_images, parse_srt
from dashboard.workflow import ProjectStore, WorkflowError

COLORS = {"11_KV_Feeder": "#22d3ee", "33_KV_Feeder": "#f97316", "low_tension": "#a3e635",
          "33KV_11KV_Sub_Station": "#e879f9", "11_KV_DTC": "#facc15"}
DEFAULT_WEIGHTS = (Path.home() / "Downloads/MSEDCL/runs/detect/msedcl_yolo11_training/"
                   "msedcl_5class_clean_model-2/weights/best.pt")
_model = None
_model_lock = threading.Lock()


def weights_path() -> Path:
    return Path(os.getenv("YOLO_WEIGHTS") or DEFAULT_WEIGHTS)


def model_info() -> dict:
    path = weights_path()
    try:
        import ultralytics  # noqa: F401
    except ImportError:
        return {"configured": False, "message": "ultralytics is not installed (requirements-train.txt)"}
    if not path.is_file():
        return {"configured": False, "message": f"Model not configured: no weights at {path}. Set YOLO_WEIGHTS."}
    return {"configured": True, "path": str(path), "classes": list(COLORS), "message": "ready"}


def load_model():
    global _model
    info = model_info()
    if not info["configured"]:
        raise WorkflowError(info["message"])
    with _model_lock:
        if _model is None:
            from ultralytics import YOLO
            _model = YOLO(str(weights_path()))  # read only
    return _model


def _each(store: ProjectStore, stage: str, items: list):
    for n, item in enumerate(items, 1):
        yield item
        store.set(stage, progress=[n, len(items)])


def run_upload(store: ProjectStore):
    images = store.state["images"]
    if not images:
        raise WorkflowError("Upload at least one image")
    bad = [i["name"] for i in images.values() if i.get("corrupt")]
    if len(bad) == len(images):
        raise WorkflowError("None of the uploaded images can be opened")
    return f"{len(images) - len(bad)} readable image(s), {len(store.state['srt'])} SRT file(s)" + (
        f"; unreadable: {', '.join(bad)}" if bad else "")


def run_preprocess(store: ProjectStore):
    out = store.dir / "preprocessed"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    enhance = store.state["settings"]["enhance"]
    seen: dict[str, str] = {}
    warnings = 0
    for image in _each(store, "preprocess", [i for i in store.state["images"].values() if not i.get("corrupt")]):
        with Image.open(store.dir / "raw" / image["file"]) as im:
            clean = ImageOps.exif_transpose(im).convert("RGB")
        if enhance:  # local contrast (CLAHE) on lightness only
            lab = cv2.cvtColor(np.asarray(clean), cv2.COLOR_RGB2LAB)
            lab[..., 0] = cv2.createCLAHE(2.0, (8, 8)).apply(lab[..., 0])
            clean = Image.fromarray(cv2.cvtColor(lab, cv2.COLOR_LAB2RGB))
        clean.save(out / f"{image['id']}.jpg", quality=95)
        issues = []
        if max(clean.size) < 1280:
            issues.append("low resolution")
        if image["sharpness"] < 100:
            issues.append("blurred")
        if not 30 <= image["brightness"] <= 225:
            issues.append("poor exposure")
        if image["phash"] in seen:
            issues.append(f"looks like a duplicate of {seen[image['phash']]}")
        seen.setdefault(image["phash"], image["name"])
        image.update(issues=issues, processed_size=list(clean.size))
        warnings += bool(issues)
    return f"{warnings} image(s) with quality warnings"


def run_detect(store: ProjectStore):
    model = load_model()
    settings = store.state["settings"]
    total = 0
    for image in _each(store, "detect", [i for i in store.state["images"].values() if not i.get("corrupt")]):
        result = model.predict(str(store.dir / "preprocessed" / f"{image['id']}.jpg"), imgsz=settings["imgsz"],
                               conf=settings["confidence"], verbose=False)[0]
        image["detections"] = [
            {"id": uuid.uuid4().hex[:8], "cls": model.names[int(c)], "conf": round(float(p), 3),
             "box": [round(float(v), 1) for v in xyxy], "source": "model"}
            for c, p, xyxy in zip(result.boxes.cls, result.boxes.conf, result.boxes.xyxy)]
        image["review"] = None
        total += len(image["detections"])
    return f"{total} object(s) detected at confidence >= {settings['confidence']}"


def render(store: ProjectStore, image: dict) -> Path:
    """Burn boxes, numbers, labels and the image's GPS into a copy."""
    out = store.dir / "superimposed"
    out.mkdir(exist_ok=True)
    with Image.open(store.dir / "preprocessed" / f"{image['id']}.jpg") as im:
        canvas = im.convert("RGB")
    draw = ImageDraw.Draw(canvas)
    size = max(16, canvas.width // 90)
    font = ImageFont.load_default(size=size)
    for n, det in enumerate(image.get("detections", []), 1):
        x1, y1, x2, y2 = det["box"]
        color = COLORS.get(det["cls"], "#ffffff")
        draw.rectangle([x1, y1, x2, y2], outline=color, width=max(2, canvas.width // 600))
        score = "manual" if det["source"] == "manual" else f"{det['conf']:.2f}"
        label = f"#{n} {det['cls']} {score}"
        top = max(0, y1 - size - 6)
        draw.rectangle([x1, top, x1 + draw.textlength(label, font=font) + 8, top + size + 6], fill=color)
        draw.text((x1 + 4, top + 2), label, fill="#000000", font=font)
    gps = (f"GPS (EXIF) {image['lat']:.6f}, {image['lon']:.6f}" if image.get("lat") is not None
           else "No GPS in image metadata")
    draw.rectangle([0, 0, draw.textlength(gps, font=font) + 16, size + 12], fill="#000000")
    draw.text((8, 4), gps, fill="#ffffff", font=font)
    path = out / f"{image['id']}.jpg"
    canvas.save(path, quality=92)
    return path


def run_superimpose(store: ProjectStore):
    shutil.rmtree(store.dir / "superimposed", ignore_errors=True)
    for image in _each(store, "superimpose", [i for i in store.state["images"].values() if not i.get("corrupt")]):
        render(store, image)
        image["review"] = None
    return "Check every image, then approve or reject it"


def write_segregation(store: ProjectStore) -> dict:
    out = store.dir / "segregated"
    shutil.rmtree(out, ignore_errors=True)
    counts = {name: 0 for name in COLORS}
    for image in store.state["images"].values():
        if image.get("review") != "approved" or not image.get("detections"):
            continue
        with Image.open(store.dir / "preprocessed" / f"{image['id']}.jpg") as im:
            source = im.convert("RGB")
        for det in image["detections"]:
            folder = out / det["cls"]
            folder.mkdir(parents=True, exist_ok=True)
            x1, y1, x2, y2 = det["box"]
            pad = 0.15 * max(x2 - x1, y2 - y1)
            source.crop((max(0, int(x1 - pad)), max(0, int(y1 - pad)), min(source.width, int(x2 + pad)),
                         min(source.height, int(y2 + pad)))).save(folder / f"{det['id']}.jpg", quality=92)
            counts[det["cls"]] += 1
    return counts


def run_segregate(store: ProjectStore):
    counts = write_segregation(store)
    store.state["categories_approved"] = []
    return f"{sum(counts.values())} object crop(s) sorted into {sum(bool(v) for v in counts.values())} category folder(s)"


def run_gps(store: ProjectStore):
    records = []
    for info in store.state["srt"].values():
        parsed = parse_srt((store.dir / "srt" / info["file"]).read_text(errors="ignore"))
        records += parsed["records"]
    images = [i for i in store.state["images"].values() if not i.get("corrupt")]
    rows = match_images(images, records)
    step = max(1, len(records) // 1500)
    store.state["gps"] = {"rows": rows, "track": [[r["lat"], r["lon"]] for r in records[::step]],
                          "records": len(records)}
    matched = sum(r["source"] == "SRT" for r in rows)
    return (f"{matched} of {len(rows)} image(s) matched to SRT records, "
            f"{sum(r['source'] == 'EXIF' for r in rows)} on EXIF GPS only, "
            f"{sum(r['source'] == 'none' for r in rows)} unmatched" + ("" if records else " (no SRT uploaded)"))


RUNNERS = {"upload": run_upload, "preprocess": run_preprocess, "detect": run_detect,
           "superimpose": run_superimpose, "segregate": run_segregate, "gps": run_gps}


def store_image(store: ProjectStore, source: Path, name: str) -> None:
    image_id = uuid.uuid4().hex[:10]
    ext = Path(name).suffix.lower()
    (store.dir / "raw").mkdir(exist_ok=True)
    dest = store.dir / "raw" / f"{image_id}{ext}"
    shutil.copyfile(source, dest)
    info = analyse_pixels(dest)
    if not info.get("corrupt"):
        info.update(read_metadata(dest))
    store.state["images"][image_id] = {"id": image_id, "name": name, "file": dest.name,
                                       "bytes": dest.stat().st_size, "review": None, **info}


def store_srt(store: ProjectStore, source: Path, name: str) -> None:
    file_id = uuid.uuid4().hex[:10]
    (store.dir / "srt").mkdir(exist_ok=True)
    dest = store.dir / "srt" / f"{file_id}.srt"
    shutil.copyfile(source, dest)
    parsed = parse_srt(dest.read_text(errors="ignore"))
    store.state["srt"][file_id] = {"id": file_id, "name": name, "file": dest.name, "bytes": dest.stat().st_size,
                                   "records": len(parsed["records"]), "invalid": parsed["invalid"],
                                   "duplicate_times": parsed["duplicate_times"]}
