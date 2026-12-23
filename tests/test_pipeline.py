"""Integration: whole pipeline and the web API with a fake VLM."""
import time

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app import api, pipeline
from app.modules.ingest import ingest_folder
from conftest import LT, FakeVLM


@pytest.fixture
def fake_vlm(monkeypatch):
    holder = {}

    def make(settings):
        holder.setdefault("client", FakeVLM(settings))
        return holder["client"]

    monkeypatch.setattr(pipeline, "make_client", make)
    return holder


def _rows(path, sheet):
    ws = openpyxl.load_workbook(path)[sheet]
    values = list(ws.iter_rows(values_only=True))
    return values[0], [dict(zip(values[0], r)) for r in values[1:]]


def test_end_to_end(project, samples, fake_vlm):
    project.feeder_info_path.write_text("values:\n  substation_code: '123'\n  earth: Yes\n")
    ingest_folder(project, samples)
    pipeline.run_pipeline(project)
    stats = pipeline.statistics(project)
    assert stats["poles"] == 3 and stats["poles_processed"] == 2 and stats["failed_groups"] == 1
    out = stats["outputs"]

    header, rows = _rows(project.output / out["import"], "Sites")
    assert list(header) == [c.value for c in openpyxl.load_workbook(LT)["Sites"][1]]
    assert len(rows) == 2  # the incomplete pole is not put in the import sheet
    assert rows[0]["substation_code"] == "123" and rows[0]["earth"] == "Yes"
    assert rows[0]["latitude"] == pytest.approx(19.86, abs=1e-6)
    assert rows[0]["drone_image_reference"] == "DJI_0001.JPG"
    assert rows[0]["pole_number"] is None  # backend field stays empty

    book = openpyxl.load_workbook(project.output / out["report"])
    for sheet in ("Final Pole Attributes", "Low Confidence Attributes", "Missing Images",
                  "Processing Errors", "GPS Validation"):
        assert sheet in book.sheetnames
    _, final = _rows(project.output / out["report"], "Final Pole Attributes")
    assert [r["Pole ID"] for r in final] == ["POLE_001", "POLE_002", "POLE_003"]
    _, missing = _rows(project.output / out["report"], "Missing Images")
    assert missing[0]["Missing Views"] == "Close"
    _, gps = _rows(project.output / out["report"], "GPS Validation")
    assert sum(r["Metadata Status"] == "Assigned & Verified" for r in gps) == 5

    calls = fake_vlm["client"].calls
    pipeline.run_pipeline(project)  # nothing changed -> no new model calls
    assert fake_vlm["client"].calls == calls


def test_existing_rows_are_never_overwritten(project, samples, fake_vlm, tmp_path):
    wb = openpyxl.load_workbook(LT)
    ws = wb["Sites"]
    head = [c.value for c in ws[1]]
    ws.cell(2, head.index("drone_image_reference") + 1, "OLD.JPG")
    ws.cell(2, head.index("remarks") + 1, "keep me")
    ws.cell(3, head.index("drone_image_reference") + 1, "DJI_0001.JPG")
    ws.cell(3, head.index("pole_type") + 1, "HAND EDITED")
    template = tmp_path / "existing.xlsx"
    wb.save(template)
    ingest_folder(project, samples)
    pipeline.run_pipeline(project, template)
    _, rows = _rows(project.output / pipeline.statistics(project)["outputs"]["import"], "Sites")
    assert rows[0]["remarks"] == "keep me" and rows[1]["pole_type"] == "HAND EDITED"
    assert rows[1]["latitude"] is not None and len(rows) == 3


def test_vlm_outage_does_not_lose_work(project, samples, monkeypatch):
    class Down(FakeVLM):
        def health(self):
            return False, "server unreachable"

    monkeypatch.setattr(pipeline, "make_client", Down)
    ingest_folder(project, samples)
    status = pipeline.run_pipeline(project)
    assert status["stage"] == "finished" and status["results"]["vlm"]["failed"] == 2
    assert pipeline.statistics(project)["outputs"]["rows_in_import"] == 0


def test_web_api(tmp_path, samples, fake_vlm, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "apidata"))
    monkeypatch.setenv("VLM_REQUESTS_PER_MINUTE", "0")
    api._projects.clear()
    client = TestClient(api.app)
    files = [("files", (p.name, p.read_bytes(), "image/jpeg")) for p in sorted(samples.iterdir())]
    assert client.post("/api/projects/web/upload", files=files).json()["added"] == 8
    assert client.post("/api/projects/web/run", json={}).status_code == 200
    for _ in range(200):
        state = client.get("/api/projects/web/status").json()
        if not state["run"]["running"] and state["run"]["stage"] in ("finished", "failed"):
            break
        time.sleep(0.2)
    assert state["run"]["stage"] == "finished"
    assert state["stats"]["total_images"] == 8 and state["stats"]["poles"] == 3
    assert client.get("/api/projects/web/download/report").status_code == 200

    pole = client.get("/api/projects/web/poles").json()["poles"][0]
    assert client.get(f"/api/projects/web/thumb/{pole['images'][0]['id']}").headers["content-type"] == "image/jpeg"
    patch = client.patch("/api/projects/web/poles/POLE_001/attributes", json={"name": "pole_type", "value": "PSC"})
    assert patch.status_code == 200
    client.post("/api/projects/web/run", json={})
    time.sleep(2)
    attrs = client.get("/api/projects/web/poles/POLE_001/attributes").json()
    assert next(a for a in attrs if a["name"] == "pole_type")["value"] == "PSC"  # manual edit survives

    image = pole["images"][0]["id"]
    assert client.patch(f"/api/projects/web/images/{image}", json={"view": "close"}).status_code == 200
    assert client.patch(f"/api/projects/web/images/{image}", json={"pole_id": "../x"}).status_code == 400
    assert client.post("/api/projects/bad name/run", json={}).status_code == 400
    evil = client.post("/api/projects/web/run", json={}, headers={"Origin": "http://evil.example"})
    assert evil.status_code == 403
