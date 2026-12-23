import io
import time
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.modules.segregate import pair_front_close
from dashboard import server


def jpeg(colour) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (320, 240), colour).save(out, "JPEG")
    return out.getvalue()


def shot(name, seconds, focal, zoom=1.0, pitch=-55):
    return {"id": name, "original_name": name, "captured_at": f"2026-12-11T13:00:{seconds:02d}", "focal35": focal,
            "zoom": zoom, "pitch": pitch, "yaw": 150.0, "rel_alt": 55.0}


def test_front_and_close_are_decided_relative_to_each_other():
    pairs = pair_front_close([shot("a", 1, 168), shot("b", 4, 168, 1.8), shot("top", 16, 28, pitch=-90)], Settings())
    assert pairs["a"][0] == "front" and pairs["b"][0] == "close" and "top" not in pairs
    same_lens = pair_front_close([shot("a", 1, 168), shot("b", 4, 168)], Settings())
    assert same_lens["a"] == ("front", 0.75) and same_lens["b"] == ("close", 0.75)  # capture order
    assert pair_front_close([shot("a", 0, 28), shot("b", 59, 70)], Settings()) == {}  # too far apart in time


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DATA", tmp_path)
    return TestClient(server.app)


def test_stage_gates(client):
    def view(pid):
        for _ in range(200):
            data = client.get(f"/api/projects/{pid}").json()
            if not data["busy"]:
                return data
            time.sleep(0.05)
        raise AssertionError("stage did not finish")

    pid = client.post("/api/projects", json={"name": "t"}).json()["id"]
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("folder/a.jpg", jpeg((90, 120, 60)))
        z.writestr("folder/b.jpg", jpeg((10, 20, 200)))
    client.post(f"/api/projects/{pid}/files", files=[("files", ("survey.zip", archive.getvalue()))])
    assert len(view(pid)["images"]) == 2
    client.patch(f"/api/projects/{pid}/settings", json={"vlm": "none"})
    url = f"/api/projects/{pid}/stages"
    assert client.post(f"{url}/segregate/run").status_code == 409
    for stage in ("upload", "segregate"):
        client.post(f"{url}/{stage}/run")
        assert view(pid)["stages"][stage]["status"] == "Awaiting Validation"  # never auto-approved
        assert client.post(f"{url}/{stage}/approve").status_code == 200
    # a manual correction regroups and asks for approval again
    image = view(pid)["images"][0]
    client.patch(f"/api/projects/{pid}/images/{image['id']}", json={"view": "top", "pole_id": "POLE_001"})
    data = view(pid)
    assert data["stages"]["segregate"]["status"] == "Awaiting Validation"
    assert next(i for i in data["images"] if i["id"] == image["id"])["role"] == "top"
    assert client.post(f"{url}/superimpose/run").status_code == 409

    assert client.post(f"{url}/segregate/approve").status_code == 200
    client.post(f"{url}/segregate/reject", json={"reason": "redo"})
    after = view(pid)["stages"]
    assert after["segregate"]["status"] == "Rejected" and after["superimpose"]["status"] == "Pending"


def test_cross_origin_write_is_refused(client):
    response = client.post("/api/projects", json={"name": "x"}, headers={"Origin": "http://evil.example"})
    assert response.status_code == 403
