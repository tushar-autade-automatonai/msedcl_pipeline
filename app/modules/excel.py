"""Modules 8 + report: fill a copy of the template (never the template itself)."""
from __future__ import annotations

import copy
import csv
import json
import logging
from datetime import datetime
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from ..project import Project
from .grouping import pole_images
from .schema import TemplateSchema, data_sheet

log = logging.getLogger(__name__)
HEADER_FILL = PatternFill("solid", fgColor="FFFFF2CC")
REVIEW_FILL = PatternFill("solid", fgColor="FFFFE699")
GPS_HEADER = ["Pole ID", "Image Name", "Image Type", "Latitude", "Longitude", "Metadata Status"]


def pole_row(project: Project, schema: TemplateSchema, pole: dict, overrides: dict,
             attrs: dict[str, dict]) -> dict[str, dict]:
    """Resolve every template column for one pole into {name: {value, origin, ...}}."""
    images = pole_images(project.db, pole["pole_id"])
    top, front = images.get("top"), images.get("front")
    lat, lon = pole["lat"], pole["lon"]
    out = {}
    for a in schema.attributes:
        stored = attrs.get(a.name)
        value, origin = None, a.source
        if a.name in overrides:
            value, origin = overrides[a.name], "master"
        elif a.source == "gps" and lat is not None:
            if a.name in ("latitude", "location_code_x"):
                value = round(lat, 8)
            elif a.name in ("longitude", "location_code_y"):
                value = round(lon, 8)
            elif a.name == "dgps_coordinates":
                value = f"{lat:.8f}, {lon:.8f}"
            elif a.name == "altitude" and top:
                value = top["alt"]
        elif a.source == "system":
            if a.name == "drone_image_reference":
                ref = front or images.get("close") or top
                value = ref["original_name"] if ref else None
            elif a.name == "pole_condition_photo" and front:
                value = "Captured"
        if stored and (stored["origin"] == "manual" or (stored["origin"] in ("vlm", "connection")
                                                      and a.name not in overrides)):
            value, origin = stored["value"], stored["origin"]
        out[a.name] = {"value": value if value != "" else None, "origin": origin, "stored": stored}
    return out


def merge_connections(attrs: dict[str, dict], links: dict[str, dict]) -> dict[str, dict]:
    """Network-derived values replace the photo guess; a disagreement is flagged. Manual edits win."""
    merged = dict(attrs)
    for name, link in links.items():
        seen = attrs.get(name)
        if seen and seen["origin"] == "manual":
            continue
        row = {**link, "source_image": "none", "origin": "connection"}
        if seen and seen["value"] in ("Yes", "No") and seen["value"] != link["value"]:
            row.update(review=1, remarks=f"photos suggested {seen['value']}; {row['remarks']}")
        merged[name] = row
    return merged


def _cell_value(value, kind: str):
    if value is None:
        return None
    if kind in ("int", "float"):
        try:
            return int(value) if kind == "int" else float(value)
        except (TypeError, ValueError):
            pass
    if isinstance(value, str) and value[:1] in ("=", "+", "@"):
        return "'" + value  # never let data become a formula
    return value


def _sheet(wb, title: str, header: list[str], rows: list[list]):
    name, n = title, 2
    while name in wb.sheetnames:
        name, n = f"{title} {n}", n + 1
    ws = wb.create_sheet(name)
    ws.append(header)
    for row in rows:
        ws.append([_cell_value(v, "str") for v in row])
    for cell in ws[1]:
        cell.font, cell.fill = Font(bold=True), HEADER_FILL
        cell.alignment = Alignment(vertical="top")
    for i, head in enumerate(header, 1):
        width = max([len(str(head))] + [len(str(r[i - 1] or "")) for r in rows[:200]])
        ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 10), 60)
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions
    return ws


def _fill_template(ws, schema: TemplateSchema, rows: list[dict], project: Project) -> None:
    """Append after existing data. A pole already present only gets its empty cells filled."""
    columns = {a.name: a for a in schema.attributes}
    ref_col = columns.get("drone_image_reference")
    last = 1
    existing = {}
    for r in range(2, ws.max_row + 1):
        if any(ws.cell(r, a.column).value not in (None, "") for a in schema.attributes):
            last = r
            if ref_col and ws.cell(r, ref_col.column).value:
                existing[str(ws.cell(r, ref_col.column).value)] = r
    style_row = 2 if ws.max_row >= 2 else None
    for data in rows:
        ref = data["values"].get("drone_image_reference")
        target = existing.get(str(ref))
        if target is None:
            last += 1
            target = last
        for name, value in data["values"].items():
            a = columns[name]
            cell = ws.cell(target, a.column)
            if cell.value not in (None, ""):
                if value not in (None, "") and str(cell.value) != str(value):
                    project.db.log_error("excel", f"Kept existing value '{cell.value}' in {name}; new value "
                                         f"'{value}' not written", pole_id=data["pole_id"], severity="warning")
                continue
            if style_row and target != style_row:
                cell._style = copy.copy(ws.cell(style_row, a.column)._style)
            cell.value = _cell_value(value, a.type)


