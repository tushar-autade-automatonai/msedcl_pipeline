"""Module 6a: inspect the Excel template; merge it with config/attributes.yaml."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import openpyxl
import yaml
from openpyxl.utils import range_boundaries


@dataclass
class Attribute:
    name: str
    column: int
    source: str = "blank"
    type: str = "str"
    allowed: list[str] = field(default_factory=list)
    mandatory: bool = False
    view: str = ""
    hint: str = ""
    requires: dict = field(default_factory=dict)
    configured: bool = True
    priority: bool = False
    guide: str = ""
    always_review: bool = False


@dataclass
class TemplateSchema:
    path: Path
    sheet: str
    attributes: list[Attribute]

    def by_name(self) -> dict[str, Attribute]:
        return {a.name: a for a in self.attributes}


def data_sheet(wb):
    return wb["Sites"] if "Sites" in wb.sheetnames else wb.worksheets[0]


def _text(v) -> str:
    # YAML 1.1 reads bare Yes/No/None as booleans/null; restore the template wording.
    return {True: "Yes", False: "No", None: "None"}.get(v, str(v)) if isinstance(v, (bool, type(None))) else str(v)


def _dropdowns(wb, ws) -> dict[int, list[str]]:
    result = {}
    for dv in ws.data_validations.dataValidation:
        if dv.type != "list" or not dv.formula1:
            continue
        formula = dv.formula1.lstrip("=")
        if formula.startswith('"'):
            values = [v.strip() for v in formula.strip('"').split(",")]
        else:  # a range reference such as Lists!$A$1:$A$5
            sheet, _, ref = formula.rpartition("!")
            try:
                src = wb[sheet.strip("'")] if sheet else ws
                c1, r1, c2, r2 = range_boundaries(ref.replace("$", ""))
                values = [str(c.value) for row in src.iter_rows(r1, r2, c1, c2) for c in row if c.value is not None]
            except (KeyError, ValueError, TypeError):
                continue
        for rng in dv.sqref.ranges:
            for col in range(rng.min_col, rng.max_col + 1):
                result[col] = values
    return result


def load_schema(template: str | Path, config_path: str | Path) -> TemplateSchema:
    template = Path(template)
    if not template.is_file():
        raise FileNotFoundError(f"Excel template not found: {template}")
    config = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))["attributes"]
    wb = openpyxl.load_workbook(template)
    ws = data_sheet(wb)
    dropdowns = _dropdowns(wb, ws)

    mandatory = set()
    if "Instructions" in wb.sheetnames:
        rows = list(wb["Instructions"].iter_rows(values_only=True))
        head = [str(h).strip().lower() for h in rows[0]] if rows else []
        if "column" in head and "mandatory" in head:
            c, m = head.index("column"), head.index("mandatory")
            mandatory = {r[c] for r in rows[1:] if str(r[m]).strip().lower() == "yes"}

    attributes = []
    for cell in ws[1]:
        if cell.value is None:
            continue
        name = str(cell.value).strip()
        cfg = config.get(name)
        cfg_allowed = [_text(v) for v in (cfg or {}).get("allowed", [])]
        attributes.append(Attribute(
            name=name, column=cell.column, configured=cfg is not None,
            source=(cfg or {}).get("source", "blank"), type=(cfg or {}).get("type", "str"),
            allowed=dropdowns.get(cell.column) or cfg_allowed,
            mandatory=name in mandatory, priority=bool((cfg or {}).get("priority")),
            guide=(cfg or {}).get("guide", ""), always_review=bool((cfg or {}).get("always_review")), view=(cfg or {}).get("view", ""), hint=(cfg or {}).get("hint", ""),
            requires={k: _text(v) for k, v in (cfg or {}).get("requires", {}).items()}))
    return TemplateSchema(template, ws.title, attributes)


def observed_values(template: str | Path, limit: int = 8) -> dict[str, list[str]]:
    """Values already present in a filled workbook - helps when editing `allowed` lists."""
    ws = data_sheet(openpyxl.load_workbook(template, read_only=True))
    rows = ws.iter_rows(values_only=True)
    header = next(rows)
    seen: list[Counter] = [Counter() for _ in header]
    for row in rows:
        for i, value in enumerate(row[: len(header)]):
            if value not in (None, ""):
                seen[i][str(value)] += 1
    return {str(h): [v for v, _ in c.most_common(limit)] for h, c in zip(header, seen) if h}
