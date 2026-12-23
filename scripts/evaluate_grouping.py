"""Score segregation + grouping against folders where each folder = one real pole.

    python scripts/evaluate_grouping.py "/path/to/folder_of_pole_folders"

Ground truth for grouping is the folder. The folder is NOT given to the pipeline.
View ground truth is not annotated, so view accuracy is reported as composition:
how many complete (3-image) folders yield exactly one front, one close and one top.
"""
import collections
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import Settings  # noqa: E402
from app.modules.grouping import build_groups, mark_near_duplicates  # noqa: E402
from app.modules.ingest import ALLOWED, analyse_pixels  # noqa: E402
from app.modules.metadata import read_metadata  # noqa: E402
from app.modules.segregate import classify_by_metadata, pair_front_close  # noqa: E402


def main(root: str) -> None:
    s = Settings()
    images = []
    for p in sorted(Path(root).expanduser().rglob("*")):
        if p.suffix.lower() not in ALLOWED or not p.parent.name.lower().startswith("pole"):
            continue
        img = {"id": str(p), "original_name": p.name, "truth": str(p.parent),
               **read_metadata(p), **analyse_pixels(p)}
        img["view_method"] = "gimbal+focal"
        images.append(img)
    pairs = pair_front_close(images, s)
    for img in images:
        img["view"], img["view_conf"] = pairs.get(img["id"]) or classify_by_metadata(img, s) or ("unknown", 0.0)

    folders = collections.defaultdict(list)
    for i in images:
        folders[i["truth"]].append(i)
    complete = [f for f, members in folders.items() if len(members) == 3]
    composed = sum(sorted(i["view"] for i in folders[f]) == ["close", "front", "top"] for f in complete)

    dupes = mark_near_duplicates(images)
    groups, unassigned = build_groups([i for i in images if i["id"] not in dupes], s)
    exact = set()
    for g in groups:
        members = [g[k] for k in ("front", "close", "top") if k in g]
        truths = {m["truth"] for m in members}
        if len(truths) == 1 and len(members) == 3 and len(folders[next(iter(truths))]) == 3:
            exact.add(next(iter(truths)))
    mixed = sum(len({g[k]["truth"] for k in ("front", "close", "top") if k in g}) > 1 for g in groups)

    def is_mixed(g):
        return len({g[k]["truth"] for k in ("front", "close", "top") if k in g}) > 1
    flagged = [g for g in groups if g.get("ambiguous")]
    print(f"ambiguity flag (margin {s.ambiguity_margin}): flags {len(flagged)} groups, "
          f"catching {sum(map(is_mixed, flagged))} of the {sum(map(is_mixed, groups))} mixed ones")
    print(f"images: {len(images)}  pole folders: {len(folders)}  complete 3-image folders: {len(complete)}")
    print(f"views: {dict(collections.Counter(i['view'] for i in images))}")
    if complete:
        print(f"complete folders classified as 1 front + 1 close + 1 top: {composed}/{len(complete)} "
              f"({composed / len(complete):.1%})")
        print(f"complete folders reconstructed exactly by grouping:      {len(exact)}/{len(complete)} "
              f"({len(exact) / len(complete):.1%})")
    print(f"groups produced: {len(groups)}  groups mixing two folders: {mixed}  "
          f"unassigned: {len(unassigned)}  near-duplicates: {len(dupes)}")
    sharp = sorted(i["sharpness"] for i in images if i.get("sharpness") is not None)
    if sharp:
        print("sharpness percentiles 1/5/50: "
              + " / ".join(f"{sharp[int(q * (len(sharp) - 1))]:.0f}" for q in (0.01, 0.05, 0.5)))


if __name__ == "__main__":
    main(sys.argv[1])
