"""One section per module."""
import json

import numpy as np
import openpyxl
import pytest
from PIL import Image

from app.config import Settings
from app.modules.gps import assign_gps
from app.modules.grouping import build_groups, group_images, mark_near_duplicates
from app.modules.ingest import ingest_folder
from app.modules.metadata import read_metadata, write_gps
from app.modules.schema import Attribute, load_schema
from app.modules.segregate import classify_by_metadata, classify_images
from app.modules.validate import validate_poles
from app.modules.vlm import providers
from app.modules.vlm.extractor import apply_dependencies, normalise
from conftest import LT, ROOT


# ---- metadata ---------------------------------------------------------
def test_reads_exif_and_dji_xmp(samples):
    meta = read_metadata(samples / "DJI_0001.JPG")
    assert meta["lat"] == pytest.approx(19.85984, abs=1e-6)
    assert meta["pitch"] == -40 and meta["focal35"] == 24
    assert meta["captured_at"] == "2026-08-01T10:00:00"


def test_write_gps_is_lossless_and_keeps_other_tags(samples):
    path = samples / "DJI_0001.JPG"
    before = np.asarray(Image.open(path)).copy()
    write_gps(path, 19.123456, 75.654321)
    meta = read_metadata(path)
    assert (meta["lat"], meta["lon"]) == pytest.approx((19.123456, 75.654321), abs=1e-6)
    assert meta["pitch"] == -40 and meta["camera"] == "DJI SAMPLE"
    assert np.array_equal(before, np.asarray(Image.open(path)))


# ---- upload -------------------------------------------------------------
def test_ingest_ids_duplicates_and_corrupt_files(project, samples):
    (samples / "copy.jpg").write_bytes((samples / "DJI_0001.JPG").read_bytes())
    (samples / "broken.jpg").write_bytes((samples / "DJI_0002.JPG").read_bytes()[:3000])
    (samples / "notes.txt").write_text("x")
    counts = ingest_folder(project, samples)
    assert counts["added"] == 9 and counts["duplicate"] == 1
    assert project.db.query("SELECT COUNT(*) n FROM images WHERE corrupt IS NOT NULL")[0]["n"] == 1
    assert len({r["id"] for r in project.db.query("SELECT id FROM images")}) == 9
    again = ingest_folder(project, samples)
    assert again["added"] == 0


# ---- segregation ----------------------------------------------------------
@pytest.mark.parametrize("pitch,focal,zoom,view", [
    (-90, 24, 1, "top"), (-77.5, 24, 1, "top"), (-45, 24, 1, "front"),
    (-45, 70, 1, "close"), (-45, 161, 1, "close"), (-31, 28, 2, "close")])
def test_classification_rules(pitch, focal, zoom, view):
    assert classify_by_metadata({"pitch": pitch, "focal35": focal, "zoom": zoom}, Settings())[0] == view


def test_no_gimbal_means_no_guess():
    assert classify_by_metadata({"pitch": None}, Settings()) is None


# ---- grouping ---------------------------------------------------------------
def _img(i, view, lat, sec, yaw=0.0, phash="0" * 16):
    return {"id": i, "original_name": i, "view": view, "lat": lat, "lon": 75.0, "yaw": yaw, "phash": phash,
            "captured_at": f"2026-08-01T10:{sec // 60:02d}:{sec % 60:02d}", "view_conf": 1.0}


def test_grouping_two_wide_shots_uses_distance():
    groups, loose = build_groups([_img("far", "front", 18.9997, 0), _img("near", "front", 18.9999, 8),
                                  _img("top", "top", 19.0, 20)], Settings())
    assert groups[0]["front"]["id"] == "far" and groups[0]["close"]["id"] == "near" and not loose
    assert groups[0]["close"]["view_conf"] == 0.5  # low confidence -> manual review


def test_grouping_keeps_orphans_together_when_top_is_missing():
    groups, loose = build_groups([_img("f", "front", 19.0, 0), _img("c", "close", 19.0, 5)], Settings())
    assert len(groups) == 1 and {"front", "close"} <= set(groups[0]) and not loose


def test_near_duplicates():
    a, b = _img("a", "top", 19.0, 0), _img("b", "top", 19.0, 3)
    assert mark_near_duplicates([a, b]) == {"b": "a"}


def test_gps_transfer_folders_and_validation(project, samples):
    ingest_folder(project, samples)
    classify_images(project)
    assert group_images(project)["poles"] == 3
    stats = assign_gps(project)
    assert stats["updated"] == 5 and stats["failed"] == 0
    folder = project.poles_dir / "POLE_001"
    assert sorted(p.name for p in folder.iterdir()) == ["Close.jpg", "Front.jpg", "Top.jpg"]
    top, front = read_metadata(folder / "Top.jpg"), read_metadata(folder / "Front.jpg")
    assert (front["lat"], front["lon"]) == pytest.approx((top["lat"], top["lon"]), abs=1e-6)
    original = project.db.one("SELECT path, lat FROM images WHERE original_name='DJI_0001.JPG'")
    assert read_metadata(original["path"])["lat"] == pytest.approx(original["lat"])  # untouched
    assert validate_poles(project) == {"ready": 2, "blocked": 1}
    flags = project.db.one("SELECT flags FROM poles WHERE pole_id='POLE_003'")["flags"]
    assert "missing close view" in json.loads(flags)


