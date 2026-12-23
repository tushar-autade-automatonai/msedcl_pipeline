"""
connection.py - STANDALONE pole network builder (timeline + SRT driven).  No other .py files needed.

Parent rule for every pole, processed in capture-time order (v4 - no crossings, no loops):
  1. SRT (HIGH)         clip that ENDED 0..SRT_MAX_LAG_S s before the photo and ended near the pole.
                        The drone TRAJECTORY of the clip is used: earlier poles near the flight path are
                        ordered along the path and the last one passed before the end is the parent
                        (falls back to the pole near the clip START).
  2. TIME-CHAIN (MEDIUM) no clip: previous photo <= BRANCH_GAP_S earlier.
  3. RETURN (LOW)       nearest EARLIER pole that gives a valid link, else a new segment.
Every candidate link must pass the same checks:
  - distance <= adaptive limit (SPACING_FACTOR x median pole spacing), relaxed to MAX_CONNECT_DIST_M only
    when nothing shorter is valid (flagged LOW)
  - does NOT cross any existing link
  - does NOT pass within NODE_ON_EDGE_M of another pole (that pole should be linked instead)
  - does NOT fold back on an existing link at the parent (< MIN_BRANCH_ANGLE)
  - parent degree < MAX_DEGREE
Near-duplicate photos of the same pole (<= MERGE_DUP_M) are merged into one pole.
SRT clips with no photo are written to <session>_srt_orphan_clips.csv (missing pole photos).

OUTPUT DIAGRAMS
  *_topology_schematic.png  digitised schematic topology (equalised link lengths, one panel per segment)
  *_topology_3d.png         3D digital model (poles as vertical masts, sagging conductors, ground shadow)
  *_topology_3d.html        INTERACTIVE 3D (rotate / zoom / hover) - needs:  pip install plotly
  *_topology_full.png       true-GPS 2D map
"""
import os, re, sys, csv, json
from datetime import datetime, timedelta
import math
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import networkx as nx
from matplotlib.lines import Line2D
from geopy.distance import geodesic
from PIL import Image
from PIL.ExifTags import TAGS, GPSTAGS

# ── CONFIGURATION ────────────────────────────────────────────
IMAGE_DIR          = "/home/tusharautade/Documents/nasik somathana/Image"          # GPS-tagged pole photos
SRT_DIR            = "/home/tusharautade/Documents/nasik somathana/SRT"
OUTPUT_DIR         = "/home/tusharautade/Documents/nasik somathana/SRT/OUTPUT"
MAX_CONNECT_DIST_M = 200.0     # HARD max span between two linked poles
BRANCH_GAP_S       = 300       # time gap after which the drone is assumed to have returned to a cut point
SRT_START_MAX_M    = 40.0      # clip start must be this near an earlier pole
SRT_END_MAX_M      = 60.0      # clip end must be this near the photographed pole
SRT_MAX_LAG_S      = 180       # photo taken at most this long after the clip ended
NEARER_WARN_M      = 25.0      # time-chain: warn when an earlier pole is this much nearer than the previous
VIRTUAL_POLES_FROM_SRT = False # True = add a pole at the end of every SRT clip that has no photo
VIRTUAL_MIN_SEP_M  = 5.0       # ...unless an existing pole is already this close
REMOVE_LINKS = []              # capture-order numbers (P-numbers). Old v2 edits belonged to another survey.
ADD_LINKS    = []
IMAGE_EXTENSIONS   = (".jpg", ".jpeg", ".png", ".JPG", ".JPEG", ".PNG")

# ── NEW LINK-VALIDATION SETTINGS ─────────────────────────────
SPACING_FACTOR     = 2.5       # normal link limit = SPACING_FACTOR x median spacing of consecutive poles
MIN_EDGE_GATE_M    = 40.0      # ...but never smaller than this
MERGE_DUP_M        = 10.0      # photos of the same pole closer than this are merged (0 = off)
TRAJ_PASS_M        = 10.0      # earlier pole within this distance of the drone path counts as "passed"
NODE_ON_EDGE_M     = 6.0       # a link may not pass this close to another pole
MIN_BRANCH_ANGLE   = 45.0      # min angle (deg) between two links leaving the same pole (stops fold-backs / zigzags)
MAX_BACKTRACK_DEG  = 90.0      # SRT: link direction may differ from the drone's travel direction by at most this
ALLOW_LONG_GUESS   = False     # False = a pole with no valid normal-length link becomes a NEW SEGMENT instead of a long guessed link
MAX_DEGREE         = 4         # max links on one pole
STITCH_SEGMENTS    = True      # after linking, join separate segments (nearest valid end/cut point pairs, flagged LOW)
STITCH_MAX_M       = 200.0     # never bridge a gap longer than this
STITCH_JUNCTION_PENALTY_M = 15.0  # prefer joining end points: extra cost per pole that is already a through pole
MIN_SPAN_M         = 8.0       # a parent closer than this to the new pole is not a real span

# ── 3D DIAGRAM SETTINGS ──────────────────────────────────────
Z_EXAG             = 1.0       # vertical exaggeration of terrain height (EXIF altitude). 1 = true scale
USE_EXIF_ALTITUDE  = True      # False = flat ground (all poles at 0 m)
POLE_HEIGHT_FRAC   = 0.045     # drawn pole height as a fraction of the network's largest extent
POLE_HEIGHT_MIN_M  = 8.0       # ...but never lower than this (metres)
SAG_FRAC           = 0.02      # conductor sag = this x span length (capped at 35% of pole height)
VIEW_ELEV, VIEW_AZIM = 28, -62 # 3D camera angle (degrees)


# ── EXIF / LOAD POLES ────────────────────────────────────────
def dms_to_decimal(dms, ref):
    d, m, s = dms
    dec = float(d) + float(m) / 60 + float(s) / 3600
    return -dec if ref in ("S", "W") else dec

def get_image_gps(path):
    try:
        img = Image.open(path)
        raw = img._getexif()
        if not raw: return None, None, None
        exif = {TAGS.get(k, k): v for k, v in raw.items()}
        gps_raw = exif.get("GPSInfo", {})
        if not gps_raw: return None, None, None
        gps = {GPSTAGS.get(k, k): v for k, v in gps_raw.items()}
        if "GPSLatitude" not in gps or "GPSLongitude" not in gps:
            return None, None, None
        lat = dms_to_decimal(gps["GPSLatitude"], gps.get("GPSLatitudeRef", "N"))
        lon = dms_to_decimal(gps["GPSLongitude"], gps.get("GPSLongitudeRef", "E"))
        alt = gps.get("GPSAltitude")
        return lat, lon, float(alt) if alt else None
    except Exception as e:
        print(f"  [EXIF ERR] {os.path.basename(path)}: {e}")
        return None, None, None

def get_exif_datetime(path):
    try:
        img = Image.open(path)
        raw = img._getexif()
        if not raw: return None
        exif = {TAGS.get(k, k): v for k, v in raw.items()}
        dt_str = exif.get("DateTimeOriginal") or exif.get("DateTime")
        return datetime.strptime(dt_str, "%Y:%m:%d %H:%M:%S") if dt_str else None
    except Exception:
        return None

def load_poles(folder):
    files = sorted(f for f in os.listdir(folder) if f.lower().endswith(IMAGE_EXTENSIONS))
    poles, no_gps = [], []
    for fname in files:
        fpath = os.path.join(folder, fname)
        lat, lon, alt = get_image_gps(fpath)
        if lat is None:
            no_gps.append(fname); continue
        ts = get_exif_datetime(fpath)
        if ts is None:                                  # fall back to the timestamp in the DJI file name
            m = re.search(r"DJI_(\d{14})_", fname)
            ts = datetime.strptime(m.group(1), "%Y%m%d%H%M%S") if m else None
        poles.append({"pole_id": os.path.splitext(fname)[0], "lat": lat, "lon": lon, "alt": alt,
                      "filename": fname, "filepath": fpath, "timestamp": ts})
    print(f"[Load]  {len(poles)}/{len(files)} images have GPS  ({len(no_gps)} skipped)")
    for f in no_gps: print(f"        no GPS: {f}")
    poles.sort(key=lambda p: (p["timestamp"] or datetime.max, p["filename"]))
    return poles


