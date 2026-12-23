const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const base = () => `/api/projects/${encodeURIComponent($("#project").value.trim())}`;
let offset = 0, total = 0, wasRunning = false;
const PAGE = 20;

async function api(url, options = {}) {
  if (options.json) {
    options.body = JSON.stringify(options.json);
    options.headers = { "Content-Type": "application/json" };
  }
  const r = await fetch(url, options);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || r.statusText);
  return data;
}
const say = (text) => { $("#message").textContent = text; };
const guard = (fn) => async (...a) => { try { await fn(...a); } catch (e) { say("Error: " + e.message); } };

const wanted = new URLSearchParams(location.search).get("project");
if (wanted) $("#project").value = wanted;

async function loadTemplates() {
  const names = await api("/api/templates");
  $("#template").innerHTML = names.map((n) => `<option ${n === "LT_template.xlsx" ? "selected" : ""}>${esc(n)}</option>`).join("");
}

async function upload() {
  const files = [...$("#files").files, ...$("#folder").files].filter((f) => /\.(jpe?g|png|zip|srt)$/i.test(f.name));
  const totals = { added: 0, duplicate: 0, skipped: 0, failed: 0 };
  const bar = $("#bar");
  bar.hidden = !files.length;
  bar.max = files.length;
  for (let i = 0; i < files.length; i += 10) {   // small requests survive large batches
    const form = new FormData();
    files.slice(i, i + 10).forEach((f) => form.append("files", f, f.webkitRelativePath || f.name));
    const r = await api(`${base()}/upload`, { method: "POST", body: form });
    for (const k in totals) totals[k] += r[k];
    bar.value = i + 10;
    say(`Uploading… ${Math.min(i + 10, files.length)}/${files.length}`);
  }
  bar.hidden = true;
  if (files.length) say(`Uploaded: ${totals.added} new, ${totals.duplicate} duplicate, ${totals.failed} failed`);
  $("#files").value = $("#folder").value = "";
}

async function run() {
  await api(`${base()}/run`, { method: "POST", json: { template: $("#template").value, use_vlm: $("#useVlm").checked } });
  wasRunning = true;
  await refreshStatus();
}

async function refreshStatus() {
  const { run: state, stats, errors } = await api(`${base()}/status`);
  $("#go").disabled = $("#rerun").disabled = state.running;
  const vlm = state.results?.vlm;
  $("#runState").innerHTML = `<b>${state.running ? "Running" : "Pipeline"}:</b> ${esc(state.stage)} ${esc(state.progress)}`
    + (state.error || vlm?.error ? ` <span class="flags">${esc(state.error || vlm.error)}</span>` : "");
  const gpsOk = (stats.gps["Assigned & Verified"] || 0);
  const gpsBad = (stats.gps["Write Failed"] || 0) + (stats.gps["Missing Top GPS"] || 0);
  const tiles = [["Uploaded images", stats.total_images], ["Front views", stats.front], ["Close views", stats.close],
    ["Top views", stats.top], ["Unclassified", stats.unknown_view], ["Corrupt", stats.corrupt_images],
    ["Poles identified", stats.poles], ["Poles processed", stats.poles_processed],
    ["Failed / blocked groups", stats.failed_groups], ["GPS verified", gpsOk], ["GPS problems", gpsBad],
    ["VLM done / failed", `${stats.vlm.done || 0} / ${stats.vlm.failed || 0}`],
    ["Excel", stats.outputs ? `${stats.outputs.rows_in_import} rows` : "not yet"],
    ["Attributes to verify", stats.attributes_to_verify]];
  $("#tiles").innerHTML = tiles.map(([k, v]) => `<div class="tile"><b>${esc(v)}</b><span>${k}</span></div>`).join("");
  $("#errors").innerHTML = errors.map((e) => `<tr><td>${esc(e.stage)}</td><td>${esc(e.severity)}</td>`
    + `<td>${esc(e.pole_id)}</td><td>${esc(e.message)}</td></tr>`).join("") || "<tr><td>None</td></tr>";
  if (wasRunning && !state.running) await refreshPoles();
  wasRunning = state.running;
}

function shot(img) {
  const opts = ["front", "close", "top"].map((v) => `<option ${img.view === v ? "selected" : ""}>${v}</option>`).join("");
  return `<div class="shot" data-id="${esc(img.id)}">
    <img loading="lazy" src="${base()}/thumb/${esc(img.id)}" title="${esc(img.original_name)}">
    <div>${esc(img.original_name)}<br><small>${esc(img.role)} · ${Math.round((img.view_conf || 0) * 100)}% ${esc(img.view_method)}</small></div>
    <select data-edit="view">${img.view === "unknown" ? "<option selected disabled>unknown</option>" : ""}${opts}</select>
    <input data-edit="pole_id" placeholder="move to POLE_…">
    <label><input type="checkbox" data-edit="excluded" ${img.excluded ? "checked" : ""}> exclude</label></div>`;
}

