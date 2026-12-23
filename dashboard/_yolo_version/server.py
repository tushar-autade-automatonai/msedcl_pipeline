"""FastAPI backend of the stage-gated dashboard.

    python -m dashboard.server            # http://127.0.0.1:8100
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import threading
import uuid
import zipfile
from pathlib import Path, PurePosixPath

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from app.config import ROOT, Settings
from app.logging_setup import setup_logging
from dashboard import stages
from dashboard.workflow import (APPROVED, AWAITING, FAILED, PROCESSING, STAGES, ProjectStore, WorkflowError)

log = logging.getLogger("dashboard")
DATA = Path(os.getenv("DASHBOARD_DATA") or Path(Settings().data_dir) / "dashboard")
DIST = ROOT / "dashboard" / "web" / "dist"
IMAGE_EXT = {".jpg", ".jpeg", ".png"}
app = FastAPI(title="MSEDCL GIS Pipeline - demo")
_stores: dict[str, ProjectStore] = {}
_busy: set[str] = set()
_guard = threading.Lock()


@app.exception_handler(WorkflowError)
async def workflow_error(_: Request, exc: WorkflowError):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.middleware("http")
async def same_origin_writes(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin and origin.split("//")[-1] != request.headers.get("host"):
        return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
    return await call_next(request)


def store_for(pid: str) -> ProjectStore:
    if not re.fullmatch(r"[0-9a-f]{10}", pid):
        raise HTTPException(404, "Unknown project")
    with _guard:
        if pid not in _stores:
            try:
                _stores[pid] = ProjectStore(DATA, pid)
            except KeyError:
                raise HTTPException(404, "Unknown project")
        return _stores[pid]


def idle(pid: str) -> ProjectStore:
    store = store_for(pid)
    if pid in _busy:
        raise HTTPException(409, "A stage is processing - wait for it to finish")
    return store


def view(store: ProjectStore) -> dict:
    return {**store.snapshot(), "busy": store.state["id"] in _busy, "model": stages.model_info(),
            "colors": stages.COLORS, "order": STAGES}


class NewProject(BaseModel):
    name: str = "Survey"


@app.get("/api/projects")
def list_projects():
    DATA.mkdir(parents=True, exist_ok=True)
    out = []
    for path in DATA.iterdir():
        if (path / "state.json").is_file():
            state = store_for(path.name).state
            out.append({"id": state["id"], "name": state["name"], "created": state["created"]})
    return sorted(out, key=lambda p: p["created"], reverse=True)


@app.post("/api/projects")
def new_project(body: NewProject):
    DATA.mkdir(parents=True, exist_ok=True)
    store = ProjectStore.create(DATA, body.name)
    _stores[store.state["id"]] = store
    return view(store)


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    return view(store_for(pid))


@app.post("/api/projects/{pid}/files")
def upload(pid: str, files: list[UploadFile] = File(...)):
    store = idle(pid)
    skipped = []
    with tempfile.TemporaryDirectory(dir=store.dir) as tmp, store.lock:
        def take(path: Path, name: str):
            ext = path.suffix.lower()
            if ext in IMAGE_EXT:
                stages.store_image(store, path, name)
            elif ext == ".srt":
                stages.store_srt(store, path, name)
            else:
                skipped.append(name)

        for f in files:
            name = PurePosixPath((f.filename or "file").replace("\\", "/")).name
            path = Path(tmp) / f"{uuid.uuid4().hex}{Path(name).suffix.lower()}"
            with open(path, "wb") as out:
                shutil.copyfileobj(f.file, out)
            if path.suffix != ".zip":
                take(path, name)
                continue
            try:
                with zipfile.ZipFile(path) as zf:
                    for info in zf.infolist():
                        entry = PurePosixPath(info.filename).name
                        ext = Path(entry).suffix.lower()
                        if info.is_dir() or entry.startswith("._") or ext not in IMAGE_EXT | {".srt"}:
                            continue
                        if info.file_size > 200_000_000:
                            skipped.append(entry)
                            continue
                        member = Path(tmp) / f"{uuid.uuid4().hex}{ext}"
                        with zf.open(info) as src, open(member, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                        take(member, entry)
            except zipfile.BadZipFile:
                skipped.append(name)
        store.invalidate_after("upload")
        store.set("upload", status="Pending", message="Files changed - validate the upload")
    return {**view(store), "skipped": skipped}


@app.delete("/api/projects/{pid}/files/{file_id}")
def remove_file(pid: str, file_id: str):
    store = idle(pid)
    with store.lock:
        for group, folder in (("images", "raw"), ("srt", "srt")):
            if info := store.state[group].pop(file_id, None):
                (store.dir / folder / info["file"]).unlink(missing_ok=True)
                store.invalidate_after("upload")
                store.set("upload", status="Pending", message="Files changed - validate the upload")
                return view(store)
    raise HTTPException(404, "No such file")


class RunOptions(BaseModel):
    confidence: float | None = Field(None, ge=0.01, le=0.99)
    imgsz: int | None = Field(None, ge=320, le=2048)
    enhance: bool | None = None


def _check_stage(stage: str):
    if stage not in STAGES:
        raise HTTPException(404, "Unknown stage")


@app.post("/api/projects/{pid}/stages/{stage}/run")
def run_stage(pid: str, stage: str, options: RunOptions | None = None):
    _check_stage(stage)
    store = store_for(pid)
    with _guard:
        if pid in _busy:
            raise HTTPException(409, "A stage is already processing")
        store.require_previous(stage)
        if stage == "detect" and not stages.model_info()["configured"]:
            raise WorkflowError(stages.model_info()["message"])
        _busy.add(pid)
    if options:
        store.state["settings"].update(options.model_dump(exclude_none=True))
    store.invalidate_after(stage)
    store.set(stage, status=PROCESSING, stale=False, message="", progress=[0, 0])

    def work():
        try:
            message = stages.RUNNERS[stage](store)
            _busy.discard(pid)
            store.set(stage, status=AWAITING, message=message)
        except Exception as exc:
            log.exception("Stage %s failed for %s", stage, pid)
            _busy.discard(pid)
            store.set(stage, status=FAILED, message=str(exc)[:500])

    threading.Thread(target=work, daemon=True).start()
    return view(store)


@app.post("/api/projects/{pid}/stages/{stage}/approve")
def approve(pid: str, stage: str):
    _check_stage(stage)
    store = idle(pid)
    store.approve(stage)
    log.info("project %s: stage %s approved", pid, stage)
    return view(store)


class Reason(BaseModel):
    reason: str = ""


@app.post("/api/projects/{pid}/stages/{stage}/reject")
def reject(pid: str, stage: str, body: Reason | None = None):
    _check_stage(stage)
    store = idle(pid)
    store.reject(stage, body.reason if body else "")
    return view(store)


class Review(BaseModel):
    decision: str = Field(pattern="^(approved|rejected)$")


@app.post("/api/projects/{pid}/images/{image_id}/review")
def review(pid: str, image_id: str, body: Review):
    store = idle(pid)
    with store.lock:
        image = store.state["images"].get(image_id)
        if not image:
            raise HTTPException(404, "No such image")
        store.require_output("superimpose")
        if image.get("review") != body.decision:
            store.edited("superimpose")
            image["review"] = body.decision
            store.save()
    return view(store)


class Detection(BaseModel):
    cls: str | None = None
    box: list[float] | None = None


def _editable(store: ProjectStore, image_id: str, stage: str, cls: str | None) -> dict:
    image = store.state["images"].get(image_id)
    if not image or "detections" not in image:
        raise HTTPException(404, "No detections for this image")
    if stage not in ("detect", "superimpose", "segregate"):
        raise HTTPException(400, "Corrections are made in the detection, superimposed or segregation stage")
    if cls is not None and cls not in stages.COLORS:
        raise HTTPException(400, "Unknown class")
    store.require_output(stage)
    return image


def _after_edit(store: ProjectStore, image: dict, stage: str, classes: set):
    store.edited(stage)
    if stage == "segregate":
        store.state["categories_approved"] = [c for c in store.state["categories_approved"] if c not in classes]
        stages.write_segregation(store)
    else:
        image["review"] = None
        if (store.dir / "superimposed" / f"{image['id']}.jpg").is_file():
            stages.render(store, image)
    store.save()


@app.post("/api/projects/{pid}/images/{image_id}/detections")
def add_detection(pid: str, image_id: str, body: Detection, stage: str):
    store = idle(pid)
    with store.lock:
        image = _editable(store, image_id, stage, body.cls)
        width, height = image["processed_size"]
        if not body.cls or not body.box or len(body.box) != 4:
            raise HTTPException(400, "A class and a box are required")
        x1, x2 = sorted(min(max(v, 0), width) for v in (body.box[0], body.box[2]))
        y1, y2 = sorted(min(max(v, 0), height) for v in (body.box[1], body.box[3]))
        if x2 - x1 < 5 or y2 - y1 < 5:
            raise HTTPException(400, "The box is too small")
        image["detections"].append({"id": uuid.uuid4().hex[:8], "cls": body.cls, "conf": 1.0,
                                    "box": [x1, y1, x2, y2], "source": "manual"})
        _after_edit(store, image, stage, {body.cls})
    return view(store)


@app.patch("/api/projects/{pid}/images/{image_id}/detections/{det_id}")
def change_detection(pid: str, image_id: str, det_id: str, body: Detection, stage: str):
    store = idle(pid)
    with store.lock:
        image = _editable(store, image_id, stage, body.cls)
        det = next((d for d in image["detections"] if d["id"] == det_id), None)
        if not det or not body.cls:
            raise HTTPException(404, "No such detection")
        classes = {det["cls"], body.cls}
        det.update(cls=body.cls, source="manual", conf=1.0)
        _after_edit(store, image, stage, classes)
    return view(store)


@app.delete("/api/projects/{pid}/images/{image_id}/detections/{det_id}")
def delete_detection(pid: str, image_id: str, det_id: str, stage: str):
    store = idle(pid)
    with store.lock:
        image = _editable(store, image_id, stage, None)
        det = next((d for d in image["detections"] if d["id"] == det_id), None)
        if not det:
            raise HTTPException(404, "No such detection")
        image["detections"].remove(det)
        _after_edit(store, image, stage, {det["cls"]})
    return view(store)


@app.post("/api/projects/{pid}/categories/{cls}/approve")
def approve_category(pid: str, cls: str):
    store = idle(pid)
    with store.lock:
        if cls not in stages.COLORS or store.state["stages"]["segregate"]["status"] != AWAITING:
            raise WorkflowError("Categories are approved while segregation awaits validation")
        if cls not in store.state["categories_approved"]:
            store.state["categories_approved"].append(cls)
            store.save()
    return view(store)


@app.get("/api/projects/{pid}/image/{kind}/{image_id}")
def image_file(pid: str, kind: str, image_id: str, size: int = 0):
    store = store_for(pid)
    image = store.state["images"].get(image_id)
    if not image or kind not in ("raw", "preprocessed", "superimposed"):
        raise HTTPException(404)
    path = store.dir / kind / (image["file"] if kind == "raw" else f"{image_id}.jpg")
    if not path.is_file():
        raise HTTPException(404, "Not generated yet")
    if not size:
        return FileResponse(path, headers={"Cache-Control": "no-cache"})
    thumb = store.dir / "thumbs" / f"{kind}_{image_id}_{int(path.stat().st_mtime_ns)}_{min(max(size, 80), 2400)}.jpg"
    if not thumb.is_file():
        thumb.parent.mkdir(exist_ok=True)
        try:
            with Image.open(path) as im:
                small = ImageOps.exif_transpose(im).convert("RGB")
                small.thumbnail((min(max(size, 80), 2400),) * 2)
                small.save(thumb, "JPEG", quality=85)
        except OSError:
            raise HTTPException(422, "Image cannot be decoded")
    return FileResponse(thumb)


@app.get("/api/projects/{pid}/crop/{cls}/{det_id}")
def crop(pid: str, cls: str, det_id: str):
    store = store_for(pid)
    if cls not in stages.COLORS or not re.fullmatch(r"[0-9a-f]{8}", det_id):
        raise HTTPException(404)
    path = store.dir / "segregated" / cls / f"{det_id}.jpg"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, headers={"Cache-Control": "no-cache"})


if DIST.is_dir():
    app.mount("/", StaticFiles(directory=DIST, html=True), name="web")


if __name__ == "__main__":
    import uvicorn

    setup_logging(Path(Settings().data_dir) / "logs")
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("DASHBOARD_PORT", "8100")))