# ── GEOJSON / KML / LOG ──────────────────────────────────────
def save_geojson(G, poles, group_name, output_dir):
    features, degree = [], dict(G.degree())
    for pole in poles:
        features.append({"type": "Feature",
            "geometry": {"type": "Point", "coordinates": [round(pole["lon"], 7), round(pole["lat"], 7),
                                                          round(pole["alt"], 2) if pole.get("alt") else 0]},
            "properties": {"pole_id": pole["pole_id"], "degree": degree.get(pole["pole_id"], 0),
                           "is_junction": degree.get(pole["pole_id"], 0) > 2,
                           "virtual": bool(pole.get("virtual")), "image": pole["filename"],
                           "timestamp": pole["timestamp"].isoformat() if pole.get("timestamp") else None}})
    for u, v, data in G.edges(data=True):
        features.append({"type": "Feature",
            "geometry": {"type": "LineString", "coordinates": [
                [round(G.nodes[u]["lon"], 7), round(G.nodes[u]["lat"], 7)],
                [round(G.nodes[v]["lon"], 7), round(G.nodes[v]["lat"], 7)]]},
            "properties": {"from_pole": u, "to_pole": v, "distance_m": data["distance"],
                           "edge_type": data.get("edge_type", "branch"), "flagged": data.get("flagged", False)}})
    path = os.path.join(output_dir, f"{group_name}_network_v3.geojson")
    with open(path, "w") as f:
        json.dump({"type": "FeatureCollection", "features": features}, f, indent=2)
    print(f"  [GeoJSON] Saved -> {path}")

def save_kml(G, poles, group_name, output_dir):
    from xml.sax.saxutils import escape
    degree = dict(G.degree())
    def style(sid, color, scale):
        return (f'<Style id="{sid}"><IconStyle><color>{color}</color><scale>{scale}</scale>'
                '<Icon><href>http://maps.google.com/mapfiles/kml/shapes/placemark_circle.png</href></Icon>'
                '</IconStyle><LabelStyle><scale>0.8</scale></LabelStyle></Style>')
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
           f"<name>{escape(group_name)} pole network</name>",
           style("pole", "ffffab4d", 1.0), style("junction", "ff3fd2ff", 1.3), style("virtual", "ffbda08f", 1.0),
           f'<Style id="branch"><LineStyle><color>ff9cf27c</color><width>3</width></LineStyle></Style>',
           "<Folder><name>Poles</name>"]
    for i, p in enumerate(poles):
        d = degree.get(p["pole_id"], 0)
        sid = "virtual" if p.get("virtual") else ("junction" if d > 2 else "pole")
        ts = p["timestamp"].isoformat() if p.get("timestamp") else ""
        out.append(f'<Placemark><name>{i+1}</name><styleUrl>#{sid}</styleUrl>'
                   f'<description>{escape(p["pole_id"])}\nDegree: {d}\nTime: {ts}</description>'
                   f'<Point><coordinates>{p["lon"]:.7f},{p["lat"]:.7f},{p.get("alt") or 0}</coordinates></Point></Placemark>')
    out.append("</Folder><Folder><name>Connections</name>")
    for u, v, data in G.edges(data=True):
        out.append(f'<Placemark><name>{data["distance"]} m</name><styleUrl>#branch</styleUrl>'
                   f'<LineString><tessellate>1</tessellate><coordinates>'
                   f'{G.nodes[u]["lon"]:.7f},{G.nodes[u]["lat"]:.7f},0 {G.nodes[v]["lon"]:.7f},{G.nodes[v]["lat"]:.7f},0'
                   f'</coordinates></LineString></Placemark>')
    out.append("</Folder></Document></kml>")
    path = os.path.join(output_dir, f"{group_name}_network_v3.kml")
    with open(path, "w", encoding="utf-8") as f: f.write("\n".join(out))
    print(f"  [KML]     Saved -> {path}")

def save_links(G, poles, group_name, output_dir):
    """One row per link: from lat/lon -> to lat/lon, distance; last row = total feeder distance."""
    seq = {p["pole_id"]: i + 1 for i, p in enumerate(poles)}
    seg = {n: k + 1 for k, comp in enumerate(sorted(nx.connected_components(G), key=len, reverse=True)) for n in comp}
    path = os.path.join(output_dir, f"{group_name}_links.csv")
    total = 0.0
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Segment", "From Pole", "From Latitude", "From Longitude", "To Pole", "To Latitude",
                    "To Longitude", "Distance (m)", "Confidence", "From Image", "To Image"])
        for u, v, d in sorted(G.edges(data=True), key=lambda e: (seg[e[0]], min(seq[e[0]], seq[e[1]]))):
            if seq[u] > seq[v]: u, v = v, u                 # earlier pole first
            total += d["distance"]
            w.writerow([seg[u], f"P{seq[u]}", f"{G.nodes[u]['lat']:.7f}", f"{G.nodes[u]['lon']:.7f}",
                        f"P{seq[v]}", f"{G.nodes[v]['lat']:.7f}", f"{G.nodes[v]['lon']:.7f}", d["distance"],
                        "LOW - verify" if d.get("flagged") else "OK", G.nodes[u]["filename"], G.nodes[v]["filename"]])
        w.writerow([]); w.writerow(["TOTAL FEEDER DISTANCE", "", "", "", "", "", "", round(total, 1), f"{total/1000:.3f} km"])
        w.writerow(["Links", G.number_of_edges(), "Poles", G.number_of_nodes()])
    print(f"  [Links]   Saved -> {path}   (total {total/1000:.3f} km)")

def save_log(log, group_name, output_dir):
    path = os.path.join(output_dir, f"{group_name}_connection_log_v3.csv")
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["From Image", "To Image", "Distance (m)", "Edge Type", "Status"])
        for r in log: w.writerow([r["from"], r["to"], r["dist"], r["type"], r["status"]])
    print(f"  [Log]     Saved -> {path}")


# ── DIAGRAM COLOURS ──────────────────────────────────────────
BG, PANEL, GRID, CYAN, ORANGE, GOLD = "#0f1a33", "#151f3a", "#3a4a6e", "#00b8e6", "#ff6b35", "#ffd23f"


