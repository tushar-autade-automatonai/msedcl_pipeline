"""Module 9: FastAPI backend + static dashboard."""
from __future__ import annotations

import io
import logging
import shutil
import tempfile
import threading
import uuid
from pathlib import Path

import openpyxl
import yaml
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel

from .config import ROOT, Settings
from .modules.excel import generate_excel
from .modules.ingest import ALLOWED, ingest_files, ingest_zip
from .modules.schema import load_schema
from .pipeline import load_overrides, run_pipeline, statistics
from .project import Project

log = logging.getLogger(__name__)
app = FastAPI(title="MSEDCL Pole Mapping Pipeline")
STATIC = Path(__file__).parent / "static"
TEMPLATES = ROOT / "templates"
_projects: dict[str, Project] = {}
_busy: set[str] = set()
_lock = threading.Lock()


def project(name: str) -> Project:
    with _lock:
        if name not in _projects:
            try:
                _projects[name] = Project(name, Settings())
            except ValueError as exc:
                raise HTTPException(400, str(exc))
        return _projects[name]


def _claim(name: str) -> None:
    with _lock:
        if name in _busy:
            raise HTTPException(409, "The pipeline is already running for this project")
        _busy.add(name)


def _release(name: str) -> None:
    with _lock:
        _busy.discard(name)


@app.middleware("http")
async def same_origin_writes(request: Request, call_next):
    """Block other websites from driving this local server through the operator's browser."""
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin and origin.split("//")[-1] != request.headers.get("host"):
        return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
    return await call_next(request)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/templates")
def templates():
    return sorted(p.name for p in TEMPLATES.glob("*.xlsx"))


@app.post("/api/projects/{name}/upload")
def upload(name: str, files: list[UploadFile] = File(...)):
    prj = project(name)
    _claim(name)
    try:
        with tempfile.TemporaryDirectory(dir=prj.dir) as tmp:
            batch, totals = [], {"added": 0, "duplicate": 0, "skipped": 0, "failed": 0}
            for f in files:
                original = Path((f.filename or "").replace("\\", "/"))
                ext = original.suffix.lower()
                target = Path(tmp) / f"{uuid.uuid4().hex}{ext}"
                if ext == ".srt":  # DJI flight log, used by the connection logic
                    (prj.dir / "srt").mkdir(exist_ok=True)
                    with open(prj.dir / "srt" / original.name, "wb") as out:
                        shutil.copyfileobj(f.file, out)
                    continue
                if ext not in ALLOWED and ext != ".zip":
                    totals["skipped"] += 1
                    continue
                with open(target, "wb") as out:
                    shutil.copyfileobj(f.file, out)
                if ext == ".zip":
                    try:
                        for k, v in ingest_zip(prj, target, Path(tmp)).items():
                            totals[k] += v
                    except Exception as exc:
                        prj.db.log_error("upload", f"{original.name}: {exc}")
                        totals["failed"] += 1
                else:
                    batch.append((target, original.name, original.parent.as_posix()))
            for k, v in ingest_files(prj, batch).items():
                totals[k] += v
        return totals
    finally:
        _release(name)


class RunRequest(BaseModel):
    template: str | None = None
    use_vlm: bool = True


@app.post("/api/projects/{name}/run")
def run(name: str, req: RunRequest):
    prj = project(name)
    template = None
    if req.template:
        template = TEMPLATES / Path(req.template).name
        if not template.is_file():
            raise HTTPException(400, "Unknown template")
    _claim(name)

    def work():
        try:
            run_pipeline(prj, template, req.use_vlm)
        except Exception:
            pass  # already logged and stored in the run status
        finally:
            _release(name)

    threading.Thread(target=work, daemon=True).start()
    return {"started": True}


@app.get("/api/projects/{name}/status")
def status(name: str):
    prj = project(name)
    run_state = prj.db.get_state("run", {"stage": "not started"})
    run_state["running"] = name in _busy and run_state.get("running", False)
    return {"run": run_state, "stats": statistics(prj),
            "errors": prj.db.query("SELECT stage,severity,pole_id,message FROM errors ORDER BY id DESC LIMIT 100")}


@app.get("/api/projects/{name}/poles")
def poles(name: str, only_issues: bool = False, offset: int = 0, limit: int = 30):
    db = project(name).db
    where = ("WHERE status='blocked' OR flags!='[]' OR vlm_status='failed' OR EXISTS"
             "(SELECT 1 FROM attributes a WHERE a.pole_id=poles.pole_id AND a.review=1)") if only_issues else ""
    total = db.query(f"SELECT COUNT(*) n FROM poles {where}")[0]["n"]
    rows = db.query(f"SELECT * FROM poles {where} ORDER BY pole_id LIMIT ? OFFSET ?", (min(limit, 200), offset))
    for row in rows:
        row["images"] = db.query("SELECT id,original_name,view,role,view_conf,view_method FROM images "
                                 "WHERE pole_id=? AND excluded=0 ORDER BY role", (row["pole_id"],))
        row["review_count"] = db.query("SELECT COUNT(*) n FROM attributes WHERE pole_id=? AND review=1",
                                       (row["pole_id"],))[0]["n"]
    loose = db.query("SELECT id,original_name,view,role,view_conf,view_method,excluded,corrupt FROM images "
                     "WHERE pole_id IS NULL OR excluded=1 LIMIT 200")
    return {"total": total, "poles": rows, "unassigned": loose}


