"""Settings: environment variables / .env, with safe defaults."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _env(name: str, default):
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    if isinstance(default, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return type(default)(raw)


def _f(name, default):
    return field(default_factory=lambda: _env(name, default))


@dataclass
class Settings:
    data_dir: str = _f("DATA_DIR", str(ROOT / "data"))

    # segregation / grouping
    top_pitch_deg: float = _f("TOP_PITCH_DEG", -75.0)
    close_focal35_mm: float = _f("CLOSE_FOCAL35_MM", 45.0)
    close_digital_zoom: float = _f("CLOSE_DIGITAL_ZOOM", 1.8)
    max_group_gap_s: float = _f("MAX_GROUP_GAP_S", 240.0)
    max_group_dist_m: float = _f("MAX_GROUP_DIST_M", 80.0)
    ambiguity_margin: float = _f("AMBIGUITY_MARGIN", 0.5)
    view_model_path: str = _f("VIEW_MODEL_PATH", str(ROOT / "models" / "view_classifier.pt"))
    min_view_confidence: float = _f("MIN_VIEW_CONFIDENCE", 0.70)

    # quality
    min_long_side_px: int = _f("MIN_LONG_SIDE_PX", 1920)
    blur_threshold: float = _f("BLUR_THRESHOLD", 100.0)

    # VLM
    vlm_provider: str = _f("VLM_PROVIDER", "ollama")  # ollama | anthropic | openai | none
    ollama_url: str = _f("OLLAMA_URL", "http://192.168.0.239:11436")
    ollama_model: str = _f("OLLAMA_MODEL", "qwen3.6:27b")
    ollama_num_ctx: int = _f("OLLAMA_NUM_CTX", 32768)
    anthropic_model: str = _f("ANTHROPIC_MODEL", "claude-opus-5-6")
    anthropic_effort: str = _f("ANTHROPIC_EFFORT", "medium")
    openai_base_url: str = _f("OPENAI_BASE_URL", "https://api.openai.com/v1")
    openai_model: str = _f("OPENAI_MODEL", "gpt-4o")
    openai_api_key: str = _f("OPENAI_API_KEY", "")
    vlm_workers: int = _f("VLM_WORKERS", 1)
    vlm_requests_per_minute: float = _f("VLM_REQUESTS_PER_MINUTE", 30.0)
    vlm_max_retries: int = _f("VLM_MAX_RETRIES", 4)
    vlm_timeout_s: float = _f("VLM_TIMEOUT_S", 900.0)
    vlm_attributes_per_call: int = _f("VLM_ATTRIBUTES_PER_CALL", 25)
    vlm_max_image_px: int = _f("VLM_MAX_IMAGE_PX", 1920)
    vlm_priority_passes: int = _f("VLM_PRIORITY_PASSES", 2)
    vlm_center_crop: bool = _f("VLM_CENTER_CROP", True)
    vlm_best_guess: bool = _f("VLM_BEST_GUESS", False)
    min_attr_confidence: float = _f("MIN_ATTR_CONFIDENCE", 0.70)

    # excel
    write_not_visible: bool = _f("EXCEL_WRITE_NOT_VISIBLE", True)

    attributes_config: str = _f("ATTRIBUTES_CONFIG", str(ROOT / "config" / "attributes.yaml"))
    default_template: str = _f("DEFAULT_TEMPLATE", str(ROOT / "templates" / "LT_template.xlsx"))

    @property
    def vlm_model_name(self) -> str:
        return {"ollama": self.ollama_model, "anthropic": self.anthropic_model,
                "openai": self.openai_model}.get(self.vlm_provider, "none")
