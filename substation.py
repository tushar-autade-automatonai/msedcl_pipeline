#!/usr/bin/env python3
"""
substation.py - ONE pipeline for a whole substation, following the hierarchy

        SUBSTATION  ->  FEEDER  ->  HT poles  ->  LT poles

Every feeder is processed separately with EXCEL + IMAGES + SRT together:
  1. HT network   : HT poles linked (SRT flight path, time chain, nearest valid pole), segments joined.
  2. LT network   : LT poles of that feeder linked the same way (own network, own numbering L1, L2 ...).
  3. HT -> LT tap : every LT segment is attached to the nearest HT pole (<= LT_TAP_MAX_M), flagged LOW.

Input layouts (images / SRT / excel / csv may sit anywhere inside the feeder folder):
  A) one sub-folder per feeder:
        SUBSTATION/Feeder_A/     HT images, SRT, HT excel                    (HT poles)
        SUBSTATION/Feeder_A/LT/  LT images, LT excel / csv                   (LT poles; any folder named LT, LT_poles, "LT images" ...)
  B) one table for the whole substation with a feeder column (feeder / feeder_name / feeder_code ...)
In a table, a 'Pole Category' / 'Voltage Level' column containing "LT" marks the LT rows (all others are HT).
Columns are matched loosely: latitude/longitude (or "DGPS Coordinates" = "lat, lon"), drone_image_reference,
cut_point, altitude.  Rows without an image file are still used.

Output  OUTPUT_DIR/<feeder>/  (topology diagrams + CSVs only):
   HT   : <feeder>_poles_v3.csv, _links.csv, _connection_log_v3.csv, _cutpoint_check.csv, _srt_orphan_clips.csv
   LT   : <feeder>_LT_poles_v3.csv, <feeder>_LT_links.csv, <feeder>_LT_connection_log_v3.csv
   XLSX : <feeder>_topology.xlsx (formatted workbook: Summary, Poles, Links, Cut Point Check, Log) + substation_summary.xlsx
   ALL  : <feeder>_hierarchy_map.png (HT + LT + taps), <feeder>_hierarchy.csv (poles), <feeder>_hierarchy_links.csv (HT/LT/TAP links + totals)
        + OUTPUT_DIR/substation_summary.csv

Run:  python substation.py "/path/to/substation"  [output_dir]
"""
import os, re, sys, csv, math, json
from datetime import datetime
import numpy as np
import pandas as pd
import networkx as nx
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
import connection as C

SKIP_DIRS = {"output", "venv", ".venv", "__pycache__", "segregated", ".git", "node_modules"}
FEEDER_COLS = ("feeder", "feeder_name", "feeder name", "feeder_id", "feeder id", "feeder_no", "feeder no", "feeder_code")
LT_TAP_MAX_M = 150.0        # an LT segment is attached to an HT pole at most this far away
LT_STITCH_MAX_M = 80.0      # LT segments are only bridged to each other over short gaps (each normally taps the HT line)
LT_MERGE_DUP_M = 5.0        # LT poles are closer together: only merge photos of the same pole within this
KEEP_INTERMEDIATE = False       # False: delete working CSVs once they are inside the workbook
SUBAREAS = {"Bachat_Bhawan": ["Nirkanth_nagar"]}   # colony areas fed from another feeder's HT line (own LT network + own DTC)
DTC_LT_MAX_M = 40.0         # every DTC also feeds the nearest LT pole within this
DTC_SNAP_M = 30.0           # a DTC photo is snapped to the nearest HT pole within this
DTC_COLOR, DTC_EDGE, DTC_LINK = "#b388ff", "#ffffff", "#b388ff"
ALIASES = {"lat": ("latitude", "lat"), "lon": ("longitude", "lon", "lng", "long"),
           "ref": ("drone_image_reference", "drone image reference (auto-filled)", "drone image reference",
                   "image_reference", "image"),
           "cut": ("cut_point", "cut point"), "alt": ("altitude",), "tm": ("transformer_mounted", "transformer mounted"),
           "level": ("pole_category", "pole category", "voltage_level", "voltage level")}
_LT_WORD = re.compile(r"(^|[^a-z])lt([^a-z]|$)", re.I)
_HT_WORD = re.compile(r"(^|[^a-z])ht([^a-z]|$)", re.I)


# ── FILE DISCOVERY ───────────────────────────────────────────
def is_lt_dir(name):
    return bool(_LT_WORD.search(name))


def _walk(folder, mode="all"):
    """mode: all | ht (skip LT folders) | lt (only inside LT folders)."""
    for root, dirs, files in os.walk(folder, followlinks=True):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
        if mode == "ht":
            dirs[:] = [d for d in dirs if not is_lt_dir(d)]
        elif mode == "lt" and os.path.abspath(root) == os.path.abspath(folder):
            dirs[:] = [d for d in dirs if is_lt_dir(d)]
            files = []
        for f in sorted(files):
            yield os.path.join(root, f)


def _tables(folder, mode="all"):
    out = []
    for p in _walk(folder, mode):
        b = os.path.basename(p).lower()
        if b.startswith("~$") or "cutpoint_check" in b:
            continue
        if b.endswith(".xlsx") or (b.endswith(".csv") and not re.search(r"_v3|_links|_hierarchy|summary|orphan", b)):
            out.append(p)
    return out


def _read_table(path):
    return pd.read_csv(path, dtype=str) if path.lower().endswith(".csv") else pd.read_excel(path, dtype=str)


def _norm(name):
    """'Copy of DJI_x_V (1).JPG' -> 'dji_x_v'  (same photo, however it was copied/renamed)."""
    n = os.path.splitext(os.path.basename(str(name).strip()))[0]
    n = re.sub(r"^copy of\s+", "", n, flags=re.I)
    n = re.sub(r"\s*\(\d+\)$", "", n)
    return n.lower()


def _image_index(folder):
    idx = {}
    for p in _walk(folder):
        if p.lower().endswith(C.IMAGE_EXTENSIONS):
            idx.setdefault(_norm(p), p)
    return idx


def _ts_from_name(name):
    m = re.search(r"DJI_(\d{14})_", str(name))
    return datetime.strptime(m.group(1), "%Y%m%d%H%M%S") if m else None


def _find(cols, key):
    return next((cols[a] for a in ALIASES[key] if a in cols), None)