@app.get("/api/projects/{name}/thumb/{image_id}")
def thumb(name: str, image_id: str, size: int = 420):
    img = project(name).db.one("SELECT path FROM images WHERE id=?", (image_id,))
    if not img:
        raise HTTPException(404)
    size = max(100, min(size, 2400))
    try:
        with Image.open(img["path"]) as im:
            im.draft("RGB", (size, size))
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((size, size))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
    except OSError:
        raise HTTPException(422, "Image cannot be decoded")
    return Response(buf.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


class ImageEdit(BaseModel):
    view: str | None = None
    pole_id: str | None = None
    excluded: bool | None = None


@app.patch("/api/projects/{name}/images/{image_id}")
def edit_image(name: str, image_id: str, edit: ImageEdit):
    db = project(name).db
    img = db.one("SELECT * FROM images WHERE id=?", (image_id,))
    if not img:
        raise HTTPException(404)
    changes: dict = {}
    if edit.view is not None:
        if edit.view not in ("front", "close", "top"):
            raise HTTPException(400, "view must be front, close or top")
        changes.update(view=edit.view, manual_view=1, view_conf=1.0, view_method="manual")
        if img["pole_id"]:  # keep it on its current pole
            changes["manual_pole"] = 1
    if edit.pole_id is not None:
        pole_id = edit.pole_id.strip().upper()
        if pole_id and not (pole_id.startswith("POLE_") and pole_id[5:].isdigit()):
            raise HTTPException(400, "Pole ID must look like POLE_001")
        changes.update(pole_id=pole_id or None, manual_pole=1 if pole_id else 0, duplicate_of=None)
    if edit.excluded is not None:
        changes["excluded"] = int(edit.excluded)
    if changes:
        db.update("images", "id", image_id, **changes)
        # The pole's photo set changed: force re-extraction on the next run.
        db.execute("UPDATE poles SET input_hash=NULL, confirmed=0 WHERE pole_id IN (?,?)",
                   (img["pole_id"], changes.get("pole_id")))
    return {"ok": True}


@app.post("/api/projects/{name}/poles/{pole_id}/confirm")
def confirm_pole(name: str, pole_id: str):
    """Operator accepts the grouping as-is; the next run may send it to the VLM."""
    if not project(name).db.update("poles", "pole_id", pole_id, confirmed=1):
        raise HTTPException(404)
    return {"ok": True}


@app.get("/api/projects/{name}/poles/{pole_id}/attributes")
def attributes(name: str, pole_id: str):
    return project(name).db.query("SELECT * FROM attributes WHERE pole_id=? ORDER BY review DESC, name", (pole_id,))


class AttributeEdit(BaseModel):
    name: str
    value: str


@app.patch("/api/projects/{name}/poles/{pole_id}/attributes")
def edit_attribute(name: str, pole_id: str, edit: AttributeEdit):
    db = project(name).db
    if not db.update_attr(pole_id, edit.name, edit.value):
        raise HTTPException(404)
    return {"ok": True}


@app.post("/api/projects/{name}/excel")
def regenerate_excel(name: str):
    prj = project(name)
    _claim(name)
    try:
        s = prj.settings
        schema = load_schema(prj.db.get_state("template") or s.default_template, s.attributes_config)
        return generate_excel(prj, schema, load_overrides(prj))
    finally:
        _release(name)


@app.post("/api/projects/{name}/feeder-info")
def feeder_info(name: str, file: UploadFile = File(...)):
    raw = file.file.read(1_000_000)
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
        assert isinstance(data, dict) and isinstance(data.get("values"), dict)
    except Exception:
        raise HTTPException(400, "Expected YAML with a 'values:' mapping (see config/feeder_info.example.yaml)")
    project(name).feeder_info_path.write_bytes(raw)
    return {"columns": len(data["values"])}


@app.post("/api/templates")
def add_template(file: UploadFile = File(...)):
    name = Path((file.filename or "").replace("\\", "/")).name
    if not name.lower().endswith(".xlsx") or name.startswith("."):
        raise HTTPException(400, "Upload an .xlsx template")
    raw = file.file.read(20_000_000)
    try:
        openpyxl.load_workbook(io.BytesIO(raw), read_only=True)
    except Exception:
        raise HTTPException(400, "Not a readable Excel workbook")
    if (TEMPLATES / name).exists():
        raise HTTPException(409, "A template with this name already exists")
    (TEMPLATES / name).write_bytes(raw)
    return {"name": name}


@app.get("/api/projects/{name}/download/{kind}")
def download(name: str, kind: str):
    prj = project(name)
    outputs = prj.db.get_state("outputs") or {}
    if kind not in ("report", "import", "gps_csv") or kind not in outputs:
        raise HTTPException(404, "Not generated yet")
    path = prj.output / outputs[kind]
    return FileResponse(path, filename=path.name)


app.mount("/static", StaticFiles(directory=STATIC), name="static")
