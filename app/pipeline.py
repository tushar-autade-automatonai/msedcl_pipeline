"""Runs all stages in order. Every stage is re-runnable, so a crashed or partial run just resumes."""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from pathlib import Path

import yaml

from .config import Settings
from .modules.connections import connect_poles
from .modules.excel import generate_excel
from .modules.gps import assign_gps
from .modules.grouping import group_images
from .modules.schema import load_schema
from .modules.segregate import classify_images
from .modules.validate import validate_poles
from .modules.vlm.extractor import run_extraction
from .modules.vlm.providers import make_client
from .project import Project

log = logging.getLogger(__name__)


def load_overrides(project: Project) -> dict:
    path = project.feeder_info_path
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    values = data.get("values", {})
    if not isinstance(values, dict):
        raise ValueError("feeder_info.yaml: 'values' must be a mapping of column name to value")
    return {k: ("Yes" if v is True else "No" if v is False else v) for k, v in values.items() if v not in (None, "")}


def run_pipeline(project: Project, template: str | Path | None = None, use_vlm: bool = True) -> dict:
    db, s = project.db, project.settings
    template = Path(template or db.get_state("template") or s.default_template)
    status = {"running": True, "stage": "starting", "started": datetime.now().isoformat(timespec="seconds"),
              "progress": "", "results": {}}

    def stage(name, fn):
        status.update(stage=name, progress="")
        db.set_state("run", status)
        start = time.monotonic()
        status["results"][name] = fn()
        log.info("Stage %s finished in %.1fs", name, time.monotonic() - start)

    def progress(done, total):
        status["progress"] = f"{done}/{total}"
        db.set_state("run", status)

    try:
        # Fail fast on configuration errors before touching any data.
        schema = load_schema(template, s.attributes_config)
        overrides = load_overrides(project)
        unknown = sorted(set(overrides) - {a.name for a in schema.attributes})
        client = make_client(s) if use_vlm else None
        db.set_state("template", str(template))
        db.set_state("use_vlm", client is not None)
        db.clear_errors("config")
        for a in schema.attributes:
            if not a.configured:
                db.log_error("config", f"Template column '{a.name}' is not in attributes.yaml; left blank",
                             severity="warning")
        for name in unknown:
            db.log_error("config", f"feeder_info column '{name}' is not in the template", severity="warning")

        stage("segregation", lambda: classify_images(project, _view_client(client)))
        stage("grouping", lambda: group_images(project))
        stage("gps", lambda: assign_gps(project))
        stage("validation", lambda: validate_poles(project))
        if client:
            stage("vlm", lambda: run_extraction(project, schema, client, overrides, progress))
        level = "HT" if "ht" in template.stem.lower().split("_") else "LT"
        stage("connections", lambda: connect_poles(project, overrides, level))
        stage("excel", lambda: generate_excel(project, schema, overrides))
        status.update(stage="finished")
    except Exception as exc:
        log.exception("Pipeline failed")
        db.log_error("pipeline", str(exc))
        status.update(stage="failed", error=str(exc))
        raise
    finally:
        status.update(running=False, finished=datetime.now().isoformat(timespec="seconds"))
        db.set_state("run", status)
        summary = project.output / "processing_report.json"
        summary.write_text(json.dumps({**status, "statistics": statistics(project)}, indent=2), encoding="utf-8")
    return status


def _view_client(client):
    """Use the VLM for view classification (metadata-less photos) only if it is reachable."""
    if client is None:
        return None
    return client if client.health()[0] else None


def statistics(project: Project) -> dict:
    db = project.db

    def count(sql):
        return db.query(sql)[0]["n"]

    def groups(sql):
        return {r["k"] or "pending": r["n"] for r in db.query(sql)}

    views = groups("SELECT view k, COUNT(*) n FROM images WHERE corrupt IS NULL GROUP BY view")
    return {
        "total_images": count("SELECT COUNT(*) n FROM images"),
        "front": views.get("front", 0), "close": views.get("close", 0), "top": views.get("top", 0),
        "unknown_view": views.get("unknown", 0) + views.get("pending", 0),
        "corrupt_images": count("SELECT COUNT(*) n FROM images WHERE corrupt IS NOT NULL"),
        "poles": count("SELECT COUNT(*) n FROM poles"),
        "poles_processed": count("SELECT COUNT(*) n FROM poles WHERE vlm_status='done'"),
        "failed_groups": count("SELECT COUNT(*) n FROM poles WHERE status='blocked' OR vlm_status='failed'"),
        "gps": groups("SELECT gps_status k, COUNT(*) n FROM images WHERE pole_id IS NOT NULL "
                      "AND role IN ('front','close','top') GROUP BY gps_status"),
        "vlm": groups("SELECT vlm_status k, COUNT(*) n FROM poles GROUP BY vlm_status"),
        "attributes_to_verify": count("SELECT COUNT(*) n FROM attributes WHERE review=1"),
        "outputs": db.get_state("outputs"),
    }


def open_project(name: str) -> Project:
    return Project(name, Settings())
