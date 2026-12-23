import { useEffect, useState } from "react";
import { api, hasOutput, imageUrl, megabytes, PRIORITY } from "./api.js";
import LinkMap from "./LinkMap.jsx";
import Viewer from "./Viewer.jsx";

const VIEWS = ["front", "close", "top"];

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
  const zone = (title, hint, accept, extra = {}) => (
    <label className="card flex-1 cursor-pointer border-dashed text-center" onDragOver={(e) => e.preventDefault()}
           onDrop={(e) => { e.preventDefault(); send(e.dataTransfer.files); }}>
      <div className="font-medium">{title}</div>
      <div className="text-xs text-slate-500">{hint}</div>
      <input type="file" multiple accept={accept} className="hidden" {...extra}
             onChange={(e) => { send([...e.target.files].filter((f) => /\.(jpe?g|png|srt|zip|ya?ml)$/i.test(f.name))); e.target.value = ""; }} />
    </label>
  );
  return (
    <div className="space-y-3">
      <div className="flex gap-3">
        {zone("Images", "JPG / PNG", ".jpg,.jpeg,.png")}
        {zone("Folder or ZIP", "ZIP archive", ".zip")}
        {zone("Survey folder", "whole folder", undefined, { webkitdirectory: "" })}
        {zone("Extras", "SRT logs, feeder_info.yaml", ".srt,.yaml,.yml")}
      </div>
      {busy && <p className="text-sm text-sky-500">Uploading…</p>}
      <p className="text-sm">{project.images.length} image(s) · {project.images.filter((i) => i.lat != null).length} with GPS ·
        {" "}{project.srt.length} SRT file(s) · feeder info: {project.feeder_info ? "loaded" : "none"}</p>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-4">
        {project.images.map((i) => (
          <div key={i.id} className="card text-xs">
            {i.corrupt ? <div className="grid h-32 place-items-center text-rose-500">Cannot be opened</div> :
              <img className="h-32 w-full rounded object-cover" loading="lazy" src={imageUrl(project, i, 360)} />}
            <div className="mt-1 truncate font-medium" title={i.original_name}>{i.original_name}</div>
            <div className="flex items-center justify-between">
              <span>{megabytes(i.size)} · {i.lat != null ? <span className="text-emerald-500">GPS</span> :
                <span className="text-amber-500">no GPS</span>}</span>
              <button className="btn-plain !py-0" onClick={() => act(() => api(`/projects/${project.id}/images/${i.id}`, { method: "DELETE" }))}>Remove</button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function ImageCard({ project, image, act }) {
  const patch = (json) => act(() => api(`/projects/${project.id}/images/${image.id}`, { method: "PATCH", json }));
  return (
    <div className="text-xs">
      <a href={imageUrl(project, image)} target="_blank">
        <img className="h-36 w-full rounded object-cover" loading="lazy" src={imageUrl(project, image, 420)} /></a>
      <div className="truncate" title={image.original_name}>{image.original_name}</div>
      <div className="text-slate-500">{image.view_method} · {Math.round((image.view_conf || 0) * 100)}%
        {image.pitch != null && ` · pitch ${image.pitch.toFixed(0)}°`}</div>
      <div className="mt-1 flex gap-1">
        <select className="field !px-1" value={VIEWS.includes(image.view) ? image.view : ""} onChange={(e) => patch({ view: e.target.value })}>
          <option value="" disabled>view?</option>
          {VIEWS.map((v) => <option key={v}>{v}</option>)}
        </select>
        <input key={image.pole_id} className="field w-24 !px-1" defaultValue={image.pole_id || ""} placeholder="POLE_001"
               title="Type a pole ID and press Enter to move the image"
               onKeyDown={(e) => e.key === "Enter" && patch({ pole_id: e.target.value })} />
        <button className="btn-plain !px-2" title={image.excluded ? "Include again" : "Exclude from the pole"}
                onClick={() => patch({ excluded: !image.excluded })}>{image.excluded ? "↺" : "✕"}</button>
      </div>
    </div>
  );
}

export function Segregate({ project, act }) {
  if (!hasOutput(project, "segregate"))
    return <p className="card">Run this stage to sort the images into Front, Close and Top and group them by pole.</p>;
  const loose = project.images.filter((i) => !i.corrupt && (!i.pole_id || i.excluded));
  return (
    <div className="space-y-3">
      {project.poles.map((p) => {
        const mine = project.images.filter((i) => i.pole_id === p.pole_id && !i.excluded && !i.corrupt);
        const extra = mine.filter((i) => !VIEWS.includes(i.role));
        return (
          <div key={p.pole_id} className="card">
            <h3 className="mb-2 font-semibold">{p.pole_id}</h3>
            <div className="grid grid-cols-3 gap-3">
              {VIEWS.map((v) => {
                const image = mine.find((i) => i.role === v);
                return (
                  <div key={v}>
                    <div className="mb-1 text-xs font-semibold uppercase text-sky-500">{v}</div>
                    {image ? <ImageCard project={project} image={image} act={act} /> :
                      <div className="grid h-36 place-items-center rounded border border-dashed border-amber-500 text-sm text-amber-500">missing</div>}
                  </div>
                );
              })}
            </div>
            {extra.length > 0 && <div className="mt-2 grid grid-cols-4 gap-2">
              {extra.map((i) => <div key={i.id}><div className="text-xs text-amber-500">extra</div><ImageCard project={project} image={i} act={act} /></div>)}
            </div>}
          </div>
        );
      })}
      {loose.length > 0 && <div className="card">
        <h3 className="mb-2 font-semibold text-amber-500">Unassigned, duplicate or excluded ({loose.length})</h3>
        <div className="grid grid-cols-4 gap-2">{loose.map((i) => <ImageCard key={i.id} project={project} image={i} act={act} />)}</div>
      </div>}
    </div>
  );
}

export function Superimpose({ project, act }) {
  const [selected, setSelected] = useState(null);
  if (!hasOutput(project, "superimpose"))
    return <p className="card">Run this stage to copy the Top-view GPS into the Front and Close images.</p>;
  const rows = project.images.filter((i) => i.gps_status).sort((a, b) => (a.pole_id + a.role).localeCompare(b.pole_id + b.role));
  const image = rows.find((i) => i.id === selected) || rows[0];
  if (!image) return <p className="card">No pole images to show.</p>;
  return (
    <div className="space-y-3">
      {project.poles.filter((p) => p.status === "blocked").map((p) => (
        <div key={p.pole_id} className="card flex items-center gap-3 border-rose-500 text-sm">
          <b>{p.pole_id} is blocked</b><span>{p.flags.join("; ")}</span>
          <button className="btn-plain ml-auto" onClick={() => act(() => api(`/projects/${project.id}/poles/${p.pole_id}/confirm`, { method: "POST" }))}>
            I checked it, accept</button>
        </div>
      ))}
      <Viewer src={imageUrl(project, image, 0, "superimposed")} />
      <div className="card overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead><tr>{["Pole ID", "Image name", "Type", "Latitude", "Longitude", "Metadata status"].map((h) => <th key={h} className="p-1">{h}</th>)}</tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={r.id} onClick={() => setSelected(r.id)}
                className={`cursor-pointer border-t border-slate-200 dark:border-slate-800 ${r.id === image.id ? "bg-sky-600/20" : ""}`}>
              {[r.pole_id, r.original_name, r.role, r.assigned_lat?.toFixed(7) ?? "-", r.assigned_lon?.toFixed(7) ?? "-", r.gps_status]
                .map((v, i) => <td key={i} className="p-1">{v}</td>)}
            </tr>))}</tbody>
        </table>
      </div>
    </div>
  );
}

export function Downloads({ project }) {
  const link = (kind, text) => <a className="btn-plain" href={`/api/projects/${project.id}/download/${kind}`}>{text}</a>;
  return (
    <div className="flex flex-wrap gap-2">
      {project.outputs.report && link("report", "Full report (.xlsx)")}
      {project.outputs.import && link("import", "Import sheet (.xlsx)")}
      {project.outputs.gps_csv && link("gps_csv", "GPS validation (.csv)")}
      {hasOutput(project, "connect") && link("geojson", "Connections (.geojson)")}
    </div>
  );
}

export function Attributes({ project, act }) {
  const [pole, setPole] = useState(null);
  const [rows, setRows] = useState([]);
  const [filter, setFilter] = useState("all");
  const current = project.poles.find((p) => p.pole_id === pole) || project.poles[0];

  useEffect(() => {
    if (!current || !hasOutput(project, "vlm")) return;
    api(`/projects/${project.id}/poles/${current.pole_id}/attributes`).then(setRows).catch(() => setRows([]));
  }, [project, current?.pole_id]);

  if (!hasOutput(project, "vlm"))
    return <p className="card">Run this stage to send each pole's three images to the VLM and fill the Excel columns.</p>;
  if (!current) return <p className="card">No poles.</p>;
  const save = (name, value) => act(() => api(`/projects/${project.id}/poles/${current.pole_id}/attributes`, { method: "PATCH", json: { name, value } }));
  const shown = rows.filter((r) => filter === "all" || (filter === "check" ? r.review : filter === "filled" ? r.value != null : r.value == null))
    .sort((a, b) => (PRIORITY.indexOf(b.name) >= 0) - (PRIORITY.indexOf(a.name) >= 0));
  const images = project.images.filter((i) => i.pole_id === current.pole_id && VIEWS.includes(i.role) && !i.excluded);
  return (
    <div className="space-y-3">
      <Downloads project={project} />
      <div className="flex flex-wrap items-center gap-2 text-sm">
        {project.poles.map((p) => (
          <button key={p.pole_id} className={p.pole_id === current.pole_id ? "btn-primary" : "btn-plain"} onClick={() => setPole(p.pole_id)}>
            {p.pole_id} · {p.vlm_status}{p.review ? ` · ${p.review} to check` : ""}</button>
        ))}
        <select className="field ml-auto" value={filter} onChange={(e) => setFilter(e.target.value)}>
          <option value="all">all columns</option><option value="check">to check</option>
          <option value="filled">filled</option><option value="empty">empty</option>
        </select>
      </div>
      <div className="grid grid-cols-3 gap-2">
        {images.map((i) => <a key={i.id} href={imageUrl(project, i)} target="_blank">
          <img className="h-40 w-full rounded object-cover" src={imageUrl(project, i, 500)} />
          <div className="text-xs uppercase text-sky-500">{i.role}</div></a>)}
      </div>
      <div className="card overflow-x-auto">
        <p className="mb-2 text-xs text-slate-500">{rows.filter((r) => r.value != null).length} of {rows.length} columns filled.
          Edit a value and press Enter; your entry is kept when the VLM runs again. ★ = priority attributes.</p>
        <table className="w-full text-left text-xs">
          <thead><tr>{["Column", "Value", "Confidence", "Filled by", "Source image", "Remarks"].map((h) => <th key={h} className="p-1">{h}</th>)}</tr></thead>
          <tbody>{shown.map((r) => (
            <tr key={current.pole_id + r.name} className={`border-t border-slate-200 dark:border-slate-800 ${r.review ? "bg-amber-500/15" : ""}`}>
              <td className="p-1 font-medium">{PRIORITY.includes(r.name) && "★ "}{r.name}</td>
              <td className="p-1">
                <input key={String(r.value)} className="field w-44" defaultValue={r.value ?? ""} list={r.allowed.length ? `dl-${r.name}` : undefined}
                       onKeyDown={(e) => e.key === "Enter" && save(r.name, e.target.value)} />
                {r.allowed.length > 0 && <datalist id={`dl-${r.name}`}>{r.allowed.map((a) => <option key={a} value={a} />)}</datalist>}
              </td>
              <td className="p-1">{r.confidence != null ? r.confidence.toFixed(2) : ""}</td>
              <td className="p-1">{r.value != null ? r.origin : ""}</td>
              <td className="p-1">{r.source_image}</td>
              <td className="p-1">{r.remarks}</td>
            </tr>))}</tbody>
        </table>
      </div>
    </div>
  );
}

export function Connect({ project }) {
  if (!hasOutput(project, "connect")) return <p className="card">Run this stage to link the poles with your substation.py logic.</p>;
  return (
    <div className="space-y-3">
      <Downloads project={project} />
      <LinkMap project={project} />
    </div>
  );
}
