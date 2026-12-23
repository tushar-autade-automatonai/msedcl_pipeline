import { useCallback, useEffect, useState } from "react";
import { api, LATER, STAGE_TITLES, STATUS_STYLE } from "./api.js";
import { DetectionList, Detections, Gps, Preprocess, Segregate, Upload } from "./stages.jsx";

export default function App() {
  const query = new URLSearchParams(location.search);
  const [dark, setDark] = useState(localStorage.theme !== "light");
  const [projects, setProjects] = useState([]);
  const [project, setProject] = useState(null);
  const [stage, setStage] = useState(query.get("stage") || "upload");
  const [selected, setSelected] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    localStorage.theme = dark ? "dark" : "light";
  }, [dark]);

  const load = useCallback(async (id) => {
    setProject(await api(`/projects/${id}`));
    localStorage.project = id;
  }, []);

  useEffect(() => {
    (async () => {
      const list = await api("/projects");
      setProjects(list);
      const wanted = query.get("project") || localStorage.project;
      const found = list.find((p) => p.id === wanted) || list[0];
      if (found) await load(found.id);
    })().catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    if (!project?.busy) return;
    const timer = setInterval(() => load(project.id).catch(() => {}), 1000);
    return () => clearInterval(timer);
  }, [project?.busy, project?.id]);

  const act = async (call) => {
    setError("");
    try {
      const data = await call();
      setProject(data);
      if (data.skipped?.length) setError(`Skipped unsupported files: ${data.skipped.join(", ")}`);
      return data;
    } catch (e) {
      setError(e.message);
    }
  };
  const create = async () => {
    const name = prompt("Project name", "Survey");
    if (name === null) return;
    const data = await act(() => api("/projects", { method: "POST", json: { name } }));
    if (data) { setProjects(await api("/projects")); localStorage.project = data.id; setStage("upload"); }
  };

  const order = project?.order || Object.keys(STAGE_TITLES);
  const index = order.indexOf(stage);
  const info = project?.stages[stage];
  const approved = project ? order.filter((s) => project.stages[s].status === "Approved").length : 0;
  const unlocked = project && (index === 0 || project.stages[order[index - 1]].status === "Approved");
  const call = (action, json) => act(() => api(`/projects/${project.id}/stages/${stage}/${action}`, { method: "POST", json }));
  const images = project ? Object.values(project.images).filter((i) => !i.corrupt) : [];
  const current = images.find((i) => i.id === selected) || images.find((i) => i.detections);

  return (
    <div className="flex h-screen flex-col bg-slate-100 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      <header className="flex flex-wrap items-center gap-4 border-b border-slate-200 bg-white px-4 py-2 dark:border-slate-800 dark:bg-slate-900">
        <div className="font-bold text-sky-500">MSEDCL · AI + GIS Pipeline <span className="text-xs font-normal text-slate-500">demo</span></div>
        <select className="field" value={project?.id || ""} onChange={(e) => load(e.target.value)}>
          {!project && <option value="">no project</option>}
          {projects.map((p) => <option key={p.id} value={p.id}>{p.name} · {p.created.replace("T", " ")}</option>)}
        </select>
        <button className="btn-plain" onClick={create}>New project</button>
        {project && <span className="text-sm">{Object.keys(project.images).length} images · {Object.keys(project.srt).length} SRT</span>}
        <div className="ml-auto flex items-center gap-3">
          <div className="w-48">
            <div className="h-2 overflow-hidden rounded bg-slate-300 dark:bg-slate-700">
              <div className="h-2 bg-emerald-500" style={{ width: `${(approved / order.length) * 100}%` }} />
            </div>
            <div className="text-xs text-slate-500">{approved}/{order.length} approved ·{" "}
              {project ? order.filter((s) => project.stages[s].status === "Failed").length : 0} failed</div>
          </div>
          <button className="btn-plain" onClick={() => setDark(!dark)}>{dark ? "Light" : "Dark"} mode</button>
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        <nav className="w-60 shrink-0 overflow-y-auto border-r border-slate-200 bg-white p-2 dark:border-slate-800 dark:bg-slate-900">
          {order.map((name, n) => (
            <button key={name} onClick={() => setStage(name)}
                    className={`mb-1 flex w-full items-center gap-2 rounded-md p-2 text-left text-sm ${stage === name ? "bg-sky-600/20" : "hover:bg-slate-500/10"}`}>
              <span className={`grid h-6 w-6 shrink-0 place-items-center rounded-full text-xs text-white ${STATUS_STYLE[project?.stages[name].status || "Pending"]}`}>{n + 1}</span>
              <span><span className="block">{STAGE_TITLES[name]}</span>
                <span className="text-xs text-slate-500">{project?.stages[name].status || "Pending"}{project?.stages[name].stale ? " · outdated" : ""}</span></span>
            </button>
          ))}
          <div className="mt-3 border-t border-slate-200 pt-2 text-xs text-slate-500 dark:border-slate-800">
            After you approve the demo:
            {LATER.map((t, n) => <div key={t} className="p-1 opacity-60">🔒 {order.length + n + 1}. {t}</div>)}
          </div>
        </nav>

        <main className="min-w-0 flex-1 overflow-y-auto p-4">
          {error && <div className="mb-3 rounded-md bg-rose-600 px-3 py-2 text-sm text-white">{error}</div>}
          {!project ? <p className="card">Create a project to begin.</p> : (
            <>
              <div className="mb-3 flex flex-wrap items-center gap-2">
                <h1 className="mr-2 text-lg font-semibold">{index + 1}. {STAGE_TITLES[stage]}</h1>
                <span className={`rounded px-2 py-0.5 text-xs text-white ${STATUS_STYLE[info.status]}`}>{info.status}</span>
                <span className="text-sm text-slate-500">{info.message}
                  {info.status === "Processing" && ` ${info.progress[0]}/${info.progress[1]}`}</span>
              </div>
              <div className="card mb-3 flex flex-wrap items-center gap-2">
                <button className="btn-plain" disabled={index === 0} onClick={() => setStage(order[index - 1])}>← Back</button>
                <button className="btn-primary" disabled={!unlocked || project.busy} onClick={() => call("run")}>
                  {info.status === "Pending" ? "Run processing" : "Reprocess"}</button>
                <button className="btn-ok" disabled={info.status !== "Awaiting Validation" || project.busy || (stage === "segregate" &&
                  images.some((i) => i.review === "approved" && (i.detections || []).some((d) => !project.categories_approved.includes(d.cls))))}
                  onClick={() => call("approve")}>Approve</button>
                <button className="btn-no" disabled={!["Awaiting Validation", "Approved"].includes(info.status) || project.busy}
                        onClick={() => call("reject", { reason: prompt("Reason for rejection (optional)") || "" })}>Reject</button>
                {info.status === "Approved" && index < order.length - 1 &&
                  <button className="btn-primary ml-auto" onClick={() => setStage(order[index + 1])}>Continue to {STAGE_TITLES[order[index + 1]]} →</button>}
                {info.status === "Approved" && index === order.length - 1 &&
                  <span className="ml-auto text-sm text-emerald-500">All demo stages approved.</span>}
                {!unlocked && <span className="text-sm text-amber-500">Approve “{STAGE_TITLES[order[index - 1]]}” first.</span>}
              </div>
              {stage === "preprocess" && (
                <label className="mb-3 flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={project.settings.enhance}
                         onChange={(e) => setProject({ ...project, settings: { ...project.settings, enhance: e.target.checked } })} />
                  Contrast enhancement (CLAHE); press Run/Reprocess to apply
                  <button className="btn-plain" disabled={!unlocked || project.busy} onClick={() => call("run", { enhance: project.settings.enhance })}>Apply</button>
                </label>
              )}
              {stage === "detect" && (
                <div className="mb-3 flex flex-wrap items-center gap-3 text-sm">
                  <span>Confidence threshold {project.settings.confidence.toFixed(2)}</span>
                  <input type="range" min="0.05" max="0.9" step="0.05" value={project.settings.confidence}
                         onChange={(e) => setProject({ ...project, settings: { ...project.settings, confidence: +e.target.value } })} />
                  <button className="btn-plain" disabled={!unlocked || project.busy} onClick={() => call("run", { confidence: project.settings.confidence })}>Detect at this threshold</button>
                  <span className={project.model.configured ? "text-slate-500" : "text-rose-500"}>
                    {project.model.configured ? `Model: ${project.model.path.split("/").slice(-3).join("/")}` : project.model.message}</span>
                </div>
              )}
              {stage === "upload" && <Upload project={project} act={act} />}
              {stage === "preprocess" && <Preprocess project={project} />}
              {(stage === "detect" || stage === "superimpose") &&
                <Detections key={stage} project={project} stage={stage} selected={selected} select={setSelected} act={act} />}
              {stage === "segregate" && <Segregate project={project} act={act} />}
              {stage === "gps" && <Gps project={project} />}
            </>
          )}
        </main>

        {project && (
          <aside className="hidden w-72 shrink-0 space-y-4 overflow-y-auto border-l border-slate-200 bg-white p-3 lg:block dark:border-slate-800 dark:bg-slate-900">
            <div>
              <h3 className="mb-1 font-semibold">Processing information</h3>
              <p className="text-sm">Status: {info.status}<br />Updated: {info.updated?.replace("T", " ") || "never"}</p>
            </div>
            <div>
              <h3 className="mb-1 font-semibold">Detection summary</h3>
              {Object.entries(project.colors).map(([name, color]) => (
                <div key={name} className="flex items-center gap-2 text-sm">
                  <span className="h-3 w-3 rounded-sm" style={{ background: color }} />{name}
                  <b className="ml-auto">{images.reduce((n, i) => n + (i.detections || []).filter((d) => d.cls === name).length, 0)}</b>
                </div>
              ))}
            </div>
            {(stage === "detect" || stage === "superimpose") &&
              <DetectionList project={project} image={current} stage={stage} act={act} />}
          </aside>
        )}
      </div>
    </div>
  );
}