# ---- template ---------------------------------------------------------------
@pytest.mark.parametrize("name,columns", [("LT_template.xlsx", 122), ("HT_template.xlsx", 107)])
def test_every_template_column_is_configured(name, columns):
    schema = load_schema(ROOT / "templates" / name, ROOT / "config" / "attributes.yaml")
    assert len(schema.attributes) == columns
    assert not [a.name for a in schema.attributes if not a.configured]


def test_template_dropdowns_and_mandatory(tmp_path):
    wb = openpyxl.load_workbook(LT)
    ws = wb["Sites"]
    col = [c.value for c in ws[1]].index("pole_type") + 1
    letter = openpyxl.utils.get_column_letter(col)
    dv = openpyxl.worksheet.datavalidation.DataValidation(type="list", formula1='"A,B"')
    dv.add(f"{letter}2:{letter}50")
    ws.add_data_validation(dv)
    wb.save(tmp_path / "t.xlsx")
    attrs = load_schema(tmp_path / "t.xlsx", ROOT / "config" / "attributes.yaml").by_name()
    assert attrs["pole_type"].allowed == ["A", "B"] and attrs["latitude"].mandatory


# ---- answer validation ------------------------------------------------------
YESNO = Attribute("cut_point", 1, "vlm", allowed=["Yes", "No"])


def _ans(**kw):
    return {"value": "yes", "confidence": 0.95, "source_image": "close", "conflict": False, "remarks": "", **kw}


def test_normalise():
    assert normalise(YESNO, _ans(), 0.7)["value"] == "Yes" and normalise(YESNO, _ans(), 0.7)["review"] == 0
    assert normalise(YESNO, _ans(confidence=0.4), 0.7)["review"] == 1
    bad = normalise(YESNO, _ans(value="Perhaps"), 0.7)
    assert bad["value"] == "" and bad["review"] == 1
    conflict = normalise(YESNO, _ans(conflict=True), 0.7)
    assert conflict["value"] == "" and conflict["review"] == 1
    assert normalise(YESNO, None, 0.7)["value"] == "Not Visible"
    assert normalise(YESNO, _ans(source_image="none"), 0.7)["review"] == 1


def test_dependent_attribute_becomes_not_applicable():
    attrs = {"stay_set_provided": Attribute("stay_set_provided", 1),
             "number_of_stays": Attribute("number_of_stays", 2, requires={"stay_set_provided": "Yes"})}
    rows = {"stay_set_provided": {"value": "No", "review": 0, "confidence": 0.9},
            "number_of_stays": {"value": "2", "review": 0, "confidence": 0.5}}
    apply_dependencies(rows, attrs)
    assert rows["number_of_stays"]["value"] == "Not Applicable"


# ---- VLM clients ----------------------------------------------------------
class _Response:
    def __init__(self, code, body):
        self.status_code, self._body, self.headers, self.text = code, body, {"retry-after": "0"}, str(body)

    def json(self):
        return self._body


def test_ollama_retries_rate_limit_then_parses(monkeypatch, settings):
    calls = []

    def post(url, json=None, **kw):
        calls.append((url, json))
        return _Response(429, {}) if len(calls) == 1 else _Response(200, {"response": '<think>x</think>{"a": 1}'})

    monkeypatch.setattr(providers.httpx, "post", post)
    client = providers.OllamaClient(settings)
    assert client.complete([("Top view", b"jpg")], "s", "p", {"type": "object"}) == {"a": 1}
    url, body = calls[-1]
    assert url.endswith("/api/generate") and body["images"] == ["anBn"] and body["stream"] is False


def test_unreachable_server_is_reported(monkeypatch, settings):
    def boom(*a, **k):
        raise providers.httpx.ConnectError("no route")

    monkeypatch.setattr(providers.httpx, "get", boom)
    ok, message = providers.OllamaClient(settings).health()
    assert not ok and "not reachable" in message


def test_anthropic_request_shape(monkeypatch, settings):
    from types import SimpleNamespace

    seen = {}

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            return SimpleNamespace(stop_reason="end_turn",
                                   content=[SimpleNamespace(type="text", text='{"ok": true}')])

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    client = providers.AnthropicClient(settings)
    client.client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(
        stream=lambda **kw: seen.update(kw) or Stream())))
    assert client.complete([("Top view", b"jpg")], "s", "p", {"type": "object"}) == {"ok": True}
    assert seen["output_config"]["format"]["type"] == "json_schema" and seen["model"] == "claude-opus-5-6"