# ── DIAGRAM 1: SCHEMATIC TOPOLOGY (digitised) ────────────────
def save_diagram_topology(G, poles, group_name, output_dir):
    """Schematic topology: equalised link lengths, GPS-oriented, no overlaps, one panel per segment."""
    from matplotlib.patches import Circle
    seq = {p["pole_id"]: i + 1 for i, p in enumerate(poles)}
    deg = dict(G.degree())
    lat0 = float(np.mean([G.nodes[n]["lat"] for n in G.nodes]))
    kx, ky = 111320.0 * math.cos(math.radians(lat0)), 110540.0

    dists = [d["distance"] for _, _, d in G.edges(data=True)]
    med = float(np.median(dists)) if dists else 30.0
    comps = sorted(nx.connected_components(G), key=len, reverse=True)
    big = [c for c in comps if len(c) > 1][:4]
    singles = sorted(seq[n] for c in comps if len(c) == 1 for n in c)
    if not big:
        print("  [Topology] no linked segments to draw"); return None

    def layout(comp):
        sub = nx.Graph(G.subgraph(comp))
        for u, v, d in sub.edges(data=True):                       # compressed length: 0.7 .. 2.2 units
            d["w"] = float(np.clip(d["distance"] / med, 0.7, 2.2))
        gps = {n: np.array([G.nodes[n]["lon"] * kx, G.nodes[n]["lat"] * ky]) / med for n in sub}
        ids = list(sub.nodes)
        B = np.array([gps[n] for n in ids]); B -= B.mean(axis=0)
        try:
            dist = dict(nx.shortest_path_length(sub, weight="w"))
            init = {n: B[i] for i, n in enumerate(ids)}
            pos = nx.kamada_kawai_layout(sub, dist=dist, pos=init, weight=None)
            A = np.array([pos[n] for n in ids]); A -= A.mean(axis=0)
            L = np.mean([np.linalg.norm(A[ids.index(u)] - A[ids.index(v)]) for u, v in sub.edges()])
            A *= 1.0 / max(L, 1e-9)
            U, _, Vt = np.linalg.svd(A.T @ B)                       # rotate (no mirror) to match true orientation
            if np.linalg.det(U @ Vt) < 0: U[:, -1] *= -1
            A = A @ (U @ Vt)
        except Exception as e:
            print(f"  [Topology] layout fallback to GPS ({e})"); A = B
        return {n: A[i] for i, n in enumerate(ids)}, sub

    n = len(big)
    layouts = [layout(c) for c in big]
    widths = [max(np.ptp([p[0] for p in l[0].values()]), 4) + 3 for l in layouts]
    heights = [max(np.ptp([p[1] for p in l[0].values()]), 4) + 3 for l in layouts]
    fig_w = min(48, sum(widths) * 1.5); fig_h = min(40, max(heights) * 1.5 + 2)
    fig, axes = plt.subplots(1, n, figsize=(max(fig_w, 10), max(fig_h, 8)), facecolor=PANEL,
                             gridspec_kw={"width_ratios": widths}, squeeze=False)
    total = sum(dists)
    fig.suptitle(f"POLE TOPOLOGY  |  {group_name}  |  Poles: {G.number_of_nodes()}  |  Links: {G.number_of_edges()}  |  "
                 f"Junctions: {sum(1 for d in deg.values() if d > 2)}  |  Total span: {total/1000:.2f} km",
                 color="white", fontsize=20, fontweight="bold")

    for ax, (pos, sub), comp in zip(axes[0], layouts, big):
        ax.set_facecolor(BG); ax.set_aspect("equal"); ax.set_xticks([]); ax.set_yticks([])
        for sp in ax.spines.values(): sp.set_color(CYAN)
        for u, v, d in sub.edges(data=True):
            a, b = pos[u], pos[v]; bad = d.get("flagged", False)
            ax.plot([a[0], b[0]], [a[1], b[1]], color="#ff5c5c" if bad else "#4de1ff",
                    lw=2.4, ls="--" if bad else "-", zorder=2, solid_capstyle="round")
            ang = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
            ang = ang - 180 if ang > 90 else ang + 180 if ang < -90 else ang
            ax.text((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, f"{d['distance']:.0f} m", color="#e8f9ff", fontsize=8,
                    rotation=ang, rotation_mode="anchor", ha="center", va="center", zorder=4,
                    bbox=dict(boxstyle="round,pad=0.15", fc=BG, ec="none", alpha=0.9))
        start = min(comp, key=lambda x: seq[x])
        for nd in comp:
            x, y = pos[nd]; j = deg[nd] > 2
            if nd == start:
                ax.add_patch(Circle((x, y), 0.27, fc="none", ec="#3ddc84", lw=3, zorder=4))
            ax.add_patch(Circle((x, y), 0.19, fc=ORANGE, ec=GOLD if j else "#ffb394",
                                lw=3.5 if j else 1.2, zorder=5))
            ax.text(x, y, str(seq[nd]), color="white", fontsize=8, fontweight="bold",
                    ha="center", va="center", zorder=6)
        xs = [p[0] for p in pos.values()]; ys = [p[1] for p in pos.values()]
        ax.set_xlim(min(xs) - 1.2, max(xs) + 1.2); ax.set_ylim(min(ys) - 1.2, max(ys) + 1.2)
        ax.set_title(f"Segment: {len(comp)} poles  (starts at P{seq[start]})", color="white", fontsize=14)
        ax.annotate("N", xy=(0.96, 0.95), xytext=(0.96, 0.88), xycoords="axes fraction",
                    color="white", ha="center", fontsize=12, fontweight="bold",
                    arrowprops=dict(arrowstyle="-|>", color="white"))

    handles = [Line2D([], [], marker="o", color="none", markerfacecolor=ORANGE, markersize=13, label="Pole (number = capture order)"),
               Line2D([], [], marker="o", color="none", markerfacecolor=ORANGE, markeredgecolor=GOLD, markeredgewidth=3, markersize=13, label="Junction (deg > 2)"),
               Line2D([], [], marker="o", color="none", markerfacecolor="none", markeredgecolor="#3ddc84", markeredgewidth=3, markersize=14, label="Segment start"),
               Line2D([], [], color="#4de1ff", lw=3, label="Link (HIGH / MEDIUM)"),
               Line2D([], [], color="#ff5c5c", lw=3, ls="--", label="Link to verify (LOW)")]
    fig.legend(handles=handles, loc="lower center", ncol=5, facecolor=PANEL, edgecolor=CYAN, labelcolor="white", fontsize=12)
    note = "Schematic: link lengths are equalised for readability (real metres printed on each link). Orientation follows true GPS."
    if singles: note += f"   Unlinked poles: {', '.join('P%d' % s for s in singles)}"
    fig.text(0.5, 0.05, note, color="#9fb3d9", ha="center", fontsize=11)
    fig.tight_layout(rect=[0, 0.08, 1, 0.95])
    out = os.path.join(output_dir, f"{group_name}_topology_schematic.png")
    plt.savefig(out, dpi=120, facecolor=PANEL); plt.close()
    print(f"  [Diagram] Saved -> {out}")
    return out


# ── DIAGRAM 2: 3D DIGITAL MODEL ──────────────────────────────
def _model_3d(G, poles):
    """Shared geometry for the PNG and HTML 3D diagrams (local metres, relative height)."""
    seq = {p["pole_id"]: i + 1 for i, p in enumerate(poles)}
    lat0 = float(np.mean([G.nodes[n]["lat"] for n in G.nodes]))
    kx, ky = 111320.0 * math.cos(math.radians(lat0)), 110540.0
    nodes = list(G.nodes)
    X = np.array([G.nodes[n]["lon"] * kx for n in nodes]); X -= X.min()
    Y = np.array([G.nodes[n]["lat"] * ky for n in nodes]); Y -= Y.min()
    alts = [G.nodes[n].get("alt") for n in nodes]
    valid = [a for a in alts if a is not None]
    if USE_EXIF_ALTITUDE and valid:
        zmin = min(valid)
        Zg = np.array([((a - zmin) if a is not None else 0.0) * Z_EXAG for a in alts])
    else:
        Zg = np.zeros(len(nodes))
    extent = max(float(np.ptp(X)), float(np.ptp(Y)), 1.0)
    H = max(POLE_HEIGHT_MIN_M, extent * POLE_HEIGHT_FRAC)
    idx = {n: i for i, n in enumerate(nodes)}
    return dict(seq=seq, nodes=nodes, idx=idx, X=X, Y=Y, Zg=Zg, H=H, extent=extent,
                deg=dict(G.degree()), floor=float(Zg.min()) - H * 0.15)


def _conductor(P, a, b, d, n=24):
    """Sagging conductor between the tops of poles a and b (parabola)."""
    H = P["H"]
    t = np.linspace(0, 1, n)
    za, zb = P["Zg"][a] + H, P["Zg"][b] + H
    sag = min(SAG_FRAC * d, H * 0.35)
    x = P["X"][a] + (P["X"][b] - P["X"][a]) * t
    y = P["Y"][a] + (P["Y"][b] - P["Y"][a]) * t
    z = za + (zb - za) * t - 4 * sag * t * (1 - t)
    return x, y, z


def save_diagram_3d(G, poles, group_name, output_dir):
    """3D digital model: vertical masts, sagging conductors, ground shadow, drop lines."""
    from mpl_toolkits.mplot3d import Axes3D  # noqa: F401  (registers the 3d projection)
    P = _model_3d(G, poles)
    X, Y, Zg, H, idx, seq, deg = P["X"], P["Y"], P["Zg"], P["H"], P["idx"], P["seq"], P["deg"]
    floor = P["floor"]

    fig = plt.figure(figsize=(24, 17), facecolor=PANEL)
    ax = fig.add_subplot(111, projection="3d")
    ax.set_facecolor(BG)
    for axis in (ax.xaxis, ax.yaxis, ax.zaxis):
        axis.set_pane_color((0.07, 0.11, 0.21, 1.0))
        axis._axinfo["grid"]["color"] = (0.23, 0.29, 0.43, 0.6)
        axis.label.set_color("#9fb3d9")
    ax.tick_params(colors="#9fb3d9", labelsize=8)

    # ground shadow of the network (on the floor plane)
    for u, v, d in G.edges(data=True):
        a, b = idx[u], idx[v]
        ax.plot([X[a], X[b]], [Y[a], Y[b]], [floor, floor], color="#4de1ff", lw=1.2, alpha=0.25, zorder=1)

    # masts + drop lines
    for n in P["nodes"]:
        i = idx[n]
        ax.plot([X[i], X[i]], [Y[i], Y[i]], [floor, Zg[i]], color="#8fa0bd", lw=0.6, ls=":", alpha=0.6)   # terrain drop line
        ax.plot([X[i], X[i]], [Y[i], Y[i]], [Zg[i], Zg[i] + H], color="#c9a27a", lw=3.0, zorder=3)        # mast
        # cross-arm
        ax.plot([X[i] - H * 0.18, X[i] + H * 0.18], [Y[i], Y[i]], [Zg[i] + H * 0.92] * 2, color="#c9a27a", lw=2.0, zorder=3)

    # conductors
    for u, v, d in G.edges(data=True):
        a, b = idx[u], idx[v]
        x, y, z = _conductor(P, a, b, d["distance"])
        bad = d.get("flagged", False)
        ax.plot(x, y, z, color="#ff5c5c" if bad else "#4de1ff", lw=2.2, ls="--" if bad else "-", zorder=4)

    # pole tops + labels
    jx = [idx[n] for n in P["nodes"] if deg[n] > 2]
    nx_ = [idx[n] for n in P["nodes"] if deg[n] <= 2]
    if nx_:
        ax.scatter(X[nx_], Y[nx_], Zg[nx_] + H, s=60, c=ORANGE, edgecolors="#ffb394", linewidths=1, depthshade=False, zorder=6)
    if jx:
        ax.scatter(X[jx], Y[jx], Zg[jx] + H, s=170, c=ORANGE, edgecolors=GOLD, linewidths=2.5, depthshade=False, zorder=6)
    for n in P["nodes"]:
        i = idx[n]
        ax.text(X[i], Y[i], Zg[i] + H * 1.3, str(seq[n]), color="white", fontsize=7, fontweight="bold",
                ha="center", va="bottom", zorder=7)

    # equal-ish scale
    w, h_ = max(float(np.ptp(X)), 1.0), max(float(np.ptp(Y)), 1.0)
    zspan = max(float(Zg.max()) + H * 1.6 - floor, P["extent"] * 0.12)
    ax.set_xlim(0, w); ax.set_ylim(0, h_); ax.set_zlim(floor, floor + zspan)
    ax.set_box_aspect((w, h_, zspan))
    ax.set_xlabel("East (m)", labelpad=12); ax.set_ylabel("North (m)", labelpad=12); ax.set_zlabel("Height (m)", labelpad=8)
    ax.view_init(elev=VIEW_ELEV, azim=VIEW_AZIM)

    total = sum(d["distance"] for _, _, d in G.edges(data=True))
    ax.set_title(f"3D POLE NETWORK  |  {group_name}  |  Poles: {G.number_of_nodes()}  |  Links: {G.number_of_edges()}  |  "
                 f"Junctions: {len(jx)}  |  Total span: {total/1000:.2f} km", color="white", fontsize=18, fontweight="bold", pad=20)
    handles = [Line2D([], [], marker="o", color="none", markerfacecolor=ORANGE, markersize=11, label="Pole top (number = capture order)"),
               Line2D([], [], marker="o", color="none", markerfacecolor=ORANGE, markeredgecolor=GOLD, markeredgewidth=2.5, markersize=13, label="Junction (deg > 2)"),
               Line2D([], [], color="#4de1ff", lw=3, label="Conductor (HIGH / MEDIUM)"),
               Line2D([], [], color="#ff5c5c", lw=3, ls="--", label="Conductor to verify (LOW)"),
               Line2D([], [], color="#c9a27a", lw=3, label=f"Mast (drawn height {H:.0f} m)")]
    fig.legend(handles=handles, loc="lower center", ncol=5, facecolor=PANEL, edgecolor=CYAN, labelcolor="white", fontsize=12)
    fig.text(0.5, 0.045, f"Height = EXIF altitude relative to lowest pole (x{Z_EXAG:g}); mast height and conductor sag are illustrative. "
                         "East/North are true metres.", color="#9fb3d9", ha="center", fontsize=11)
    out = os.path.join(output_dir, f"{group_name}_topology_3d.png")
    plt.savefig(out, dpi=120, facecolor=PANEL, bbox_inches="tight"); plt.close()
    print(f"  [Diagram] Saved -> {out}")
    return out


def save_diagram_3d_html(G, poles, group_name, output_dir):
    """Interactive 3D (rotate / zoom / hover). Requires plotly; skipped quietly if missing."""
    try:
        import plotly.graph_objects as go
    except ImportError:
        print("  [3D HTML] plotly not installed -> skipped  (pip install plotly)"); return None
    P = _model_3d(G, poles)
    X, Y, Zg, H, idx, seq, deg = P["X"], P["Y"], P["Zg"], P["H"], P["idx"], P["seq"], P["deg"]
    floor = P["floor"]
    fig = go.Figure()

    def lines(items):
        xs, ys, zs = [], [], []
        for x, y, z in items:
            xs += list(x) + [None]; ys += list(y) + [None]; zs += list(z) + [None]
        return xs, ys, zs

    # masts
    mx, my, mz = lines([([X[i]] * 2, [Y[i]] * 2, [Zg[i], Zg[i] + H]) for i in range(len(P["nodes"]))])
    fig.add_trace(go.Scatter3d(x=mx, y=my, z=mz, mode="lines", line=dict(color="#c9a27a", width=6),
                               hoverinfo="skip", name="Mast"))
    # drop lines
    dx, dy, dz = lines([([X[i]] * 2, [Y[i]] * 2, [floor, Zg[i]]) for i in range(len(P["nodes"]))])
    fig.add_trace(go.Scatter3d(x=dx, y=dy, z=dz, mode="lines", line=dict(color="#8fa0bd", width=1, dash="dot"),
                               hoverinfo="skip", name="Terrain drop line", visible="legendonly"))
    # shadow
    sx, sy, sz = lines([([X[idx[u]], X[idx[v]]], [Y[idx[u]], Y[idx[v]]], [floor, floor]) for u, v in G.edges()])
    fig.add_trace(go.Scatter3d(x=sx, y=sy, z=sz, mode="lines", line=dict(color="rgba(77,225,255,0.25)", width=3),
                               hoverinfo="skip", name="Ground shadow"))
    # conductors
    good, bad = [], []
    for u, v, d in G.edges(data=True):
        (bad if d.get("flagged") else good).append(_conductor(P, idx[u], idx[v], d["distance"]))
    if good:
        gx, gy, gz = lines(good)
        fig.add_trace(go.Scatter3d(x=gx, y=gy, z=gz, mode="lines", line=dict(color="#4de1ff", width=5), name="Conductor (HIGH/MEDIUM)"))
    if bad:
        bx, by, bz = lines(bad)
        fig.add_trace(go.Scatter3d(x=bx, y=by, z=bz, mode="lines", line=dict(color="#ff5c5c", width=5, dash="dash"), name="Conductor to verify (LOW)"))
    # poles
    for name, sel, size, edge in (("Pole", [n for n in P["nodes"] if deg[n] <= 2], 6, "#ffb394"),
                                  ("Junction", [n for n in P["nodes"] if deg[n] > 2], 10, GOLD)):
        if not sel: continue
        ii = [idx[n] for n in sel]
        fig.add_trace(go.Scatter3d(
            x=X[ii], y=Y[ii], z=Zg[ii] + H, mode="markers+text", text=[str(seq[n]) for n in sel],
            textposition="top center", textfont=dict(color="white", size=10),
            marker=dict(size=size, color=ORANGE, line=dict(color=edge, width=3)),
            hovertext=[f"P{seq[n]}<br>{G.nodes[n]['filename']}<br>degree {deg[n]}<br>height {Zg[idx[n]]:.1f} m" for n in sel],
            hoverinfo="text", name=name))
    w, h_ = max(float(np.ptp(X)), 1.0), max(float(np.ptp(Y)), 1.0)
    zspan = max(float(Zg.max()) + H * 1.6 - floor, P["extent"] * 0.12)
    ax_style = dict(backgroundcolor=BG, gridcolor=GRID, color="#9fb3d9", showbackground=True)
    fig.update_layout(
        title=dict(text=f"3D POLE NETWORK | {group_name} | Poles {G.number_of_nodes()} | Links {G.number_of_edges()}",
                   font=dict(color="white", size=20)),
        paper_bgcolor=PANEL, font=dict(color="white"), legend=dict(bgcolor=PANEL, bordercolor=CYAN, borderwidth=1),
        scene=dict(xaxis=dict(title="East (m)", **ax_style), yaxis=dict(title="North (m)", **ax_style),
                   zaxis=dict(title="Height (m)", range=[floor, floor + zspan], **ax_style),
                   aspectmode="manual", aspectratio=dict(x=w / max(w, h_), y=h_ / max(w, h_), z=max(zspan / max(w, h_), 0.12)),
                   camera=dict(eye=dict(x=1.4, y=-1.6, z=0.9))),
        margin=dict(l=0, r=0, t=60, b=0))
    out = os.path.join(output_dir, f"{group_name}_topology_3d.html")
    fig.write_html(out, include_plotlyjs="cdn")
    print(f"  [3D HTML] Saved -> {out}")
    return out


# ── DIAGRAM 3: TRUE-GPS 2D MAP ───────────────────────────────
def save_diagram_full(G, poles, group_name, output_dir):
    """ONE image, whole network, TRUE GPS positions (no nudging). LOW-confidence links are dashed red."""
    seq = {p["pole_id"]: i + 1 for i, p in enumerate(poles)}
    lat0 = float(np.mean([G.nodes[n]["lat"] for n in G.nodes]))
    kx, ky = 111320.0 * math.cos(math.radians(lat0)), 110540.0
    pos = {n: ((G.nodes[n]["lon"]) * kx, (G.nodes[n]["lat"]) * ky) for n in G.nodes}
    xs = [p[0] for p in pos.values()]; ys = [p[1] for p in pos.values()]
    w, h = max(max(xs) - min(xs), 1), max(max(ys) - min(ys), 1)
    side = 26
    fig, ax = plt.subplots(figsize=(side, max(8, min(40, side * h / w))) if w >= h
                           else (max(8, min(40, side * w / h)), side), facecolor=PANEL)
    ax.set_facecolor(BG); ax.set_aspect("equal")
    ax.grid(True, color=GRID, lw=0.4, alpha=0.5)
    ax.tick_params(colors="#9fb3d9", labelsize=8)
    for sp in ax.spines.values(): sp.set_color(CYAN)
    ax.set_xlabel("East (m, local)", color="#9fb3d9"); ax.set_ylabel("North (m, local)", color="#9fb3d9")
    for u, v, d in G.edges(data=True):
        a, b = pos[u], pos[v]
        bad = d.get("flagged", False)
        ax.plot([a[0], b[0]], [a[1], b[1]], color="#ff5c5c" if bad else "#4de1ff",
                lw=1.8, ls="--" if bad else "-", zorder=2)
        if d["distance"] >= 15:
            ax.text((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, f"{d['distance']:.0f}", color="#e8f9ff", fontsize=6,
                    ha="center", va="center", zorder=3,
                    bbox=dict(boxstyle="round,pad=0.1", fc=BG, ec="none", alpha=0.75))
    deg = dict(G.degree())
    for n in G.nodes:
        j = deg[n] > 2
        ax.scatter(*pos[n], s=150 if j else 90, c=ORANGE, edgecolors=GOLD if j else "#ffb394",
                   linewidths=2.5 if j else 1, zorder=5)
        ax.annotate(str(seq[n]), pos[n], xytext=(5, 5), textcoords="offset points",
                    color="white", fontsize=7, fontweight="bold", zorder=6)
    total = sum(d["distance"] for _, _, d in G.edges(data=True))
    ax.set_title(f"Session: {group_name}  |  Poles: {G.number_of_nodes()}  |  Links: {G.number_of_edges()}  |  "
                 f"Junctions: {sum(1 for d in deg.values() if d > 2)}  |  Total span: {total/1000:.2f} km",
                 color="white", fontsize=16, fontweight="bold")
    handles = [Line2D([], [], marker="o", color="none", markerfacecolor=ORANGE, markersize=10, label="Pole (number = capture order)"),
               Line2D([], [], marker="o", color="none", markerfacecolor=ORANGE, markeredgecolor=GOLD, markeredgewidth=2.5, markersize=11, label="Junction (deg > 2)"),
               Line2D([], [], color="#4de1ff", lw=2, label="Link (HIGH / MEDIUM)"),
               Line2D([], [], color="#ff5c5c", lw=2, ls="--", label="Link to verify (LOW)")]
    ax.legend(handles=handles, loc="upper right", facecolor=PANEL, edgecolor=CYAN, labelcolor="white", fontsize=10)
    fig.tight_layout()
    out = os.path.join(output_dir, f"{group_name}_topology_full.png")
    plt.savefig(out, dpi=150, facecolor=PANEL); plt.close()
    print(f"  [Diagram] Saved -> {out}")
    return out


# ── GEOMETRY HELPERS ─────────────────────────────────────────
def gd(a, b):
    return geodesic((a[0], a[1]), (b[0], b[1])).meters

def _xy(lat, lon, lat0):
    """Local flat metres (fine for a few km)."""
    return (lon * 111320.0 * math.cos(math.radians(lat0)), lat * 110540.0)

def _ccw(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

def seg_cross(a, b, c, d):
    """True if segment ab properly crosses segment cd."""
    return (_ccw(a, b, c) * _ccw(a, b, d) < 0) and (_ccw(c, d, a) * _ccw(c, d, b) < 0)

def pt_seg(p, a, b):
    """(distance, t in 0..1) of point p to segment ab."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    q = (a[0] + t * dx, a[1] + t * dy)
    return math.hypot(p[0] - q[0], p[1] - q[1]), t

def project_on_path(p, path):
    """(distance to path, distance along path, total path length)."""
    best, s = (1e18, 0.0), 0.0
    for a, b in zip(path[:-1], path[1:]):
        d, t = pt_seg(p, a, b)
        seg = math.hypot(b[0] - a[0], b[1] - a[1])
        if d < best[0]:
            best = (d, s + t * seg)
        s += seg
    return best[0], best[1], s

def _angle_deg(p, a, b):
    """Angle at a between a->b and a->p."""
    v1, v2 = (b[0] - a[0], b[1] - a[1]), (p[0] - a[0], p[1] - a[1])
    cross = abs(v1[0] * v2[1] - v1[1] * v2[0]); dot = v1[0] * v2[0] + v1[1] * v2[1]
    return math.degrees(math.atan2(cross, dot))


# ── SRT ──────────────────────────────────────────────────────
# DJI writes "2026-10-09 16:31:38,854,359" (TWO millisecond groups) and spells it "longtitude".
_PT = re.compile(r'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:[.,]\d+)*\s*\n.*?'
                 r'\[\s*latitude\s*:\s*([\d.\-]+)\s*\].*?\[\s*long(?:t)?itude\s*:\s*([\d.\-]+)\s*\]', re.S)

def load_srt_clips(srt_dir):
    clips, seen, n_files, n_dup = [], set(), 0, 0
    for root, _, files in os.walk(srt_dir, followlinks=True):
        for f in sorted(files):
            if not f.lower().endswith(".srt"):
                continue
            n_files += 1
            try:
                txt = open(os.path.join(root, f), errors="ignore").read()
            except OSError:
                continue
            pts = [(datetime.strptime(t, "%Y-%m-%d %H:%M:%S"), float(la), float(lo))
                   for t, la, lo in _PT.findall(txt) if abs(float(la)) > 0.001]
            if not pts:
                print(f"  [SRT WARN] no GPS points in {f}"); continue
            key = (pts[0][0], pts[-1][0], round(pts[0][1], 6), round(pts[-1][2], 6))
            if key in seen:                       # "Copy of ..." and "(1)" duplicates
                n_dup += 1; continue
            seen.add(key)
            m = re.search(r'DJI_(\d{14})_(\d{4})_([A-Za-z])', f)
            if m:
                nm = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
                if abs((nm - pts[0][0]).total_seconds()) > 120:
                    print(f"  [SRT WARN] {f}: filename time and SRT time differ by "
                          f"{(pts[0][0]-nm).total_seconds():.0f}s (clock/timezone?)")
            traj, last = [], None                 # drone trajectory, one point per second
            for t, la, lo in pts:
                if t != last:
                    traj.append((la, lo)); last = t
            if traj[-1] != (pts[-1][1], pts[-1][2]):
                traj.append((pts[-1][1], pts[-1][2]))
            clips.append({"name": f, "t0": pts[0][0], "t1": pts[-1][0], "traj": traj,
                          "start": (pts[0][1], pts[0][2]), "end": (pts[-1][1], pts[-1][2]), "used": False})
    clips.sort(key=lambda c: c["t0"])
    print(f"[SRT]   {n_files} files -> {len(clips)} unique clips ({n_dup} duplicate copies ignored)")
    return clips


def nat(s):
    """natural sort key: '10A' after '9A'."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(s))]


def _times(p):
    return p.get("times") or ([p["timestamp"]] if p.get("timestamp") else [])


def match_clip(pole, clips, mark=True):
    best = None
    for c in clips:
        if c["used"]:
            continue
        for ts in _times(pole):
            lag = (ts - c["t1"]).total_seconds()
            if 0 <= lag <= SRT_MAX_LAG_S and gd(c["end"], (pole["lat"], pole["lon"])) <= SRT_END_MAX_M:
                if best is None or lag < best[0]:
                    best = (lag, c)
    if best and mark:
        best[1]["used"] = True
    return best[1] if best else None


def find_orphans(poles, clips):
    """Clips that no photo claims (dry run, does not change clip state)."""
    taken = set()
    for p in sorted(poles, key=lambda p: p["timestamp"] or datetime.max):
        if not p.get("timestamp"): continue
        best = None
        for idx, c in enumerate(clips):
            if idx in taken: continue
            for ts in _times(p):
                lag = (ts - c["t1"]).total_seconds()
                if 0 <= lag <= SRT_MAX_LAG_S and gd(c["end"], (p["lat"], p["lon"])) <= SRT_END_MAX_M:
                    if best is None or lag < best[0]: best = (lag, idx)
        if best: taken.add(best[1])
    return [c for i, c in enumerate(clips) if i not in taken]


def save_orphans(orphans, poles, output_dir, group):
    path = os.path.join(output_dir, f"{group}_srt_orphan_clips.csv")
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["SRT file", "Start time", "End time", "Start lat", "Start lon", "End lat", "End lon",
                    "Nearest photographed pole to END (m)"])
        for c in orphans:
            dn = min(gd(c["end"], (p["lat"], p["lon"])) for p in poles)
            w.writerow([c["name"], c["t0"], c["t1"], *c["start"], *c["end"], round(dn, 1)])
    print(f"  [SRT]     {len(orphans)} clips have no photo -> {path}")


def add_virtual_poles(poles, orphans):
    out = list(poles)
    for c in orphans:
        if min(gd(c["end"], (p["lat"], p["lon"])) for p in out) < VIRTUAL_MIN_SEP_M:
            continue
        stem = os.path.splitext(c["name"])[0].replace("Copy of ", "")
        out.append({"pole_id": "SRT_" + stem, "lat": c["end"][0], "lon": c["end"][1], "alt": None,
                    "filename": "(no photo) " + c["name"], "filepath": None,
                    "timestamp": c["t1"] + timedelta(seconds=5), "seq": 0, "virtual": True})
    print(f"[SRT]   {len(out)-len(poles)} virtual poles added from clips without photos")
    return out


# ── MERGE NEAR-DUPLICATE PHOTOS OF THE SAME POLE ─────────────
def merge_duplicates(poles):
    """Keep the earliest photo of a pole; later photos within MERGE_DUP_M are folded into it."""
    if MERGE_DUP_M <= 0:
        return poles, []
    kept, mlog = [], []
    for p in sorted(poles, key=lambda p: (p["timestamp"] or datetime.max, nat(p["filename"]))):
        dup = None
        for q in kept:
            if abs(q["lat"] - p["lat"]) < 0.0003 and abs(q["lon"] - p["lon"]) < 0.0003 \
                    and gd((q["lat"], q["lon"]), (p["lat"], p["lon"])) <= MERGE_DUP_M:
                dup = q; break
        if dup is None:
            kept.append(p); continue
        dup.setdefault("alts", []).append((p["filename"], p.get("filepath")))      # extra photos of the same pole
        dup.setdefault("times", [dup["timestamp"]] if dup.get("timestamp") else [])
        if p.get("timestamp"): dup["times"].append(p["timestamp"])
        if str(p.get("excel_cut")).lower() == "yes": dup["excel_cut"] = "Yes"      # keep an Excel cut-point flag
        d = gd((dup["lat"], dup["lon"]), (p["lat"], p["lon"]))
        mlog.append({"from": dup["filename"], "to": p["filename"], "dist": round(d, 1), "type": "merged",
                     "status": f"MERGED: same pole photographed twice ({d:.1f} m apart) - second photo folded in"})
    print(f"[Merge] {len(mlog)} duplicate photos merged -> {len(kept)} poles")
    return kept, mlog


# ── GRAPH ────────────────────────────────────────────────────
def build_timeline_graph(poles, clips):
    """Returns (G, log, poles).  G.graph["how"] maps pole_id -> how it was linked."""
    if all("order" in p for p in poles):                # caller supplied an explicit capture order (e.g. Excel)
        poles = sorted(poles, key=lambda p: p["order"])
    else:
        poles = sorted(poles, key=lambda p: (p["timestamp"] or datetime.max, nat(p["filename"])))
    lat0 = float(np.mean([p["lat"] for p in poles]))
    XY = {p["pole_id"]: _xy(p["lat"], p["lon"], lat0) for p in poles}

    # adaptive normal-span limit from the survey's own spacing
    steps = [gd((a["lat"], a["lon"]), (b["lat"], b["lon"])) for a, b in zip(poles[:-1], poles[1:])]
    steps = [s for s in steps if s <= MAX_CONNECT_DIST_M] or [MIN_EDGE_GATE_M]
    med = float(np.median(steps))
    gate = min(MAX_CONNECT_DIST_M, max(MIN_EDGE_GATE_M, SPACING_FACTOR * med))
    print(f"[Gate]  median pole spacing {med:.0f} m -> normal link limit {gate:.0f} m (hard limit {MAX_CONNECT_DIST_M:.0f} m)")

    G, log = nx.Graph(), []
    for p in poles:
        G.add_node(p["pole_id"], lat=p["lat"], lon=p["lon"], alt=p.get("alt"), filename=p["filename"],
                   timestamp=p.get("timestamp"), virtual=bool(p.get("virtual")))
    n_srt = n_chain = n_ret = n_new = 0
    done = []                                           # poles already placed (earlier in time)
    how = G.graph["how"] = {}

    def link(a, b, d, conf, why, src="manual"):
        how[b["pole_id"]] = f"{src} ({conf})"
        G.add_edge(a["pole_id"], b["pole_id"], distance=round(d, 1), edge_type="branch", flagged=conf == "LOW")
        log.append({"from": a["filename"], "to": b["filename"], "dist": round(d, 1), "type": "branch",
                    "status": f"{conf}: {why}"})

    def edge_problem(a, b, relaxed, min_span=MIN_SPAN_M):
        """None if a-b is a valid link, else the reason it is rejected."""
        ia, ib = a["pole_id"], b["pole_id"]
        d = gd((a["lat"], a["lon"]), (b["lat"], b["lon"]))
        if d < min_span:
            return f"only {d:.0f} m apart"
        if d > (MAX_CONNECT_DIST_M if relaxed else gate):
            return f"too long ({d:.0f} m)"
        if G.degree(ia) >= MAX_DEGREE:
            return "parent already has the maximum links"
        pa, pb = XY[ia], XY[ib]
        for u, v in G.edges():                          # 1) no crossings
            if ia in (u, v) or ib in (u, v):
                continue
            if seg_cross(pa, pb, XY[u], XY[v]):
                return f"would cross link {u}-{v}"
        for q in done:                                  # 2) must not skip over another pole
            if q["pole_id"] in (ia, ib):
                continue
            dd, t = pt_seg(XY[q["pole_id"]], pa, pb)
            if dd < NODE_ON_EDGE_M and 0.02 < t < 0.98:
                return f"passes {dd:.0f} m from pole {q['filename']}"
        for nb in G.neighbors(ia):                      # 3) no fold-back at the parent
            if _angle_deg(pb, pa, XY[nb]) < MIN_BRANCH_ANGLE:
                return "folds back on an existing link"
        return None

    def first_valid(cands, cur, modes):
        rej = []
        for relaxed in modes:
            for q, why in cands:
                prob = edge_problem(q, cur, relaxed)
                if prob is None:
                    return q, why, relaxed, rej
                if not relaxed and len(rej) < 2:
                    rej.append(f"{q['filename']}: {prob}")
        return None, None, None, rej

    def srt_parents(clip, cur):
        """Earlier poles near the drone flight path, ordered by position along the path (last passed first)."""
        path = [_xy(la, lo, lat0) for la, lo in clip["traj"]]
        if len(path) < 2:
            path = path * 2
        out = []
        pc = XY[cur["pole_id"]]
        net = (path[-1][0] - path[0][0], path[-1][1] - path[0][1])     # drone travel direction
        net_len = math.hypot(*net)
        for q in done:
            pq = XY[q["pole_id"]]
            dpath, s, total = project_on_path(pq, path)
            dstart = math.hypot(pq[0] - path[0][0], pq[1] - path[0][1])
            if dstart <= SRT_START_MAX_M or dpath <= TRAJ_PASS_M:
                if net_len >= 10:                                       # no BACKWARD links against the flight direction
                    v = (pc[0] - pq[0], pc[1] - pq[1])
                    ang = math.degrees(math.atan2(abs(net[0] * v[1] - net[1] * v[0]), net[0] * v[0] + net[1] * v[1]))
                    if ang > MAX_BACKTRACK_DEG:
                        continue
                out.append((s, dpath, dstart, q))
        out.sort(key=lambda x: -x[0])
        return [(q, f"flight path: {dpath:.0f} m off path, {dstart:.0f} m from clip start") for s, dpath, dstart, q in out]

    for i in range(1, len(poles)):
        done.append(poles[i - 1])
        cur, prev = poles[i], poles[i - 1]
        cpos = (cur["lat"], cur["lon"])
        placed, notes = False, []

        # 1) SRT trajectory
        clip = match_clip(cur, clips)
        if clip:
            cands = srt_parents(clip, cur)
            if cands:
                q, why, relaxed, rej = first_valid(cands, cur, (False, True))
                if q is not None:
                    d = gd((q["lat"], q["lon"]), cpos)
                    link(q, cur, d, "LOW" if relaxed else "HIGH",
                         f"SRT {clip['name']} ({why})" + (" | long span, missing pole?" if relaxed else ""), "SRT")
                    n_srt += 1; placed = True
                else:
                    notes.append("SRT rejected: " + "; ".join(rej))
                    log.append({"from": clip["name"], "to": cur["filename"], "dist": "", "type": "info",
                                "status": "SRT parent rejected - " + "; ".join(rej)})
            else:
                log.append({"from": clip["name"], "to": cur["filename"], "dist": "", "type": "info",
                            "status": "SRT flight path not near any earlier pole (missing pole?) - SRT not used"})

        # 2) time chain (previous photo)
        if cur.get("timestamp") and prev.get("timestamp"):
            dt = (cur["timestamp"] - prev["timestamp"]).total_seconds()
        elif not cur.get("timestamp") and not prev.get("timestamp"):
            dt = 0                                       # no capture times at all: list order = survey order
        else:
            dt = 1e9
        if not placed and dt <= BRANCH_GAP_S:
            q, _, _, rej = first_valid([(prev, "")], cur, (False,))
            if q is not None:
                dprev = gd((prev["lat"], prev["lon"]), cpos)
                near_d, near_j = min((gd((x["lat"], x["lon"]), cpos), j) for j, x in enumerate(done))
                note = ""
                if near_j != i - 1 and dprev - near_d > NEARER_WARN_M:
                    note = f" | CHECK: {done[near_j]['filename']} is {near_d:.0f} m away (nearer than previous)"
                link(prev, cur, dprev, "LOW" if note else "MEDIUM", f"time-chain, {dt:.0f}s after previous{note}", "time-chain")
                n_chain += 1; placed = True
            else:
                notes.append("previous rejected: " + "; ".join(rej))

        # 3) nearest earlier pole that gives a valid link
        if not placed:
            order = sorted(done, key=lambda q: math.hypot(XY[q["pole_id"]][0] - XY[cur["pole_id"]][0],
                                                          XY[q["pole_id"]][1] - XY[cur["pole_id"]][1]))
            cands = [(q, "") for q in order
                     if math.hypot(XY[q["pole_id"]][0] - XY[cur["pole_id"]][0],
                                   XY[q["pole_id"]][1] - XY[cur["pole_id"]][1]) <= MAX_CONNECT_DIST_M * 1.05]
            q, _, relaxed, _ = first_valid(cands, cur, (False, True) if ALLOW_LONG_GUESS else (False,))
            if q is not None:
                d = gd((q["lat"], q["lon"]), cpos)
                link(q, cur, d, "LOW", f"nearest valid earlier pole (gap {dt:.0f}s)"
                     + (" | long span, missing pole?" if relaxed else "")
                     + (" | " + " | ".join(notes) if notes else ""), "nearest-valid")
                n_ret += 1; placed = True

        if not placed:
            n_new += 1
            how[cur["pole_id"]] = "NEW SEGMENT"
            near_d = min(gd((q["lat"], q["lon"]), cpos) for q in done)
            log.append({"from": cur["filename"], "to": "", "dist": round(near_d, 1), "type": "gap",
                        "status": f"NEW SEGMENT - no valid link to any earlier pole (nearest {near_d:.0f} m)"
                                  + (" | " + " | ".join(notes) if notes else "")})

    by_id = {p["pole_id"]: p for p in poles}
    sid = lambda k: poles[k - 1]["pole_id"]
    for a, b in REMOVE_LINKS:
        if G.has_edge(sid(a), sid(b)): G.remove_edge(sid(a), sid(b))
    for a, b in ADD_LINKS:
        pa, pb = by_id[sid(a)], by_id[sid(b)]
        link(pa, pb, gd((pa["lat"], pa["lon"]), (pb["lat"], pb["lon"])), "MANUAL", "manual link")


    # 5) join separate segments: shortest VALID link between two different segments, end points preferred
    n_bridge = 0
    if STITCH_SEGMENTS and len(poles) > 1:
        done = list(poles)
        par = {n: n for n in G}
        def find(x):
            while par[x] != x:
                par[x] = par[par[x]]; x = par[x]
            return x
        for u, v in G.edges():
            par[find(u)] = find(v)
        order_ix = {p["pole_id"]: k for k, p in enumerate(poles)}
        cands = []
        for i, a in enumerate(poles):
            for b in poles[i + 1:]:
                if find(a["pole_id"]) == find(b["pole_id"]):
                    continue
                d = gd((a["lat"], a["lon"]), (b["lat"], b["lon"]))
                if d <= STITCH_MAX_M:
                    pen = STITCH_JUNCTION_PENALTY_M * ((G.degree(a["pole_id"]) >= 2) + (G.degree(b["pole_id"]) >= 2))
                    cands.append((d + pen, d, a, b))
        cands.sort(key=lambda x: x[0])
        for _, d, a, b in cands:
            if find(a["pole_id"]) == find(b["pole_id"]):
                continue
            if edge_problem(a, b, True, 0) is None and edge_problem(b, a, True, 0) is None:
                link(a, b, d, "LOW", f"BRIDGE between segments ({d:.0f} m) - verify, a pole may be missing", "bridge")
                G[a["pole_id"]][b["pole_id"]]["edge_type"] = "bridge"
                log[-1]["type"] = "bridge"
                par[find(a["pole_id"])] = find(b["pole_id"])
                n_bridge += 1
        left = nx.number_connected_components(G)
        if left > 1:
            log.append({"from": "", "to": "", "dist": "", "type": "info",
                        "status": f"{left} segments remain unjoined: no valid link <= {STITCH_MAX_M:.0f} m (missing poles?)"})
        print(f"[Stitch] {n_bridge} bridge links added -> {left} segment(s) remain")

    # self-check: crossings and loops
    E = list(G.edges()); n_cross = 0
    for x in range(len(E)):
        for y in range(x + 1, len(E)):
            if set(E[x]) & set(E[y]): continue
            if seg_cross(XY[E[x][0]], XY[E[x][1]], XY[E[y][0]], XY[E[y][1]]):
                n_cross += 1
                log.append({"from": E[x][0], "to": E[y][0], "dist": "", "type": "info",
                            "status": f"CHECK: link {E[x][0]}-{E[x][1]} crosses {E[y][0]}-{E[y][1]}"})
    loops = len(nx.cycle_basis(G))

    deg = dict(G.degree())
    print(f"[Build] SRT={n_srt}  time-chain={n_chain}  nearest-valid={n_ret}  new-segments={n_new}")
    print(f"[Graph] Nodes={G.number_of_nodes()}  Edges={G.number_of_edges()}  "
          f"Components={nx.number_connected_components(G)}  Cut-points(deg>2)={sum(1 for d in deg.values() if d > 2)}  "
          f"Isolated={sum(1 for d in deg.values() if d == 0)}")
    print(f"[Check] crossing links={n_cross}  loops={loops}   (both should be 0)")
    return G, log, poles


def save_csv(G, poles, group_name, output_dir):
    deg = dict(G.degree())
    path = os.path.join(output_dir, f"{group_name}_poles_v3.csv")
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Seq", "Pole ID", "Latitude", "Longitude", "Altitude (m)", "Degree", "Type", "Source",
                    "Connected To", "Distance (m)", "Image Filename", "Timestamp"])
        for i, p in enumerate(poles):
            pid, d = p["pole_id"], deg.get(p["pole_id"], 0)
            t = "junction" if d > 2 else ("isolated" if d == 0 else "normal")
            nbs = [(v, G[pid][v]["distance"]) for v in G.neighbors(pid)] or [(None, None)]
            for nb, dist in nbs:
                w.writerow([i + 1, pid, round(p["lat"], 7), round(p["lon"], 7),
                            round(p["alt"], 2) if p.get("alt") is not None else "", d, t,
                            "srt-virtual" if p.get("virtual") else "photo", nb or "",
                            "" if dist is None else dist, p["filename"],
                            p["timestamp"].isoformat() if p.get("timestamp") else ""])
    print(f"  [CSV]     Saved -> {path}")