# ── DTC (distribution transformer) workbook: one sheet per feeder, first column = front-view photos ──
def _key(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def load_dtc_sheets(root):
    """-> {sheet_name: [front-view image names]} from the first *dtc*.xlsx in root ({} if none)."""
    f = next((os.path.join(root, x) for x in sorted(os.listdir(root))
              if x.lower().endswith(".xlsx") and "dtc" in x.lower() and not x.startswith("~$")), None)
    if not f:
        return {}
    out = {}
    for sh, df in pd.read_excel(f, sheet_name=None, header=None, dtype=str).items():
        out[sh] = [str(v).strip() for v in df.iloc[:, 0].dropna() if str(v).strip().lower().endswith(C.IMAGE_EXTENSIONS)]
    print(f"[DTC] {os.path.basename(f)}: " + ", ".join(f"{k} ({len(v)})" for k, v in out.items()))
    return out


def dtc_images_for(feeder, sheets):
    import difflib
    keys = {_key(k): k for k in sheets}
    m = difflib.get_close_matches(_key(feeder), list(keys), n=1, cutoff=0.8)
    return sheets[keys[m[0]]] if m else []


def locate_dtcs(names, folder, ht):
    """Front-view photo -> GPS (EXIF) -> snapped to nearest HT pole.  -> (dtcs, problems)."""
    idx, dtcs, bad, used = _image_index(folder), [], [], set()
    for n in names:
        path = idx.get(_norm(n))
        lat, lon, _ = C.get_image_gps(path) if path else (None, None, None)
        if lat is None:
            bad.append((n, "image not found in feeder folder" if not path else "no GPS in image")); continue
        d, pole = min((C.gd((lat, lon), (p["lat"], p["lon"])), p) for p in ht)
        if d > DTC_SNAP_M:                      # still a DTC (one per Excel row); flagged for review
            bad.append((n, f"placed, but nearest HT pole is {d:.0f} m away"))
        if pole["pole_id"] in used:
            bad.append((n, "placed, shares an HT pole with another DTC row"))
        used.add(pole["pole_id"])
        dtcs.append({"pole_id": f"DTC_{len(dtcs) + 1}", "lat": lat, "lon": lon, "filename": os.path.basename(path),
                     "ht": pole, "ht_dist": d, "is_dtc": True, "filepath": path})
    print(f"[DTC]   {len(dtcs)}/{len(names)} DTC rows placed (one DTC per Excel row)" + "".join(f"\n        - {n}: {w}" for n, w in bad))
    return dtcs, bad


def load_subarea(root, sub):
    """LT poles + DTC records of a colony fed from another feeder.  -> (lt_poles, [(lat, lon, image)])"""
    sf = os.path.join(root, sub)
    files = [os.path.join(root, x) for x in sorted(os.listdir(root))
             if x.lower().endswith(".xlsx") and _key(sub) in _key(x) and "dtc" not in x.lower() and not x.startswith("~$")]
    files += _tables(sf) if os.path.isdir(sf) else []
    images, lt, dtc = _image_index(sf), [], []
    for f in files:
        try:
            lt += poles_from_table(_read_table(f), images, prefix="N_", default="LT")
        except RuntimeError as e:
            print(f"  (skipping {os.path.basename(f)}: {e})"); continue
        try:
            sheet = pd.read_excel(f, sheet_name="DTC", header=None, dtype=str)
        except ValueError:
            continue
        for _, r in sheet.iterrows():
            cells = [str(v).strip() for v in r.dropna()]
            ll = next((re.match(r"^(\d+\.\d+)\s*,\s*(\d+\.\d+)$", c) for c in cells if re.match(r"^\d+\.\d+\s*,\s*\d+\.\d+$", c)), None)
            if not ll:
                continue
            lat, lon = float(ll.group(1)), float(ll.group(2))
            if any(C.gd((lat, lon), (a, b)) < 5 for a, b, *_ in dtc):          # same DTC photographed twice
                continue
            img = next((c for c in cells if c.lower().endswith(C.IMAGE_EXTENSIONS)), f"{sub} DTC")
            dtc.append((lat, lon, img, images.get(_norm(img))))
    if not lt and os.path.isdir(sf):
        lt = poles_from_photos(sf, "lt", "LT")
    for p in lt:
        p["level"], p["area"] = "LT", sub
    print(f"[Area]  {sub}: {len(lt)} LT poles, {len(dtc)} DTC")
    return lt, dtc


# ── POLES: table rows enriched with images ───────────────────
def poles_from_table(df, images, prefix="", default="HT"):
    cols = {c.strip().lower(): c for c in df.columns}
    c_lat, c_lon, c_ref = _find(cols, "lat"), _find(cols, "lon"), _find(cols, "ref")
    c_cut, c_alt, c_tm = _find(cols, "cut"), _find(cols, "alt"), _find(cols, "tm")
    c_lvl = [cols[a] for a in ALIASES["level"] if a in cols]
    c_dgps = cols.get("dgps coordinates")
    if not ((c_lat and c_lon) or c_dgps):
        raise RuntimeError("table has no latitude/longitude (or 'DGPS Coordinates') column")
    poles, n_img = [], 0
    for i, r in df.iterrows():
        try:
            if c_lat and c_lon:
                lat, lon = float(r[c_lat]), float(r[c_lon])
            else:
                lat, lon = (float(x) for x in str(r[c_dgps]).split(","))
        except (TypeError, ValueError):
            continue
        if math.isnan(lat) or math.isnan(lon):
            continue
        ref = str(r[c_ref]).strip() if c_ref and not pd.isna(r[c_ref]) else f"row{i + 2}"
        path = images.get(_norm(ref))
        ts = _ts_from_name(ref)
        alt = pd.to_numeric(r[c_alt], errors="coerce") if c_alt else float("nan")
        alt = None if pd.isna(alt) else float(alt)
        if path:
            n_img += 1
            ts = ts or C.get_exif_datetime(path)
            if alt is None:
                alt = C.get_image_gps(path)[2]
        cut = r[c_cut] if c_cut else None
        txt = [str(r[c]) for c in c_lvl if not pd.isna(r[c])]
        has_lt, has_ht = any(_LT_WORD.search(t) for t in txt), any(_HT_WORD.search(t) for t in txt)
        level = "LT" if has_lt and not has_ht else "HT" if has_ht else default     # "HT and LT Pole" stays on the HT line
        poles.append({"pole_id": f"{prefix}P{i + 2}", "lat": lat, "lon": lon, "alt": alt, "filename": ref,
                      "filepath": path, "timestamp": ts, "excel_row": i + 2, "level": level,
                      "excel_cut": None if cut is None or pd.isna(cut) else str(cut).strip(),
                      "excel_tm": None if c_tm is None or pd.isna(r[c_tm]) else str(r[c_tm]).strip(),
                      "category": " / ".join(txt)})
    print(f"[Table] {len(poles)} poles ({sum(p['level'] == 'LT' for p in poles)} LT), {n_img} matched to an image file")
    return poles


def poles_from_photos(folder, mode, level):
    prefix = "L_" if level == "LT" else ""
    poles, no_gps, seen = [], 0, set()
    files = [p for p in _walk(folder, mode) if p.lower().endswith(C.IMAGE_EXTENSIONS)]
    for fpath in files:
        fname = os.path.basename(fpath)
        lat, lon, alt = C.get_image_gps(fpath)
        if lat is None:
            no_gps += 1; continue
        pid = prefix + os.path.splitext(fname)[0]
        pid = pid if pid not in seen else f"{pid}_{len(seen)}"
        seen.add(pid)
        poles.append({"pole_id": pid, "lat": lat, "lon": lon, "alt": alt, "filename": fname, "filepath": fpath,
                      "timestamp": C.get_exif_datetime(fpath) or _ts_from_name(fname), "excel_cut": None,
                      "level": level})
    print(f"[Photos/{level}] {len(poles)}/{len(files)} images have GPS ({no_gps} skipped)")
    return poles


def load_feeder_poles(folder):
    """HT + LT poles of one feeder folder.  Every table is used (first sheet), the same photo listed in several
    tables is kept once; a level with no poles in any table falls back to its photos."""
    images = _image_index(folder)
    ht, lt, seen, k = [], [], {}, 0
    for mode in ("ht", "lt"):
        for t in _tables(folder, mode):
            k += 1
            default = "LT" if mode == "lt" or _LT_WORD.search(os.path.basename(t)) else "HT"
            try:
                got = poles_from_table(_read_table(t), images, prefix=f"T{k}_", default=default)
            except RuntimeError as e:
                print(f"  (skipping {os.path.basename(t)}: {e})"); continue
            for p in got:
                if mode == "lt":                           # anything inside an LT folder is LT
                    p["level"] = "LT"
                key = (p["level"], _norm(p["filename"]))
                if p["filename"].startswith("row"):
                    key = None
                if key in seen:                            # duplicate listing of the same pole photo
                    if str(p.get("excel_cut")).lower() == "yes":
                        seen[key]["excel_cut"] = "Yes"
                    continue
                if key:
                    seen[key] = p
                (ht if p["level"] == "HT" else lt).append(p)
    if not ht:
        ht = poles_from_photos(folder, "ht", "HT")
    if not lt:
        lt = poles_from_photos(folder, "lt", "LT")
    print(f"[Tables] {k} table(s) read -> {len(ht)} HT, {len(lt)} LT poles (duplicates across tables removed)")
    return ht, lt


def discover(root):
    """-> list of (feeder_name, folder_for_images_and_srt, loader() -> (ht_poles, lt_poles))."""
    for x in [p for p in os.listdir(root) if p.lower().endswith((".xlsx", ".csv"))]:     # layout B
        try:
            df = _read_table(os.path.join(root, x))
        except Exception:
            continue
        col = next((c for c in df.columns if c.strip().lower() in FEEDER_COLS), None)
        if col and df[col].notna().any():
            print(f"[Layout] one table ({x}) with feeder column '{col}'; shared images / SRT")
            df[col] = df[col].fillna("UNASSIGNED")
            images = _image_index(root)

            def loader(g):
                allp = poles_from_table(g, images)
                return [p for p in allp if p["level"] == "HT"], [p for p in allp if p["level"] == "LT"]
            return [(re.sub(r'[\\/:*?"<>|]+', "_", str(n).strip()), root, (lambda g=g: loader(g)))
                    for n, g in df.groupby(col)]
    print("[Layout] one sub-folder per feeder")
    out = [(d, os.path.join(root, d), (lambda f=os.path.join(root, d): load_feeder_poles(f)))
           for d in sorted(os.listdir(root))
           if os.path.isdir(os.path.join(root, d)) and d.lower() not in SKIP_DIRS and not is_lt_dir(d)
           and d not in {a for v in SUBAREAS.values() for a in v}]
    return out or [(os.path.basename(root), root, lambda: load_feeder_poles(root))]


# ── ONE NETWORK (HT or LT) ───────────────────────────────────
def build_and_save(poles, folder, root_srt, group, out, label, merge_m, stitch_m, save_orphans=True):
    old, C.MERGE_DUP_M = C.MERGE_DUP_M, merge_m
    try:
        poles, merge_log = C.merge_duplicates(poles)
    finally:
        C.MERGE_DUP_M = old
    clips = C.load_srt_clips(folder)
    if not clips and root_srt:
        clips = C.load_srt_clips(root_srt)
    orphans = [c for c in C.find_orphans(poles, clips)
               if min(C.gd(c["end"], (p["lat"], p["lon"])) for p in poles) <= C.MAX_CONNECT_DIST_M]
    if save_orphans:
        C.save_orphans(orphans, poles, out, group)
    old_s, C.STITCH_MAX_M = C.STITCH_MAX_M, stitch_m
    try:
        G, log, poles = C.build_timeline_graph(poles, clips)
    finally:
        C.STITCH_MAX_M = old_s
    log = merge_log + log + break_cycles(G, label)
    for what, call in (("csv", lambda: C.save_csv(G, poles, group, out)),
                       ("links", lambda: C.save_links(G, poles, group, out)),
                       ("log", lambda: C.save_log(log, group, out))):
        try:
            call()
        except Exception as e:
            print(f"  [WARN] {label} {what} failed: {e}")
    return G, poles, orphans


def break_cycles(G, label):
    """A pole network must be radial (no closed circuit): while a loop exists, drop its weakest link
    (a low-confidence one first, else the longest).  -> log rows for the connection log."""
    log = []
    while True:
        try:
            cyc = nx.find_cycle(G)
        except nx.NetworkXNoCycle:
            return log
        u, v = max(((a, b) for a, b, *_ in cyc), key=lambda e: (bool(G.edges[e].get("flagged")), G.edges[e]["distance"]))
        d = G.edges[u, v]
        G.remove_edge(u, v)
        log.append({"from": G.nodes[u].get("filename", u), "to": G.nodes[v].get("filename", v), "dist": d["distance"],
                    "type": "loop-removed", "status": f"REMOVED: {label} link would close a circuit"})


def split_lt_by_dtc(G_lt, taps):
    """Each LT pole is fed by exactly ONE DTC: where two DTCs reach the same LT network it is cut at the
    boundary between their nearest-pole regions (those cut links are returned as open points).
    -> (taps, open_points)"""
    if G_lt is None:
        return taps, []
    seeds, kept = {}, []
    for t in sorted((t for t in taps if t[2].get("is_dtc")), key=lambda t: t[0]):
        if t[1]["pole_id"] in seeds:           # that LT pole is already fed by another DTC
            continue
        seeds[t[1]["pole_id"]] = t[2]["pole_id"]; kept.append(t)
    best = {}
    for sp in seeds:
        for n, dist in nx.single_source_dijkstra_path_length(G_lt, sp, weight="distance").items():
            if n not in best or dist < best[n][0]:
                best[n] = (dist, seeds[sp])
    opened = [(u, v, dict(d)) for u, v, d in G_lt.edges(data=True)
              if u in best and v in best and best[u][1] != best[v][1]]
    G_lt.remove_edges_from([(u, v) for u, v, _ in opened])
    return kept + [t for t in taps if not t[2].get("is_dtc")], opened


def count_loops(G_ht, G_lt, dtcs, taps):
    """Independent closed circuits in HT + DTC + LT + taps together (0 = fully radial)."""
    Gc = nx.Graph()
    for G in (G_ht, G_lt):
        if G is not None:
            Gc.add_edges_from(G.edges())
    Gc.add_edges_from((d["pole_id"], d["ht"]["pole_id"]) for d in dtcs)
    Gc.add_edges_from((a["pole_id"], b["pole_id"]) for _, a, b in taps)
    return Gc.number_of_edges() - Gc.number_of_nodes() + nx.number_connected_components(Gc)


def cutpoint_check(G, poles, name, out, dtcs=()):
    dtc_at = {}
    for i, d in enumerate(dtcs):
        k = d["ht"]["pole_id"]
        dtc_at[k] = (dtc_at[k] + ", " if k in dtc_at else "") + f"D{i + 1}"
    deg, how = dict(G.degree()), G.graph.get("how", {})
    seq = {p["pole_id"]: i + 1 for i, p in enumerate(poles)}
    art, mism = set(nx.articulation_points(G)), 0
    has = any(p.get("excel_cut") is not None for p in poles)
    path = os.path.join(out, f"{name}_cutpoint_check.csv")
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Seq", "Pole", "Excel row", "Latitude", "Longitude", "Image", "Linked to", "Degree", "Type",
                    "DTC here", "Excel transformer_mounted", "Cut point (network)", "Excel cut_point", "Match", "Link source", "Splits network if removed"])
        for p in poles:
            pid, d = p["pole_id"], deg[p["pole_id"]]
            nbs = ", ".join(f"#{seq[n]}" for n in sorted(G.neighbors(pid), key=seq.get))
            typ = "JUNCTION" if d > 2 else "ISOLATED" if d == 0 else "END POINT" if d == 1 else "Through pole"
            match = ""
            if p.get("excel_cut") is not None:
                match = "OK" if (p["excel_cut"].lower() in ("yes", "y", "true", "1")) == (d > 2) else "MISMATCH"
                mism += match == "MISMATCH"
            w.writerow([seq[pid], pid, p.get("excel_row", ""), p["lat"], p["lon"], p["filename"], nbs, d, typ,
                        dtc_at.get(pid, ""), p.get("excel_tm") or "", "Yes" if d > 2 else "No", p.get("excel_cut") or "", match,
                        how.get(pid, "first pole"), "Yes" if pid in art else "No"])
    print(f"  [CutPoint] Saved -> {path}" + (f"  ({mism} mismatches with Excel)" if has else ""))
    return mism if has else "n/a"


