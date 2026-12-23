import { useState } from "react";
import { api, imageUrl, megabytes } from "./api.js";
import GpsMap from "./GpsMap.jsx";
import Viewer from "./Viewer.jsx";

export const numbered = (image) => (image.detections || []).map((d, i) => ({ ...d, number: i + 1 }));
const good = (project) => Object.values(project.images).filter((i) => !i.corrupt);

export function Upload({ project, act }) {
  const [busy, setBusy] = useState(false);
  const send = async (list) => {
    if (!list.length) return;
    const form = new FormData();
    [...list].forEach((f) => form.append("files", f, f.name));
    setBusy(true);
    await act(() => api(`/projects/${project.id}/files`, { method: "POST", body: form }));
    setBusy(false);
  };
  const remove = (id) => act(() => api(`/projects/${project.id}/files/${id}`, { method: "DELETE" }));
  const images = Object.values(project.images), srt = Object.values(project.srt);
  const zone = (title, accept, extra = {}) => (
    <label className="card flex-1 cursor-pointer border-dashed text-center" onDragOver={(e) => e.preventDefault()}
           onDrop={(e) => { e.preventDefault(); send(e.dataTransfer.files); }}>
      <div className="font-medium">{title}</div>
      <div className="text-xs text-slate-500">click or drop here</div>
      <input type="file" multiple accept={accept} className="hidden" {...extra}
             onChange={(e) => { send([...e.target.files].filter((f) => /\.(jpe?g|png|srt|zip)$/i.test(f.name))); e.target.value = ""; }} />
    </label>
  );
  return (
    <div className="space-y-3">
      <div className="flex gap-3">
        {zone("Images (JPG / PNG)", ".jpg,.jpeg,.png")}
        {zone("SRT flight logs", ".srt")}
        {zone("ZIP archive", ".zip")}
        {zone("Survey folder", undefined, { webkitdirectory: "" })}
      </div>
      {busy && <p className="text-sm text-sky-500">Uploading…</p>}
      <p className="text-sm">{images.length} image(s) · {srt.length} SRT file(s) ·
        {" "}{srt.reduce((n, s) => n + s.records, 0)} SRT records ·
        {" "}{images.filter((i) => i.lat != null).length} image(s) with EXIF GPS</p>
      {srt.map((s) => (
        <div key={s.id} className="card flex items-center gap-3 text-sm">
          <b>{s.name}</b><span>{megabytes(s.bytes)}</span><span>{s.records} records</span>
          {s.invalid > 0 && <span className="text-amber-500">{s.invalid} invalid</span>}
          {s.duplicate_times > 0 && <span className="text-amber-500">{s.duplicate_times} repeated timestamps</span>}
          {s.records === 0 && <span className="text-rose-500">no GPS records found</span>}
          <button className="btn-plain ml-auto" onClick={() => remove(s.id)}>Remove</button>
        </div>
      ))}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-4">
        {images.map((i) => (
          <div key={i.id} className="card text-xs">
            {i.corrupt ? <div className="grid h-32 place-items-center text-rose-500">Cannot be opened</div> :
              <img className="h-32 w-full rounded object-cover" src={`/api/projects/${project.id}/image/raw/${i.id}?size=360`} />}
            <div className="mt-1 truncate font-medium" title={i.name}>{i.name}</div>
            <div className="flex items-center justify-between">
              <span>{megabytes(i.bytes)} · {i.lat != null ? <span className="text-emerald-500">GPS</span> :
                <span className="text-amber-500">no GPS</span>}</span>
              <button className="btn-plain !py-0" onClick={() => remove(i.id)}>Remove</button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function Preprocess({ project }) {
  if (!["Awaiting Validation", "Approved", "Rejected"].includes(project.stages.preprocess.status))
    return <p className="card">Run preprocessing to compare originals with processed copies.</p>;
  return good(project).map((i) => (
    <div key={i.id} className="card mb-3">
      <div className="mb-2 text-sm"><b>{i.name}</b> · {i.width}×{i.height} · sharpness {Math.round(i.sharpness)} ·
        brightness {Math.round(i.brightness)} · {i.camera || "unknown camera"} · {i.captured_at || "no capture time"}
        {(i.issues || []).map((w) => <span key={w} className="ml-2 rounded bg-amber-500 px-1.5 text-black">{w}</span>)}
      </div>
      <div className="grid grid-cols-2 gap-2">
        {[["raw", "Original"], ["preprocessed", "Processed"]].map(([kind, title]) => (
          <figure key={kind}><img className="w-full rounded" src={imageUrl(project, kind, i, 900)} />
            <figcaption className="text-xs text-slate-500">{title}</figcaption></figure>
        ))}
      </div>
    </div>
  ));
}

/** Stages 3 and 4: results viewer with manual correction. */
export function Detections({ project, stage, selected, select, act }) {
  const [hidden, setHidden] = useState([]);
  const [minimum, setMinimum] = useState(0);
  const [boxes, setBoxes] = useState(true);
  const [scores, setScores] = useState(true);
  const [draw, setDraw] = useState(false);
  const [cls, setCls] = useState(Object.keys(project.colors)[0]);
  const [compare, setCompare] = useState(false);
  const images = good(project).filter((i) => i.detections);
  const image = images.find((i) => i.id === selected) || images[0];
  if (!image) return <p className="card">Run this stage to see results.</p>;
  const all = numbered(image);
  const shown = boxes ? all.filter((d) => !hidden.includes(d.cls) && d.conf >= minimum) : [];
  const path = `/projects/${project.id}/images/${image.id}`;
  const review = (decision) => act(() => api(`${path}/review`, { method: "POST", json: { decision } }));
  const add = (box) => { setDraw(false); return act(() => api(`${path}/detections?stage=${stage}`, { method: "POST", json: { cls, box } })); };

  return (
    <div className="space-y-2">
      <div className="flex gap-2 overflow-x-auto pb-1">
        {images.map((i) => (
          <button key={i.id} onClick={() => select(i.id)}
                  className={`shrink-0 rounded border-2 ${i.id === image.id ? "border-sky-500" : "border-transparent"}`}>
            <img className="h-16 w-24 rounded object-cover" src={imageUrl(project, "preprocessed", i, 200)} />
            <div className="text-xs">{i.detections.length} obj {i.review === "approved" ? "✅" : i.review === "rejected" ? "❌" : ""}</div>
          </button>
        ))}
      </div>
      <div className="card flex flex-wrap items-center gap-3 text-sm">
        <label><input type="checkbox" checked={boxes} onChange={(e) => setBoxes(e.target.checked)} /> Boxes</label>
        <label><input type="checkbox" checked={scores} onChange={(e) => setScores(e.target.checked)} /> Scores</label>
        <label><input type="checkbox" checked={compare} onChange={(e) => setCompare(e.target.checked)} /> Compare with original</label>
        {Object.entries(project.colors).map(([name, color]) => (
          <label key={name} className="flex items-center gap-1">
            <input type="checkbox" checked={!hidden.includes(name)}
                   onChange={() => setHidden(hidden.includes(name) ? hidden.filter((h) => h !== name) : [...hidden, name])} />
            <span className="h-3 w-3 rounded-sm" style={{ background: color }} />{name}
          </label>
        ))}
        <label className="flex items-center gap-1">Show ≥ {minimum.toFixed(2)}
          <input type="range" min="0" max="0.95" step="0.05" value={minimum} onChange={(e) => setMinimum(+e.target.value)} /></label>
      </div>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span>Missed object:</span>
        <select className="field" value={cls} onChange={(e) => setCls(e.target.value)}>
          {Object.keys(project.colors).map((c) => <option key={c}>{c}</option>)}
        </select>
        <button className={draw ? "btn-primary" : "btn-plain"} onClick={() => setDraw(!draw)}>
          {draw ? "Drag a box on the image…" : "Add box"}</button>
        {stage === "superimpose" && (
          <span className="ml-auto flex items-center gap-2">
            <a className="btn-plain" href={imageUrl(project, "superimposed", image)} target="_blank">Open superimposed file</a>
            <button className={image.review === "approved" ? "btn-ok ring-2 ring-white" : "btn-ok"} onClick={() => review("approved")}>Approve image</button>
            <button className={image.review === "rejected" ? "btn-no ring-2 ring-white" : "btn-no"} onClick={() => review("rejected")}>Reject image</button>
          </span>
        )}
      </div>
      <div className={compare ? "grid grid-cols-2 gap-2" : ""}>
        {compare && <Viewer src={imageUrl(project, "raw", image)} size={image.processed_size} />}
        <Viewer src={imageUrl(project, "preprocessed", image)} size={image.processed_size} detections={shown}
                colors={project.colors} showScores={scores} draw={draw} onDraw={add} height="54vh" />
      </div>
    </div>
  );
}

export function DetectionList({ project, image, stage, act }) {
  if (!image?.detections) return null;
  const url = (d) => `/projects/${project.id}/images/${image.id}/detections/${d.id}?stage=${stage}`;
  return (
    <div>
      <h3 className="mb-1 font-semibold">Objects in this image ({image.detections.length})</h3>
      {!image.detections.length && <p className="text-sm text-slate-500">Nothing detected.</p>}
      {numbered(image).map((d) => (
        <div key={d.id} className="mb-1 flex items-center gap-1 text-sm">
          <b style={{ color: project.colors[d.cls] }}>#{d.number}</b>
          <select className="field min-w-0 flex-1" value={d.cls}
                  onChange={(e) => act(() => api(url(d), { method: "PATCH", json: { cls: e.target.value } }))}>
            {Object.keys(project.colors).map((c) => <option key={c}>{c}</option>)}
          </select>
          <span className="w-10 text-right">{d.source === "manual" ? "man." : d.conf.toFixed(2)}</span>
          <button title="Delete detection" className="btn-plain !px-2" onClick={() => act(() => api(url(d), { method: "DELETE" }))}>✕</button>
        </div>
      ))}
    </div>
  );
}

export function Segregate({ project, act }) {
  const [tab, setTab] = useState(Object.keys(project.colors)[0]);
  if (!["Awaiting Validation", "Approved", "Rejected"].includes(project.stages.segregate.status))
    return <p className="card">Run segregation to sort detections from approved images into category folders.</p>;
  const items = good(project).filter((i) => i.review === "approved")
    .flatMap((i) => numbered(i).map((d) => ({ ...d, image: i })));
  const of = (name) => items.filter((d) => d.cls === name);
  const url = (d) => `/projects/${project.id}/images/${d.image.id}/detections/${d.id}?stage=segregate`;
  return (
    <div>
      <div className="mb-3 flex flex-wrap gap-2">
        {Object.keys(project.colors).map((name) => (
          <button key={name} className={tab === name ? "btn-primary" : "btn-plain"} onClick={() => setTab(name)}>
            {name} ({of(name).length}) {project.categories_approved.includes(name) && "✅"}
          </button>
        ))}
      </div>
      <button className="btn-ok mb-3" disabled={!of(tab).length || project.categories_approved.includes(tab) ||
              project.stages.segregate.status !== "Awaiting Validation"}
              onClick={() => act(() => api(`/projects/${project.id}/categories/${tab}/approve`, { method: "POST" }))}>
        Approve category {tab}
      </button>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-4">
        {of(tab).map((d) => (
          <div key={d.id} className="card text-xs">
            <img className="h-40 w-full rounded bg-black object-contain"
                 src={`/api/projects/${project.id}/crop/${d.cls}/${d.id}?v=${project.stages.segregate.updated}`} />
            <div className="truncate">{d.image.name} #{d.number} · {d.source === "manual" ? "manual" : d.conf.toFixed(2)}</div>
            <div className="mt-1 flex gap-1">
              <select className="field min-w-0 flex-1" value={d.cls}
                      onChange={(e) => act(() => api(url(d), { method: "PATCH", json: { cls: e.target.value } }))}>
                {Object.keys(project.colors).map((c) => <option key={c}>{c}</option>)}
              </select>
              <button className="btn-no !px-2" onClick={() => act(() => api(url(d), { method: "DELETE" }))}>Delete</button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function Gps({ project }) {
  const gps = project.gps;
  if (!gps.rows || !["Awaiting Validation", "Approved", "Rejected"].includes(project.stages.gps.status))
    return <p className="card">Run SRT / GPS matching to see coordinates and the map.</p>;
  return (
    <div className="space-y-3">
      <GpsMap gps={gps} />
      <div className="card overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead><tr>{["Seq", "Image", "Latitude", "Longitude", "Altitude", "Timestamp", "GPS from", "Confidence", "Note"]
            .map((h) => <th key={h} className="p-1">{h}</th>)}</tr></thead>
          <tbody>{gps.rows.map((r) => (
            <tr key={r.id} className={`border-t border-slate-200 dark:border-slate-800 ${r.source === "none" ? "text-rose-500" : ""}`}>
              {[r.sequence, r.name, r.lat?.toFixed(6) ?? "missing", r.lon?.toFixed(6) ?? "missing", r.altitude ?? "-",
                r.timestamp ?? "-", r.source, r.confidence, r.note].map((v, i) => <td key={i} className="p-1">{v}</td>)}
            </tr>))}</tbody>
        </table>
      </div>
    </div>
  );
}