def main():
    global IMAGE_DIR, SRT_DIR, OUTPUT_DIR
    if len(sys.argv) > 1:                               # python connection.py IMAGE_DIR [SRT_DIR] [OUTPUT_DIR]
        IMAGE_DIR = os.path.abspath(sys.argv[1])
        SRT_DIR = os.path.abspath(sys.argv[2]) if len(sys.argv) > 2 else IMAGE_DIR
        OUTPUT_DIR = os.path.abspath(sys.argv[3]) if len(sys.argv) > 3 else os.path.join(IMAGE_DIR, "OUTPUT")
    print("\n" + "=" * 55 + "\n  POLE NETWORK (timeline + SRT)\n" + "=" * 55)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    poles = load_poles(IMAGE_DIR)
    if len(poles) < 2:
        print("[ERROR] Need at least 2 GPS-tagged images."); return
    poles, merge_log = merge_duplicates(poles)
    clips = load_srt_clips(SRT_DIR)
    group = os.path.basename(os.path.normpath(IMAGE_DIR))

    orphans = find_orphans(poles, clips)
    save_orphans(orphans, poles, OUTPUT_DIR, group)
    if VIRTUAL_POLES_FROM_SRT:
        poles = add_virtual_poles(poles, orphans)

    G, log, poles = build_timeline_graph(poles, clips)
    log = merge_log + log
    save_diagram_topology(G, poles, group, OUTPUT_DIR)   # digitised schematic topology
    save_diagram_3d(G, poles, group, OUTPUT_DIR)         # 3D digital model (PNG)
    save_diagram_3d_html(G, poles, group, OUTPUT_DIR)    # interactive 3D (needs plotly)
    save_diagram_full(G, poles, group, OUTPUT_DIR)       # true-GPS 2D map
    save_csv(G, poles, group, OUTPUT_DIR)
    save_links(G, poles, group, OUTPUT_DIR)              # from lat/lon -> to lat/lon + total distance
    save_geojson(G, poles, group, OUTPUT_DIR)
    save_kml(G, poles, group, OUTPUT_DIR)
    save_log(log, group, OUTPUT_DIR)
    low = [r for r in log if str(r["status"]).startswith("LOW") or r["type"] in ("gap", "removed", "info")]
    print(f"\n[Review] {len(low)} LOW / unlinked rows in the connection log - check against the photos.")
    print(f"[Done] Outputs in: {OUTPUT_DIR}")

if __name__ == "__main__":
    main()