# ── HT -> LT TAP + HIERARCHY OUTPUTS ─────────────────────────
def attach_lt(ht, G_lt, lt, dtcs=()):
    """Per LT segment: nearest (LT pole, DTC) pair within LT_TAP_MAX_M, else nearest (LT pole, HT pole).
    -> (taps, unattached); a tap is (distance, LT pole, DTC-or-HT pole)."""
    def nearest(comp, targets):
        best = None
        for a in (p for p in lt if p["pole_id"] in comp):
            for b in targets:
                d = C.gd((a["lat"], a["lon"]), (b["lat"], b["lon"]))
                if best is None or d < best[0]:
                    best = (d, a, b)
        return best
    taps, lost = [], []
    area_of = {p["pole_id"]: p.get("area") for p in lt}
    for comp in nx.connected_components(G_lt):
        mine = [d for d in dtcs if d.get("area") == area_of[next(iter(comp))]]     # a colony only uses its own DTC
        best = nearest(comp, mine) if mine else None          # MANDATORY: an LT section starts at a DTC (any distance)
        if not best:
            best = nearest(comp, ht)
            if best and best[0] > LT_TAP_MAX_M:
                best = None
        if best:
            taps.append(best)
        else:
            lost.append((sorted(comp), best[0] if best else None))
    for dd in dtcs:                                   # a DTC feeds its own LT section, not just one per segment
        if any(b is dd for _, _, b in taps):
            continue
        best = nearest({a["pole_id"] for a in lt if a.get("area") == dd.get("area")}, [dd])
        if best and best[0] <= DTC_LT_MAX_M:
            taps.append(best)
    return taps, lost


def save_hierarchy(substation, feeder, ht, G_ht, lt, G_lt, taps, lost, out, dtcs=()):
    hs = ht_names(ht)
    ds = {d["pole_id"]: f"D{i + 1}" for i, d in enumerate(dtcs)}
    nm = {**hs, **ds}
    ls = {p["pole_id"]: f"L{i + 1}" for i, p in enumerate(lt)}
    tap_of = {a["pole_id"]: (b, d) for d, a, b in taps}
    typ_of = lambda d: "JUNCTION" if d > 2 else "ISOLATED" if d == 0 else "END POINT" if d == 1 else "Through pole"
    pp = os.path.join(out, f"{feeder}_hierarchy.csv")
    with open(pp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Substation", "Feeder", "Level", "Pole", "Latitude", "Longitude", "Degree", "Type",
                    "Connected To", "Parent (DTC / HT pole)", "Tap distance (m)", "Image"])
        for lvl, poles, G, sq in (("HT", ht, G_ht, hs), ("LT", lt, G_lt, ls)):
            if G is None:
                continue
            for p in poles:
                pid, d = p["pole_id"], G.degree(p["pole_id"])
                nbs = ", ".join(sq[n] for n in sorted(G.neighbors(pid), key=lambda x: _n(sq[x])))
                tb = tap_of.get(pid)
                if tb:
                    nbs = (nbs + ", " if nbs else "") + nm[tb[0]["pole_id"]] + (" (DTC tap)" if tb[0].get("is_dtc") else " (HT tap)")
                w.writerow([substation, feeder, lvl, sq[pid], f"{p['lat']:.7f}", f"{p['lon']:.7f}", d, typ_of(d), nbs,
                            nm[tb[0]["pole_id"]] if tb else "", round(tb[1], 1) if tb else "", p["filename"]])
        for d in dtcs:
            lts = [ls[a["pole_id"]] for _, a, b in taps if b is d]
            w.writerow([substation, feeder, "DTC", ds[d["pole_id"]], f"{d['lat']:.7f}", f"{d['lon']:.7f}", "", "DTC",
                        ", ".join([hs[d["ht"]["pole_id"]] + " (HT)"] + lts), hs[d["ht"]["pole_id"]],
                        round(d["ht_dist"], 1), d["filename"]])
    lp = os.path.join(out, f"{feeder}_hierarchy_links.csv")
    tot = {"HT": 0.0, "LT": 0.0, "TAP": 0.0, "DTC": 0.0}
    with open(lp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Level", "From Pole", "From Latitude", "From Longitude", "To Pole", "To Latitude", "To Longitude",
                    "Distance (m)", "Confidence", "Excel check"])
        pmap = {p["pole_id"]: p for p in ht + lt}

        def xl(u, v):
            cuts = [str(pmap[n].get("excel_cut")).lower() for n in (u, v) if pmap.get(n) and pmap[n].get("excel_cut") is not None]
            return "no Excel" if not cuts else "cut_point=Yes at an end" if "yes" in cuts else "no cut_point at ends"
        for lvl, G, sq in (("HT", G_ht, hs), ("LT", G_lt, ls)):
            if G is None:
                continue
            for u, v, d in sorted(G.edges(data=True), key=lambda e: min(_n(sq[e[0]]), _n(sq[e[1]]))):
                if _n(sq[u]) > _n(sq[v]):
                    u, v = v, u
                tot[lvl] += d["distance"]
                w.writerow([lvl, sq[u], f"{G.nodes[u]['lat']:.7f}", f"{G.nodes[u]['lon']:.7f}", sq[v],
                            f"{G.nodes[v]['lat']:.7f}", f"{G.nodes[v]['lon']:.7f}", d["distance"],
                            "LOW - verify" if d.get("flagged") else "OK", xl(u, v) if d.get("flagged") else ""])
        for dd in dtcs:
            tot["DTC"] += dd["ht_dist"]
            h = dd["ht"]
            w.writerow(["DTC (HT->DTC)", hs[h["pole_id"]], f"{h['lat']:.7f}", f"{h['lon']:.7f}", ds[dd["pole_id"]],
                        f"{dd['lat']:.7f}", f"{dd['lon']:.7f}", round(dd["ht_dist"], 1), "OK"])
        for d, a, b in sorted(taps, key=lambda t: _n(nm[t[2]["pole_id"]])):
            tot["TAP"] += d
            w.writerow(["TAP (DTC->LT)" if b.get("is_dtc") else "TAP (HT->LT)", nm[b["pole_id"]], f"{b['lat']:.7f}", f"{b['lon']:.7f}", ls[a["pole_id"]],
                        f"{a['lat']:.7f}", f"{a['lon']:.7f}", round(d, 1), "LOW - verify"])
        w.writerow([])
        for label, key in (("TOTAL HT DISTANCE", "HT"), ("TOTAL HT->DTC DISTANCE", "DTC"), ("TOTAL LT DISTANCE", "LT"),
                           ("TOTAL DTC/HT->LT TAP DISTANCE", "TAP")):
            w.writerow([label, "", "", "", "", "", "", round(tot[key], 1), f"{tot[key] / 1000:.3f} km"])
        w.writerow(["TOTAL FEEDER DISTANCE (HT+DTC+LT+TAP)", "", "", "", "", "", "", round(sum(tot.values()), 1),
                    f"{sum(tot.values()) / 1000:.3f} km"])
        for comp, dist in lost:
            w.writerow([f"UNATTACHED LT segment ({len(comp)} poles)", ", ".join(ls[i] for i in comp[:8]), "", "", "", "",
                        "", "" if dist is None else round(dist, 1), f"no DTC/HT pole within {LT_TAP_MAX_M:.0f} m"])
    print(f"  [Hierarchy] Saved -> {pp}\n  [Hierarchy] Saved -> {lp}")
    return tot


DUMMY_COLOR = "#ffe600"


def ht_names(ht):
    """H1..Hn for real poles, HD1.. for dummy poles (appended last, so real numbering never shifts)."""
    names, h, d = {}, 0, 0
    for p in ht:
        if p.get("dummy"):
            d += 1; names[p["pole_id"]] = f"HD{d}"
        else:
            h += 1; names[p["pole_id"]] = f"H{h}"
    return names


def _n(name):
    return int(re.sub(r"\D", "", name))


def add_dummy_poles(G_ht, ht, dtcs):
    """HT -> DTC -> LT is the hierarchy: two DTC poles must not be linked directly.  A dummy HT pole is inserted
    at the middle of every HT link whose two poles both carry a DTC."""
    carriers = {d["ht"]["pole_id"] for d in dtcs}
    pm = {p["pole_id"]: p for p in ht}
    added = []
    for u, v, data in [(u, v, dict(d)) for u, v, d in G_ht.edges(data=True) if u in carriers and v in carriers]:
        a, b = pm[u], pm[v]
        pid = f"DUMMY_{len(added) + 1}"
        lat, lon = (a["lat"] + b["lat"]) / 2, (a["lon"] + b["lon"]) / 2
        G_ht.remove_edge(u, v)
        G_ht.add_node(pid, lat=lat, lon=lon, filename="(dummy HT pole)")
        half = round(data["distance"] / 2, 1)
        G_ht.add_edge(u, pid, **{**data, "distance": half}); G_ht.add_edge(pid, v, **{**data, "distance": half})
        added.append({"pole_id": pid, "lat": lat, "lon": lon, "alt": None, "filename": "(dummy HT pole)", "filepath": None,
                      "timestamp": None, "excel_cut": None, "level": "HT", "dummy": True, "between": (u, v)})
    ht.extend(added)
    print(f"[Dummy] {len(added)} dummy HT pole(s) inserted between directly linked DTC poles")
    return len(added)


MAP_FILES = {"all": "hierarchy_map", "ht": "HT_topology", "lt": "LT_topology", "dtc": "DTC_topology"}


