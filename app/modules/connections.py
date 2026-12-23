"""Pole-to-pole connections, using the team's substation.py / connection.py unchanged.

Runs after extraction (HT/LT level comes from pole_category) and before Excel.
"""
from __future__ import annotations

import contextlib
import io
import logging
import shutil
import sys
import threading
from datetime import datetime

from ..config import ROOT
from ..project import Project
from .grouping import pole_images

log = logging.getLogger(__name__)
_lock = threading.Lock()  # connection.py keeps its settings in module globals


def _team_logic():
    if str(ROOT) not in sys.path:
        sys.path.append(str(ROOT))
    import substation
    return substation


def _pole_level(db, pole_id: str, overrides: dict, default: str) -> str:
    row = db.one("SELECT value FROM attributes WHERE pole_id=? AND name='pole_category'", (pole_id,))
    text = str(overrides.get("pole_category") or (row and row["value"]) or "").upper()
    if "HT" in text:          # "HT and LT Pole" stays on the HT line, as in substation.py
        return "HT"
    if "LT" in text:
        return "LT"
    return default


def _poles(db, overrides: dict, default_level: str) -> list[dict]:
    out = []
    for n, pole in enumerate(db.query("SELECT * FROM poles WHERE lat IS NOT NULL ORDER BY pole_id"), 2):
        images = pole_images(db, pole["pole_id"])
        ref = images.get("front") or images.get("close") or images.get("top")
        if not ref:
            continue
        times = sorted(i["captured_at"] for i in images.values() if i["captured_at"])
        out.append({"pole_id": pole["pole_id"], "lat": pole["lat"], "lon": pole["lon"],
                    "alt": (images.get("top") or ref)["alt"], "filename": ref["original_name"],
                    "filepath": ref["processed_path"],
                    "timestamp": datetime.fromisoformat(times[0]) if times else None,
                    "excel_row": n, "level": _pole_level(db, pole["pole_id"], overrides, default_level),
                    "excel_cut": None, "excel_tm": None})
    return out


def _results_for(graph, poles: list[dict]) -> dict:
    order = {p["pole_id"]: i for i, p in enumerate(sorted(
        poles, key=lambda p: (p["timestamp"] or datetime.max, p["filename"])))}
    results = {}
    for pole in poles:
        pid = pole["pole_id"]
        if pid not in graph or graph.degree(pid) == 0:
            continue
        neighbours = sorted(graph.neighbors(pid), key=order.get)
        low = any(graph[pid][n].get("flagged") for n in neighbours)
        note = "from pole links: " + ", ".join(
            f"{n} ({graph[pid][n]['distance']:.0f} m{', LOW confidence' if graph[pid][n].get('flagged') else ''})"
            for n in neighbours)
        degree = graph.degree(pid)

        def entry(value, review=low):
            return {"value": value, "review": int(review), "confidence": 0.5 if low else 0.9, "remarks": note}

        item = {"end_point": entry("Yes" if degree == 1 else "No"),
                "cut_point": entry("Yes" if degree > 2 else "No")}
        before = [n for n in neighbours if order[n] < order[pid]]
        after = [n for n in neighbours if order[n] > order[pid]]
        if before:
            item["adjacent_pole_id_prev"] = entry(", ".join(before))
        if after:
            item["adjacent_pole_id_next"] = entry(", ".join(after))
        results[pid] = item
    return results


def connect_poles(project: Project, overrides: dict, default_level: str = "LT") -> dict:
    db = project.db
    db.clear_errors("connections")
    db.set_state("connections", {})
    try:
        team = _team_logic()
    except ImportError as exc:
        db.log_error("connections", f"substation.py / connection.py could not be loaded: {exc}")
        return {"links": 0, "error": str(exc)}
    C = team.C
    out = project.output / "connections"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    srt_dir = project.dir / "srt"  # optional DJI flight logs
    srt_dir.mkdir(exist_ok=True)

    poles = _poles(db, overrides, default_level)
    results, links = {}, 0
    for level, merge_m, stitch_m in (("HT", C.MERGE_DUP_M, C.STITCH_MAX_M),
                                     ("LT", team.LT_MERGE_DUP_M, team.LT_STITCH_MAX_M)):
        mine = [dict(p) for p in poles if p["level"] == level]
        if len(mine) < 2:
            continue
        console = io.StringIO()
        try:
            with _lock, contextlib.redirect_stdout(console):
                graph, kept, _ = team.build_and_save(mine, str(srt_dir), None, f"{project.name}_{level}",
                                                     str(out), level, merge_m, stitch_m, False)
                C.save_geojson(graph, kept, f"{project.name}_{level}", str(out))
        except Exception as exc:
            log.exception("Connection logic failed for %s poles", level)
            db.log_error("connections", f"{level}: {exc}")
            continue
        finally:
            if console.getvalue():
                log.info("connection.py (%s):\n%s", level, console.getvalue().strip())
        for pole_id in sorted({p["pole_id"] for p in mine} - {p["pole_id"] for p in kept}):
            db.log_error("connections", f"Within {merge_m:.0f} m of another {level} pole, so the connection logic "
                         "treated them as one - check for a duplicate", pole_id=pole_id, severity="warning")
        results.update(_results_for(graph, kept))
        links += graph.number_of_edges()
    db.set_state("connections", results)
    stats = {"links": links, "poles_linked": len(results)}
    log.info("Connections: %s", stats)
    return stats
