"""The five dashboard stages. All processing is done by the pipeline modules in app/."""
from __future__ import annotations

import dataclasses
import logging
import shutil
from pathlib import Path

from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageFont, ImageOps

from app.config import ROOT, Settings
from app.modules.connections import connect_poles
from app.modules.excel import generate_excel
from app.modules.gps import assign_gps
from app.modules.grouping import group_images
from app.modules.schema import load_schema
from app.modules.segregate import classify_images
from app.modules.validate import validate_poles
from app.modules.vlm.extractor import run_extraction
from app.modules.vlm.providers import make_client
from app.pipeline import load_overrides
from app.project import Project

log = logging.getLogger("dashboard")
PREVIEW_PX = 1600


def template_path(level: str) -> Path:
    return ROOT / "templates" / f"{'HT' if level == 'HT' else 'LT'}_template.xlsx"


HAIKU = "claude-haiku-5-5"
PRICE_PER_MTOK = {"claude-opus-5-6": (4.0, 20.0), HAIKU: (0.10, 0.50)}  # USD input, output; prompts under 100k


def settings_for(project: Project, store) -> Settings:
    """The model chosen in the dashboard for this project (default: VLM_PROVIDER in .env)."""
    load_dotenv(ROOT / ".env")  # picks up a key added after the server started
    chosen = store.state["settings"].get("vlm") or project.settings.vlm_provider
    if chosen == "haiku":
        return dataclasses.replace(project.settings, vlm_provider="anthropic", anthropic_model=HAIKU)
    return dataclasses.replace(project.settings, vlm_provider=chosen)


def schema_for(project: Project, level: str):
    return load_schema(template_path(level), project.settings.attributes_config)


def excel(project: Project, level: str) -> None:
    generate_excel(project, schema_for(project, level), load_overrides(project))


def run_upload(project: Project, store) -> str:
    total = project.db.query("SELECT COUNT(*) n FROM images")[0]["n"]
    readable = project.db.query("SELECT COUNT(*) n FROM images WHERE corrupt IS NULL")[0]["n"]
    if not readable:
        raise ValueError("Upload at least one readable JPG or PNG image")
    logs = len(list((project.dir / "srt").glob("*"))) if (project.dir / "srt").is_dir() else 0
    return f"{readable} readable image(s), {total - readable} unreadable, {logs} SRT file(s)"


def run_segregate(project: Project, store) -> str:
    client = None
    settings = settings_for(project, store)  # the model is only asked about photos without gimbal metadata
    if settings.vlm_provider != "none":
        client = make_client(settings)
        if client is not None and not client.health()[0]:
            client = None
    counts = classify_images(project, client)
    grouped = group_images(project)
    return (f"{counts['front']} front, {counts['close']} close, {counts['top']} top, {counts['unknown']} unknown; "
            f"{grouped['poles']} pole(s), {grouped['unassigned']} unassigned, "
            f"{grouped['near_duplicates']} near-duplicate(s)")


def stamp(source: str, target: Path, lines: list[str]) -> None:
    """A preview copy with the coordinates written on it. Pole-folder files are not touched."""
    with Image.open(source) as im:
        im.draft("RGB", (PREVIEW_PX, PREVIEW_PX))
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((PREVIEW_PX, PREVIEW_PX))
    size = max(16, im.width // 50)
    font = ImageFont.load_default(size=size)
    draw = ImageDraw.Draw(im)
    top = im.height - len(lines) * int(size * 1.35) - size // 2
    draw.rectangle([0, top, im.width, im.height], fill=(0, 0, 0))
    for n, line in enumerate(lines):
        draw.text((size // 2, top + size // 4 + n * int(size * 1.35)), line, font=font, fill=(255, 255, 255))
    im.save(target, "JPEG", quality=88)


def run_superimpose(project: Project, store) -> str:
    gps = assign_gps(project)
    checked = validate_poles(project)
    folder = project.output / "superimposed"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    rows = project.db.query("SELECT * FROM images WHERE processed_path IS NOT NULL")
    for n, img in enumerate(rows, 1):
        where = (f"Lat {img['assigned_lat']:.7f}   Lon {img['assigned_lon']:.7f}"
                 if img["assigned_lat"] is not None else "NO COORDINATES")
        stamp(img["processed_path"], folder / f"{img['id']}.jpg",
              [f"{img['pole_id']}  {img['role'].upper()} VIEW   {img['gps_status']}", where])
        store.set("superimpose", progress=[n, len(rows)])
    excel(project, store.state["settings"]["level"])  # GPS validation sheet
    return (f"GPS copied from the top view to {gps['updated']} image(s), {gps['failed']} write failure(s), "
            f"{gps['no_top_gps']} without top GPS; {checked['ready']} pole(s) ready, {checked['blocked']} blocked")


def run_vlm(project: Project, store) -> str:
    level = store.state["settings"]["level"]
    settings = settings_for(project, store)
    schema = schema_for(project, level)
    client = make_client(settings)
    project.db.set_state("use_vlm", client is not None)
    project.db.set_state("template", str(template_path(level)))
    if client is None:
        project.db.clear_errors("vlm")
        excel(project, level)
        return "VLM not used: attribute columns are empty, fill them by hand"

    def progress(done, total):
        store.set("vlm", progress=[done, total])

    project_settings, project.settings = project.settings, settings
    try:
        stats = run_extraction(project, schema, client, load_overrides(project), progress)
    finally:
        project.settings = project_settings
    if stats.get("error") or (stats["failed"] and not stats["done"] and not stats["skipped_unchanged"]):
        detail = stats.get("error") or (project.db.query(
            "SELECT error FROM poles WHERE vlm_status='failed' LIMIT 1") or [{"error": ""}])[0]["error"]
        raise RuntimeError(f"VLM failed: {detail}. Choose another model, or 'None' to fill the columns by hand, and run again.")
    excel(project, level)
    return (f"{stats['done']} pole(s) analysed, {stats['skipped_unchanged']} unchanged, {stats['failed']} failed, "
            f"{stats['blocked']} blocked, with {client.model}{cost_note(client)}")


def cost_note(client) -> str:
    usage = getattr(client, "usage", None)
    if not usage or not usage["input"]:
        return ""
    text = f"; {usage['input']:,} input + {usage['output']:,} output tokens"
    if price := PRICE_PER_MTOK.get(client.model):
        text += f" = about ${(usage['input'] * price[0] + usage['output'] * price[1]) / 1e6:.2f}"
    return text


def run_connect(project: Project, store) -> str:
    level = store.state["settings"]["level"]
    stats = connect_poles(project, load_overrides(project), level)
    if stats.get("error"):
        raise RuntimeError(stats["error"])
    excel(project, level)
    return f"{stats['links']} link(s) between {stats['poles_linked']} pole(s); Excel updated"


RUNNERS = {"upload": run_upload, "segregate": run_segregate, "superimpose": run_superimpose,
           "vlm": run_vlm, "connect": run_connect}


def open_project(data: Path, pid: str) -> Project:
    settings = Settings()
    settings.data_dir = str(data)
    return Project(pid, settings)