def generate_excel(project: Project, schema: TemplateSchema, overrides: dict) -> dict:
    db = project.db
    db.clear_errors("excel")
    write_nv = project.settings.write_not_visible
    poles = db.query("SELECT * FROM poles ORDER BY pole_id")
    final, import_rows, details, low, missing = [], [], [], [], []
    links = db.get_state("connections", {})

    for pole in poles:
        pid = pole["pole_id"]
        attrs = {r["name"]: r for r in db.query("SELECT * FROM attributes WHERE pole_id=?", (pid,))}
        attrs = merge_connections(attrs, links.get(pid, {}))
        resolved = pole_row(project, schema, pole, overrides, attrs)
        values = {}
        for a in schema.attributes:
            info = resolved[a.name]
            value = info["value"]
            if value == "Not Visible" and not write_nv:
                value = None
            values[a.name] = value
            stored = info["stored"]
            if stored:
                line = [pid, a.name, stored["value"], round(stored["confidence"] or 0, 2),
                        stored["source_image"], stored["remarks"], stored["origin"]]
                details.append(line)
                if stored["review"]:
                    low.append(line)
        images = pole_images(db, pid)
        absent = [v.capitalize() for v in ("front", "close", "top") if v not in images]
        if absent:
            missing.append([pid, ", ".join(absent), ", ".join(sorted(i["original_name"] for i in images.values()))])
        review = sum(1 for r in attrs.values() if r["review"])
        flags = "; ".join(json.loads(pole["flags"] or "[]"))
        final.append({"pole_id": pid, "lat": pole["lat"], "lon": pole["lon"], "status": pole["status"],
                      "vlm": pole["vlm_status"], "review": review, "flags": flags, "values": values})
        # Only complete results go into the sheet meant for import.
        if pole["status"] == "ready" and (pole["vlm_status"] == "done" or not db.get_state("use_vlm", True)):
            import_rows.append({"pole_id": pid, "values": values})
            for a in schema.attributes:
                if a.mandatory and values[a.name] in (None, ""):
                    db.log_error("excel", f"Mandatory field {a.name} is empty", pole_id=pid, severity="warning")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    import_path = project.output / f"{project.name}_import_{stamp}.xlsx"
    report_path = project.output / f"{project.name}_full_report_{stamp}.xlsx"

    wb = openpyxl.load_workbook(schema.path)
    _fill_template(data_sheet(wb), schema, import_rows, project)
    wb.save(import_path)  # identical structure to the template

    names = [a.name for a in schema.attributes]
    extra = ["pole_id", "latitude", "longitude"]
    ws = _sheet(wb, "Final Pole Attributes",
                ["Pole ID", "Latitude", "Longitude", "Pole Status", "VLM Status", "Fields To Verify", "Flags",
                 *[n for n in names if n not in extra]],
                [[f["pole_id"], f["lat"], f["lon"], f["status"], f["vlm"], f["review"], f["flags"],
                  *[f["values"][n] for n in names if n not in extra]] for f in final])
    header = [c.value for c in ws[1]]
    flagged = {(r[0], r[1]) for r in low}
    for r, f in enumerate(final, 2):
        for c, name in enumerate(header, 1):
            if (f["pole_id"], name) in flagged:
                ws.cell(r, c).fill = REVIEW_FILL

    detail_header = ["Pole ID", "Attribute Name", "Extracted Value", "Confidence Score", "Source Image",
                     "Remarks", "Origin"]
    _sheet(wb, "Attribute Details", detail_header, details)
    _sheet(wb, "Low Confidence Attributes", detail_header, low)
    _sheet(wb, "Missing Images", ["Pole ID", "Missing Views", "Images Present"], missing)
    errors = db.query("SELECT ts,stage,severity,pole_id,image_id,message FROM errors ORDER BY id")
    _sheet(wb, "Processing Errors", ["Time", "Stage", "Severity", "Pole ID", "Image ID", "Message"],
           [list(e.values()) for e in errors])
    gps = gps_table(db)
    _sheet(wb, "GPS Validation", GPS_HEADER, gps)
    wb.save(report_path)

    csv_path = project.output / f"{project.name}_gps_validation_{stamp}.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerows([GPS_HEADER, *gps])

    result = {"report": report_path.name, "import": import_path.name, "gps_csv": csv_path.name,
              "rows_in_import": len(import_rows), "poles": len(poles), "attributes_to_verify": len(low)}
    db.set_state("outputs", result)
    log.info("Excel: %s", result)
    return result


def gps_table(db) -> list[list]:
    rows = db.query("SELECT pole_id, original_name, role, assigned_lat, assigned_lon, gps_status FROM images "
                    "WHERE pole_id IS NOT NULL AND role IN ('front','close','top') AND excluded=0 "
                    "ORDER BY pole_id, role")
    return [[r["pole_id"], r["original_name"], r["role"].capitalize(), r["assigned_lat"], r["assigned_lon"],
             r["gps_status"] or "Not processed"] for r in rows]
