"""Module 2b: group front + close + top shots of the same pole.

Each top (nadir) image anchors a pole, because the drone is directly above it.
An oblique is scored against nearby anchors using capture-time gap, distance, and
whether its gimbal yaw actually points at the anchor position.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime

from ..config import Settings
from ..project import Project
from .geo import angle_diff, bearing_deg, distance_m

log = logging.getLogger(__name__)


def _seconds(a: dict, b: dict) -> float | None:
    if not a.get("captured_at") or not b.get("captured_at"):
        return None
    return (datetime.fromisoformat(a["captured_at"]) - datetime.fromisoformat(b["captured_at"])).total_seconds()


def pointing_error(oblique: dict, anchor: dict) -> float | None:
    """Degrees between the oblique's gimbal yaw and the bearing from it to the anchor."""
    if oblique.get("yaw") is None or oblique.get("lat") is None or anchor.get("lat") is None:
        return None
    if distance_m(oblique["lat"], oblique["lon"], anchor["lat"], anchor["lon"]) < 3:
        return None  # bearing is meaningless at this range
    bearing = bearing_deg(oblique["lat"], oblique["lon"], anchor["lat"], anchor["lon"])
    return angle_diff(bearing, oblique["yaw"] % 360)


def association_cost(oblique: dict, anchor: dict, s: Settings) -> float | None:
    gap = _seconds(anchor, oblique)
    dist = None
    if oblique.get("lat") is not None and anchor.get("lat") is not None:
        dist = distance_m(oblique["lat"], oblique["lon"], anchor["lat"], anchor["lon"])
    if gap is None and dist is None:
        return None
    if (gap is not None and abs(gap) > s.max_group_gap_s) or (dist is not None and dist > s.max_group_dist_m):
        return None
    cost = 0.0
    if gap is not None:
        cost += abs(gap) / 60 + (1.0 if gap < 0 else 0.0)  # field procedure: obliques first, top last
    cost += dist / 30 if dist is not None else 1.0
    err = pointing_error(oblique, anchor)
    if err is not None:
        cost += err / 45
    return cost


def _phash_distance(a: str | None, b: str | None) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1") if a and b else 64


def mark_near_duplicates(images: list[dict]) -> dict[str, str]:
    """Same view, near-identical pixels, taken within seconds at the same spot."""
    dupes: dict[str, str] = {}
    ordered = sorted(images, key=lambda i: (i["captured_at"] or "", i["original_name"]))
    for n, img in enumerate(ordered):
        for prev in ordered[max(0, n - 6):n]:
            gap = _seconds(img, prev)
            if (prev["id"] in dupes or prev["view"] != img["view"] or gap is None or abs(gap) > 60
                    or _phash_distance(img["phash"], prev["phash"]) > 4):
                continue
            if img["lat"] is None or distance_m(img["lat"], img["lon"], prev["lat"] or 0, prev["lon"] or 0) <= 3:
                dupes[img["id"]] = prev["id"]
                break
    return dupes


def build_groups(images: list[dict], s: Settings) -> tuple[list[dict], list[dict]]:
    """Pure function. Returns (groups, unassigned). A group is {slot: image, 'extra': [...]}."""
    def order(i):
        return (i.get("captured_at") or "", i.get("original_name") or "")

    anchors = sorted((i for i in images if i["view"] == "top"), key=order)
    groups = [{"top": a, "extra": []} for a in anchors]
    obliques = sorted((i for i in images if i["view"] != "top"), key=order)

    pairs = []
    for ob in obliques:
        for n, group in enumerate(groups):
            cost = association_cost(ob, group["top"], s)
            if cost is not None:
                pairs.append((cost, n, ob["id"], ob))
    pairs.sort(key=lambda p: p[:3])

    used: set[str] = set()
    for _, n, oid, ob in pairs:
        slot = ob["view"]
        if oid not in used and slot in ("front", "close") and slot not in groups[n]:
            groups[n][slot] = ob
            used.add(oid)

    # Flag assignments where another pole explains the shot almost as well.
    costs: dict[str, dict[int, float]] = {}
    for cost, n, oid, _ob in pairs:
        costs.setdefault(oid, {})[n] = cost
    for n, group in enumerate(groups):
        group["ambiguous"] = []
        for slot in ("front", "close"):
            if slot in group:
                mine = costs[group[slot]["id"]]
                rivals = [c for m, c in mine.items() if m != n]
                if rivals and min(rivals) - mine[n] < s.ambiguity_margin:
                    group["ambiguous"].append(slot)

    # Cameras without a tele lens: two wide obliques -> the nearer one is the close shot.
    for _, n, oid, ob in pairs:
        group = groups[n]
        if oid in used or ob["view"] != "front" or "front" not in group or "close" in group:
            continue
        anchor, other = group["top"], group["front"]
        if None in (anchor["lat"], ob["lat"], other["lat"]):
            continue
        near, far = sorted((ob, other), key=lambda i: distance_m(i["lat"], i["lon"], anchor["lat"], anchor["lon"]))
        near.update(view="close", view_conf=0.5, view_method="distance-rank")
        group["front"], group["close"] = far, near
        used.add(oid)

    # Anything left is an extra shot of the best-matching pole, or unassigned.
    best: dict[str, int] = {}
    for _, n, oid, _ob in pairs:
        best.setdefault(oid, n)
    unassigned = []
    for ob in obliques:
        if ob["id"] in used:
            continue
        if ob["id"] in best and ob["view"] != "unknown":
            groups[best[ob["id"]]]["extra"].append(ob)
        else:
            unassigned.append(ob)

    # Poles whose top view is missing: cluster leftovers that are close in time and space.
    orphans: list[dict] = []
    still_unassigned = []
    for ob in unassigned:
        if ob["view"] not in ("front", "close") or ob["captured_at"] is None:
            still_unassigned.append(ob)
            continue
        for group in orphans:
            ref = group.get("front") or group.get("close")
            near = (ob["lat"] is None or ref["lat"] is None
                    or distance_m(ob["lat"], ob["lon"], ref["lat"], ref["lon"]) <= 40)
            if ob["view"] not in group and abs(_seconds(ob, ref)) <= 90 and near:
                group[ob["view"]] = ob
                break
        else:
            orphans.append({ob["view"]: ob, "extra": []})
    return groups + orphans, still_unassigned


