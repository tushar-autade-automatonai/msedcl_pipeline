"""A project = one survey batch: its own database, originals, pole folders and outputs."""
from __future__ import annotations

import re
from pathlib import Path

from .config import Settings
from .database import Database
from .logging_setup import setup_logging


class Project:
    def __init__(self, name: str, settings: Settings | None = None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
            raise ValueError("Project name may contain only letters, digits, '_' and '-' (max 64).")
        self.name = name
        self.settings = settings or Settings()
        self.dir = Path(self.settings.data_dir) / "projects" / name
        self.originals = self.dir / "originals"
        self.poles_dir = self.dir / "MSEDCL_PROJECT"
        self.output = self.dir / "output"
        for d in (self.originals, self.poles_dir, self.output):
            d.mkdir(parents=True, exist_ok=True)
        setup_logging(Path(self.settings.data_dir) / "logs")
        self.db = Database(self.dir / "pipeline.db")

    @property
    def feeder_info_path(self) -> Path:
        return self.dir / "feeder_info.yaml"
