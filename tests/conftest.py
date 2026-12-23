import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from app.config import Settings  # noqa: E402
from app.modules.vlm.providers import VLMClient  # noqa: E402
from app.project import Project  # noqa: E402
from make_sample_data import make_dataset  # noqa: E402

LT = ROOT / "templates" / "LT_template.xlsx"


class FakeVLM(VLMClient):
    """Answers every requested attribute: the first allowed value, high confidence."""
    name, model = "fake", "fake-1"

    def __init__(self, settings):
        super().__init__(settings)
        self.calls = 0

    def _complete(self, images, system, prompt, schema):
        self.calls += 1
        names = schema["properties"]["attributes"]["items"]["properties"]["attribute"]["enum"]
        lines = {line.split(";")[0][2:]: line for line in prompt.splitlines() if line.startswith("- ")}
        answers = []
        for name in names:
            line = lines[name]
            value = line.split("one of: ")[1].split(";")[0].split(" | ")[0] if "one of: " in line else (
                "3" if "whole number" in line else "Not Visible")
            answers.append({"attribute": name, "value": value, "confidence": 0.9, "source_image": "close",
                            "conflict": False, "remarks": "fake"})
        return {"same_pole": True, "attributes": answers}


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=str(tmp_path / "data"), vlm_requests_per_minute=0, view_model_path="",
                    vlm_provider="ollama", write_not_visible=True, default_template=str(LT))


@pytest.fixture
def project(settings):
    return Project("test", settings)


@pytest.fixture
def samples(tmp_path):
    return make_dataset(tmp_path / "input")
