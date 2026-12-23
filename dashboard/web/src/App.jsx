import { useCallback, useEffect, useState } from "react";
import { api, STAGE_TITLES, STATUS_STYLE } from "./api.js";
import { Attributes, Connect, Segregate, Superimpose, Upload } from "./stages.jsx";

const VIEW = { upload: Upload, segregate: Segregate, superimpose: Superimpose, vlm: Attributes, connect: Connect };

export default function App() {
  const query = new URLSearchParams(location.search);
  const [dark, setDark] = useState(localStorage.theme !== "light");
  const [projects, setProjects] = useState([]);
  const [project, setProject] = useState(null);
  const [stage, setStage] = useState(VIEW[query.get("stage")] ? query.get("stage") : "upload");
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

  const running = project && Object.keys(project.stages).find((s) => project.stages[s].status === "Processing");
  useEffect(() => { if (running) setStage(running); }, [running]); // follow an unattended run

  const act = async (call) => {
    setError("");
    try {
      const data = await call();
      setProject(data);
      if (data.skipped?.length) setError(`Skipped: ${data.skipped.join(", ")}`);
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
  const setting = (json) => act(() => api(`/projects/${project.id}/settings`, { method: "PATCH", json }));
  const Body = VIEW[stage];

  return (
    <div className="flex h-screen flex-col bg-slate-100 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      <header className="flex flex-wrap items-center gap-4 border-b border-slate-200 bg-white px-4 py-2 dark:border-slate-800 dark:bg-slate-900">
        <div className="font-bold text-sky-500">MSEDCL Pole Mapping</div>
        <select className="field" value={project?.id || ""} onChange={(e) => load(e.target.value)}>
          {!project && <option value="">no project</option>}
          {projects.map((p) => <option key={p.id} value={p.id}>{p.name} · {p.created.replace("T", " ")}</option>)}
        </select>
        <button className="btn-plain" onClick={create}>New project</button>
        {project && <label className="text-sm">Excel template{" "}
          <select className="field" value={project.settings.level} disabled={project.busy} onChange={(e) => setting({ level: e.target.value })}>
            <option>LT</option><option>HT</option>
          </select></label>}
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
        <nav className="w-64 shrink-0 overflow-y-auto border-r border-slate-200 bg-white p-2 dark:border-slate-800 dark:bg-slate-900">
          {order.map((name, n) => (
            <button key={name} onClick={() => setStage(name)}
                    className={`mb-1 flex w-full items-center gap-2 rounded-md p-2 text-left text-sm ${stage === name ? "bg-sky-600/20" : "hover:bg-slate-500/10"}`}>
              <span className={`grid h-6 w-6 shrink-0 place-items-center rounded-full text-xs text-white ${STATUS_STYLE[project?.stages[name].status || "Pending"]}`}>{n + 1}</span>
              <span><span className="block">{STAGE_TITLES[name]}</span>
                <span className="text-xs text-slate-500">{project?.stages[name].status || "Pending"}{project?.stages[name].stale ? " · outdated" : ""}</span></span>
            </button>
          ))}
        </nav>

        <main className="min-w-0 flex-1 overflow-y-auto p-4">
          {error && <div className="mb-3 rounded-md bg-rose-600 px-3 py-2 text-sm text-white">{error}</div>}
          {!project ? <p className="card">Create a project to begin.</p> : (
            <>
              <div className="mb-3 flex flex-wrap items-center gap-2">
                <h1 className="mr-2 text-lg font-semibold">{index + 1}. {STAGE_TITLES[stage]}</h1>
                <span className={`rounded px-2 py-0.5 text-xs text-white ${STATUS_STYLE[info.status]}`}>{info.status}</span>
                <span className="text-sm text-slate-500">{info.message}
                  {info.status === "Processing" && info.progress[1] > 0 && ` ${info.progress[0]}/${info.progress[1]}`}</span>
              </div>
              <div className="card mb-3 flex flex-wrap items-center gap-2">
                <button className="btn-plain" disabled={index === 0} onClick={() => setStage(order[index - 1])}>← Back</button>
                <button className="btn-primary" disabled={!unlocked || project.busy} onClick={() => call("run")}>
                  {info.status === "Pending" ? "Run processing" : "Reprocess"}</button>
                <button className="btn-ok" disabled={info.status !== "Awaiting Validation" || project.busy} onClick={() => call("approve")}>Approve</button>
                <button className="btn-no" disabled={!["Awaiting Validation", "Approved"].includes(info.status) || project.busy}
                        onClick={() => call("reject", { reason: prompt("Reason for rejection (optional)") || "" })}>Reject</button>
                <button className="btn-primary" title="Runs stages 1-4 and approves 1-3 unless something needs checking"
                        disabled={project.busy || ["Awaiting Validation", "Approved"].includes(project.stages.vlm.status)}
                        onClick={() => act(() => api(`/projects/${project.id}/run-all`, { method: "POST" }))}>
                  ⚡ Run all to Excel</button>
                {stage === "vlm" && <label className="ml-3 flex items-center gap-1 text-sm">Model
                  <select className="field" value={project.vlm.selected} disabled={project.busy}
                          onChange={(e) => setting({ vlm: e.target.value })}>
                    <option value="anthropic">Claude vision ({project.vlm.anthropic}), cloud</option>
                    <option value="haiku">Claude Haiku 5.5, lowest cost, cloud</option>
                    <option value="ollama">Team Ollama ({project.vlm.ollama})</option>
                    <option value="none">None: fill by hand</option>
                  </select></label>}
                {info.status === "Approved" && index < order.length - 1 &&
                  <button className="btn-primary ml-auto" onClick={() => setStage(order[index + 1])}>Continue to {STAGE_TITLES[order[index + 1]]} →</button>}
                {info.status === "Approved" && index === order.length - 1 &&
                  <span className="ml-auto text-sm text-emerald-500">All stages approved.</span>}
                {!unlocked && <span className="text-sm text-amber-500">Approve “{STAGE_TITLES[order[index - 1]]}” first.</span>}
              </div>
              <Body project={project} act={act} />
            </>
          )}
        </main>

        {project && (
          <aside className="hidden w-72 shrink-0 space-y-4 overflow-y-auto border-l border-slate-200 bg-white p-3 xl:block dark:border-slate-800 dark:bg-slate-900">
            <div>
              <h3 className="mb-1 font-semibold">Summary</h3>
              {[["Images", project.images.length], ["Front", project.images.filter((i) => i.view === "front").length],
                ["Close", project.images.filter((i) => i.view === "close").length], ["Top", project.images.filter((i) => i.view === "top").length],
                ["Poles", project.poles.length], ["Blocked poles", project.poles.filter((p) => p.status === "blocked").length],
                ["Values to check", project.poles.reduce((n, p) => n + p.review, 0)]].map(([k, v]) => (
                <div key={k} className="flex text-sm">{k}<b className="ml-auto">{v}</b></div>
              ))}
            </div>
            <div>
              <h3 className="mb-1 font-semibold">Warnings and errors ({project.issues.length})</h3>
              {project.issues.slice(0, 30).map((i, n) => (
                <p key={n} className={`mb-1 text-xs ${i.severity === "error" ? "text-rose-500" : "text-amber-500"}`}>
                  {i.pole_id && <b>{i.pole_id} </b>}{i.message}</p>
              ))}
            </div>
          </aside>
        )}
      </div>
    </div>
  );
}