def save_hierarchy_map(substation, feeder, ht, G_ht, lt, G_lt, taps, lost, out, dtcs=(), mode="all"):
    """mode: all (HT+DTC+LT) | ht (HT poles only) | lt (LT poles only) | dtc (DTCs with their HT pole and the LT poles they feed)."""
    far = {i for comp, _ in lost for i in comp}                  # unattached LT segments would stretch the map
    lt_all, lt = lt, [p for p in lt if p["pole_id"] not in far]
    show_ht, show_lt, show_dtc = mode in ("all", "ht"), mode in ("all", "lt"), True      # DTC symbol on every diagram
    parents = {d["ht"]["pole_id"] for d in dtcs}
    fed = {a["pole_id"] for _, a, b in taps if b.get("is_dtc")}
    ht_shown = ht if show_ht else [p for p in ht if p["pole_id"] in parents] if mode == "dtc" else []
    lt_shown = lt if show_lt else [p for p in lt if p["pole_id"] in fed] if mode == "dtc" else []
    dtc_shown = list(dtcs) if show_dtc else []
    shown = ht_shown + lt_shown + dtc_shown
    if not shown:
        return
    allp = ht + lt + list(dtcs)
    lat0 = float(np.mean([p["lat"] for p in allp]))
    pos = {p["pole_id"]: (p["lon"] * 111320.0 * math.cos(math.radians(lat0)), p["lat"] * 110540.0) for p in allp}
    xs, ys = [pos[p["pole_id"]][0] for p in shown], [pos[p["pole_id"]][1] for p in shown]
    w, h = max(max(xs) - min(xs), 1), max(max(ys) - min(ys), 1)
    side = 26
    fig, ax = plt.subplots(figsize=(side, max(8, min(40, side * h / w))) if w >= h
                           else (max(8, min(40, side * w / h)), side), facecolor=C.PANEL)
    ax.set_facecolor(C.BG); ax.set_aspect("equal"); ax.grid(True, color=C.GRID, lw=0.4, alpha=0.5)
    ax.tick_params(colors="#9fb3d9", labelsize=8)
    for sp in ax.spines.values():
        sp.set_color(C.CYAN)
    for G, col, lw, low, on in ((G_ht, "#4de1ff", 2.2, "#ff5c5c", show_ht), (G_lt, "#5be37d", 1.6, "#ffb000", show_lt)):
        for u, v, d in (G.edges(data=True) if G is not None and on else []):
            if u in far:
                continue
            ax.plot([pos[u][0], pos[v][0]], [pos[u][1], pos[v][1]], color=low if d.get("flagged") else col,
                    lw=lw + (0.6 if d.get("flagged") else 0), ls=":" if d.get("flagged") else "-", zorder=2)
    if mode == "dtc" and G_ht is not None:                       # faint HT line for orientation only
        for u, v in G_ht.edges():
            ax.plot([pos[u][0], pos[v][0]], [pos[u][1], pos[v][1]], color="#5c6b8f", lw=1.2, alpha=0.6, zorder=1)
    for dd in (dtc_shown if mode != "lt" else []):
        hp = dd["ht"]["pole_id"]
        ax.plot([pos[hp][0], pos[dd["pole_id"]][0]], [pos[hp][1], pos[dd["pole_id"]][1]], color=DTC_LINK, lw=2.2, ls=":", zorder=3)
    for d, a, b in (taps if mode != "ht" else []):
        if mode in ("dtc", "lt") and not b.get("is_dtc"):
            continue
        ax.plot([pos[a["pole_id"]][0], pos[b["pole_id"]][0]], [pos[a["pole_id"]][1], pos[b["pole_id"]][1]],
                color="white" if b.get("is_dtc") else "#ff4fd8", lw=1.8, ls="--" if b.get("is_dtc") else ":", zorder=3)
    hn = ht_names(ht)
    for p in ht_shown:
        if p.get("dummy"):
            ax.scatter(*pos[p["pole_id"]], s=170, marker="D", c=DUMMY_COLOR, edgecolors="#7a6a00", linewidths=1.5, zorder=5)
            ax.annotate(hn[p["pole_id"]], pos[p["pole_id"]], xytext=(5, 5), textcoords="offset points", color=DUMMY_COLOR,
                        fontsize=8, fontweight="bold", zorder=6)
            continue
        j = G_ht.degree(p["pole_id"]) > 2
        ax.scatter(*pos[p["pole_id"]], s=150 if j else 90, c=C.ORANGE, edgecolors=C.GOLD if j else "#ffb394",
                   linewidths=2.5 if j else 1, zorder=5)
        ax.annotate(hn[p["pole_id"]], pos[p["pole_id"]], xytext=(5, 5), textcoords="offset points", color="white",
                    fontsize=7 if mode != "dtc" else 9, fontweight="bold", zorder=6)
    if show_ht and "incom" not in feeder.lower():                # rule: every HT line must END at a DTC
        for p in ht:
            if G_ht.degree(p["pole_id"]) == 1 and p["pole_id"] not in parents and p is not ht[0]:
                ax.scatter(*pos[p["pole_id"]], s=420, facecolors="none", edgecolors="#ff2d55", linewidths=2.5, zorder=4)
    for p in lt_shown:
        root = p["pole_id"] in fed
        ax.scatter(*pos[p["pole_id"]], s=(90 if root else 45) if mode != "dtc" else 80, c="#5be37d",
                   edgecolors=DTC_COLOR if root else "#1d6b32", linewidths=2.5 if root else 1, zorder=5)
        ax.annotate(f"L{lt_all.index(p) + 1}", pos[p["pole_id"]], xytext=(4, -9), textcoords="offset points", color="#c8ffd6",
                    fontsize=6 if mode != "dtc" else 9, zorder=6)
    for i, d in enumerate(dtcs):
        if not show_dtc:
            break
        ax.scatter(*pos[d["pole_id"]], s=260, marker="s", c=DTC_COLOR, edgecolors=DTC_EDGE, linewidths=2, zorder=7)
        ax.annotate(f"D{i + 1}", pos[d["pole_id"]], xytext=(8, 8), textcoords="offset points", color=DTC_COLOR,
                    fontsize=9 if mode == "all" else 12, fontweight="bold", zorder=8)
    title = {"all": f"HT poles {len(ht)}   DTCs {len(dtcs)}   LT poles {len(lt)}   LT taps {len(taps)}",
             "ht": f"HT network   |   HT poles {len(ht)}   DTCs {len(dtcs)}", "lt": f"LT network   |   LT poles {len(lt)}   DTCs {len(dtcs)}",
             "dtc": f"DTC network   |   DTCs {len(dtcs)}   (HT pole -> DTC -> LT poles fed)"}[mode]
    ax.set_title(f"{substation}  >  {feeder}   |   {title}" + (f"   ({len(far)} unattached LT poles not shown)" if far and mode in ("all", "lt") else ""),
                 color="white", fontsize=16, fontweight="bold")
    H = lambda **k: Line2D([], [], **k)
    items = [("all ht dtc", H(marker="o", color="none", markerfacecolor=C.ORANGE, markersize=10, label="HT pole (H#)")),
             ("all ht", H(marker="D", color="none", markerfacecolor=DUMMY_COLOR, markeredgecolor="#7a6a00", markersize=10, label="Dummy HT pole (HD#) between two DTCs")),
             ("all ht lt dtc", H(marker="s", color="none", markerfacecolor=DTC_COLOR, markeredgecolor=DTC_EDGE, markersize=12, label="DTC transformer (D#)")),
             ("all lt dtc", H(marker="o", color="none", markerfacecolor="#5be37d", markersize=8, label="LT pole (L#)")),
             ("all lt", H(marker="o", color="none", markerfacecolor="#5be37d", markeredgecolor=DTC_COLOR, markeredgewidth=2.5, markersize=10, label="LT start (fed by a DTC)")),
             ("all ht", H(marker="o", color="none", markerfacecolor="none", markeredgecolor="#ff2d55", markeredgewidth=2.5, markersize=14, label="HT end WITHOUT a DTC (rule)")),
             ("all ht", H(color="#4de1ff", lw=2, label="HT link")), ("all lt", H(color="#5be37d", lw=2, label="LT link")),
             ("dtc", H(color="#5c6b8f", lw=2, label="HT line (context)")),
             ("all ht dtc", H(color=DTC_LINK, lw=2, ls=":", label="HT -> DTC")), ("all lt dtc", H(color="white", lw=2, ls="--", label="DTC -> LT")),
             ("all", H(color="#ff4fd8", lw=2, ls=":", label="HT -> LT tap (no DTC)")),
             ("all ht", H(color="#ff5c5c", lw=2.5, ls=":", label="HT link to verify (SRT check)")),
             ("all lt", H(color="#ffb000", lw=2.5, ls=":", label="LT link to verify (SRT check)"))]
    ax.legend(handles=[h for m, h in items if mode in m.split()], loc="upper right", facecolor=C.PANEL, edgecolor=C.CYAN,
              labelcolor="white", fontsize=10)
    fig.tight_layout()
    path = os.path.join(out, f"{feeder}_{MAP_FILES[mode]}.png")
    plt.savefig(path, dpi=150, facecolor=C.PANEL); plt.close()
    print(f"  [Diagram] Saved -> {path}")


# ── DTC-WISE: one diagram per DTC (its HT pole, itself, and the LT section it feeds) ──
def save_dtc_wise(substation, feeder, ht, G_ht, lt, G_lt, taps, dtcs, out):
    if not dtcs:
        return 0
    folder = os.path.join(out, "DTC_wise")
    os.makedirs(folder, exist_ok=True)
    hn, ln = ht_names(ht), {p["pole_id"]: f"L{i + 1}" for i, p in enumerate(lt)}
    pm = {p["pole_id"]: p for p in ht + lt}
    allp = ht + lt + list(dtcs)
    lat0 = float(np.mean([p["lat"] for p in allp]))
    proj = lambda p: (p["lon"] * 111320.0 * math.cos(math.radians(lat0)), p["lat"] * 110540.0)
    for i, d in enumerate(dtcs):
        tapped = [a for _, a, b in taps if b is d]
        sec = set()
        for a in tapped:
            sec |= nx.node_connected_component(G_lt, a["pole_id"])
        hp = d["ht"]["pole_id"]
        near = {hp} | set(nx.single_source_shortest_path_length(G_ht, hp, cutoff=2))     # HT line around the DTC pole
        pos = {n: proj(pm[n]) for n in near | sec}
        pos["DTC"] = proj(d)
        xs, ys = [v[0] for v in pos.values()], [v[1] for v in pos.values()]
        w, h = max(max(xs) - min(xs), 30), max(max(ys) - min(ys), 30)
        fig, ax = plt.subplots(figsize=(11, max(6, min(13, 11 * h / w))) if w >= h else (max(7, min(13, 11 * w / h)), 11), facecolor=C.PANEL)
        ax.set_facecolor(C.BG); ax.set_aspect("equal"); ax.grid(True, color=C.GRID, lw=0.4, alpha=0.5)
        ax.tick_params(colors="#9fb3d9", labelsize=7)
        for sp in ax.spines.values():
            sp.set_color(C.CYAN)
        for u, v, e in G_ht.subgraph(near).edges(data=True):
            ax.plot([pos[u][0], pos[v][0]], [pos[u][1], pos[v][1]], color="#ff5c5c" if e.get("flagged") else "#4de1ff",
                    lw=2.2, ls=":" if e.get("flagged") else "-", zorder=2)
        lt_len = 0.0
        for u, v, e in G_lt.subgraph(sec).edges(data=True):
            lt_len += e["distance"]
            ax.plot([pos[u][0], pos[v][0]], [pos[u][1], pos[v][1]], color="#ffb000" if e.get("flagged") else "#5be37d",
                    lw=1.8, ls=":" if e.get("flagged") else "-", zorder=2)
        ax.plot([pos[hp][0], pos["DTC"][0]], [pos[hp][1], pos["DTC"][1]], color=DTC_LINK, lw=2.2, ls=":", zorder=3)
        for a in tapped:
            ax.plot([pos["DTC"][0], pos[a["pole_id"]][0]], [pos["DTC"][1], pos[a["pole_id"]][1]], color="white", lw=2, ls="--", zorder=3)
        for n in near:
            p = pm[n]
            if p.get("dummy"):
                ax.scatter(*pos[n], s=170, marker="D", c=DUMMY_COLOR, edgecolors="#7a6a00", linewidths=1.5, zorder=5)
            else:
                ax.scatter(*pos[n], s=130 if n == hp else 70, c=C.ORANGE, edgecolors=C.GOLD if n == hp else "#ffb394",
                           linewidths=2.5 if n == hp else 1, zorder=5)
            ax.annotate(hn[n], pos[n], xytext=(6, 6), textcoords="offset points", color="white", fontsize=9, fontweight="bold", zorder=6)
        roots = {a["pole_id"] for a in tapped}
        for n in sec:
            ax.scatter(*pos[n], s=110 if n in roots else 55, c="#5be37d", edgecolors=DTC_COLOR if n in roots else "#1d6b32",
                       linewidths=2.5 if n in roots else 1, zorder=5)
            ax.annotate(ln[n], pos[n], xytext=(4, -10), textcoords="offset points", color="#c8ffd6", fontsize=8, zorder=6)
        ax.scatter(*pos["DTC"], s=420, marker="s", c=DTC_COLOR, edgecolors=DTC_EDGE, linewidths=2.2, zorder=7)
        ax.annotate(f"D{i + 1}", pos["DTC"], xytext=(10, 10), textcoords="offset points", color=DTC_COLOR, fontsize=13,
                    fontweight="bold", zorder=8)
        ax.set_title(f"{substation} > {feeder}   |   DTC D{i + 1}   fed from HT pole {hn[hp]}   |   LT poles {len(sec)}   "
                     f"LT length {lt_len:.0f} m" + ("" if sec else "   (no LT section found)"),
                     color="white", fontsize=12, fontweight="bold")
        H = lambda **k: Line2D([], [], **k)
        ax.legend(handles=[H(marker="s", color="none", markerfacecolor=DTC_COLOR, markeredgecolor=DTC_EDGE, markersize=11, label=f"DTC D{i + 1}"),
                           H(marker="o", color="none", markerfacecolor=C.ORANGE, markersize=9, label="HT pole (nearby line, 2 poles each way)"),
                           H(marker="D", color="none", markerfacecolor=DUMMY_COLOR, markeredgecolor="#7a6a00", markersize=8, label="Dummy HT pole"),
                           H(marker="o", color="none", markerfacecolor="#5be37d", markeredgecolor=DTC_COLOR, markeredgewidth=2, markersize=9, label="LT pole (ring = LT start)"),
                           H(color="#4de1ff", lw=2, label="HT link"), H(color="#5be37d", lw=2, label="LT link"),
                           H(color=DTC_LINK, lw=2, ls=":", label="HT -> DTC"), H(color="white", lw=2, ls="--", label="DTC -> LT"),
                           H(color="#ffb000", lw=2, ls=":", label="LT link to verify")],
                  loc="upper right", facecolor=C.PANEL, edgecolor=C.CYAN, labelcolor="white", fontsize=8)
        fig.tight_layout()
        plt.savefig(os.path.join(folder, f"{feeder}_D{i + 1}.png"), dpi=110, facecolor=C.PANEL); plt.close(fig)
    print(f"  [DTC-wise] {len(dtcs)} diagram(s) -> {folder}")
    return len(dtcs)


