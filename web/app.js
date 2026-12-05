/* BSK-Cloud web UI: scenario builder, job/sweep status pages, Plotly result plots.
 * Plain JS, no build step. Talks to the REST API with an X-API-Key header. */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const view = $("#view");
const TERMINAL = new Set(["DONE", "FAILED", "CANCELLED"]);
let viewToken = 0; // incremented on navigation; stale pollers stop themselves
const cache = { templates: null, schemas: {} };

// ------------------------------------------------------------------ helpers

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function h(html) { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstElementChild; }
function fmt(v, digits = 4) {
  if (v === null || v === undefined) return "–";
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (typeof v === "number") {
    if (Number.isInteger(v)) return v.toLocaleString();
    const a = Math.abs(v);
    return (a !== 0 && (a < 1e-3 || a >= 1e6)) ? v.toExponential(3) : v.toPrecision(digits).replace(/\.?0+$/, "");
  }
  if (Array.isArray(v)) return v.map(x => fmt(x, 3)).join(", ");
  return String(v);
}
function fmtTime(s) {
  if (s === null || s === undefined) return "–";
  if (s < 1) return (s * 1000).toFixed(0) + " ms";
  if (s < 120) return s.toFixed(2) + " s";
  return (s / 60).toFixed(1) + " min";
}
function badge(status) { return `<span class="badge ${esc(status)}">${esc(status)}</span>`; }
function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (bad ? " bad" : "");
  clearTimeout(t._timer); t._timer = setTimeout(() => t.classList.add("hidden"), 5000);
}
function shortId(id) { return id ? id.slice(0, 8) : ""; }
function ago(iso) {
  if (!iso) return "";
  const d = (Date.now() - new Date(iso).getTime()) / 1000;
  if (d < 60) return Math.round(d) + "s ago";
  if (d < 3600) return Math.round(d / 60) + "m ago";
  if (d < 86400) return Math.round(d / 3600) + "h ago";
  return new Date(iso).toLocaleString();
}

// ------------------------------------------------------------------ API

function apiKey() { return localStorage.getItem("bskApiKey") || ""; }

async function api(path, opts = {}) {
  const headers = { "Accept": "application/json", ...(opts.headers || {}) };
  if (apiKey()) headers["X-API-Key"] = apiKey();
  if (opts.body && typeof opts.body !== "string") { headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(opts.body); }
  const res = await fetch(path, { ...opts, headers });
  let data = null;
  const text = await res.text();
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) {
    if (res.status === 401) openKeyDialog();
    const err = new Error(detailText(data) || res.statusText);
    err.status = res.status; err.data = data;
    throw err;
  }
  return data;
}

function detailText(data) {
  if (!data) return "";
  const d = data.detail ?? data;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map(e => `${(e.loc || []).filter(x => x !== "body").join(".")}: ${e.msg}`).join("\n");
  if (d.message) {
    const runs = (d.invalid_runs || []).slice(0, 3).map(r => `run ${r.run_index}: ` + r.errors.map(e => `${e.loc} ${e.msg}`).join("; "));
    return [d.message, ...runs].join("\n");
  }
  return JSON.stringify(d);
}

async function templates() {
  if (!cache.templates) cache.templates = await api("/api/v1/templates");
  return cache.templates;
}
async function templateSchema(name) {
  if (!cache.schemas[name]) cache.schemas[name] = await api(`/api/v1/templates/${name}`);
  return cache.schemas[name];
}

// ------------------------------------------------------------------ key dialog

function openKeyDialog() {
  const d = $("#keyDialog");
  if (d.open) return;
  $("#keyInput").value = apiKey();
  d.showModal();
}
$("#keyBtn").addEventListener("click", openKeyDialog);
$("#keyDialog").addEventListener("close", () => {
  if ($("#keyDialog").returnValue === "ok") {
    localStorage.setItem("bskApiKey", $("#keyInput").value.trim());
    refreshWhoami(); route();
  }
});
async function refreshWhoami() {
  try { const me = await api("/api/v1/me"); $("#whoami").textContent = `${me.name} · ${me.active_jobs} active`; }
  catch { $("#whoami").textContent = "not signed in"; }
}

// ------------------------------------------------------------------ router

