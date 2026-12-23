"""Build a front/close/top classification dataset from drone photos, labelled by gimbal metadata.

    python training/prepare_dataset.py <image_root> [more roots] --out datasets/views --val "DTC name"

--val holds out every image whose path contains the text, so the score is on unseen sites.
You may also drop hand-labelled mobile photos into datasets/views/{train,val}/{front,close,top}.
"""
import argparse
import hashlib
import sys
from pathlib import Path

from PIL import Image, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import Settings  # noqa: E402
from app.modules.metadata import read_metadata  # noqa: E402
from app.modules.segregate import classify_by_metadata  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("roots", nargs="+")
parser.add_argument("--out", default="datasets/views")
parser.add_argument("--val", action="append", default=[])
args = parser.parse_args()

settings, counts = Settings(), {}
for root in args.roots:
    for path in sorted(Path(root).expanduser().rglob("*")):
        if path.suffix.lower() not in (".jpg", ".jpeg", ".png"):
            continue
        result = classify_by_metadata(read_metadata(path), settings)
        if not result or result[1] < 0.8:  # keep only confident labels
            continue
        if args.val:
            split = "val" if any(v.lower() in str(path).lower() for v in args.val) else "train"
        else:
            split = "val" if int(hashlib.md5(str(path.parent).encode()).hexdigest(), 16) % 5 == 0 else "train"
        dest = Path(args.out) / split / result[0]
        dest.mkdir(parents=True, exist_ok=True)
        with Image.open(path) as im:
            im.draft("RGB", (640, 640))
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((640, 640))
            im.save(dest / f"{hashlib.md5(str(path).encode()).hexdigest()[:12]}.jpg", quality=90)
        counts[split, result[0]] = counts.get((split, result[0]), 0) + 1
for key in sorted(counts):
    print(*key, counts[key])