VIEWER_HTML = r'''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#0f1a33;--panel:#151f3a;--line:#3a4a6e;--cyan:#00b8e6;--text:#e8eefc;--mut:#9fb3d9}
*{box-sizing:border-box}html,body{height:100%;margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,Segoe UI,Roboto,sans-serif}
#app{display:grid;grid-template-columns:1fr 400px;height:100%}
#mapwrap{position:relative;min-width:0}
#map{width:100%;height:100%;display:block;cursor:grab;background:var(--bg);touch-action:none}
#map.drag{cursor:grabbing}
#bar{position:absolute;left:12px;top:12px;right:12px;display:flex;gap:12px;flex-wrap:wrap;align-items:center;pointer-events:none}
#bar>*{pointer-events:auto;background:rgba(21,31,58,.92);border:1px solid var(--line);border-radius:8px;padding:6px 10px}
#bar h1{font-size:14px;margin:0;font-weight:650}
#bar label{margin-right:10px;cursor:pointer;white-space:nowrap}
#q{background:#0f1a33;color:var(--text);border:1px solid var(--line);border-radius:6px;padding:5px 8px;width:130px}
#legend{position:absolute;left:12px;bottom:12px;background:rgba(21,31,58,.92);border:1px solid var(--line);border-radius:8px;padding:8px 12px;font-size:12px;color:var(--mut)}
#legend i{display:inline-block;width:11px;height:11px;margin-right:6px;vertical-align:-1px}
#side{background:var(--panel);border-left:1px solid var(--cyan);overflow:auto;padding:16px}
#side h2{margin:0 0 2px;font-size:20px}
.badge{display:inline-block;font-size:12px;padding:1px 8px;border-radius:99px;border:1px solid var(--line);color:var(--mut);margin-bottom:10px}
table{width:100%;border-collapse:collapse;margin:8px 0 14px;font-size:13px}
td{padding:3px 0;vertical-align:top;border-bottom:1px solid #243258}td:first-child{color:var(--mut);width:42%;padding-right:8px}
.bad{color:#ff8a8a}.good{color:#7ff0a0}
.imgs{display:grid;gap:10px}
.imgs figure{margin:0;background:#0f1a33;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.imgs img{width:100%;display:block;cursor:zoom-in;min-height:60px}
.imgs figcaption{padding:5px 9px;font-size:12px;color:var(--mut);display:flex;justify-content:space-between;gap:8px;word-break:break-all}
.imgs a{color:var(--cyan);white-space:nowrap}
.none{padding:12px;border:1px dashed var(--line);border-radius:8px;color:var(--mut)}
#hint{color:var(--mut)}
#lb{position:fixed;inset:0;background:rgba(5,10,25,.94);display:none;align-items:center;justify-content:center;flex-direction:column;z-index:9;cursor:zoom-out}
#lb img{max-width:96vw;max-height:88vh;border-radius:6px}#lb div{margin-top:8px;color:var(--mut)}
@media(max-width:820px){#app{grid-template-columns:1fr;grid-template-rows:55% 45%}#side{border-left:0;border-top:1px solid var(--cyan)}}
</style></head><body>
<div id="app">
 <div id="mapwrap">
  <svg id="map" xmlns="http://www.w3.org/2000/svg"><g id="gE"></g><g id="gN"></g></svg>
  <div id="bar"><h1>__TITLE__</h1>
   <span><label><input type="checkbox" id="tHT" checked> HT</label><label><input type="checkbox" id="tLT" checked> LT</label><label><input type="checkbox" id="tDTC" checked> DTC</label><label><input type="checkbox" id="tLab" checked> Labels</label></span>
   <input id="q" placeholder="Find pole e.g. H12, L40, D5" list="ids" autocomplete="off"><datalist id="ids"></datalist></div>
  <div id="legend"><span><i style="background:#ff6b35;border-radius:50%"></i>HT pole</span> &nbsp;<span><i style="background:#5be37d;border-radius:50%"></i>LT pole</span> &nbsp;<span><i style="background:#b388ff"></i>DTC</span> &nbsp;<span><i style="background:#ffe600;transform:rotate(45deg)"></i>Dummy HT pole</span><br>Click a pole or DTC to see its photo. Scroll = zoom, drag = pan, double-click = reset.</div>
 </div>
 <aside id="side"><p id="hint">Click any HT pole, LT pole or DTC on the diagram to see its details and photo(s).</p></aside>
</div>
<div id="lb"><img id="lbi"><div id="lbc"></div></div>
<script>
const D=__DATA__;
const svg=document.getElementById('map'),gE=document.getElementById('gE'),gN=document.getElementById('gN'),side=document.getElementById('side');
const NS='http://www.w3.org/2000/svg',COL={HT:'#ff6b35',LT:'#5be37d',DTC:'#b388ff',DUMMY:'#ffe600'};
const EC={HT:['#4de1ff',2.2],LT:['#5be37d',1.6],H2D:['#b388ff',2],D2L:['#ffffff',1.6],H2L:['#ff4fd8',1.6]};
const LOW={HT:'#ff5c5c',LT:'#ffb000'};
const el=(t,a,p)=>{const e=document.createElementNS(NS,t);for(const k in a)e.setAttribute(k,a[k]);if(p)p.appendChild(e);return e};
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const byId={};D.nodes.forEach(n=>byId[n.id]=n);
let sel=null,full=null,vb={x:0,y:0,w:100,h:100};
// edges
D.edges.forEach(e=>{const a=byId[e[0]],b=byId[e[1]];if(!a||!b)return;
 const flag=e[3],c=EC[e[2]],layer=(e[2]==='HT'?'HT':e[2]==='LT'?'LT':'DTC');
 e.el=el('line',{x1:a.x,y1:a.y,x2:b.x,y2:b.y,stroke:flag?LOW[e[2]]||c[0]:c[0],'stroke-width':c[1]+(flag?.6:0),'stroke-linecap':'round',
  'stroke-dasharray':e[2]==='D2L'?'7 5':(flag||e[2]==='H2D'||e[2]==='H2L')?'2 4':'none','vector-effect':'non-scaling-stroke'},gE);e.el.dataset.layer=layer;});
// nodes
const order={LT:0,HT:1,DUMMY:1,DTC:2};
D.nodes.slice().sort((a,b)=>order[a.kind]-order[b.kind]).forEach(n=>{
 const layer=n.kind==='LT'?'LT':n.kind==='DTC'?'DTC':'HT';
 const g=el('g',{'data-id':n.id,style:'cursor:pointer'},gN);g.dataset.layer=layer;
 let s;
 if(n.kind==='DTC'){s=el('rect',{fill:COL.DTC,stroke:'#fff','stroke-width':2},g)}
 else if(n.kind==='DUMMY'){s=el('rect',{fill:COL.DUMMY,stroke:'#7a6a00','stroke-width':1.5},g)}
 else{s=el('circle',{fill:COL[n.kind],stroke:n.root?'#b388ff':n.junc?'#ffd23f':'#101828','stroke-width':n.root||n.junc?2.5:1},g)}
 s.setAttribute('vector-effect','non-scaling-stroke');
 const t=el('text',{fill:n.kind==='LT'?'#c8ffd6':n.kind==='DTC'?'#b388ff':'#fff','font-weight':n.kind==='LT'?400:700},g);t.textContent=n.id;t.style.pointerEvents='none';
 el('title',{},g).textContent=n.id+'  ('+n.title+')';
 n.g=g;n.s=s;n.t=t;
 const dl=document.createElement('option');dl.value=n.id;document.getElementById('ids').appendChild(dl);
});
function resize(){ // keep marker size constant on screen
 const W=svg.clientWidth||800,k=vb.w/W,lab=document.getElementById('tLab').checked&&k<0.9;
 D.nodes.forEach(n=>{const base=n.kind==='DTC'?9:n.kind==='DUMMY'?7:n.kind==='LT'?3.6:5,r=(n.id===sel?base+3:base)*k;
  if(n.kind==='DTC'||n.kind==='DUMMY'){n.s.setAttribute('x',n.x-r);n.s.setAttribute('y',n.y-r);n.s.setAttribute('width',2*r);n.s.setAttribute('height',2*r);
   if(n.kind==='DUMMY')n.s.setAttribute('transform','rotate(45 '+n.x+' '+n.y+')')}
  else{n.s.setAttribute('cx',n.x);n.s.setAttribute('cy',n.y);n.s.setAttribute('r',r)}
  n.s.setAttribute('stroke',n.id===sel?'#fff':n.kind==='DTC'?'#fff':n.kind==='DUMMY'?'#7a6a00':n.root?'#b388ff':n.junc?'#ffd23f':'#101828');
  n.t.setAttribute('x',n.x+r+2*k);n.t.setAttribute('y',n.y-r);n.t.setAttribute('font-size',(n.kind==='LT'?10:11)*k);
  n.t.style.display=(lab&&(n.kind!=='LT'||k<0.45)||n.id===sel)?'':'none';});
}
function setVB(){svg.setAttribute('viewBox',vb.x+' '+vb.y+' '+vb.w+' '+vb.h);resize()}
function fit(){const xs=D.nodes.map(n=>n.x),ys=D.nodes.map(n=>n.y),x0=Math.min(...xs),x1=Math.max(...xs),y0=Math.min(...ys),y1=Math.max(...ys);
 const W=svg.clientWidth||800,H=svg.clientHeight||600,pad=40,w=x1-x0+2*pad,h=y1-y0+2*pad,sc=Math.max(w/W,h/H);
 vb={w:sc*W,h:sc*H,x:(x0+x1)/2-sc*W/2,y:(y0+y1)/2-sc*H/2};full={...vb};setVB()}
// pan / zoom / click
let drag=null,moved=0;
svg.addEventListener('pointerdown',e=>{drag={x:e.clientX,y:e.clientY,vx:vb.x,vy:vb.y};moved=0;svg.setPointerCapture(e.pointerId)});
svg.addEventListener('pointermove',e=>{if(!drag)return;const k=vb.w/svg.clientWidth,dx=e.clientX-drag.x,dy=e.clientY-drag.y;moved=Math.max(moved,Math.hypot(dx,dy));
 if(moved>4){svg.classList.add('drag');vb.x=drag.vx-dx*k;vb.y=drag.vy-dy*k;setVB()}});
svg.addEventListener('pointerup',e=>{svg.classList.remove('drag');if(drag&&moved<=4){const g=document.elementFromPoint(e.clientX,e.clientY);const n=g&&g.closest&&g.closest('[data-id]');if(n)select(n.dataset.id)}drag=null});
svg.addEventListener('wheel',e=>{e.preventDefault();const r=svg.getBoundingClientRect(),k=vb.w/r.width,mx=vb.x+(e.clientX-r.left)*k,my=vb.y+(e.clientY-r.top)*k,f=e.deltaY<0?0.8:1.25;
 vb.w*=f;vb.h*=f;vb.x=mx-(e.clientX-r.left)*vb.w/r.width;vb.y=my-(e.clientY-r.top)*vb.h/r.height;setVB()},{passive:false});
svg.addEventListener('dblclick',()=>{vb={...full};setVB()});
window.addEventListener('resize',()=>{if(full){vb.h=vb.w*svg.clientHeight/svg.clientWidth;setVB()}});
// layers
function layers(){const on={HT:tHT.checked,LT:tLT.checked,DTC:tDTC.checked};
 document.querySelectorAll('[data-layer]').forEach(x=>{x.style.display=on[x.dataset.layer]?'':'none'});
 gE.querySelectorAll('line').forEach(l=>{});resize()}
['tHT','tLT','tDTC','tLab'].forEach(i=>document.getElementById(i).addEventListener('change',layers));
// details
function select(id){const n=byId[id];if(!n)return;sel=id;
 const rows=n.rows.map(r=>{let v=esc(r[1]),c='';if(/MISMATCH|WITHOUT/.test(r[1]))c=' class="bad"';else if(/^OK/.test(r[1]))c=' class="good"';return '<tr><td>'+esc(r[0])+'</td><td'+c+'>'+v+'</td></tr>'}).join('');
 const imgs=n.imgs.length?n.imgs.map(i=>'<figure><img loading="lazy" src="'+i.src+'" data-cap="'+esc(i.cap)+'" alt="'+esc(i.cap)+'"><figcaption><span>'+esc(i.cap)+'</span>'+(i.orig?'<a href="'+i.orig+'" target="_blank">full size</a>':'')+'</figcaption></figure>').join(''):
  '<div class="none">No photo available for this '+(n.kind==='DTC'?'DTC':'pole')+' (the image is not in the survey folder).</div>';
 side.innerHTML='<h2>'+esc(n.id)+'</h2><span class="badge">'+esc(n.title)+'</span><div><a style="color:#00b8e6" target="_blank" href="https://www.google.com/maps?q='+n.lat+','+n.lon+'">'+n.lat.toFixed(6)+', '+n.lon.toFixed(6)+'</a></div><table>'+rows+'</table><div class="imgs">'+imgs+'</div>';
 side.querySelectorAll('img').forEach(im=>im.addEventListener('click',()=>{lbi.src=im.src;lbc.textContent=im.dataset.cap;lb.style.display='flex'}));
 side.scrollTop=0;resize()}
const lb=document.getElementById('lb'),lbi=document.getElementById('lbi'),lbc=document.getElementById('lbc');lb.addEventListener('click',()=>lb.style.display='none');
document.addEventListener('keydown',e=>{if(e.key==='Escape')lb.style.display='none'});
document.getElementById('q').addEventListener('change',e=>{const v=e.target.value.trim().toUpperCase(),n=byId[v];if(!n)return;
 const k=vb.w/svg.clientWidth;vb.w=Math.min(vb.w,160/1);vb.h=vb.w*svg.clientHeight/svg.clientWidth;vb.x=n.x-vb.w/2;vb.y=n.y-vb.h/2;setVB();select(n.id)});
fit();layers();
</script></body></html>'''