const routes = [
  [/^#\/new(?:\/(\w+))?$/, newView],
  [/^#\/job\/([\w-]+)$/, jobView],
  [/^#\/sweep\/([\w-]+)$/, sweepView],
  [/^#\/jobs$/, jobsView],
  [/^#\/sweeps$/, sweepsView],
  [/^#\/scenarios$/, scenariosView],
  [/^#\/system$/, systemView],
];

function route() {
  viewToken++;
  const hash = location.hash || "#/new";
  for (const [re, fn] of routes) {
    const m = hash.match(re);
    if (m) {
      $$("[data-nav]").forEach(a => a.classList.toggle("active", hash.startsWith("#/" + a.dataset.nav)));
      fn(...m.slice(1)).catch(err => { view.innerHTML = `<div class="panel errors">${esc(err.message)}</div>`; });
      return;
    }
  }
  location.hash = "#/new";
}
window.addEventListener("hashchange", route);

function poll(fn, intervalMs) {
  const token = viewToken;
  const tick = async () => {
    if (token !== viewToken) return;
    let again = true;
    try { again = await fn(); } catch (e) { console.warn(e); }
    if (again !== false && token === viewToken) setTimeout(tick, intervalMs);
  };
  tick();
}

// ------------------------------------------------------------------ schema-driven form

function resolve(schema, root) {
  if (!schema) return {};
  if (schema.$ref) return resolve(root.$defs[schema.$ref.split("/").pop()], root);
  if (schema.allOf && schema.allOf.length === 1) return { ...resolve(schema.allOf[0], root), description: schema.description };
  if (schema.anyOf) {
    const nonNull = schema.anyOf.filter(s => s.type !== "null");
    if (nonNull.length === 1) return { ...resolve(nonNull[0], root), nullable: true, description: schema.description };
  }
  return schema;
}

function buildFields(defaults, schema, root, prefix, container) {
  const leaves = h(`<div class="fields"></div>`);
  const groups = [];
  for (const [key, value] of Object.entries(defaults)) {
    if (!prefix && (key === "template")) continue;
    const path = prefix ? `${prefix}.${key}` : key;
    const propSchema = resolve((schema.properties || {})[key], root);
    const desc = ((schema.properties || {})[key] || {}).description || propSchema.description || "";
    if (value && typeof value === "object" && !Array.isArray(value)) {
      const fs = h(`<fieldset><legend>${esc(key.replace(/_/g, " "))}</legend></fieldset>`);
      buildFields(value, propSchema, root, path, fs);
      groups.push(fs);
      continue;
    }
    leaves.appendChild(leafField(path, key, value, propSchema, desc));
  }
  if (leaves.children.length) container.appendChild(leaves);
  groups.forEach(g => container.appendChild(g));
}

function leafField(path, key, value, s, desc) {
  const label = `<label title="${esc(desc)}">${esc(key)}</label>`;
  const type = s.type || (Array.isArray(value) ? "array" : typeof value === "boolean" ? "boolean" : typeof value === "number" ? "number" : "string");
  if (s.enum) {
    const opts = s.enum.map(o => `<option ${o === value ? "selected" : ""}>${esc(o)}</option>`).join("");
    return h(`<div class="field">${label}<select data-path="${path}" data-kind="enum">${opts}</select></div>`);
  }
  if (type === "boolean") {
    return h(`<div class="field check"><input type="checkbox" data-path="${path}" data-kind="bool" ${value ? "checked" : ""}> ${label}</div>`);
  }
  if (type === "array") {
    const v = value === null || value === undefined ? "" : value.join(", ");
    return h(`<div class="field">${label}<input type="text" data-path="${path}" data-kind="array" data-nullable="${!!s.nullable}" value="${esc(v)}" placeholder="comma separated"></div>`);
  }
  if (type === "number" || type === "integer") {
    const v = value === null || value === undefined ? "" : value;
    return h(`<div class="field">${label}<input type="number" step="any" data-path="${path}" data-kind="${type}" data-nullable="${!!s.nullable}" value="${esc(v)}" ${s.nullable ? 'placeholder="(default)"' : ""}></div>`);
  }
  return h(`<div class="field">${label}<input type="text" data-path="${path}" data-kind="string" value="${esc(value ?? "")}"></div>`);
}

function setPath(obj, path, value) {
  const parts = path.split(".");
  let cur = obj;
  parts.slice(0, -1).forEach(p => { cur[p] = cur[p] ?? {}; cur = cur[p]; });
  cur[parts[parts.length - 1]] = value;
}

function readForm(form, template) {
  const out = { template };
  $$("[data-path]", form).forEach(el => {
    const kind = el.dataset.kind, nullable = el.dataset.nullable === "true";
    let v;
    if (kind === "bool") v = el.checked;
    else if (kind === "number" || kind === "integer") {
      v = el.value === "" ? (nullable ? null : NaN) : Number(el.value);
      if (kind === "integer" && v !== null) v = Math.round(v);
    } else if (kind === "array") {
      v = el.value.trim() === "" ? (nullable ? null : []) : el.value.split(",").map(x => Number(x.trim()));
    } else v = el.value;
    setPath(out, el.dataset.path, v);
  });
  return out;
}

function fillForm(form, scenario, prefix = "") {
  for (const [k, v] of Object.entries(scenario)) {
    const path = prefix ? `${prefix}.${k}` : k;
    if (v && typeof v === "object" && !Array.isArray(v)) { fillForm(form, v, path); continue; }
    const el = form.querySelector(`[data-path="${path}"]`);
    if (!el) continue;
    if (el.dataset.kind === "bool") el.checked = !!v;
    else if (el.dataset.kind === "array") el.value = v === null ? "" : v.join(", ");
    else el.value = v ?? "";
  }
}

function numericPaths(obj, prefix = "") {
  const out = [];
  for (const [k, v] of Object.entries(obj)) {
    if (!prefix && k === "template") continue;
    const p = prefix ? `${prefix}.${k}` : k;
    if (typeof v === "number") out.push(p);
    else if (Array.isArray(v)) v.forEach((x, i) => { if (typeof x === "number") out.push(`${p}.${i}`); });
    else if (v && typeof v === "object") out.push(...numericPaths(v, p));
  }
  return out;
}

// ------------------------------------------------------------------ new simulation

async function newView(templateName) {
  const tpls = await templates();
  const name = templateName || sessionStorage.getItem("bskTemplate") || "attitude_rw";
  const tpl = tpls.find(t => t.name === name) || tpls[0];
  sessionStorage.setItem("bskTemplate", tpl.name);
  const info = await templateSchema(tpl.name);
  const loaded = sessionStorage.getItem("bskLoadScenario");
  sessionStorage.removeItem("bskLoadScenario");

  view.innerHTML = "";
  const page = h(`<div>
    <h1>New simulation</h1>
    <div class="grid two">
      <div>
        <div class="panel">
          <div class="row" style="margin-bottom:10px">
            <label class="muted">Template</label>
            <select id="tplSelect">${tpls.map(t => `<option value="${t.name}" ${t.name === tpl.name ? "selected" : ""}>${t.name}</option>`).join("")}</select>
            <span class="spacer"></span>
            <button class="ghost" id="resetBtn">Reset to defaults</button>
            <button class="ghost" id="jsonBtn">Edit JSON</button>
          </div>
          <p class="muted" style="margin-top:0">${esc(tpl.description)}</p>
          <form id="scenarioForm" onsubmit="return false"></form>
          <div id="jsonBox" class="hidden"><textarea id="jsonText" rows="22"></textarea>
            <div class="row" style="margin-top:6px"><button class="ghost" id="jsonApply">Apply JSON to form</button></div></div>
        </div>
      </div>
      <div>
        <div class="panel">
          <h2>Single run</h2>
          <div class="row"><label class="muted">Seed</label><input id="seed" type="number" placeholder="random">
            <span class="spacer"></span>
            <button class="ghost" id="validateBtn">Validate</button>
            <button id="runBtn">Run simulation</button></div>
          <div id="validation" style="margin-top:10px"></div>
          <div class="row" style="margin-top:10px">
            <input id="saveName" type="text" placeholder="scenario name" style="flex:1">
            <button class="ghost" id="saveBtn">Save scenario</button></div>
        </div>
        <div class="panel">
          <h2>Sweep / Monte Carlo</h2>
          <div class="tabs"><button data-kind="monte_carlo" class="active">Monte Carlo</button><button data-kind="grid">Grid</button></div>
          <table><thead id="sweepHead"></thead><tbody id="sweepRows"></tbody></table>
          <div class="row" style="margin:8px 0"><button class="ghost" id="addParam">+ parameter</button></div>
          <div class="row">
            <input id="sweepName" type="text" placeholder="sweep name" value="${esc(tpl.name)} study" style="flex:1">
            <span id="mcOpts" class="row"><label class="muted">runs</label><input id="numRuns" type="number" value="100" min="1" style="width:80px">
            <label class="muted">seed</label><input id="sweepSeed" type="number" value="1" style="width:80px"></span>
          </div>
          <div class="row" style="margin-top:8px"><span id="sweepInfo" class="muted"></span><span class="spacer"></span>
            <button class="ghost" id="previewBtn">Preview</button><button id="sweepBtn">Submit sweep</button></div>
          <div id="sweepMsg"></div>
        </div>
      </div>
    </div></div>`);
  view.appendChild(page);

  const form = $("#scenarioForm");
  buildFields(info.defaults, info.schema, info.schema, "", form);
  if (loaded) { try { fillForm(form, JSON.parse(loaded)); } catch { } }
  const paths = numericPaths(info.defaults);
  const current = () => readForm(form, tpl.name);

  $("#tplSelect").onchange = e => { location.hash = `#/new/${e.target.value}`; };
  $("#resetBtn").onclick = () => newView(tpl.name);
  $("#jsonBtn").onclick = () => {
    const box = $("#jsonBox"); box.classList.toggle("hidden");
    $("#jsonText").value = JSON.stringify(current(), null, 2);
  };
  $("#jsonApply").onclick = () => {
    try { fillForm(form, JSON.parse($("#jsonText").value)); toast("JSON applied"); } catch (e) { toast("Invalid JSON: " + e.message, true); }
  };

  $("#validateBtn").onclick = async () => {
    const v = await api("/api/v1/validate", { method: "POST", body: current() });
    const box = $("#validation");
    if (v.valid) {
      const d = v.derived;
      box.innerHTML = `<div class="ok">✓ valid</div>` + (d.orbit_period_s ? `<div class="kv mono" style="margin-top:6px">
        <div>orbit period</div><div>${fmt(d.orbit_period_s / 60)} min</div>
        <div>perigee / apogee</div><div>${fmt(d.perigee_altitude_km)} / ${fmt(d.apogee_altitude_km)} km</div>
        <div>orbits simulated</div><div>${fmt(d.orbits_simulated, 3)}</div>
        <div>integration steps</div><div>${fmt(d.integration_steps)}</div>
        <div>telemetry samples</div><div>${fmt(d.log_samples)}</div></div>` : "");
    } else box.innerHTML = `<div class="errors">${esc(v.errors.map(e => `${e.loc}: ${e.msg}`).join("\n"))}</div>`;
  };

  $("#runBtn").onclick = async () => {
    const btn = $("#runBtn"); btn.disabled = true;
    try {
      const seed = $("#seed").value;
      const body = { scenario: current() };
      if (seed !== "") body.seed = Number(seed);
      const r = await api("/api/v1/simulations", { method: "POST", body });
      location.hash = `#/job/${r.job_id}`;
    } catch (e) { $("#validation").innerHTML = `<div class="errors">${esc(e.message)}</div>`; }
    finally { btn.disabled = false; }
  };

  $("#saveBtn").onclick = async () => {
    const name = $("#saveName").value.trim() || current().name || tpl.name;
    try { await api("/api/v1/scenarios", { method: "POST", body: { name, scenario: current() } }); toast(`Saved "${name}"`); }
    catch (e) { toast(e.message, true); }
  };

  // sweep builder
  let kind = "monte_carlo";
  const head = $("#sweepHead"), rows = $("#sweepRows");
  const pathOptions = sel => paths.map(p => `<option ${p === sel ? "selected" : ""}>${p}</option>`).join("");
  function renderHead() {
    head.innerHTML = kind === "grid"
      ? `<tr><th>parameter</th><th>values (comma) or start:stop:num</th><th></th></tr>`
      : `<tr><th>parameter</th><th>dist.</th><th>std / low</th><th>high</th><th>rel.</th><th></th></tr>`;
    $("#mcOpts").classList.toggle("hidden", kind === "grid");
  }
  function addRow(path) {
    const sel = `<select class="p">${pathOptions(path || paths[0])}</select>`;
    const tr = kind === "grid"
      ? h(`<tr class="sweeprow"><td>${sel}</td><td><input class="vals" type="text" placeholder="e.g. 30, 45, 60  or  0:90:7"></td><td><button class="ghost rm">×</button></td></tr>`)
      : h(`<tr class="sweeprow"><td>${sel}</td><td><select class="dist"><option>normal</option><option>uniform</option></select></td>
          <td><input class="a" type="number" step="any" value="0.05" style="width:80px"></td><td><input class="b" type="number" step="any" style="width:80px" placeholder="(uniform)"></td>
          <td><input class="rel" type="checkbox" checked title="relative to the base value"></td><td><button class="ghost rm">×</button></td></tr>`);
    tr.querySelector(".rm").onclick = () => tr.remove();
    rows.appendChild(tr);
  }
  $$(".tabs button", page).forEach(b => b.onclick = () => {
    kind = b.dataset.kind; $$(".tabs button", page).forEach(x => x.classList.toggle("active", x === b));
    rows.innerHTML = ""; renderHead(); addRow();
  });
  $("#addParam").onclick = () => addRow();
  renderHead();
  addRow(tpl.name === "attitude_rw" ? "spacecraft.inertia_kgm2.0" : tpl.name === "orbit" ? "orbit.inc_deg" : paths[0]);

  function sweepBody() {
    const body = { name: $("#sweepName").value || "sweep", base: current(), kind };
    if (kind === "grid") {
      body.parameters = $$("tr", rows).map(tr => {
        const path = tr.querySelector(".p").value, raw = tr.querySelector(".vals").value.trim();
        const m = raw.match(/^(-?[\d.e+-]+)\s*:\s*(-?[\d.e+-]+)\s*:\s*(\d+)$/);
        return m ? { path, start: Number(m[1]), stop: Number(m[2]), num: Number(m[3]) }
          : { path, values: raw.split(",").filter(x => x.trim() !== "").map(x => Number(x.trim())) };
      });
    } else {
      body.num_runs = Number($("#numRuns").value);
      body.seed = Number($("#sweepSeed").value || 0);
      body.dispersions = $$("tr", rows).map(tr => {
        const d = { path: tr.querySelector(".p").value, distribution: tr.querySelector(".dist").value, relative: tr.querySelector(".rel").checked };
        const a = Number(tr.querySelector(".a").value), b = tr.querySelector(".b").value;
        if (d.distribution === "normal") d.std = a; else { d.low = a; d.high = Number(b); }
        return d;
      });
    }
    return body;
  }
  $("#previewBtn").onclick = async () => {
    try {
      const p = await api("/api/v1/sweeps?dry_run=true", { method: "POST", body: sweepBody() });
      $("#sweepInfo").textContent = `${p.total_runs} runs, all valid`;
      $("#sweepMsg").innerHTML = `<pre class="small">${esc(p.runs.slice(0, 8).map(r => `#${r.run_index} ` + JSON.stringify(r.overrides)).join("\n"))}${p.total_runs > 8 ? "\n…" : ""}</pre>`;
    } catch (e) { $("#sweepMsg").innerHTML = `<div class="errors">${esc(e.message)}</div>`; }
  };
  $("#sweepBtn").onclick = async () => {
    const btn = $("#sweepBtn"); btn.disabled = true;
    try { const r = await api("/api/v1/sweeps", { method: "POST", body: sweepBody() }); location.hash = `#/sweep/${r.sweep_id}`; }
    catch (e) { $("#sweepMsg").innerHTML = `<div class="errors">${esc(e.message)}</div>`; }
    finally { btn.disabled = false; }
  };
}

// ------------------------------------------------------------------ job page

async function jobView(jobId) {
  view.innerHTML = "";
  const page = h(`<div>
    <h1>Run <span class="mono">${esc(shortId(jobId))}</span> <span id="jobBadge"></span></h1>
    <div class="panel">
      <div class="row"><div style="flex:1"><div class="progress"><div class="bar" id="jobBar" style="width:0%"></div></div></div>
        <span id="jobPct" class="mono" style="width:60px;text-align:right">0%</span>
        <button class="ghost" id="rerunBtn">Re-run (same seed)</button><button class="danger" id="cancelBtn">Cancel</button></div>
      <div id="jobMeta" class="muted" style="margin-top:8px"></div>
      <div id="jobError" class="errors"></div>
    </div>
    <div id="jobResults"></div></div>`);
  view.appendChild(page);

  $("#cancelBtn").onclick = async () => { await api(`/api/v1/jobs/${jobId}`, { method: "DELETE" }); toast("Cancellation requested"); };
  $("#rerunBtn").onclick = async () => { const r = await api(`/api/v1/jobs/${jobId}/rerun`, { method: "POST" }); location.hash = `#/job/${r.job_id}`; };

  poll(async () => {
    const st = await api(`/api/v1/jobs/${jobId}`);
    $("#jobBadge").innerHTML = badge(st.status);
    const pct = Math.round((st.progress || 0) * 100);
    $("#jobBar").style.width = pct + "%"; $("#jobPct").textContent = pct + "%";
    $("#jobMeta").innerHTML = [st.sweep_id ? `sweep <a href="#/sweep/${st.sweep_id}">${shortId(st.sweep_id)}</a>` : "",
      st.attempt ? `attempt ${st.attempt}` : "", st.worker ? `worker ${esc(st.worker)}` : "", `status from ${st.source}`].filter(Boolean).join(" · ");
    $("#jobError").textContent = st.error || st.last_error ? `${st.status === "FAILED" ? "Error" : "Last error (retrying)"}: ${st.error || st.last_error}` : "";
    $("#cancelBtn").disabled = TERMINAL.has(st.status);
    if (st.status === "DONE") { await renderResults(jobId); return false; }
    return !TERMINAL.has(st.status);
  }, 1000);
}

async function renderResults(jobId) {
  const res = await api(`/api/v1/jobs/${jobId}/results`);
  const box = $("#jobResults");
  const m = res.metrics, t = res.timings;
  const keyOrder = Object.keys(m).filter(k => !Array.isArray(m[k]) || m[k].length < 6);
  const fileLinks = res.files.filter(f => f.kind !== "preview").map(f =>
    `<a href="${esc(f.url)}">${esc(f.name)}</a> <span class="muted">(${fmt(f.size / 1024, 3)} KiB)</span>`).join(" ");
  box.innerHTML = `
    <div class="grid two">
      <div class="panel"><h2>${esc(res.name)} <span class="muted">· ${esc(res.template)} · seed ${res.seed}</span></h2>
        <table>${keyOrder.map(k => `<tr><th>${esc(k)}</th><td class="num mono">${esc(fmt(m[k]))}</td></tr>`).join("")}</table></div>
      <div>
        <div class="panel"><h2>Downloads</h2><div class="files">${fileLinks}</div>
          <p class="muted" style="margin-bottom:0">Links expire in ${Math.round(res.url_expires_in_s / 60)} min. Open <code>vizard.bin</code> in Basilisk's Vizard for 3D playback.</p></div>
        <div class="panel"><h2>Where the time went</h2><div class="kv mono">
          <div>queue wait</div><div>${fmtTime(t.queue_wait_s)}</div>
          <div>run (build + simulate + outputs)</div><div>${fmtTime(t.run_time_s)}</div>
          <div>Basilisk integration</div><div>${fmtTime(t.sim_time_s)}</div>
          <div>upload</div><div>${fmtTime(t.upload_time_s)}</div>
          <div>attempts</div><div>${res.attempts}</div>
          <div>worker</div><div>${esc(res.worker_id || "")}</div></div></div>
        <div class="panel"><h2>Scenario</h2><pre class="small">${esc(JSON.stringify(res.scenario, null, 1))}</pre>
          <button class="ghost" id="editCopy">Open in builder</button></div>
      </div>
    </div>
    <div class="grid plots" id="plots"></div>`;
  $("#editCopy").onclick = () => {
    sessionStorage.setItem("bskLoadScenario", JSON.stringify(res.scenario));
    location.hash = `#/new/${res.template}`;
  };
  const preview = res.files.find(f => f.kind === "preview");
  if (preview) {
    try { drawPreview(await (await fetch(preview.url)).json(), $("#plots")); }
    catch (e) { $("#plots").innerHTML = `<div class="panel errors">Could not load telemetry preview: ${esc(e.message)}</div>`; }
  }
}

const PLOT_CFG = { responsive: true, displaylogo: false };
// Categorical slots in fixed order (validated for colour-vision deficiency); every
// multi-series chart also carries a legend, so identity never rests on colour alone.
const SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
const AXIS = { gridcolor: "#e7e7e7", linecolor: "#c2c2c2", zerolinecolor: "#c2c2c2", tickfont: { color: "#666666" } };
const LAYOUT = { margin: { l: 60, r: 20, t: 40, b: 45 }, font: { size: 11, color: "#191919" }, colorway: SERIES,
                 xaxis: AXIS, yaxis: AXIS, legend: { orientation: "h", x: 0, y: -0.35, yanchor: "top" } };
// Room under the x-axis title for a horizontal legend, so the two never overlap.
const LEGEND_BELOW = { margin: { ...LAYOUT.margin, b: 90 } };

function drawPreview(p, container) {
  const t = p.t, longRun = t.length && t[t.length - 1] > 1200;
  const tx = longRun ? t.map(x => x / 60) : t;
  const xTitle = longRun ? "time [min]" : "time [s]";
  for (const g of p.groups) {
    const card = h(`<div class="panel"><div class="plot"></div></div>`);
    container.appendChild(card);
    const div = card.firstElementChild;
    if (g.type === "3d") {
      const R = g.earth_radius_km || 6378.1;
      const n = 30, u = [...Array(n + 1).keys()].map(i => i / n * 2 * Math.PI), v = [...Array(n + 1).keys()].map(i => i / n * Math.PI);
      const sx = v.map(b => u.map(a => R * Math.cos(a) * Math.sin(b)));
      const sy = v.map(b => u.map(a => R * Math.sin(a) * Math.sin(b)));
      const sz = v.map(b => u.map(() => R * Math.cos(b)));
      Plotly.newPlot(div, [
        { type: "surface", x: sx, y: sy, z: sz, showscale: false, opacity: 0.55, colorscale: [[0, "#2a6fdb"], [1, "#7fb0ff"]], hoverinfo: "skip" },
        { type: "scatter3d", mode: "lines", x: p.series[g.x], y: p.series[g.y], z: p.series[g.z], line: { width: 4, color: SERIES[1] }, name: "orbit" },
      ], { ...LAYOUT, title: g.title, scene: { aspectmode: "data", xaxis: { title: "x [km]" }, yaxis: { title: "y [km]" }, zaxis: { title: "z [km]" } }, showlegend: false }, PLOT_CFG);
    } else if (g.type === "geo") {
      Plotly.newPlot(div, [{ type: "scattergeo", mode: "lines", lat: p.series[g.lat], lon: p.series[g.lon], line: { width: 2, color: SERIES[1] } }],
        { ...LAYOUT, title: g.title, geo: { projection: { type: "natural earth" }, showland: true, landcolor: "#e9eef5", showcountries: true, countrycolor: "#c3ccd8" } }, PLOT_CFG);
    } else {
      const traces = g.y.map(k => ({ x: tx, y: p.series[k], name: k, mode: "lines", type: "scattergl", line: { width: 2 } }));
      const multi = g.y.length > 1;
      Plotly.newPlot(div, traces, { ...LAYOUT, ...(multi ? LEGEND_BELOW : {}), title: g.title, showlegend: multi,
        xaxis: { ...AXIS, title: xTitle }, yaxis: { ...AXIS, title: g.ylabel && g.ylabel !== "-" ? g.ylabel : "", type: g.log ? "log" : "linear" } }, PLOT_CFG);
    }
  }
}

// ------------------------------------------------------------------ sweep page

async function sweepView(sweepId) {
  view.innerHTML = "";
  const page = h(`<div>
    <h1>Sweep <span class="mono">${esc(shortId(sweepId))}</span> <span id="swBadge"></span> <span id="swName" class="muted"></span></h1>
    <div class="panel">
      <div class="progress" style="height:14px"><div class="done" id="pDone"></div><div class="failed" id="pFailed"></div><div class="running" id="pRun"></div></div>
      <div class="row" style="margin-top:10px" id="swStats"></div>
      <div class="row" style="margin-top:6px"><span id="swTimes" class="muted"></span><span class="spacer"></span>
        <button class="danger" id="swCancel">Cancel sweep</button></div>
    </div>
    <div id="swSummary"></div>
    <div class="panel"><div class="row"><h2 style="margin:0">Runs</h2><span class="spacer"></span><span class="muted" id="swCount"></span></div>
      <div style="max-height:480px;overflow:auto"><table id="swTable"></table></div></div></div>`);
  view.appendChild(page);
  $("#swCancel").onclick = async () => {
    if (!confirm("Cancel all queued and running jobs in this sweep?")) return;
    const r = await api(`/api/v1/sweeps/${sweepId}`, { method: "DELETE" }); toast(`Cancelled ${r.cancelled_jobs} jobs`);
  };
  let lastKey = "";
  poll(async () => {
    const st = await api(`/api/v1/sweeps/${sweepId}`);
    $("#swBadge").innerHTML = badge(st.status);
    $("#swName").textContent = `${st.name || ""} · ${st.kind || ""} · ${st.template || ""}`;
    const pc = n => (100 * n / Math.max(1, st.total)) + "%";
    $("#pDone").style.width = pc(st.done); $("#pFailed").style.width = pc(st.failed + st.cancelled); $("#pRun").style.width = pc(st.running);
    $("#swStats").innerHTML = [["total", st.total], ["done", st.done], ["running", st.running], ["queued", st.queued], ["failed", st.failed], ["cancelled", st.cancelled]]
      .map(([k, v]) => `<span class="stat"><b>${v}</b><span class="muted">${k}</span></span>`).join("");
    const elapsed = st.started_at ? ((st.finished_at || Date.now() / 1000) - st.started_at) : null;
    $("#swTimes").textContent = elapsed !== null ? `wall time ${fmtTime(elapsed)}` + (st.done && elapsed ? ` · throughput ${(st.done / elapsed * 60).toFixed(1)} runs/min` : "") : "";
    $("#swCancel").disabled = ["DONE", "CANCELLED"].includes(st.status);
    // Re-list the runs whenever any count moves (a run started, finished or was cancelled).
    const finished = st.done + st.failed + st.cancelled;
    const key = [st.done, st.failed, st.cancelled, st.running, st.status].join("/");
    if (key !== lastKey) { lastKey = key; await renderSweepJobs(sweepId); }
    if (st.status === "DONE" || (st.status === "CANCELLED" && finished >= st.total)) {
      await renderSweepSummary(sweepId);
      return false;
    }
    return true;
  }, 1500);
}

let sweepJobsCache = [];
async function renderSweepJobs(sweepId) {
  const page = await api(`/api/v1/sweeps/${sweepId}/jobs?limit=2000`);
  sweepJobsCache = page.items;
  $("#swCount").textContent = `${page.total} runs`;
  const ovKeys = [...new Set(page.items.flatMap(j => Object.keys(j.overrides || {})))];
  const metricKeys = ["final_pointing_error_deg", "settling_time_s", "max_wheel_speed_rpm", "wheel_saturated", "final_altitude_km", "delta_sma_km", "measured_work_s"]
    .filter(k => page.items.some(j => j.metrics && k in j.metrics));
  $("#swTable").innerHTML = `<thead><tr><th>#</th><th>status</th>${ovKeys.map(k => `<th class="num">${esc(k)}</th>`).join("")}${metricKeys.map(k => `<th class="num">${esc(k)}</th>`).join("")}<th class="num">wait</th><th class="num">run</th><th class="num">att.</th></tr></thead><tbody>` +
    page.items.map(j => `<tr><td><a href="#/job/${j.job_id}">${j.run_index}</a></td><td>${badge(j.status)}</td>
      ${ovKeys.map(k => `<td class="num mono">${esc(fmt((j.overrides || {})[k]))}</td>`).join("")}
      ${metricKeys.map(k => `<td class="num mono">${esc(fmt(j.metrics ? j.metrics[k] : null))}</td>`).join("")}
      <td class="num mono">${fmtTime(j.queue_wait_s)}</td><td class="num mono">${fmtTime(j.run_time_s)}</td><td class="num">${j.attempts}</td></tr>`).join("") + "</tbody>";
}

async function renderSweepSummary(sweepId) {
  const res = await api(`/api/v1/sweeps/${sweepId}/results`);
  const s = res.summary, box = $("#swSummary");
  const metricNames = Object.keys(s.metrics).filter(k => s.metrics[k].count > 0);
  const ovKeys = [...new Set(sweepJobsCache.flatMap(j => Object.keys(j.overrides || {})))];
  const def = metricNames.includes("final_pointing_error_deg") ? "final_pointing_error_deg" : metricNames.includes("final_altitude_km") ? "final_altitude_km" : metricNames[0];
  box.innerHTML = `<div class="grid two">
    <div class="panel"><h2>Summary statistics</h2>
      <div class="files" style="margin-bottom:8px">${res.files.map(f => `<a href="${esc(f.url)}">${esc(f.name)}</a>`).join("")}</div>
      <div style="max-height:360px;overflow:auto"><table><thead><tr><th>metric</th>${["mean", "std", "p5", "p50", "p95", "max"].map(x => `<th class="num">${x}</th>`).join("")}</tr></thead><tbody>
      ${metricNames.map(k => { const d = s.metrics[k]; return `<tr><td>${esc(k)}</td>${["mean", "std", "p5", "p50", "p95", "max"].map(x => `<td class="num mono">${esc(fmt(d[x]))}</td>`).join("")}</tr>`; }).join("")}
      ${Object.entries(s.fractions).map(([k, v]) => `<tr><td>${esc(k)} (fraction)</td><td class="num mono">${fmt(v)}</td><td colspan="5"></td></tr>`).join("")}
      </tbody></table></div>
      <h3 style="margin-top:12px">Timings over ${s.done} runs</h3><div class="kv mono">${Object.entries(s.timings).filter(([, d]) => d.count).map(([k, d]) => `<div>${k}</div><div>mean ${fmtTime(d.mean)} · p95 ${fmtTime(d.p95)}</div>`).join("")}</div>
    </div>
    <div class="panel">
      <div class="row"><label class="muted">metric</label><select id="mSel">${metricNames.map(k => `<option ${k === def ? "selected" : ""}>${k}</option>`).join("")}</select>
        ${ovKeys.length ? `<label class="muted">vs</label><select id="xSel"><option value="">(histogram)</option>${ovKeys.map(k => `<option>${k}</option>`).join("")}</select>` : ""}</div>
      <div id="swPlot" class="plot"></div></div></div>`;
  const draw = () => {
    const m = $("#mSel").value, x = $("#xSel") ? $("#xSel").value : "";
    const done = sweepJobsCache.filter(j => j.metrics && typeof j.metrics[m] === "number");
    if (!x) {
      Plotly.newPlot("swPlot", [{ type: "histogram", x: done.map(j => j.metrics[m]), marker: { color: SERIES[0], line: { color: "#ffffff", width: 2 } } }],
        { ...LAYOUT, title: `Distribution of ${m}`, xaxis: { ...AXIS, title: m }, yaxis: { ...AXIS, title: "runs" }, bargap: 0.04 }, PLOT_CFG);
    } else {
      Plotly.newPlot("swPlot", [{ type: "scattergl", mode: "markers", x: done.map(j => j.overrides[x]), y: done.map(j => j.metrics[m]),
        text: done.map(j => `run ${j.run_index}`), marker: { size: 8, color: SERIES[0], opacity: .8, line: { color: "#ffffff", width: 1 } } }],
        { ...LAYOUT, title: `${m} vs ${x}`, xaxis: { ...AXIS, title: x }, yaxis: { ...AXIS, title: m } }, PLOT_CFG);
    }
  };
  $("#mSel").onchange = draw; if ($("#xSel")) $("#xSel").onchange = draw;
  if (def) draw();
}

// ------------------------------------------------------------------ lists

async function jobsView() {
  const page = await api("/api/v1/jobs?limit=100");
  view.innerHTML = `<h1>Single runs</h1><div class="panel"><table><thead><tr><th>run</th><th>name</th><th>template</th><th>status</th><th>submitted</th><th class="num">run time</th><th class="num">attempts</th></tr></thead><tbody>
    ${page.items.map(j => `<tr><td class="mono"><a href="#/job/${j.job_id}">${shortId(j.job_id)}</a></td><td>${esc(j.name)}</td><td>${esc(j.template)}</td>
      <td>${badge(j.status)}</td><td class="muted">${ago(j.created_at)}</td><td class="num mono">${fmtTime(j.run_time_s)}</td><td class="num">${j.attempts}</td></tr>`).join("") ||
    `<tr><td colspan="7" class="muted">No runs yet. <a href="#/new">Start one</a>.</td></tr>`}</tbody></table></div>`;
}

async function sweepsView() {
  const page = await api("/api/v1/sweeps?limit=100");
  view.innerHTML = `<h1>Sweeps</h1><div class="panel"><table><thead><tr><th>sweep</th><th>name</th><th>kind</th><th>template</th><th>status</th><th class="num">runs</th><th>submitted</th></tr></thead><tbody>
    ${page.items.map(s => `<tr><td class="mono"><a href="#/sweep/${s.sweep_id}">${shortId(s.sweep_id)}</a></td><td>${esc(s.name)}</td><td>${esc(s.kind)}</td><td>${esc(s.template)}</td>
      <td>${badge(s.status)}</td><td class="num">${s.total_runs}</td><td class="muted">${ago(s.created_at)}</td></tr>`).join("") ||
    `<tr><td colspan="7" class="muted">No sweeps yet.</td></tr>`}</tbody></table></div>`;
}

async function scenariosView() {
  const items = await api("/api/v1/scenarios");
  view.innerHTML = `<h1>Saved scenarios</h1><div class="panel"><table><thead><tr><th>name</th><th>template</th><th>saved</th><th></th></tr></thead><tbody id="scRows">
    ${items.map(s => `<tr><td>${esc(s.name)}</td><td>${esc(s.template)}</td><td class="muted">${ago(s.created_at)}</td>
      <td><button class="ghost" data-open="${s.id}">Open</button> <button class="ghost" data-del="${s.id}">Delete</button></td></tr>`).join("") ||
    `<tr><td colspan="4" class="muted">Nothing saved yet.</td></tr>`}</tbody></table></div>`;
  $$("[data-open]").forEach(b => b.onclick = () => {
    const s = items.find(x => x.id === b.dataset.open);
    sessionStorage.setItem("bskLoadScenario", JSON.stringify(s.scenario)); location.hash = `#/new/${s.template}`;
  });
  $$("[data-del]").forEach(b => b.onclick = async () => { await api(`/api/v1/scenarios/${b.dataset.del}`, { method: "DELETE" }); scenariosView(); });
}

async function systemView() {
  view.innerHTML = `<h1>System</h1><div class="grid two"><div class="panel"><h2>Queues</h2><table id="qTable"></table></div>
    <div class="panel"><h2>Workers</h2><table id="wTable"></table></div></div>
    <div class="grid two"><div class="panel"><div id="qPlot" class="plot"></div></div><div class="panel"><div id="wPlot" class="plot"></div></div></div>`;
  // Messages and workers have different units, so they get separate charts over the same window.
  const WINDOW_MS = 5 * 60 * 1000;
  const hist = { t: [], ready: [], unacked: [], workers: [] };
  poll(async () => {
    const s = await api("/api/v1/system/stats");
    const qs = s.queues && !s.queues.error ? s.queues : {};
    const cell = v => `<td class="num">${v === null || v === undefined ? "–" : v}</td>`;
    $("#qTable").innerHTML = `<thead><tr><th>queue</th><th class="num">ready</th><th class="num">in flight</th><th class="num">consumers</th></tr></thead><tbody>${Object.entries(qs).map(([q, v]) =>
      `<tr><td class="mono">${esc(q)}</td>${cell(v.ready)}${cell(v.unacked)}${cell(v.consumers)}</tr>`).join("")}</tbody>`;
    const ws = Array.isArray(s.workers) ? s.workers : [];
    $("#wTable").innerHTML = `<thead><tr><th>worker</th><th>status</th><th>job</th><th class="num">done</th><th class="num">failed</th></tr></thead><tbody>${ws.map(w =>
      `<tr><td class="mono">${esc(w.worker_id)}</td><td>${badge(w.status === "busy" ? "RUNNING" : w.status)}</td><td class="mono">${w.job_id ? `<a href="#/job/${w.job_id}">${shortId(w.job_id)}</a>` : ""}</td>
      <td class="num">${w.jobs_done}</td><td class="num">${w.jobs_failed}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">No live workers</td></tr>`}</tbody>`;
    const jobsQ = Object.entries(qs).find(([q]) => q.endsWith("jobs"));
    const now = new Date();
    hist.t.push(now); hist.ready.push(jobsQ ? jobsQ[1].ready || 0 : 0); hist.unacked.push(jobsQ ? jobsQ[1].unacked || 0 : 0); hist.workers.push(ws.length);
    while (hist.t.length && now - hist.t[0] > WINDOW_MS) for (const k in hist) hist[k].shift();
    // Fixed window (sane ticks from the first sample) with a little headroom so the newest point is not clipped.
    const xaxis = { ...AXIS, type: "date", range: [new Date(now - WINDOW_MS), new Date(+now + WINDOW_MS / 40)] };
    const ymax = a => Math.max(1, ...a) * 1.15;
    const mode = hist.t.length < 2 ? "markers" : "lines";  // a single sample would draw nothing as a line
    const marker = { size: 8 };
    Plotly.react("qPlot", [
      { x: hist.t, y: hist.ready, name: "waiting", mode, marker, line: { width: 2, color: SERIES[0] } },
      { x: hist.t, y: hist.unacked, name: "in flight", mode, marker, line: { width: 2, color: SERIES[1] } }],
      { ...LAYOUT, ...LEGEND_BELOW, title: "sim.jobs messages (last 5 min)", xaxis, yaxis: { ...AXIS, title: "messages", rangemode: "tozero", range: [0, ymax([...hist.ready, ...hist.unacked])] } }, PLOT_CFG);
    Plotly.react("wPlot", [{ x: hist.t, y: hist.workers, name: "live workers", mode, marker, line: { width: 2, color: SERIES[0], shape: "hv" } }],
      { ...LAYOUT, title: "Live workers (last 5 min)", showlegend: false, xaxis, yaxis: { ...AXIS, title: "workers", range: [0, ymax(hist.workers)], dtick: 1 } }, PLOT_CFG);
    return true;
  }, 2000);
}

// ------------------------------------------------------------------ boot

refreshWhoami();
route();