def _pole_number(pole_id: str) -> int:
    m = re.search(r"(\d+)$", pole_id or "")
    return int(m.group(1)) if m else 0


def group_images(project: Project) -> dict:
    db, s = project.db, project.settings
    db.clear_errors("grouping")
    images = db.query("SELECT * FROM images WHERE corrupt IS NULL AND excluded=0")
    auto = [i for i in images if not i["manual_pole"]]
    dupes = mark_near_duplicates(auto)
    db.execute("UPDATE images SET duplicate_of=NULL, ambiguous=0")
    for dup, original in dupes.items():
        db.update("images", "id", dup, duplicate_of=original, pole_id=None, role="duplicate")
        db.log_error("grouping", f"Near-duplicate of {original}", image_id=dup, severity="warning")

    groups, unassigned = build_groups([i for i in auto if i["id"] not in dupes], s)

    manual_ids = {i["pole_id"] for i in images if i["manual_pole"] and i["pole_id"]}
    previous = {i["id"]: i["pole_id"] for i in auto if i["pole_id"]}
    next_number = max((_pole_number(p) for p in manual_ids | set(previous.values())), default=0) + 1
    taken = set(manual_ids)

    def group_time(g):
        members = [g[k] for k in ("top", "front", "close") if k in g]
        return (min(m["captured_at"] or "~" for m in members), members[0]["original_name"])

    for group in sorted(groups, key=group_time):
        anchor = group.get("top") or group.get("front") or group.get("close")
        pole_id = previous.get(anchor["id"])
        if not pole_id or pole_id in taken:
            pole_id = f"POLE_{next_number:03d}"
            next_number += 1
        taken.add(pole_id)
        for slot in ("top", "front", "close"):
            if slot in group:
                img = group[slot]
                db.update("images", "id", img["id"], pole_id=pole_id, role=slot, view=img["view"],
                          view_conf=img["view_conf"], view_method=img["view_method"])
        for img in group["extra"]:
            db.update("images", "id", img["id"], pole_id=pole_id, role="extra")
            db.log_error("grouping", f"Extra {img['view']} image (possible re-shoot/duplicate): "
                         f"{img['original_name']}", image_id=img["id"], pole_id=pole_id, severity="warning")
    for group in groups:
        for slot in group.get("ambiguous", []):
            img = group[slot]
            pole_id = db.one("SELECT pole_id FROM images WHERE id=?", (img["id"],))["pole_id"]
            db.log_error("grouping", f"Ambiguous association: {slot} image {img['original_name']} also fits "
                         "a neighbouring pole", image_id=img["id"], pole_id=pole_id, severity="warning")
            db.update("images", "id", img["id"], ambiguous=1)
    for img in unassigned:
        db.update("images", "id", img["id"], pole_id=None, role="unassigned")
        db.log_error("grouping", f"Could not assign {img['original_name']} to any pole", image_id=img["id"])

    # Manually assigned images take the slot named by their view.
    for pole_id in manual_ids:
        filled = set()
        for img in db.query("SELECT * FROM images WHERE pole_id=? AND excluded=0 AND corrupt IS NULL "
                            "ORDER BY manual_pole DESC, manual_view DESC", (pole_id,)):
            role = img["view"] if img["view"] in ("front", "close", "top") and img["view"] not in filled else "extra"
            filled.add(role)
            db.update("images", "id", img["id"], role=role)

    live = [r["pole_id"] for r in db.query(
        "SELECT DISTINCT pole_id FROM images WHERE pole_id IS NOT NULL AND excluded=0 AND corrupt IS NULL")]
    for row in db.query("SELECT pole_id FROM poles"):
        if row["pole_id"] not in live:
            db.execute("DELETE FROM poles WHERE pole_id=?", (row["pole_id"],))
            db.execute("DELETE FROM attributes WHERE pole_id=?", (row["pole_id"],))
    for pole_id in live:
        db.execute("INSERT OR IGNORE INTO poles(pole_id, status) VALUES(?, 'grouped')", (pole_id,))
    result = {"poles": len(live), "unassigned": len(unassigned), "near_duplicates": len(dupes)}
    log.info("Grouping: %s", result)
    return result


def pole_images(db, pole_id: str) -> dict[str, dict]:
    rows = db.query("SELECT * FROM images WHERE pole_id=? AND excluded=0 AND corrupt IS NULL "
                    "AND role IN ('front','close','top')", (pole_id,))
    return {r["role"]: r for r in rows}
