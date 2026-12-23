"""Generate synthetic sample images (with EXIF GPS + DJI gimbal XMP) for demos and tests.

    python scripts/make_sample_data.py samples/input

Creates two complete poles and one pole without a Close view.
"""
import io
import sys
from pathlib import Path

import numpy as np
import piexif
from PIL import Image, ImageDraw

POLES = [(19.860000, 75.320000), (19.860800, 75.320000), (19.861600, 75.320000)]


def dms(value):
    d = int(value)
    m = int((value - d) * 60)
    return (d, 1), (m, 1), (round((value - d - m / 60) * 3600 * 1_000_000), 1_000_000)


def make_image(path, label, lat, lon, when, pitch, yaw, focal35, seed, size=(2000, 1500)):
    rng = np.random.default_rng(seed)
    blocks = rng.integers(60, 190, (size[1] // 50, size[0] // 50, 3), dtype=np.uint8)
    img = Image.fromarray(blocks).resize(size, Image.NEAREST)
    draw = ImageDraw.Draw(img)
    cx = size[0] // 2
    draw.rectangle([cx - 14, 200, cx + 14, 1350], fill=(70, 50, 40))
    draw.rectangle([cx - 220, 230, cx + 220, 260], fill=(40, 40, 40))
    draw.text((40, 40), f"SYNTHETIC SAMPLE - {label}", fill=(255, 255, 0))
    exif = {"0th": {piexif.ImageIFD.Make: b"DJI", piexif.ImageIFD.Model: b"SAMPLE"},
            "Exif": {piexif.ExifIFD.DateTimeOriginal: when.encode(),
                     piexif.ExifIFD.FocalLengthIn35mmFilm: focal35},
            "GPS": {piexif.GPSIFD.GPSLatitudeRef: b"N", piexif.GPSIFD.GPSLatitude: dms(lat),
                    piexif.GPSIFD.GPSLongitudeRef: b"E", piexif.GPSIFD.GPSLongitude: dms(lon),
                    piexif.GPSIFD.GPSAltitude: (5000, 10)}}
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=92, exif=piexif.dump(exif))
    xmp = ('http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta xmlns:x="adobe:ns:meta/">'
           '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about="" '
           'xmlns:drone-dji="http://www.dji.com/drone-dji/1.0/" '
           f'drone-dji:GimbalPitchDegree="{pitch:+.2f}" drone-dji:GimbalRollDegree="+0.00" '
           f'drone-dji:GimbalYawDegree="{yaw:+.2f}" drone-dji:FlightYawDegree="{yaw:+.2f}"/>'
           '</rdf:RDF></x:xmpmeta>').encode()
    data = buf.getvalue()
    segment = b"\xff\xe1" + (len(xmp) + 2).to_bytes(2, "big") + xmp
    Path(path).write_bytes(data[:2] + segment + data[2:])


def make_dataset(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    number = 0
    for p, (lat, lon) in enumerate(POLES):
        # obliques are taken ~18 m south of the pole looking north (yaw 0); top is overhead
        shots = [("front", lat - 0.00016, -40.0, 24), ("close", lat - 0.00015, -42.0, 70),
                 ("top", lat, -90.0, 24)]
        if p == 2:
            shots.pop(1)
        for i, (view, shot_lat, pitch, focal) in enumerate(shots):
            number += 1
            make_image(folder / f"DJI_{number:04d}.JPG", f"pole {p + 1} {view}", shot_lat, lon,
                       f"2026:08:01 10:{p * 5:02d}:{i * 12:02d}", pitch, 0.0, focal, seed=number)
    return folder


if __name__ == "__main__":
    out = make_dataset(sys.argv[1] if len(sys.argv) > 1 else "samples/input")
    print(f"sample images written to {out}")