async function refreshPoles() {
  const data = await api(`${base()}/poles?only_issues=${$("#onlyIssues").checked}&offset=${offset}&limit=${PAGE}`);
  total = data.total;
  $("#page").textContent = `${total ? offset + 1 : 0}–${Math.min(offset + PAGE, total)} of ${total}`;
  let html = data.poles.map((p) => `<div class="pole" data-pole="${esc(p.pole_id)}">
    <div class="row"><b>${esc(p.pole_id)}</b><span>${esc(p.status)} · VLM ${esc(p.vlm_status)} · ${esc(p.lat)}, ${esc(p.lon)}</span>
    <button class="alt" data-act="attributes">Attributes (${p.review_count} to verify)</button>
    ${p.status === "blocked" ? '<button class="alt" data-act="confirm">Accept as-is</button>' : ""}</div>
    <div class="flags">${JSON.parse(p.flags || "[]").map(esc).join(" · ")}</div>
    <div class="shots">${p.images.map(shot).join("")}</div></div>`).join("");
  if (data.unassigned.length) html += `<h2>Unassigned / excluded images</h2><div class="shots">${data.unassigned.map(shot).join("")}</div>`;
  $("#poles").innerHTML = html || "<p>Nothing to review.</p>";
}

async function showAttributes(poleId) {
  const rows = await api(`${base()}/poles/${poleId}/attributes`);
  $("#dialogTitle").textContent = poleId;
  $("#dialogBody").innerHTML = `<p>Edit a value and press Enter. Highlighted rows need checking.</p><table>
    <tr><th>Attribute</th><th>Value</th><th>Confidence</th><th>Source</th><th>Remarks</th></tr>
    ${rows.map((r) => `<tr class="${r.review ? "review" : ""}"><td>${esc(r.name)}</td>
      <td><input data-attr="${esc(r.name)}" data-pole="${esc(poleId)}" value="${esc(r.value)}"></td>
      <td>${(r.confidence || 0).toFixed(2)}</td><td>${esc(r.source_image)}</td><td>${esc(r.remarks)}</td></tr>`).join("")}
    </table>${rows.length ? "" : "<p>No VLM results for this pole yet.</p>"}`;
  $("#dialog").showModal();
}

$("#poles").addEventListener("click", guard(async (e) => {
  const card = e.target.closest(".pole");
  if (e.target.tagName === "IMG") {
    $("#dialogTitle").textContent = e.target.title;
    $("#dialogBody").innerHTML = `<img src="${e.target.src}?size=2400">`;
    $("#dialog").showModal();
  } else if (e.target.dataset.act === "attributes") {
    await showAttributes(card.dataset.pole);
  } else if (e.target.dataset.act === "confirm") {
    await api(`${base()}/poles/${card.dataset.pole}/confirm`, { method: "POST" });
    say(`${card.dataset.pole} accepted. Press "Run again".`);
  }
}));
$("#poles").addEventListener("change", guard(async (e) => {
  const key = e.target.dataset.edit;
  if (!key) return;
  const value = key === "excluded" ? e.target.checked : e.target.value;
  await api(`${base()}/images/${e.target.closest(".shot").dataset.id}`, { method: "PATCH", json: { [key]: value } });
  say('Saved. Press "Run again" to apply.');
}));
$("#dialogBody").addEventListener("change", guard(async (e) => {
  if (!e.target.dataset.attr) return;
  await api(`${base()}/poles/${e.target.dataset.pole}/attributes`,
    { method: "PATCH", json: { name: e.target.dataset.attr, value: e.target.value } });
  e.target.closest("tr").classList.remove("review");
  say('Saved. Press "Rebuild Excel".');
}));
$("#go").onclick = guard(async () => { $("#go").disabled = true; try { await upload(); await run(); } finally { $("#go").disabled = false; } });
$("#rerun").onclick = guard(run);
$("#regen").onclick = guard(async () => { const r = await api(`${base()}/excel`, { method: "POST" }); say(`Excel rebuilt: ${r.rows_in_import} rows`); await refreshStatus(); });
$("#feeder").onchange = guard(async (e) => {
  const form = new FormData(); form.append("file", e.target.files[0]);
  const r = await api(`${base()}/feeder-info`, { method: "POST", body: form }); say(`Feeder info saved (${r.columns} columns)`);
});
$("#newTemplate").onchange = guard(async (e) => {
  const form = new FormData(); form.append("file", e.target.files[0]);
  const r = await api("/api/templates", { method: "POST", body: form });
  await loadTemplates(); $("#template").value = r.name; say("Template added");
});
document.querySelectorAll("[data-dl]").forEach((b) => b.onclick = () => { location.href = `${base()}/download/${b.dataset.dl}`; });
$("#refresh").onclick = guard(refreshPoles);
$("#onlyIssues").onchange = guard(async () => { offset = 0; await refreshPoles(); });
$("#prev").onclick = guard(async () => { offset = Math.max(0, offset - PAGE); await refreshPoles(); });
$("#next").onclick = guard(async () => { if (offset + PAGE < total) offset += PAGE; await refreshPoles(); });
$("#project").onchange = guard(async () => { offset = 0; await refreshStatus(); await refreshPoles(); });
$("#close").onclick = () => $("#dialog").close();
setInterval(guard(refreshStatus), 3000);
guard(async () => { await loadTemplates(); await refreshStatus(); await refreshPoles(); })();
