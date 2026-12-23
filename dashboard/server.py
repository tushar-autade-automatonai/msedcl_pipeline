"""FastAPI backend of the stage-gated dashboard.

    python -m dashboard.server            # http://127.0.0.1:8100
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import uuid
import zipfile
from pathlib import Path, PurePosixPath

import yaml
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from app.config import ROOT, Settings
from app.logging_setup import setup_logging
from app.modules.excel import pole_row
from app.modules.grouping import group_images, pole_images
from app.modules.ingest import ALLOWED, ingest_files
from app.pipeline import load_overrides
from dashboard import stages
from dashboard.workflow import (APPROVED, AWAITING, FAILED, PROCESSING, STAGES, ProjectStore, WorkflowError)

log = logging.getLogger("dashboard")
DATA = Path(os.getenv("DASHBOARD_DATA") or Path(Settings().data_dir) / "dashboard5")
DIST = ROOT / "dashboard" / "web" / "dist"
app = FastAPI(title="MSEDCL Pole Mapping - stage approval")
_stores: dict[str, ProjectStore] = {}
_projects: dict[Path, object] = {}
_busy: set[str] = set()
_guard = threading.RLock()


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


def project_for(pid: str):
    store_for(pid)
    with _guard:
        key = DATA / pid
        if key not in _projects:
            _projects[key] = stages.open_project(DATA, pid)
        return _projects[key]


def idle(pid: str) -> ProjectStore:
    store = store_for(pid)
    if pid in _busy:
        raise HTTPException(409, "A stage is processing - wait for it to finish")
    return store


def view(pid: str) -> dict:
    store, project = store_for(pid), project_for(pid)
    db = project.db
    images = db.query("SELECT id,original_name,size,lat,lon,corrupt,view,view_conf,view_method,pole_id,role,excluded,"
                      "gps_status,assigned_lat,assigned_lon,pitch,captured_at FROM images ORDER BY captured_at,"
                      "original_name")
    poles = db.query("SELECT pole_id,lat,lon,status,flags,vlm_status,confirmed,error FROM poles ORDER BY pole_id")
    review = {r["pole_id"]: r["n"] for r in db.query(
        "SELECT pole_id, COUNT(*) n FROM attributes WHERE review=1 GROUP BY pole_id")}
    for pole in poles:
        pole["flags"] = json.loads(pole["flags"] or "[]")
        pole["review"] = review.get(pole["pole_id"], 0)
    srt_dir = project.dir / "srt"
    settings = project.settings
    return {**store.snapshot(), "busy": pid in _busy, "order": STAGES, "images": images, "poles": poles,
            "srt": sorted(p.name for p in srt_dir.glob("*")) if srt_dir.is_dir() else [],
            "feeder_info": project.feeder_info_path.is_file(),
            "vlm": {"selected": store.state["settings"].get("vlm") or settings.vlm_provider,
                    "anthropic": settings.anthropic_model, "ollama": settings.ollama_model},
            "outputs": db.get_state("outputs") or {},
            "issues": db.query("SELECT stage,severity,pole_id,message FROM errors ORDER BY id DESC LIMIT 100")}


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
    return view(store.state["id"])


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    return view(pid)


class SettingsEdit(BaseModel):
    level: str | None = Field(None, pattern="^(LT|HT)$")
    vlm: str | None = Field(None, pattern="^(anthropic|haiku|ollama|none)$")


@app.patch("/api/projects/{pid}/settings")
def edit_settings(pid: str, body: SettingsEdit):
    store = idle(pid)
    with store.lock:
        changes = body.model_dump(exclude_none=True)
        if changes.get("level", store.state["settings"]["level"]) != store.state["settings"]["level"]:
            store.invalidate_after("superimpose")  # a different template: redo attributes
        store.state["settings"].update(changes)
        store.save()
    return view(pid)


def _files_changed(store: ProjectStore):
    store.invalidate_after("upload")
    store.set("upload", status="Pending", message="Files changed - validate the upload")


@app.post("/api/projects/{pid}/files")
def upload(pid: str, files: list[UploadFile] = File(...)):
    store, project = idle(pid), project_for(pid)
    skipped, batch, duplicates = [], [], 0
    with store.lock, tempfile.TemporaryDirectory(dir=store.dir) as tmp:
        def take(path: Path, name: str):
            ext = path.suffix.lower()
            if ext in ALLOWED:
                batch.append((path, name, ""))
            elif ext == ".srt":
                (project.dir / "srt").mkdir(exist_ok=True)
                shutil.copyfile(path, project.dir / "srt" / name)
            elif ext in (".yaml", ".yml"):
                try:
                    data = yaml.safe_load(path.read_text(encoding="utf-8"))
                    assert isinstance(data["values"], dict)
                except Exception:
                    skipped.append(f"{name} (needs a 'values:' mapping)")
                    return
                shutil.copyfile(path, project.feeder_info_path)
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
                        if info.is_dir() or entry.startswith("._") or ext not in ALLOWED | {".srt"}:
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
        counts = ingest_files(project, batch)
        duplicates = counts["duplicate"]
        _files_changed(store)
    if duplicates:
        skipped.append(f"{duplicates} exact duplicate(s)")
    return {**view(pid), "skipped": skipped}


@app.delete("/api/projects/{pid}/images/{image_id}")
def remove_image(pid: str, image_id: str):
    store, project = idle(pid), project_for(pid)
    with store.lock:
        image = project.db.one("SELECT path FROM images WHERE id=?", (image_id,))
        if not image:
            raise HTTPException(404, "No such image")
        Path(image["path"]).unlink(missing_ok=True)  # the project's own copy
        project.db.execute("DELETE FROM images WHERE id=?", (image_id,))
        _files_changed(store)
    return view(pid)


class RunOptions(BaseModel):
    pass


def _check_stage(stage: str):
    if stage not in STAGES:
        raise HTTPException(404, "Unknown stage")


@app.post("/api/projects/{pid}/stages/{stage}/run")
def run_stage(pid: str, stage: str):
    _check_stage(stage)
    store, project = store_for(pid), project_for(pid)
    with _guard:
        if pid in _busy:
            raise HTTPException(409, "A stage is already processing")
        store.require_previous(stage)
        _busy.add(pid)
    store.invalidate_after(stage)
    store.set(stage, status=PROCESSING, stale=False, message="", progress=[0, 0])

    def work():
        try:
            message = stages.RUNNERS[stage](project, store)
            _busy.discard(pid)
            store.set(stage, status=AWAITING, message=message)
        except Exception as exc:
            log.exception("Stage %s failed for %s", stage, pid)
            _busy.discard(pid)
            store.set(stage, status=FAILED, message=str(exc)[:600])

    threading.Thread(target=work, daemon=True).start()
    return view(pid)


def _stop_reason(stage: str, project) -> str:
    """Why an unattended run must not approve this stage by itself."""
    if stage == "segregate":
        n = project.db.query("SELECT COUNT(*) n FROM images WHERE role='unassigned' AND excluded=0")[0]["n"]
        return f"{n} image(s) belong to no pole - assign or exclude them" if n else ""
    if stage == "superimpose":
        n = project.db.query("SELECT COUNT(*) n FROM poles WHERE status='blocked'")[0]["n"]
        return f"{n} pole(s) are blocked - check them" if n else ""
    return ""


@app.post("/api/projects/{pid}/run-all")
def run_all(pid: str):
    """Stages 1-4 in one go. Stages 1-3 are approved automatically unless something needs a person;
    the attribute values are always left for review."""
    store, project = store_for(pid), project_for(pid)
    with _guard:
        if pid in _busy:
            raise HTTPException(409, "A stage is already processing")
        _busy.add(pid)

    def work():
        stage = "upload"
        try:
            for stage in ("upload", "segregate", "superimpose", "vlm"):
                status = store.snapshot()["stages"][stage]["status"]
                if status == APPROVED:
                    continue
                if status != AWAITING:
                    store.invalidate_after(stage)
                    store.set(stage, status=PROCESSING, stale=False, message="", progress=[0, 0])
                    message = stages.RUNNERS[stage](project, store)
                    store.set(stage, status=AWAITING, message=message)
                if stage == "vlm":
                    break
                if reason := _stop_reason(stage, project):
                    store.set(stage, message=f"Stopped: {reason}, then approve and run again")
                    break
                store.approve(stage)
                log.info("project %s: stage %s approved automatically (run all)", pid, stage)
        except Exception as exc:
            log.exception("Run all failed at %s for %s", stage, pid)
            store.set(stage, status=FAILED, message=str(exc)[:600])
        finally:
            _busy.discard(pid)

    threading.Thread(target=work, daemon=True).start()
    return view(pid)


@app.post("/api/projects/{pid}/stages/{stage}/approve")
def approve(pid: str, stage: str):
    _check_stage(stage)
    idle(pid).approve(stage)
    log.info("project %s: stage %s approved", pid, stage)
    return view(pid)


class Reason(BaseModel):
    reason: str = ""


@app.post("/api/projects/{pid}/stages/{stage}/reject")
def reject(pid: str, stage: str, body: Reason | None = None):
    _check_stage(stage)
    idle(pid).reject(stage, body.reason if body else "")
    return view(pid)


class ImageEdit(BaseModel):
    view: str | None = Field(None, pattern="^(front|close|top)$")
    pole_id: str | None = None
    excluded: bool | None = None


@app.patch("/api/projects/{pid}/images/{image_id}")
def edit_image(pid: str, image_id: str, edit: ImageEdit):
    """Manual correction of the segregation; poles are regrouped straight away."""
    store, project = idle(pid), project_for(pid)
    db = project.db
    with store.lock:
        store.require_output("segregate")
        img = db.one("SELECT * FROM images WHERE id=?", (image_id,))
        if not img:
            raise HTTPException(404, "No such image")
        changes: dict = {}
        if edit.view:
            changes.update(view=edit.view, manual_view=1, view_conf=1.0, view_method="manual")
            if img["pole_id"]:
                changes["manual_pole"] = 1
        if edit.pole_id is not None:
            pole_id = edit.pole_id.strip().upper()
            if pole_id and not re.fullmatch(r"POLE_\d+", pole_id):
                raise HTTPException(400, "Pole ID must look like POLE_001")
            changes.update(pole_id=pole_id or None, manual_pole=1 if pole_id else 0, duplicate_of=None)
        if edit.excluded is not None:
            changes["excluded"] = int(edit.excluded)
        if changes:
            db.update("images", "id", image_id, **changes)
            db.execute("UPDATE poles SET input_hash=NULL, confirmed=0, vlm_status='pending' WHERE pole_id IN (?,?)",
                       (img["pole_id"], changes.get("pole_id")))
            group_images(project)
            store.edited("segregate")
    return view(pid)


@app.post("/api/projects/{pid}/poles/{pole_id}/confirm")
def confirm_pole(pid: str, pole_id: str):
    """Operator accepts a blocked pole so that it is sent to the VLM."""
    store, project = idle(pid), project_for(pid)
    with store.lock:
        store.require_output("superimpose")
        if not project.db.update("poles", "pole_id", pole_id, confirmed=1, status="ready"):
            raise HTTPException(404, "No such pole")
        store.edited("superimpose")
    return view(pid)


@app.get("/api/projects/{pid}/poles/{pole_id}/attributes")
def attributes(pid: str, pole_id: str):
    store, project = store_for(pid), project_for(pid)
    pole = project.db.one("SELECT * FROM poles WHERE pole_id=?", (pole_id,))
    if not pole:
        raise HTTPException(404, "No such pole")
    schema = stages.schema_for(project, store.state["settings"]["level"])
    stored = {r["name"]: r for r in project.db.query("SELECT * FROM attributes WHERE pole_id=?", (pole_id,))}
    row = pole_row(project, schema, pole, load_overrides(project), stored)
    out = []
    for a in schema.attributes:
        info, saved = row[a.name], row[a.name]["stored"] or {}
        out.append({"name": a.name, "value": info["value"], "origin": info["origin"], "allowed": a.allowed or [],
                    "confidence": saved.get("confidence"), "source_image": saved.get("source_image"),
                    "remarks": saved.get("remarks"), "review": bool(saved.get("review"))})
    return out


class AttributeEdit(BaseModel):
    name: str
    value: str = Field(max_length=500)


@app.patch("/api/projects/{pid}/poles/{pole_id}/attributes")
def edit_attribute(pid: str, pole_id: str, edit: AttributeEdit):
    store, project = idle(pid), project_for(pid)
    with store.lock:
        store.require_output("vlm")
        level = store.state["settings"]["level"]
        if not project.db.one("SELECT 1 FROM poles WHERE pole_id=?", (pole_id,)):
            raise HTTPException(404, "No such pole")
        if edit.name not in {a.name for a in stages.schema_for(project, level).attributes}:
            raise HTTPException(400, "Not a column of the template")
        project.db.upsert("attributes", {"pole_id": pole_id, "name": edit.name, "value": edit.value,
                                         "confidence": 1.0, "source_image": "", "review": 0, "origin": "manual",
                                         "remarks": "entered by operator"}, ("pole_id", "name"))
        stages.excel(project, level)
        store.edited("vlm")
    return view(pid)


@app.get("/api/projects/{pid}/image/{kind}/{image_id}")
def image_file(pid: str, kind: str, image_id: str, size: int = 0):
    project = project_for(pid)
    image = project.db.one("SELECT id,path FROM images WHERE id=?", (image_id,))
    if not image or kind not in ("original", "superimposed"):
        raise HTTPException(404)
    path = Path(image["path"]) if kind == "original" else project.output / "superimposed" / f"{image['id']}.jpg"
    if not path.is_file():
        raise HTTPException(404, "Not generated yet")
    if not size:
        return FileResponse(path, headers={"Cache-Control": "no-cache"})
    size = max(80, min(size, 2400))
    try:
        with Image.open(path) as im:
            im.draft("RGB", (size, size))
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((size, size))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
    except OSError:
        raise HTTPException(422, "Image cannot be decoded")
    return Response(buf.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "no-cache"})


@app.get("/api/projects/{pid}/connections")
def connections(pid: str):
    folder = project_for(pid).output / "connections"
    features = []
    for path in sorted(folder.rglob("*.geojson")) if folder.is_dir() else []:
        features += json.loads(path.read_text(encoding="utf-8")).get("features", [])
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/projects/{pid}/download/{kind}")
def download(pid: str, kind: str):
    project = project_for(pid)
    if kind == "geojson":
        return JSONResponse(connections(pid), headers={"Content-Disposition": 'attachment; filename="links.geojson"'})
    outputs = project.db.get_state("outputs") or {}
    if kind not in ("report", "import", "gps_csv") or kind not in outputs:
        raise HTTPException(404, "Not generated yet")
    path = project.output / outputs[kind]
    return FileResponse(path, filename=path.name)


if DIST.is_dir():
    app.mount("/", StaticFiles(directory=DIST, html=True), name="web")


if __name__ == "__main__":
    import uvicorn

    setup_logging(Path(Settings().data_dir) / "logs")
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("DASHBOARD_PORT", "8100")))