def _thumb(src, dst, maxpx=1100):
    from PIL import Image, ImageOps
    if os.path.exists(dst):
        return True
    try:
        with Image.open(src) as im:
            im.draft("RGB", (maxpx, maxpx))                     # fast JPEG down-scaling on decode
            im = ImageOps.exif_transpose(im)
            im.thumbnail((maxpx, maxpx))
            im.convert("RGB").save(dst, "JPEG", quality=78, optimize=True)
        return True
    except Exception:
        return False


def save_viewer(substation, feeder, ht, G_ht, lt, G_lt, taps, dtcs, reg, out):
    """Interactive page: click an HT pole, LT pole or DTC on the topology to see its photo(s) and details."""
    import hashlib, urllib.parse
    from concurrent.futures import ThreadPoolExecutor
    img_dir = os.path.join(out, "viewer_images")
    os.makedirs(img_dir, exist_ok=True)
    hn, ln = ht_names(ht), {p["pole_id"]: f"L{i + 1}" for i, p in enumerate(lt)}
    ds = {d["pole_id"]: f"D{i + 1}" for i, d in enumerate(dtcs)}
    info = {r["Pole"]: r for r in reg.to_dict("records")}
    fed = {a["pole_id"] for _, a, b in taps if b.get("is_dtc")}
    allp = ht + lt + list(dtcs)
    lat0 = float(np.mean([p["lat"] for p in allp]))
    todo = {}

    def img(path, cap):
        if not path or not os.path.exists(path):
            return None
        name = hashlib.md5(path.encode()).hexdigest()[:8] + "_" + os.path.splitext(os.path.basename(path))[0] + ".jpg"
        todo[os.path.join(img_dir, name)] = path
        return {"src": "viewer_images/" + urllib.parse.quote(name), "cap": cap,
                "orig": urllib.parse.quote(os.path.relpath(path, out).replace(os.sep, "/"))}

    def rows(pid):
        r = info.get(pid, {})
        keys = ["Pole class", "Type", "Degree", "Connected To", "Parent (DTC / HT pole)", "Tap distance (m)", "Excel category",
                "Excel cut_point", "Network cut point", "Cut point match", "Rule check", "DTC here", "Excel transformer_mounted"]
        return [[k, str(r[k])] for k in keys if k in r and str(r[k]) not in ("", "nan")]

    nodes = []
    for p in ht:
        pid, nid = p["pole_id"], hn[p["pole_id"]]
        dummy = bool(p.get("dummy"))
        ims = [] if dummy else [img(p.get("filepath"), f"{nid} - {p['filename']}")] + \
              [img(fp, f"{nid} - {fn} (same pole, 2nd photo)") for fn, fp in p.get("alts", [])]
        ims = [i for i in ims if i]
        if not dummy:                                           # DTC photos on this pole are shown with the pole too
            for d in dtcs:
                if d["ht"]["pole_id"] == pid and (i := img(d.get("filepath"), f"{ds[d['pole_id']]} front view - {d['filename']}")):
                    ims.append(i)
        nodes.append({"id": nid, "kind": "DUMMY" if dummy else "HT", "x": 0, "y": 0, "lat": p["lat"], "lon": p["lon"],
                      "title": "Dummy HT pole (inserted between two DTC poles)" if dummy else "HT pole",
                      "rows": rows(nid) if not dummy else [["Note", "Dummy pole: no photo, inserted so a DTC does not link directly to another DTC"]],
                      "imgs": ims, "junc": bool(G_ht.degree(pid) > 2), "_p": p})
    for p in lt:
        nid = ln[p["pole_id"]]
        ims = [img(p.get("filepath"), f"{nid} - {p['filename']}")] + [img(fp, f"{nid} - {fn} (same pole, 2nd photo)") for fn, fp in p.get("alts", [])]
        nodes.append({"id": nid, "kind": "LT", "x": 0, "y": 0, "lat": p["lat"], "lon": p["lon"],
                      "title": "LT pole" + (" - LT start (fed by a DTC)" if p["pole_id"] in fed else "") + (f" - {p['area']}" if p.get("area") else ""),
                      "rows": rows(nid), "imgs": [i for i in ims if i], "root": p["pole_id"] in fed,
                      "junc": bool(G_lt is not None and G_lt.degree(p["pole_id"]) > 2), "_p": p})
    for d in dtcs:
        nid = ds[d["pole_id"]]
        ims = [img(d.get("filepath"), f"{nid} front view - {d['filename']}")]
        nodes.append({"id": nid, "kind": "DTC", "x": 0, "y": 0, "lat": d["lat"], "lon": d["lon"],
                      "title": "DTC (distribution transformer)" + (f" - {d['area']}" if d.get("area") else ""),
                      "rows": rows(nid), "imgs": [i for i in ims if i], "_p": d})
    for n in nodes:                                              # local metres, y up -> SVG y down
        p = n.pop("_p")
        n["x"], n["y"] = round(p["lon"] * 111320.0 * math.cos(math.radians(lat0)), 2), round(-p["lat"] * 110540.0, 2)
    edges = [[hn[u], hn[v], "HT", bool(e.get("flagged"))] for u, v, e in G_ht.edges(data=True)]
    if G_lt is not None:
        edges += [[ln[u], ln[v], "LT", bool(e.get("flagged"))] for u, v, e in G_lt.edges(data=True)]
    edges += [[hn[d["ht"]["pole_id"]], ds[d["pole_id"]], "H2D", False] for d in dtcs]
    edges += [[ds[b["pole_id"]] if b.get("is_dtc") else hn[b["pole_id"]], ln[a["pole_id"]], "D2L" if b.get("is_dtc") else "H2L", False]
              for _, a, b in taps]
    with ThreadPoolExecutor(6) as ex:
        ok = list(ex.map(lambda kv: _thumb(kv[1], kv[0]), todo.items()))
    for n in nodes:                                              # drop images that could not be converted
        n["imgs"] = [i for i in n["imgs"] if os.path.exists(os.path.join(out, urllib.parse.unquote(i["src"])))]
    title = f"{substation} - {feeder}"
    html = VIEWER_HTML.replace("__TITLE__", title).replace("__DATA__", json.dumps({"nodes": nodes, "edges": edges}))
    path = os.path.join(out, f"{feeder}_viewer.html")
    open(path, "w", encoding="utf-8").write(html)
    print(f"  [Viewer]  Saved -> {path}  ({len(nodes)} clickable poles/DTCs, {sum(ok)}/{len(ok)} photos)")


# ── MERGED: every feeder's HT network on one diagram, one colour per feeder ──
FEEDER_COLORS = ["#ffffff", "#4de1ff", "#ff8c42", "#5be37d", "#ff4fd8", "#ffd23f", "#ff5c5c", "#7fffd4"]


