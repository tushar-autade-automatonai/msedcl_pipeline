"""Train the view classifier and install it at models/view_classifier.pt.

    python training/train_view_classifier.py --data datasets/views --epochs 30
"""
import argparse
import shutil
from pathlib import Path

from ultralytics import YOLO

ROOT = Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser()
parser.add_argument("--data", default=str(ROOT / "datasets" / "views"))
parser.add_argument("--epochs", type=int, default=30)
parser.add_argument("--imgsz", type=int, default=320)
parser.add_argument("--base", default="yolo11n-cls.pt")
args = parser.parse_args()

model = YOLO(args.base)
result = model.train(data=str(Path(args.data).resolve()), epochs=args.epochs, imgsz=args.imgsz, batch=16,
                     project=str(ROOT / "runs"), name="view_cls", exist_ok=True, workers=2, patience=10,
                     # keep "which way is down" cues: no vertical flips or large rotations
                     flipud=0.0, degrees=5.0, scale=0.2)
best = Path(model.trainer.best)
(ROOT / "models").mkdir(exist_ok=True)
shutil.copy2(best, ROOT / "models" / "view_classifier.pt")
metrics = YOLO(best).val(data=str(Path(args.data).resolve()), imgsz=args.imgsz)
print(f"held-out top-1 accuracy: {metrics.top1:.3f}")
