import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


def setup_logging(log_dir: str | Path, level: int = logging.INFO) -> None:
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    if getattr(root, "_pole_pipeline_configured", False):
        return
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    for handler in (logging.StreamHandler(),
                    RotatingFileHandler(Path(log_dir) / "pipeline.log", maxBytes=10_000_000, backupCount=5)):
        handler.setFormatter(fmt)
        root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("httpx", "httpx2", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    root._pole_pipeline_configured = True
