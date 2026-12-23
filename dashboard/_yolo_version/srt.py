"""DJI SRT parsing and image <-> GPS association."""
from __future__ import annotations

import bisect
import re
from datetime import datetime

from app.modules.geo import distance_m

_TIME = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:[.,](\d{1,6}))?")
_FIELD = {"lat": re.compile(r"\[latitude\s*:\s*(-?[\d.]+)"), "lon": re.compile(r"\[longt?itude\s*:\s*(-?[\d.]+)"),
          "rel_alt": re.compile(r"rel_alt\s*:\s*(-?[\d.]+)"), "abs_alt": re.compile(r"abs_alt\s*:\s*(-?[\d.]+)")}
_OLD_GPS = re.compile(r"GPS\s*\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)")  # older DJI: lon, lat, alt
MATCH_WINDOW_S = 5.0


def valid_coordinate(lat, lon) -> bool:
    return lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 and abs(lat) + abs(lon) > 0.01


def parse_srt(text: str) -> dict:
    records, invalid = [], 0
    for block in re.split(r"\r?\n\s*\r?\n", text):
        time = _TIME.search(block)
        values = {k: (float(m.group(1)) if (m := rx.search(block)) else None) for k, rx in _FIELD.items()}
        if values["lat"] is None and (old := _OLD_GPS.search(block)):
            values.update(lon=float(old.group(1)), lat=float(old.group(2)), abs_alt=float(old.group(3)))
        if not time and values["lat"] is None:
            continue
        if not valid_coordinate(values["lat"], values["lon"]):
            invalid += 1
            continue
        stamp = None
        if time:
            stamp = datetime.strptime(time.group(1), "%Y-%m-%d %H:%M:%S").timestamp()
            stamp += float("0." + time.group(2)) if time.group(2) else 0.0
        records.append({"t": stamp, **values})
    stamps = [r["t"] for r in records if r["t"] is not None]
    return {"records": records, "invalid": invalid, "duplicate_times": len(stamps) - len(set(stamps)),
            "without_time": len(records) - len(stamps)}


def image_time(image: dict) -> tuple[float | None, str]:
    if image.get("captured_at"):
        return datetime.fromisoformat(image["captured_at"]).timestamp(), "EXIF"
    if m := re.search(r"(?<!\d)(20\d{12})(?!\d)", image["name"]):
        try:
            return datetime.strptime(m.group(1), "%Y%m%d%H%M%S").timestamp(), "file name"
        except ValueError:
            pass
    return None, "none"


def match_images(images: list[dict], records: list[dict]) -> list[dict]:
    timed = sorted((r for r in records if r["t"] is not None), key=lambda r: r["t"])
    times = [r["t"] for r in timed]
    out = []
    for sequence, image in enumerate(sorted(images, key=lambda i: (image_time(i)[0] or 0, i["name"])), 1):
        stamp, time_source = image_time(image)
        best = None
        if stamp is not None and times:
            i = bisect.bisect_left(times, stamp)
            best = min(timed[max(0, i - 1): i + 1], key=lambda r: abs(r["t"] - stamp))
            if abs(best["t"] - stamp) > MATCH_WINDOW_S:
                best = None
        exif_ok = valid_coordinate(image.get("lat"), image.get("lon"))
        row = {"id": image["id"], "name": image["name"], "sequence": sequence, "time_source": time_source,
               "timestamp": datetime.fromtimestamp(stamp).isoformat(sep=" ") if stamp else None,
               "lat": None, "lon": None, "altitude": None, "source": "none", "confidence": "none", "note": ""}
        if best:
            delta = abs(best["t"] - stamp)
            row.update(lat=best["lat"], lon=best["lon"], altitude=best["abs_alt"], source="SRT",
                       confidence="high" if delta <= 1.5 else "medium", note=f"time difference {delta:.1f} s")
            if exif_ok:
                gap = distance_m(image["lat"], image["lon"], best["lat"], best["lon"])
                row["note"] += f"; {gap:.1f} m from image EXIF GPS"
                if gap > 20:
                    row["confidence"] = "low"
        elif exif_ok:
            row.update(lat=image["lat"], lon=image["lon"], altitude=image.get("alt"), source="EXIF",
                       confidence="medium", note="no SRT record within 5 s; image's own GPS")
        else:
            row["note"] = "no capture time" if stamp is None else "no SRT record within 5 s and no EXIF GPS"
        out.append(row)
    return out