def save_merged(out_root, substation, nets, reg):
    out = os.path.join(out_root, "Merged")
    os.makedirs(out, exist_ok=True)
    allp = [p for _, (ht, _, _) in nets for p in ht]
    lat0 = float(np.mean([p["lat"] for p in allp]))
    proj = lambda p: (p["lon"] * 111320.0 * math.cos(math.radians(lat0)), p["lat"] * 110540.0)
    xs, ys = zip(*(proj(p) for p in allp))
    w, h = max(max(xs) - min(xs), 1), max(max(ys) - min(ys), 1)
    side = 26
    fig, ax = plt.subplots(figsize=(side, max(8, min(40, side * h / w))) if w >= h
                           else (max(8, min(40, side * w / h)), side), facecolor=C.PANEL)
    ax.set_facecolor(C.BG); ax.set_aspect("equal"); ax.grid(True, color=C.GRID, lw=0.4, alpha=0.5)
    ax.tick_params(colors="#9fb3d9", labelsize=8)
    for sp in ax.spines.values():
        sp.set_color(C.CYAN)
    handles = []
    for k, (name, (ht, G, dtcs)) in enumerate(nets):
        col = FEEDER_COLORS[k % len(FEEDER_COLORS)]
        pos = {p["pole_id"]: proj(p) for p in ht}
        hn = ht_names(ht)
        for u, v, d in G.edges(data=True):
            ax.plot([pos[u][0], pos[v][0]], [pos[u][1], pos[v][1]], color=col, lw=2.2 + (0.6 if d.get("flagged") else 0),
                    ls=":" if d.get("flagged") else "-", zorder=2)
        for p in ht:
            if p.get("dummy"):
                ax.scatter(*pos[p["pole_id"]], s=170, marker="D", c=DUMMY_COLOR, edgecolors="#7a6a00", linewidths=1.5, zorder=5)
            else:
                j = G.degree(p["pole_id"]) > 2
                ax.scatter(*pos[p["pole_id"]], s=150 if j else 80, c=col, edgecolors=C.GOLD if j else "#101828",
                           linewidths=2.5 if j else 0.8, zorder=4)
            ax.annotate(hn[p["pole_id"]], pos[p["pole_id"]], xytext=(5, 5), textcoords="offset points", color=col,
                        fontsize=7, fontweight="bold", zorder=6)
        for i, d in enumerate(dtcs):
            xy = proj(d)
            ax.scatter(*xy, s=240, marker="s", c=DTC_COLOR, edgecolors=col, linewidths=2.5, zorder=7)
            ax.annotate(f"D{i + 1}", xy, xytext=(8, 8), textcoords="offset points", color=DTC_COLOR, fontsize=8,
                        fontweight="bold", zorder=8)
        n_real = sum(1 for p in ht if not p.get("dummy"))
        handles.append(Line2D([], [], marker="o", color=col, lw=2.5, markersize=9,
                              label=f"{name}  ({n_real} HT poles, {len(dtcs)} DTCs)"))
    handles += [Line2D([], [], marker="s", color="none", markerfacecolor=DTC_COLOR, markeredgecolor="white", markersize=11,
                       label="DTC transformer (D#) - ring = feeder colour"),
                Line2D([], [], marker="D", color="none", markerfacecolor=DUMMY_COLOR, markeredgecolor="#7a6a00", markersize=9,
                       label="Dummy HT pole (HD#)"),
                Line2D([], [], color="white", lw=2.5, ls=":", label="Link to verify (dotted)")]
    ax.set_title(f"{substation}  |  merged HT network of all feeders ({sum(len(n[1][0]) for n in nets)} poles)",
                 color="white", fontsize=16, fontweight="bold")
    ax.legend(handles=handles, loc="upper right", facecolor=C.PANEL, edgecolor=C.CYAN, labelcolor="white", fontsize=10)
    fig.tight_layout()
    png = os.path.join(out, "merged_HT_topology.png")
    plt.savefig(png, dpi=150, facecolor=C.PANEL); plt.close()
    ht_reg = reg[reg["Level"].isin(["HT", "Dummy HT"])].copy()
    links = []
    for name, _ in nets:
        p = os.path.join(out_root, name, f"{name}_hierarchy_links.csv")
        if os.path.exists(p):
            lk = pd.read_csv(p, dtype=str, keep_default_na=False)
            links.append(lk[lk["Level"] == "HT"].assign(Feeder=name))
    links = pd.concat(links, ignore_index=True) if links else pd.DataFrame()
    if len(links):
        links = _num(links[["Feeder"] + [c for c in links.columns if c != "Feeder"]])
    count = ht_reg.groupby("Feeder").agg(**{"HT poles": ("Level", lambda x: (x == "HT").sum()),
                                           "Dummy HT poles": ("Level", lambda x: (x == "Dummy HT").sum())}).reset_index()
    count["Colour"] = [FEEDER_COLORS[[n for n, _ in nets].index(f) % len(FEEDER_COLORS)] for f in count["Feeder"]]
    count.loc[len(count)] = ["TOTAL", count["HT poles"].sum(), count["Dummy HT poles"].sum(), ""]
    ht_reg.to_csv(os.path.join(out, "merged_HT_poles.csv"), index=False)
    write_workbook(os.path.join(out, "merged_HT_poles.xlsx"),
                   [("Count", count), ("All HT Poles", ht_reg)] + ([("HT Links", links)] if len(links) else []))
    print(f"  [Merged]  Saved -> {png}")


# ── POLE REGISTER: one table of every HT pole, LT pole, DTC and HT-and-LT pole ──
REGISTER_COLS = ["Substation", "Feeder", "Area", "Pole class", "Level", "Pole", "Latitude", "Longitude", "Degree", "Type",
                 "Connected To", "Parent (DTC / HT pole)", "Tap distance (m)", "Excel category", "Excel cut_point",
                 "Network cut point", "Cut point match", "Rule check", "DTC here", "Excel transformer_mounted", "Image"]


def pole_class(p, level):
    c = str(p.get("category", ""))
    return "HT and LT Pole" if _HT_WORD.search(c) and _LT_WORD.search(c) else f"{level} Pole"


def build_register(substation, feeder, ht, G_ht, lt, G_lt, taps, dtcs):
    hs = ht_names(ht)
    ls = {p["pole_id"]: f"L{i + 1}" for i, p in enumerate(lt)}
    ds = {d["pole_id"]: f"D{i + 1}" for i, d in enumerate(dtcs)}
    nm = {**hs, **ds}
    tap_of = {a["pole_id"]: (b, d) for d, a, b in taps}
    dtc_at = {}
    for d in dtcs:
        k = d["ht"]["pole_id"]
        dtc_at[k] = (dtc_at[k] + ", " if k in dtc_at else "") + ds[d["pole_id"]]
    typ_of = lambda d: "JUNCTION" if d > 2 else "ISOLATED" if d == 0 else "END POINT" if d == 1 else "Through pole"
    exempt = "incom" in feeder.lower()                              # an incoming 33 kV line carries no DTC
    roots = {a["pole_id"]: ds[b["pole_id"]] for _, a, b in taps if b.get("is_dtc")}
    comp_of = {n: i for i, c in enumerate(nx.connected_components(G_lt)) for n in c} if G_lt is not None else {}
    fed = {comp_of[r] for r in roots if r in comp_of}

    def rule(p, lvl, pid, d):
        if lvl == "HT" and d == 1 and not exempt:
            if pid in dtc_at:
                return f"OK - HT end = DTC {dtc_at[pid]}"
            if p is ht[0]:
                return "Feeder start (source end)"
            near = min((C.gd((p["lat"], p["lon"]), (x["lat"], x["lon"])) for x in dtcs), default=None)
            return "HT END WITHOUT DTC" + ("" if near is None else f" (nearest DTC {near:.0f} m)")
        if lvl == "LT":
            if pid in roots:
                return f"OK - LT start <- {roots[pid]}"
            if comp_of.get(pid) not in fed and dtcs:
                return "LT SECTION WITHOUT DTC"
        return ""
    rows = []
    for lvl, poles, G, sq in (("HT", ht, G_ht, hs), ("LT", lt, G_lt, ls)):
        if G is None:
            continue
        for p in poles:
            pid, d = p["pole_id"], G.degree(p["pole_id"])
            nbs = [sq[n] for n in sorted(G.neighbors(pid), key=lambda x: _n(sq[x]))]
            tb = tap_of.get(pid)
            if tb:
                nbs.append(nm[tb[0]["pole_id"]] + (" (DTC tap)" if tb[0].get("is_dtc") else " (HT tap)"))
            ex = p.get("excel_cut")
            match = "" if ex is None else "OK" if (ex.lower() in ("yes", "y", "true", "1")) == (d > 2) else "MISMATCH"
            dm = p.get("dummy")
            rows.append([substation, feeder, p.get("area") or feeder, "Dummy HT Pole" if dm else pole_class(p, lvl),
                         "Dummy HT" if dm else lvl, sq[pid], round(p["lat"], 7), round(p["lon"], 7), d,
                         typ_of(d), ", ".join(nbs), nm[tb[0]["pole_id"]] if tb else "", round(tb[1], 1) if tb else "",
                         p.get("category", ""), ex or "", "Yes" if d > 2 else "No", match,
                         (f"Dummy pole between DTC poles {hs[p['between'][0]]} and {hs[p['between'][1]]}" if dm else rule(p, lvl, pid, d)),
                         dtc_at.get(pid, "") if lvl == "HT" else "", p.get("excel_tm") or "", p["filename"]])
    for d in dtcs:
        lts = [ls[a["pole_id"]] for _, a, b in taps if b is d]
        rows.append([substation, feeder, d.get("area") or feeder, "DTC", "DTC", ds[d["pole_id"]], round(d["lat"], 7), round(d["lon"], 7), "", "DTC",
                     ", ".join([hs[d["ht"]["pole_id"]] + " (HT)"] + lts), hs[d["ht"]["pole_id"]], round(d["ht_dist"], 1),
                     "", "", "", "", "", "", "", d["filename"]])
    return pd.DataFrame(rows, columns=REGISTER_COLS)


def register_sheets(reg):
    n = reg.groupby("Feeder").apply(lambda g: pd.Series({
        "HT poles (incl. HT and LT)": (g["Level"] == "HT").sum(), "of which HT and LT poles": (g["Pole class"] == "HT and LT Pole").sum(),
        "LT poles": (g["Level"] == "LT").sum(), "DTCs": (g["Level"] == "DTC").sum(),
        "Dummy HT poles": (g["Level"] == "Dummy HT").sum(),
        "HT junctions": ((g["Level"] == "HT") & (g["Type"] == "JUNCTION")).sum(),
        "LT junctions": ((g["Level"] == "LT") & (g["Type"] == "JUNCTION")).sum(),
        "Cut point mismatches": (g["Cut point match"] == "MISMATCH").sum(),
        "HT ends without DTC": g["Rule check"].astype(str).str.startswith("HT END WITHOUT").sum(),
        "LT poles in sections without DTC": g["Rule check"].astype(str).str.startswith("LT SECTION").sum()}), include_groups=False).reset_index()
    n.loc[len(n)] = ["TOTAL"] + [n[c].sum() for c in n.columns[1:]]
    return [("Count Summary", n), ("All Poles", reg), ("HT Poles", reg[reg["Level"] == "HT"]),
            ("LT Poles", reg[reg["Level"] == "LT"]), ("DTCs", reg[reg["Level"] == "DTC"]), ("Dummy HT Poles", reg[reg["Level"] == "Dummy HT"]),
            ("HT and LT Poles", reg[reg["Pole class"] == "HT and LT Pole"])]


# ── EXCEL WORKBOOKS (formatted copies of the CSVs) ───────────
def _num(df):
    for c in df.columns:
        conv = pd.to_numeric(df[c], errors="coerce")
        if conv.notna().sum() == df[c].notna().sum() and conv.notna().any():
            df[c] = conv
    return df


def _style_sheet(ws, df):
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    head = PatternFill("solid", fgColor="1F3864")
    thin = Side(style="thin", color="BFBFBF")
    for c in ws[1]:
        c.fill, c.font = head, Font(bold=True, color="FFFFFF")
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 32
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, col in enumerate(df.columns, 1):
        width = max([len(str(col))] + [len(str(v)) for v in df[col].head(300) if v == v]) + 2
        ws.column_dimensions[get_column_letter(i)].width = min(max(width, 9), 48)
    fills = {"LOW": "FDE9E7", "MISMATCH": "F8CBAD", "JUNCTION": "FFF2CC", "ISOLATED": "F4B084",
             "TOTAL": "D9E1F2", "UNATTACHED": "F8CBAD", "TAP": "FCE4F4", "DTC": "E4D9FF", "WITHOUT": "F8CBAD"}
    for row in ws.iter_rows(min_row=2):
        text = " ".join(str(c.value) for c in row if c.value is not None).upper()
        key = next((k for k in ("TOTAL", "UNATTACHED", "WITHOUT", "MISMATCH", "ISOLATED", "JUNCTION", "DTC", "TAP", "LOW") if k in text), None)
        for c in row:
            c.border = Border(top=thin, bottom=thin, left=thin, right=thin)
            hdr = str(ws.cell(1, c.column).value)
            if hdr in ("Latitude", "Longitude", "From Latitude", "From Longitude", "To Latitude", "To Longitude") \
                    and isinstance(c.value, (int, float)):
                c.number_format = "0.0000000"
            elif isinstance(c.value, float):
                c.number_format = "0.0"
            if key and (key in ("TOTAL", "UNATTACHED") or hdr in ("Confidence", "Match", "Type", "Level", "Status",
                                                                  "Pole", "From Pole", "Link source", "Rule check")):
                c.fill = PatternFill("solid", fgColor=fills[key])
        if key == "TOTAL":
            for c in row:
                c.font = Font(bold=True)


def write_workbook(path, sheets):
    with pd.ExcelWriter(path, engine="openpyxl") as w:
        for name, df in sheets:
            df.to_excel(w, sheet_name=name[:31], index=False)
            _style_sheet(w.sheets[name[:31]], df)
    print(f"  [Excel]   Saved -> {path}")


