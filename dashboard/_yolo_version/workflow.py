"""Stage-gated state machine and per-project JSON state.

Rules: a stage runs only when the previous one is approved; nothing is approved automatically;
changing anything upstream marks every later stage as needing to be run again.
"""
from __future__ import annotations

import copy
import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path

STAGES = ["upload", "preprocess", "detect", "superimpose", "segregate", "gps"]
PENDING, PROCESSING, AWAITING, APPROVED, REJECTED, FAILED = (
    "Pending", "Processing", "Awaiting Validation", "Approved", "Rejected", "Failed")


class WorkflowError(ValueError):
    pass


def _fresh() -> dict:
    return {"status": PENDING, "stale": False, "message": "", "progress": [0, 0], "updated": None}


class ProjectStore:
    def __init__(self, root: Path, project_id: str):
        self.dir = root / project_id
        self.path = self.dir / "state.json"
        self.lock = threading.RLock()
        if not self.path.is_file():
            raise KeyError(project_id)
        self.state = json.loads(self.path.read_text(encoding="utf-8"))
        # a job cannot survive a server restart
        for stage in self.state["stages"].values():
            if stage["status"] == PROCESSING:
                stage.update(status=FAILED, message="Interrupted by a server restart - run it again")

    @classmethod
    def create(cls, root: Path, name: str) -> "ProjectStore":
        project_id = uuid.uuid4().hex[:10]
        (root / project_id).mkdir(parents=True)
        state = {"id": project_id, "name": name.strip()[:80] or "Survey",
                 "created": datetime.now().isoformat(timespec="seconds"),
                 "stages": {s: _fresh() for s in STAGES}, "images": {}, "srt": {}, "gps": {},
                 "categories_approved": [], "settings": {"confidence": 0.25, "imgsz": 960, "enhance": False}}
        (root / project_id / "state.json").write_text(json.dumps(state), encoding="utf-8")
        return cls(root, project_id)

    def save(self):
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state), encoding="utf-8")
            os.replace(tmp, self.path)

    def snapshot(self) -> dict:
        with self.lock:
            return copy.deepcopy(self.state)

    def set(self, stage: str, **values):
        with self.lock:
            self.state["stages"][stage].update(values, updated=datetime.now().isoformat(timespec="seconds"))
            self.save()

    def invalidate_after(self, stage: str):
        with self.lock:
            for later in STAGES[STAGES.index(stage) + 1:]:
                info = self.state["stages"][later]
                if info["status"] != PENDING:
                    info.update(_fresh(), stale=True, message="An earlier stage changed - run again")
                if later == "segregate":
                    self.state["categories_approved"] = []
                if later == "superimpose":
                    for img in self.state["images"].values():
                        img["review"] = None
            self.save()

    def require_previous(self, stage: str):
        index = STAGES.index(stage)
        if index and self.state["stages"][STAGES[index - 1]]["status"] != APPROVED:
            raise WorkflowError(f"Approve '{STAGES[index - 1]}' first")

    def require_output(self, stage: str):
        if self.state["stages"][stage]["status"] not in (AWAITING, APPROVED, REJECTED):
            raise WorkflowError(f"'{stage}' has no output to edit - run it first")

    def approve(self, stage: str):
        with self.lock:
            self.require_previous(stage)
            if self.state["stages"][stage]["status"] != AWAITING:
                raise WorkflowError("Only a stage awaiting validation can be approved")
            if stage == "superimpose":
                waiting = [i["name"] for i in self.state["images"].values() if i.get("review") is None]
                if waiting:
                    raise WorkflowError(f"Approve or reject every image first ({len(waiting)} left)")
                if not any(i.get("review") == "approved" for i in self.state["images"].values()):
                    raise WorkflowError("No image is approved - nothing to pass on")
            if stage == "segregate":
                missing = sorted({d["cls"] for i in self.state["images"].values() if i.get("review") == "approved"
                                  for d in i.get("detections", [])} - set(self.state["categories_approved"]))
                if missing:
                    raise WorkflowError(f"Approve each category first: {', '.join(missing)}")
            self.set(stage, status=APPROVED, message="")

    def reject(self, stage: str, reason: str = ""):
        with self.lock:
            if self.state["stages"][stage]["status"] not in (AWAITING, APPROVED):
                raise WorkflowError("There is no output to reject")
            self.invalidate_after(stage)
            self.set(stage, status=REJECTED, message=reason[:300] or "Rejected - correct and reprocess")

    def edited(self, stage: str):
        """A manual correction inside `stage` output: it needs approval again."""
        with self.lock:
            self.require_output(stage)
            self.invalidate_after(stage)
            self.set(stage, status=AWAITING, message="Edited - validate again")
