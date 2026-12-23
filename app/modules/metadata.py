"""EXIF / XMP (DJI) metadata reading and GPS writing.

ExifTool is preferred (lossless, keeps MakerNotes and DJI XMP). Without it, a
Pillow + XMP-regex reader and a piexif lossless writer are used (JPEG only).
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import threading
from datetime import datetime
from pathlib import Path

import piexif
from PIL import Image

log = logging.getLogger(__name__)

TAGS = ["-GPSLatitude", "-GPSLongitude", "-GPSAltitude", "-RelativeAltitude", "-AbsoluteAltitude",
        "-DateTimeOriginal", "-CreateDate", "-Make", "-Model", "-FocalLength",
        "-FocalLengthIn35mmFormat", "-DigitalZoomRatio", "-Orientation", "-GimbalPitchDegree",
        "-GimbalRollDegree", "-GimbalYawDegree", "-FlightYawDegree"]


class ExifTool:
    """A persistent `exiftool -stay_open` process (avoids one process start per image)."""

    def __init__(self):
        self._proc = None
        self._lock = threading.Lock()

    @staticmethod
    def available() -> bool:
        return shutil.which("exiftool") is not None

    def run(self, *args: str) -> str:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._proc = subprocess.Popen(["exiftool", "-stay_open", "True", "-@", "-"],
                                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                              stderr=subprocess.STDOUT, text=True, errors="replace")
            self._proc.stdin.write("\n".join(args) + "\n-execute\n")
            self._proc.stdin.flush()
            out = []
            for line in self._proc.stdout:
                if line.strip() == "{ready}":
                    return "".join(out)
                out.append(line)
            raise RuntimeError("exiftool terminated unexpectedly: " + "".join(out))


_exiftool = ExifTool()


def _num(v):
    try:
        return float(str(v).split()[0])
    except (TypeError, ValueError, IndexError):
        return None


def _time(v):
    if not v:
        return None
    try:
        return datetime.strptime(str(v)[:19], "%Y:%m:%d %H:%M:%S").isoformat()
    except ValueError:
        return None


def _normalise(tags: dict) -> dict:
    lat, lon = _num(tags.get("GPSLatitude")), _num(tags.get("GPSLongitude"))
    if lat is None or lon is None or (abs(lat) < 1e-9 and abs(lon) < 1e-9):
        lat = lon = None
    camera = " ".join(str(tags[k]) for k in ("Make", "Model") if tags.get(k)) or None
    alt = _num(tags.get("GPSAltitude"))
    return {
        "lat": lat, "lon": lon,
        "alt": alt if alt is not None else _num(tags.get("AbsoluteAltitude")),
        "rel_alt": _num(tags.get("RelativeAltitude")),
        "captured_at": _time(tags.get("DateTimeOriginal") or tags.get("CreateDate")),
        "camera": camera,
        "focal35": _num(tags.get("FocalLengthIn35mmFormat")),
        "zoom": _num(tags.get("DigitalZoomRatio")),
        "pitch": _num(tags.get("GimbalPitchDegree")),
        "roll": _num(tags.get("GimbalRollDegree")),
        "yaw": _num(tags.get("GimbalYawDegree")),
        "flight_yaw": _num(tags.get("FlightYawDegree")),
        "orientation": int(_num(tags.get("Orientation")) or 1),
    }


def dms_to_decimal(dms, ref) -> float:
    d, m, s = (float(x) for x in dms)
    value = d + m / 60 + s / 3600
    return -value if str(ref).upper() in ("S", "W") else value


def _read_fallback(path: Path) -> dict:
    tags: dict = {}
    with Image.open(path) as im:
        exif = im.getexif()
        sub = exif.get_ifd(0x8769)
        gps = exif.get_ifd(0x8825)
        tags.update(Make=exif.get(271), Model=exif.get(272), Orientation=exif.get(274),
                    DateTimeOriginal=sub.get(36867), FocalLengthIn35mmFormat=sub.get(41989),
                    DigitalZoomRatio=float(sub[41988]) if 41988 in sub else None)
        if 2 in gps and 4 in gps:
            tags["GPSLatitude"] = dms_to_decimal(gps[2], gps.get(1, "N"))
            tags["GPSLongitude"] = dms_to_decimal(gps[4], gps.get(3, "E"))
        if 6 in gps:
            tags["GPSAltitude"] = float(gps[6])
    with open(path, "rb") as fh:  # DJI XMP sits near the start of the file
        head = fh.read(262_144).decode("latin-1", "ignore")
    for key in ("GimbalPitchDegree", "GimbalRollDegree", "GimbalYawDegree", "FlightYawDegree",
                "RelativeAltitude", "AbsoluteAltitude"):
        m = re.search(rf'drone-dji:{key}(?:="|>)([+-]?[\d.]+)', head)
        if m:
            tags[key] = m.group(1)
    return tags


def read_metadata(path: str | Path) -> dict:
    path = Path(path)
    if ExifTool.available():
        out = _exiftool.run("-j", "-n", *TAGS, str(path))
        start = out.find("[")
        if start >= 0:
            data, _ = json.JSONDecoder().raw_decode(out[start:])
            return _normalise(data[0])
        log.warning("exiftool could not read %s: %s", path.name, out.strip())
    return _normalise(_read_fallback(path))


def _to_dms_rational(value: float):
    value = abs(value)
    d = int(value)
    m = int((value - d) * 60)
    s = round((value - d - m / 60) * 3600 * 1_000_000)
    return (d, 1), (m, 1), (s, 1_000_000)


def write_gps(path: str | Path, lat: float, lon: float) -> None:
    """Write coordinates in place without re-encoding pixels. Raises on failure."""
    path = str(path)
    lat_ref, lon_ref = ("N" if lat >= 0 else "S"), ("E" if lon >= 0 else "W")
    if ExifTool.available():
        out = _exiftool.run("-overwrite_original", "-m", "-n",
                            f"-GPSLatitude={abs(lat):.10f}", f"-GPSLatitudeRef={lat_ref}",
                            f"-GPSLongitude={abs(lon):.10f}", f"-GPSLongitudeRef={lon_ref}", path)
        if "1 image files updated" not in out:
            raise RuntimeError(f"exiftool write failed: {out.strip()}")
        # DJI files also carry coordinates in XMP; keep them consistent when present.
        if "GPSLatitude" in _exiftool.run("-s", "-XMP-drone-dji:GPSLatitude", path):
            _exiftool.run("-overwrite_original", "-m", "-n",
                          f"-XMP-drone-dji:GPSLatitude={lat:.10f}",
                          f"-XMP-drone-dji:GPSLongitude={lon:.10f}", path)
        return
    if not path.lower().endswith((".jpg", ".jpeg")):
        raise RuntimeError("Writing GPS into PNG requires ExifTool (sudo apt install libimage-exiftool-perl)")
    exif = piexif.load(path)
    exif["GPS"].update({piexif.GPSIFD.GPSLatitudeRef: lat_ref,
                        piexif.GPSIFD.GPSLatitude: _to_dms_rational(lat),
                        piexif.GPSIFD.GPSLongitudeRef: lon_ref,
                        piexif.GPSIFD.GPSLongitude: _to_dms_rational(lon)})
    piexif.insert(piexif.dump(exif), path)