def save_feeder_excel(out, name, summary_row):
    def load(suffix):
        p = os.path.join(out, f"{name}_{suffix}.csv")
        return _num(pd.read_csv(p, dtype=str, keep_default_na=False).replace("", np.nan)) if os.path.exists(p) else None
    sheets = [("Summary", pd.DataFrame([{k: v for k, v in summary_row.items() if k != "Output"}]).T.reset_index()
               .rename(columns={"index": "Item", 0: "Value"}))]
    for title, suffix in (("Poles (HT+LT)", "hierarchy"), ("Links (HT+LT+Tap)", "hierarchy_links"),
                          ("Pole Register", "pole_register"), ("Cut Point Check", "cutpoint_check"), ("LT Cut Point Check", "LT_cutpoint_check"), ("LT Open Points", "lt_open_points"), ("Connection Log", "connection_log_v3"),
                          ("SRT Orphan Clips", "srt_orphan_clips")):
        df = load(suffix)
        if df is not None and len(df):
            sheets.append((title, df))
    write_workbook(os.path.join(out, f"{name}_topology.xlsx"), sheets)


def clean_feeder_folder(out):
    """Keep: hierarchy map, pole register, hierarchy links, topology workbook.  Everything else is in the workbook."""
    for f in os.listdir(out):
        if f.endswith((".csv")) and not f.endswith(("_pole_register.csv", "_hierarchy_links.csv")):
            os.remove(os.path.join(out, f))


# ── ONE FEEDER ───────────────────────────────────────────────
def run_feeder(substation, name, folder, loader, out_root, root_srt, dtc_names=()):
    root = os.path.dirname(folder)
    out = os.path.join(out_root, name)
    os.makedirs(out, exist_ok=True)
    ht, lt = loader()
    print(f"[Feeder] {len(ht)} HT poles, {len(lt)} LT poles")
    if len(ht) < 2:
        raise RuntimeError("need at least 2 HT poles")
    print("\n--- HT network ---")
    G_ht, ht, orphans = build_and_save(ht, folder, root_srt, name, out, "HT", C.MERGE_DUP_M, C.STITCH_MAX_M)
    dtcs, dtc_bad = locate_dtcs(dtc_names, folder, ht) if dtc_names else ([], [])
    subs = [(sub,) + load_subarea(root, sub) for sub in SUBAREAS.get(name, [])]
    for sub, _, recs in subs:                                    # a colony DTC hangs on the nearest HT pole of this feeder
        for lat, lon, img, ipath in recs:
            d, pole = min((C.gd((lat, lon), (p["lat"], p["lon"])), p) for p in ht)
            dtcs.append({"pole_id": f"DTC_{len(dtcs) + 1}", "lat": lat, "lon": lon, "filename": img, "ht": pole,
                         "ht_dist": d, "is_dtc": True, "area": sub, "filepath": ipath})
            print(f"[DTC]   {sub} DTC placed on the {name} HT line ({d:.1f} m from the nearest HT pole)")
    mism = cutpoint_check(G_ht, ht, name, out, dtcs)
    n_dummy = add_dummy_poles(G_ht, ht, dtcs)
    G_lt, taps, lost, mism_lt, opened = None, [], [], "n/a", []
    if lt:
        print("\n--- LT network ---")
        if len(lt) >= 2:
            G_lt, lt, _ = build_and_save(lt, folder, None, f"{name}_LT", out, "LT", LT_MERGE_DUP_M, LT_STITCH_MAX_M, False)
        else:
            G_lt = nx.Graph(); G_lt.add_node(lt[0]["pole_id"], lat=lt[0]["lat"], lon=lt[0]["lon"])
        for sub, sub_lt, _ in subs:
            if len(sub_lt) >= 2:
                G_sub, sub_lt, _ = build_and_save(sub_lt, folder, None, f"{name}_{sub}_LT", out, "LT", LT_MERGE_DUP_M, LT_STITCH_MAX_M, False)
            else:
                G_sub = nx.Graph()
                for p in sub_lt:
                    G_sub.add_node(p["pole_id"], lat=p["lat"], lon=p["lon"])
            G_lt = nx.compose(G_lt, G_sub); lt = lt + sub_lt
        mism_lt = cutpoint_check(G_lt, lt, f"{name}_LT", out)
        taps, lost = attach_lt(ht, G_lt, lt, dtcs)
        taps, opened = split_lt_by_dtc(G_lt, taps)
        if opened:
            for what, call in (("csv", lambda: C.save_csv(G_lt, lt, f"{name}_LT", out)),
                               ("links", lambda: C.save_links(G_lt, lt, f"{name}_LT", out))):
                call()
            pm = {p["pole_id"]: i + 1 for i, p in enumerate(lt)}
            pd.DataFrame([{"From LT pole": f"L{pm[u]}", "To LT pole": f"L{pm[v]}", "Distance (m)": d["distance"],
                           "Why": "two DTCs reach this LT network - cut between them so no circuit forms"}
                          for u, v, d in opened]).to_csv(os.path.join(out, f"{name}_lt_open_points.csv"), index=False)
        print(f"[Radial] {len(opened)} LT link(s) cut between DTC sections (no circuits)")
        print(f"[Tap]   {len(taps)} LT segment(s) attached ({sum(b.get('is_dtc', False) for _, _, b in taps)} to a DTC), "
              f"{len(lost)} unattached (> {LT_TAP_MAX_M:.0f} m from any DTC/HT pole)")
    loops = count_loops(G_ht, G_lt, dtcs, taps)
    print(f"[Loops] {loops} closed circuit(s) in HT + DTC + LT")
    tot = save_hierarchy(substation, name, ht, G_ht, lt, G_lt, taps, lost, out, dtcs)
    for mode in MAP_FILES:
        try:
            save_hierarchy_map(substation, name, ht, G_ht, lt, G_lt, taps, lost, out, dtcs, mode)
        except Exception as e:
            print(f"  [WARN] {mode} map failed: {e}")
    try:
        save_dtc_wise(substation, name, ht, G_ht, lt, G_lt, taps, dtcs, out)
    except Exception as e:
        print(f"  [WARN] DTC-wise diagrams failed: {e}")
    deg = dict(G_ht.degree())
    row = {"Substation": substation, "Feeder": name, "HT poles": G_ht.number_of_nodes() - n_dummy, "Dummy HT poles": n_dummy, "HT links": G_ht.number_of_edges() - n_dummy,
            "HT segments": nx.number_connected_components(G_ht),
            "HT junctions": sum(1 for d in deg.values() if d > 2), "HT isolated": sum(1 for d in deg.values() if d == 0),
            "DTCs": len(dtcs), "DTC rows in Excel": len(dtc_names), "DTC rows not placed": sum(not w.startswith("placed") for _, w in dtc_bad),
            "HT distance (km)": round(tot["HT"] / 1000, 3),
            "HT low-confidence links": sum(1 for *_, d in G_ht.edges(data=True) if d.get("flagged")),
            "LT poles": len(lt), "LT links": G_lt.number_of_edges() if G_lt is not None else 0,
            "LT segments": nx.number_connected_components(G_lt) if G_lt is not None else 0,
            "LT distance (km)": round(tot["LT"] / 1000, 3), "LT taps (DTC/HT)": len(taps),
            "LT segments unattached": len(lost), "LT open points (loop avoided)": len(opened), "Colony LT poles": sum(1 for p in lt if p.get("area")), "Closed circuits": loops, "Tap + DTC distance (km)": round((tot["TAP"] + tot["DTC"]) / 1000, 3),
            "Total feeder distance (km)": round(sum(tot.values()) / 1000, 3),
            "SRT orphan clips": len(orphans), "Excel cut_point mismatches (HT)": mism, "Excel cut_point mismatches (LT)": mism_lt, "Output": out}
    reg = build_register(substation, name, ht, G_ht, lt, G_lt, taps, dtcs)
    reg.to_csv(os.path.join(out, f"{name}_pole_register.csv"), index=False)
    print(f"  [Register] Saved -> {name}_pole_register.csv ({len(reg)} rows)")
    row["HT ends without DTC"] = int(reg["Rule check"].astype(str).str.startswith("HT END WITHOUT").sum())
    row["LT poles in sections without DTC"] = int(reg["Rule check"].astype(str).str.startswith("LT SECTION").sum())
    print(f"[Rule]  HT ends without DTC: {row['HT ends without DTC']}   LT poles in sections without DTC: {row['LT poles in sections without DTC']}")
    try:
        save_viewer(substation, name, ht, G_ht, lt, G_lt, taps, dtcs, reg, out)
    except Exception as e:
        print(f"  [WARN] viewer failed: {e}")
    row["_reg"] = reg
    try:
        save_feeder_excel(out, name, {k: v for k, v in row.items() if k != "_reg"})
    except Exception as e:
        print(f"  [WARN] excel failed: {e}")
    else:
        if not KEEP_INTERMEDIATE:
            clean_feeder_folder(out)
    row["_net"] = (ht, G_ht, dtcs)
    return row


def main():
    if len(sys.argv) < 2:
        raise SystemExit('Usage: python substation.py "/path/to/substation" [output_dir]')
    root = os.path.abspath(sys.argv[1])
    substation = os.path.basename(root.rstrip("/"))
    out_root = os.path.abspath(sys.argv[2]) if len(sys.argv) > 2 else os.path.join(root, "OUTPUT")
    os.makedirs(out_root, exist_ok=True)
    root_srt = next((os.path.join(root, d) for d in os.listdir(root)
                     if d.lower() == "srt" and os.path.isdir(os.path.join(root, d))), None)
    feeders = discover(root)
    dtc_sheets = load_dtc_sheets(root)
    print(f"Substation: {substation}  ({root})\nFeeders found: {len(feeders)}")
    summary, failed = [], []
    for name, folder, loader in feeders:
        print("\n" + "=" * 60 + f"\n  FEEDER: {name}\n" + "=" * 60)
        try:
            summary.append(run_feeder(substation, name, folder, loader, out_root, root_srt,
                                      dtc_images_for(name, dtc_sheets)))
        except Exception as e:
            print(f"  [SKIPPED] {name}: {e}"); failed.append((name, str(e)))
    nets = [(r["Feeder"], r.pop("_net")) for r in summary]
    regs = [r.pop("_reg") for r in summary]
    if regs:
        reg = pd.concat(regs, ignore_index=True)
        reg.to_csv(os.path.join(out_root, "substation_pole_register.csv"), index=False)
        write_workbook(os.path.join(out_root, "substation_pole_register.xlsx"), register_sheets(reg))
    if regs:
        try:
            save_merged(out_root, substation, nets, reg)
        except Exception as e:
            print(f"  [WARN] merged failed: {e}")
    if summary:
        links = "".join(f'<li><a href="{r["Feeder"]}/{r["Feeder"]}_viewer.html">{r["Feeder"]}</a> '
                        f'<span>{r["HT poles"]} HT poles, {r["LT poles"]} LT poles, {r["DTCs"]} DTCs</span></li>' for r in summary)
        open(os.path.join(out_root, "viewer_index.html"), "w", encoding="utf-8").write(
            f'<!DOCTYPE html><meta charset="utf-8"><title>{substation} - photo viewers</title>'
            '<style>body{font:16px system-ui;background:#0f1a33;color:#e8eefc;max-width:640px;margin:40px auto;padding:0 16px}'
            'a{color:#00b8e6;font-size:18px}li{margin:10px 0}span{color:#9fb3d9;margin-left:10px}</style>'
            f'<h1>{substation}</h1><p>Open a feeder, then click any pole or DTC to see its photo.</p><ul>{links}</ul>')
        path = os.path.join(out_root, "substation_summary.csv")
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(summary[0])); w.writeheader(); w.writerows(summary)
        print(f"\n[Summary] {path}")
        write_workbook(os.path.join(out_root, "substation_summary.xlsx"),
                       [("Substation Summary", pd.DataFrame(summary).drop(columns=["Output"]))])
    for n, e in failed:
        print(f"[Failed] {n}: {e}")
    print(f"[Done] {len(summary)} feeders processed, {len(failed)} skipped -> {out_root}")


if __name__ == "__main__":
    main()
