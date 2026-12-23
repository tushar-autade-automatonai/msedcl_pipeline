"""Modules 5-7: joint analysis of Front + Close + Top and strict post-validation."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from ...project import Project
from ..grouping import pole_images
from ..schema import Attribute, TemplateSchema
from .providers import VLMClient, encode_image

log = logging.getLogger(__name__)
PROMPT_VERSION = "3"
NOT_VISIBLE, NOT_APPLICABLE = "Not Visible", "Not Applicable"

SYSTEM = """You inspect electric distribution poles for MSEDCL (Maharashtra, India) from drone or phone photos.
All photos show ONE target pole, the one at the centre of the Top view and the main subject of the others.
Ignore neighbouring poles. Analyse the views together and cross-check them.

Rules:
- Report only what is visibly supported by the photos. Never infer equipment from what poles usually have.
- If you cannot see enough to decide, answer "Not Visible". Absence is "No" only when the relevant part of
  the pole is clearly visible and the item is not there.
- If the attribute cannot apply to this pole, answer "Not Applicable".
- confidence is your probability (0 to 1) that the value is correct.
- source_image is the view that supports the value: front, close, top, or none.
- If two views disagree, set conflict to true and describe both observations in remarks.
- remarks: a few words of visual evidence."""


BEST_GUESS = """

Override for blanks: the surveyor wants every field filled. When the photos give only partial evidence, do not
answer "Not Visible": give the most probable value from what you can see and standard Indian overhead-line
practice, set confidence to 0.5 or lower and start remarks with "estimate:". A person will check those.
The estimate goes in "value" itself: for counts write the digits (for example "3"), never leave "Not Visible"
when your remarks state a number or a likely answer. An estimate from a partial view still counts.
Never invent painted numbers or text, or place names; those stay "Not Visible" unless you can read them."""


def response_schema(names: list[str]) -> dict:
    item = {"type": "object", "additionalProperties": False,
            "required": ["attribute", "value", "confidence", "source_image", "conflict", "remarks"],
            "properties": {
                "attribute": {"type": "string", "enum": names},
                "value": {"type": "string"},
                "confidence": {"type": "number"},
                "source_image": {"type": "string", "enum": ["front", "close", "top", "none"]},
                "conflict": {"type": "boolean"},
                "remarks": {"type": "string"}}}
    return {"type": "object", "additionalProperties": False, "required": ["same_pole", "attributes"],
            "properties": {"same_pole": {"type": "boolean"}, "attributes": {"type": "array", "items": item}}}


def build_prompt(attributes: list[Attribute]) -> str:
    lines = []
    for a in attributes:
        parts = [f"- {a.name}"]
        if a.allowed:
            parts.append(f"one of: {' | '.join(a.allowed)}")
        elif a.type == "int":
            parts.append("a whole number")
        if a.view:
            parts.append(f"best seen in {a.view}")
        if a.hint:
            parts.append(a.hint)
        lines.append("; ".join(parts))
    return ("Give exactly one entry for every attribute below. same_pole says whether the photos show the "
            'same pole. Any value may also be "Not Visible" or "Not Applicable".\n\n' + "\n".join(lines))


def prepare_images(images: dict[str, dict], settings) -> list[tuple[str, bytes]]:
    titles = {"front": "Front view (whole pole)", "close": "Close view (pole-top equipment)",
              "top": "Top view (straight down)"}
    out = []
    for view, title in titles.items():
        if view not in images:
            continue
        path = images[view]["processed_path"] or images[view]["path"]
        out.append((title, encode_image(path, settings.vlm_max_image_px)))
        if view != "close" and settings.vlm_center_crop:  # the drone centres the target pole
            out.append((f"{title}, enlarged centre crop", encode_image(path, settings.vlm_max_image_px, 0.45)))
    return out


def priority_images(images: dict[str, dict], settings, second_reading: bool) -> list[tuple[str, bytes]]:
    """Enlarged pole-top detail. The second reading uses different crops and order, so that agreement
    between the two readings means more than the same answer to the same pixels."""
    plan = ([("front", None, "Front view"), ("front", 0.35, "Front view, enlarged centre"),
             ("close", 0.6, "Close view, enlarged centre"), ("top", 0.45, "Top view, enlarged centre"),
             ("top", None, "Top view")] if second_reading else
            [("close", None, "Close view"), ("close", 0.5, "Close view, enlarged pole top"),
             ("front", 0.45, "Front view, enlarged centre"), ("top", None, "Top view"),
             ("top", 0.45, "Top view, enlarged centre")])
    if not settings.vlm_center_crop:  # fast mode: one image per view
        plan = [("front", None, "Front view"), ("close", 0.5, "Close view, enlarged pole top"),
                ("top", 0.45, "Top view, enlarged centre")]
    out = []
    for view, crop, title in plan:
        if view in images:
            path = images[view]["processed_path"] or images[view]["path"]
            out.append((title, encode_image(path, settings.vlm_max_image_px, crop)))
    return out


def build_priority_prompt(attributes: list[Attribute]) -> str:
    rules = "\n\n".join(f"{a.name}: {a.guide}" for a in attributes if a.guide)
    return ("These attributes matter most. Examine the pole top carefully before answering, and put the "
            "visual evidence for each answer in its remarks.\n\n" + rules + "\n\n" + build_prompt(attributes))


def merge_readings(first: dict, second: dict) -> dict:
    """Two readings agree -> keep. Disagree -> leave empty for a person; never pick one."""
    a, b = first["value"], second["value"]
    if a == b:
        best = first if first["confidence"] <= second["confidence"] else second
        return {**best, "review": int(first["review"] or second["review"])}
    for seen, other in ((first, second), (second, first)):
        if other["value"] == NOT_VISIBLE and seen["value"]:
            return {**seen, "review": 1, "remarks": f"only one of two readings could see it; {seen['remarks']}"}
    return {**first, "value": "", "review": 1, "confidence": min(first["confidence"], second["confidence"]),
            "remarks": f"two readings disagree: '{a or 'unclear'}' vs '{b or 'unclear'}'; "
                       f"{first['remarks']} | {second['remarks']}"[:500]}


def check_consistency(rows: dict[str, dict]) -> None:
    """Flag (never silently change) priority answers that contradict each other."""
    def number(name):
        value = rows.get(name, {}).get("value", "")
        return int(value) if value.isdigit() else None

    def flag(names, message):
        for name in names:
            if name in rows:
                rows[name]["review"] = 1
                rows[name]["remarks"] = f"{message}; {rows[name]['remarks']}"[:500]

    insulators, circuits, arms = number("no_of_insulators"), number("no_of_circuits"), number("number_of_cross_arms")
    kind = rows.get("insulator_type", {}).get("value")
    if insulators is not None and circuits:
        per_circuit = 3 if kind in ("Pin", "Disc") else 2
        if insulators < per_circuit * circuits:
            flag(["no_of_insulators", "no_of_circuits"],
                 f"{insulators} insulators is too few for {circuits} circuit(s)")
    arm_type = rows.get("cross_arm_type", {}).get("value")
    if arms == 0 and arm_type not in (None, "", "None", NOT_APPLICABLE, NOT_VISIBLE):
        flag(["cross_arm_type", "number_of_cross_arms"], "a cross-arm type was given but 0 cross arms counted")
    if arms and arm_type in ("None", NOT_APPLICABLE):
        flag(["cross_arm_type", "number_of_cross_arms"], "cross arms counted but type marked not applicable")


def check_cut_point(rows: dict[str, dict]) -> None:
    """Flag cut-point answers that the other answers make impossible or unlikely."""
    def value(name):
        return rows.get(name, {}).get("value", "")

    def flag(names, message):
        for name in names:
            if name in rows:
                rows[name]["review"] = 1
                rows[name]["remarks"] = f"{message}; {rows[name]['remarks']}"[:500]

    if value("cut_point") != "Yes":
        return
    if value("end_point") == "Yes":
        flag(["cut_point", "end_point"], "marked both cut point and end point")
    if value("insulator_type") == "Pin":
        flag(["cut_point", "insulator_type"], "a cut point needs tension insulators, not only pins")
    count, circuits = value("no_of_insulators"), value("no_of_circuits")
    if value("insulator_type") == "Disc" and count.isdigit() and circuits.isdigit() and int(count) < 6 * int(circuits):
        flag(["cut_point", "no_of_insulators"], f"a cut point on {circuits} circuit(s) usually has {6 * int(circuits)} discs")


def normalise(attr: Attribute, raw: dict | None, min_conf: float) -> dict:
    """Turn one model answer into a stored row, flagging anything doubtful."""
    row = {"name": attr.name, "value": NOT_VISIBLE, "confidence": 0.0, "source_image": "none",
           "remarks": "", "review": 1, "origin": "vlm"}
    if raw is None:
        row["remarks"] = "model gave no answer"
        return row
    value = str(raw.get("value", "")).strip()
    try:
        conf = float(raw.get("confidence", 0))
    except (TypeError, ValueError):
        conf = 0.0
    if conf > 1:
        conf /= 100
    conf = min(max(conf, 0.0), 1.0)
    remarks = str(raw.get("remarks", ""))[:500]
    source = raw.get("source_image") if raw.get("source_image") in ("front", "close", "top") else "none"
    problems = []

    lowered = value.lower().replace("_", " ")
    if lowered in ("", "not visible", "cannot see", "unknown", "unclear", "n/a"):
        value = NOT_VISIBLE
    elif lowered == "not applicable":
        value = NOT_APPLICABLE
    elif attr.allowed:
        match = next((a for a in attr.allowed if a.lower().replace(" ", "") == lowered.replace(" ", "")), None)
        if match is None:
            problems.append(f"model answered '{value}', which is not an allowed value")
            value = ""
        else:
            value = match
    elif attr.type in ("int", "float"):
        if re.fullmatch(r"\d+(\.\d+)?", value) and (attr.type == "float" or float(value).is_integer()):
            value = str(int(float(value))) if attr.type == "int" else value
        else:
            problems.append(f"model answered '{value}', expected a number")
            value = ""

    if raw.get("conflict"):
        problems.append(f"views disagree (model suggested '{value or raw.get('value')}')")
        value = ""  # never pick a side automatically
    if value == NOT_VISIBLE:
        problems.append("not visible in any view")
    elif value and value != NOT_APPLICABLE:
        if source == "none":
            problems.append("no supporting view named")
        if conf < min_conf:
            problems.append(f"low confidence {conf:.2f}")
        if attr.always_review:
            problems.append("estimate from photos - verify")
    row.update(value=value, confidence=conf, source_image=source, review=int(bool(problems)),
               remarks="; ".join([*problems, remarks] if remarks else problems))
    return row


def apply_dependencies(rows: dict[str, dict], attributes: dict[str, Attribute]) -> None:
    for name, row in rows.items():
        for other, needed in attributes[name].requires.items():
            parent = rows.get(other)
            if parent and parent["value"] and parent["value"] not in (needed, NOT_VISIBLE):
                row.update(value=NOT_APPLICABLE, review=parent["review"], confidence=parent["confidence"],
                           remarks=f"{other} = {parent['value']}")


def _ask(client, payload, prompt, attributes, settings) -> tuple[dict, bool]:
    system = SYSTEM + (BEST_GUESS if settings.vlm_best_guess else "")
    data = client.complete(payload, system, prompt, response_schema([a.name for a in attributes]))
    answers = {e.get("attribute"): e for e in data.get("attributes", []) if isinstance(e, dict)}
    rows = {a.name: normalise(a, answers.get(a.name), settings.min_attr_confidence) for a in attributes}
    return rows, data.get("same_pole") is not False


def extract_pole(client: VLMClient, images: dict[str, dict], attributes: list[Attribute], settings):
    """Returns (rows_by_name, same_pole)."""
    rows, same_pole = {}, True
    priority = [a for a in attributes if a.priority]
    others = [a for a in attributes if not a.priority]

    if priority:
        readings = []
        for n in range(max(1, min(settings.vlm_priority_passes, 2))):
            answer, same = _ask(client, priority_images(images, settings, n == 1),
                                build_priority_prompt(priority), priority, settings)
            readings.append(answer)
            same_pole = same_pole and same
        rows = readings[0]
        if len(readings) == 2:
            rows = {name: merge_readings(rows[name], readings[1][name]) for name in rows}

    if others:
        payload = prepare_images(images, settings)
        size = max(1, settings.vlm_attributes_per_call)
        for start in range(0, len(others), size):
            chunk = others[start:start + size]
            answer, same = _ask(client, payload, build_prompt(chunk), chunk, settings)
            rows.update(answer)
            same_pole = same_pole and same

    apply_dependencies(rows, {a.name: a for a in attributes})
    check_consistency(rows)
    check_cut_point(rows)
    return rows, same_pole


def run_extraction(project: Project, schema: TemplateSchema, client: VLMClient, overrides: dict,
                   progress=lambda done, total: None) -> dict:
    db, settings = project.db, project.settings
    db.clear_errors("vlm")
    wanted = [a for a in schema.attributes if a.source == "vlm" and a.name not in overrides]
    stats = {"done": 0, "failed": 0, "skipped_unchanged": 0, "blocked": 0}

    todo = []
    for pole in db.query("SELECT * FROM poles ORDER BY pole_id"):
        if pole["status"] == "blocked":
            stats["blocked"] += 1
            db.update("poles", "pole_id", pole["pole_id"], vlm_status="blocked")
            continue
        images = pole_images(db, pole["pole_id"])
        digest = hashlib.sha256(json.dumps(
            [PROMPT_VERSION, client.name, client.model, [(a.name, a.guide, a.allowed) for a in wanted],
             settings.vlm_priority_passes, settings.vlm_best_guess,
             sorted((v, i["sha256"]) for v, i in images.items())]).encode()).hexdigest()
        if pole["vlm_status"] == "done" and pole["input_hash"] == digest:
            stats["skipped_unchanged"] += 1
            continue
        todo.append((pole["pole_id"], images, digest))

    ok, message = client.health() if todo else (True, "")
    if not ok:
        db.log_error("vlm", message)
        for pole_id, *_ in todo:
            db.update("poles", "pole_id", pole_id, vlm_status="pending", error=message)
        return {**stats, "failed": len(todo), "error": message}

    consecutive_failures = 0
    with ThreadPoolExecutor(max_workers=max(1, settings.vlm_workers)) as pool:
        futures = {pool.submit(extract_pole, client, images, wanted, settings): (pole_id, digest)
                   for pole_id, images, digest in todo}
        for n, future in enumerate(as_completed(futures), 1):
            pole_id, digest = futures[future]
            try:
                rows, same_pole = future.result()
                manual = {r["name"] for r in db.query(
                    "SELECT name FROM attributes WHERE pole_id=? AND origin='manual'", (pole_id,))}
                db.execute("DELETE FROM attributes WHERE pole_id=? AND origin!='manual'", (pole_id,))
                for name, row in rows.items():
                    if name not in manual:
                        if not same_pole:
                            row["review"] = 1
                        db.upsert("attributes", {"pole_id": pole_id, **row}, ("pole_id", "name"))
                if not same_pole:
                    db.log_error("vlm", "Model says the images may show different poles", pole_id=pole_id)
                db.update("poles", "pole_id", pole_id, vlm_status="done", vlm_model=client.model,
                          input_hash=digest, error=None)
                stats["done"] += 1
                consecutive_failures = 0
            except Exception as exc:
                log.error("VLM failed for %s: %s", pole_id, exc)
                db.log_error("vlm", str(exc), pole_id=pole_id)
                db.update("poles", "pole_id", pole_id, vlm_status="failed", error=str(exc)[:500])
                stats["failed"] += 1
                consecutive_failures += 1
                if consecutive_failures >= 5:  # server/key problem: stop instead of burning the batch
                    db.log_error("vlm", "Stopped after 5 consecutive failures; run again to resume")
                    pool.shutdown(cancel_futures=True)
                    break
            progress(n, len(todo))
    log.info("VLM: %s", stats)
    return stats
