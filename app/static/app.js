/* CertiGuard web console - plain JavaScript, no build step. Talks only to the API under /api. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const VERDICT = { consistent: "Matches genuine", review: "Needs a closer look", high_risk: "Likely edited or fake",
  unregistered: "Event not registered", error: "Could not read" };
const ROLE = { teacher: "Teacher", hod: "HOD", proctor: "Proctor", admin: "Admin", club_head: "Club head" };
const RISKCOL = (r) => (r >= 60 ? "var(--bad)" : r >= 30 ? "#f29900" : "var(--ok)");
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const fmtSize = (b) => (b >= 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);

const state = { token: null, user: null, privacy: false, batch: null, filter: "all", poll: null, uploading: false };
function store(k, v) { try { v === null ? sessionStorage.removeItem(k) : sessionStorage.setItem(k, v); } catch (e) { /* storage may be blocked */ } }
function recall(k) { try { return sessionStorage.getItem(k); } catch (e) { return null; } }
const params = new URLSearchParams(location.search);
if (params.get("code")) store("cg_code", params.get("code"));
const accessCode = () => params.get("code") || recall("cg_code") || "";
const readOnly = (x) => !!(x && x.locked) && !can("admin");
const LOCK_TIP = "Part of the demo data, so it is read-only (only the admin can change it). Make your own to try editing and deleting.";
function chunked(items, maxFiles, maxBytes = Infinity) {
  const out = [];
  let cur = [], size = 0;
  items.forEach((it) => {
    if (cur.length && (cur.length >= maxFiles || size + it.file.size > maxBytes)) { out.push(cur); cur = []; size = 0; }
    cur.push(it); size += it.file.size;
  });
  if (cur.length) out.push(cur);
  return out;
}


function errorText(body, fallback) {
  if (body && body.detail) return typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
  return fallback;
}
async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  if (opts.json !== undefined) { headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(opts.json); }
  const res = await fetch(path, { ...opts, headers });
  if (res.status === 401) { logout(); throw new Error("Please log in again"); }
  if (!res.ok) {
    let body = null;
    try { body = await res.json(); } catch (e) { /* not JSON */ }
    throw new Error(errorText(body, res.statusText));
  }
  return res.status === 204 ? null : res.json();
}
/* Uploads go through XMLHttpRequest so a big class (75+ files) shows real upload progress. */
function upload(path, formData, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", path);
    xhr.setRequestHeader("Authorization", `Bearer ${state.token}`);
    xhr.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total); };
    xhr.onload = () => {
      let body = null;
      try { body = JSON.parse(xhr.responseText); } catch (e) { /* not JSON */ }
      if (xhr.status === 401) { logout(); reject(new Error("Please log in again")); return; }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body);
      else reject(new Error(errorText(body, `Upload failed (${xhr.status} ${xhr.statusText})`)));
    };
    xhr.onerror = () => reject(new Error("Upload failed - is the server still running?"));
    xhr.send(formData);
  });
}
const withToken = (url) => `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(state.token)}`;
const can = (...roles) => state.user && roles.includes(state.user.role);

/* ------------------------------------------------------------ login */
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#login-error").textContent = "";
  try {
    const r = await api("/api/auth/login", { method: "POST", json: { username: $("#login-user").value.trim(), password: $("#login-pass").value } });
    startSession(r.access_token, r.user);
  } catch (err) { $("#login-error").textContent = err.message; }
});

async function loadDemoAccounts() {
  let list = [];
  const code = accessCode();
  try {
    const res = await fetch(`/api/auth/demo-accounts${code ? `?code=${encodeURIComponent(code)}` : ""}`);
    if (res.ok) list = await res.json();
  } catch (e) { /* offline */ }
  $("#demo-accounts").hidden = !list.length;
  if (!list.length) return;
  const row = (who, a) => `<tr><td class="who-col">${who}</td>
    <td><code>${esc(a.username)}</code><span class="pw-inline"> <code>${esc(a.password)}</code></span></td>
    <td class="pw-col"><code>${esc(a.password)}</code></td>
    <td><button type="button" data-u="${esc(a.username)}" data-p="${esc(a.password)}">use</button></td></tr>`;
  const staff = list.filter((a) => a.role !== "club_head");
  const heads = list.filter((a) => a.role === "club_head");
  $("#demo-table").innerHTML = `<table>
    <tr class="group"><td>Role</td><td>Username<span class="pw-inline"> &amp; password</span></td><td class="pw-col">Password</td><td></td></tr>
    ${staff.map((a) => row(`<b>${ROLE[a.role] || esc(a.role)}</b>`, a)).join("")}
    ${heads.length ? `<tr class="group"><td colspan="4">Club heads &mdash; one per club</td></tr>
      ${heads.map((a) => row(esc(a.club || a.display_name || "Club head"), a)).join("")}` : ""}
  </table>`;
  $$("#demo-table [data-u]").forEach((b) => b.addEventListener("click", () => {
    $("#login-user").value = b.dataset.u; $("#login-pass").value = b.dataset.p; $("#login-form button.primary").focus();
  }));
}

function startSession(token, user) {
  state.token = token; state.user = user; store("cg_token", token);
  $("#login-screen").hidden = true; $("#app").hidden = false;
  $("#who").textContent = `${user.display_name || user.username} · ${(ROLE[user.role] || user.role)}${user.club ? " · " + user.club : ""}`;
  $$("[data-roles]").forEach((el) => { el.hidden = !el.dataset.roles.split(",").includes(user.role); });
  const verifier = can("admin", "teacher", "hod", "proctor");
  $('[data-view="check"]').hidden = !verifier;
  show(verifier ? "check" : "events");
}
function logout() {
  state.token = null; state.user = null; state.batch = null; store("cg_token", null); clearInterval(state.poll);
  $("#results-card").hidden = true;
  $("#app").hidden = true; $("#login-screen").hidden = false;
  loadDemoAccounts();
}
$("#logout").addEventListener("click", logout);

/* ------------------------------------------------------------ navigation */
$$("[data-view]").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));
function show(view) {
  $$(".view").forEach((v) => (v.hidden = v.id !== `view-${view}`));
  $$("[data-view]").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  if (view === "check") loadBatches();
  if (view === "events") loadEvents();
  if (view === "users") loadUsers();
}
$("#privacy").addEventListener("change", (e) => {
  state.privacy = e.target.checked;
  document.body.classList.toggle("privacy", state.privacy);
  if (state.batch) renderBatch(state.batch);
  if (!$("#view-events").hidden) loadEvents();
});

/* ------------------------------------------------------------ picking many files (files, folders, zips) */
const OK_FILE = /\.(pdf|png|jpe?g|webp|bmp|tiff?|zip)$/i;

/* "Class/Asha Rao/certificate.pdf" -> "Asha Rao_certificate.pdf": a per-student folder still says who handed it in. */
function uploadName(path) {
  const parts = path.split("/").filter(Boolean);
  return parts.length >= 3 ? `${parts[parts.length - 2]}_${parts[parts.length - 1]}` : parts[parts.length - 1];
}

async function droppedFiles(dt) {
  // webkitGetAsEntry must be called before the first await, while the drop event is still live
  const entries = [...(dt.items || [])].map((it) => (it.kind === "file" && it.webkitGetAsEntry ? it.webkitGetAsEntry() : null)).filter(Boolean);
  if (!entries.length) return [...(dt.files || [])].map((f) => ({ file: f, path: f.name }));
  const out = [];
  const walk = async (entry) => {
    if (entry.isFile) {
      out.push({ file: await new Promise((res, rej) => entry.file(res, rej)), path: entry.fullPath.replace(/^\//, "") });
    } else if (entry.isDirectory) {
      const reader = entry.createReader();
      for (;;) { // readEntries hands out at most 100 entries per call
        const chunk = await new Promise((res, rej) => reader.readEntries(res, rej));
        if (!chunk.length) break;
        for (const e of chunk) await walk(e);
      }
    }
  };
  for (const e of entries) await walk(e);
  return out;
}

function filePicker(root, onChange) {
  const picked = new Map();
  const drop = $(".drop", root), list = $(".filelist", root);
  const inFiles = $("[data-files]", root), inFolder = $("[data-folder]", root);
  let note = "";
  const render = () => {
    const items = [...picked.entries()];
    const total = items.reduce((s, [, v]) => s + v.file.size, 0);
    list.hidden = !items.length && !note;
    list.innerHTML = (items.length ? `
      <div class="fl-head"><b>${plural(items.length, "file")}</b> selected · ${fmtSize(total)}
        <button type="button" class="link" data-clear>Clear all</button></div>
      <ul>${items.map(([k, v]) => `<li><span class="nm" title="${esc(v.path)}">${esc(v.path)}</span>
        <span class="sz">${fmtSize(v.file.size)}</span><button type="button" class="icon" data-k="${esc(k)}" title="Remove">✕</button></li>`).join("")}</ul>` : "")
      + (note ? `<div class="muted small">${esc(note)}</div>` : "");
    $$("[data-k]", list).forEach((b) => b.addEventListener("click", () => { picked.delete(b.dataset.k); render(); }));
    $("[data-clear]", list)?.addEventListener("click", () => { picked.clear(); note = ""; render(); });
    onChange(items.length);
  };
  const add = (items) => {
    let skipped = 0;
    items.forEach(({ file, path }) => {
      if (file.name.startsWith(".") || !OK_FILE.test(file.name)) { skipped += 1; return; }
      const key = `${path}|${file.size}|${file.lastModified}`;
      if (!picked.has(key)) picked.set(key, { file, path, name: uploadName(path) });
    });
    note = skipped ? `${plural(skipped, "other file")} ignored (only PDF, images and .zip are used).` : "";
    render();
  };
  $('[data-pick="files"]', root).addEventListener("click", (e) => { e.stopPropagation(); inFiles.click(); });
  $('[data-pick="folder"]', root).addEventListener("click", (e) => { e.stopPropagation(); inFolder.click(); });
  drop.addEventListener("click", () => inFiles.click());
  drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); inFiles.click(); } });
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", async (e) => add(await droppedFiles(e.dataTransfer)));
  inFiles.addEventListener("change", () => { add([...inFiles.files].map((f) => ({ file: f, path: f.name }))); inFiles.value = ""; });
  inFolder.addEventListener("change", () => { add([...inFolder.files].map((f) => ({ file: f, path: f.webkitRelativePath || f.name }))); inFolder.value = ""; });
  return {
    files: () => [...picked.values()],
    clear: () => { picked.clear(); note = ""; render(); },
    flash: () => { drop.classList.add("over"); setTimeout(() => drop.classList.remove("over"), 900); },
  };
}
// a file dropped next to the drop zone must not make the browser navigate away from the app
["dragover", "drop"].forEach((t) => window.addEventListener(t, (e) => e.preventDefault()));

/* ------------------------------------------------------------ check certificates: new batch or add to one */
const batchPicker = filePicker($("#batch-picker"), () => updateStart());
$("#batch-target").addEventListener("change", updateStart);

function targetLabel() {
  const b = state.batches?.find((x) => String(x.id) === $("#batch-target").value);
  return b ? (b.label || `Batch ${b.id}`) : "";
}
function updateStart() {
  const n = batchPicker.files().length, target = $("#batch-target").value;
  $("#batch-label-row").hidden = !!target;
  $("#start").disabled = !n || state.uploading;
  $("#start").textContent = !n ? "Check certificates"
    : target ? `Add ${plural(n, "certificate")} to “${targetLabel()}”` : `Check ${plural(n, "certificate")}`;
}
function setProgress(pct, text) {
  $("#progress").hidden = false;
  $("#progress .bar").style.width = `${Math.round(pct)}%`;
  $("#progress span").textContent = text;
}

$("#start").addEventListener("click", async () => {
  const files = batchPicker.files();
  if (!files.length) return;
  const target = $("#batch-target").value;
  const roster = $("#roster").files[0];
  // several smaller uploads instead of one huge one: public proxies cap request size and time
  const parts = chunked(files, 25, 40 * 1048576);
  const total = files.reduce((s, f) => s + f.file.size, 0);
  let sent = 0, bid = target ? +target : null;
  const warnings = [];
  state.uploading = true; updateStart();
  $("#upload-msg").textContent = "";
  setProgress(0, `Uploading ${plural(files.length, "file")}…`);
  try {
    for (const part of parts) {
      const fd = new FormData();
      part.forEach(({ file, name }) => fd.append("files", file, name));
      if (roster) fd.append("roster", roster);
      if (!bid && $("#batch-label").value.trim()) fd.append("label", $("#batch-label").value.trim());
      const size = part.reduce((s, f) => s + f.file.size, 0);
      const url = bid ? `/api/verify/batches/${bid}/files` : "/api/verify/batch";
      const b = await upload(url, fd, (f) => {
        const pct = total ? (100 * (sent + f * size)) / total : 100;
        setProgress(pct, pct < 100 ? `Uploading ${Math.round(pct)}%` : "Unpacking…");
      });
      sent += size; bid = b.id;
      warnings.push(...(b.warnings || []));
    }
    batchPicker.clear(); $("#roster").value = ""; $("#batch-label").value = ""; $("#batch-target").value = "";
    $("#upload-msg").textContent = warnings.length ? `Note: ${warnings.join("; ")}` : "";
    state.filter = "all";
  } catch (err) {
    $("#upload-msg").textContent = err.message + (bid ? " (the files uploaded before this were kept)" : "");
    $("#progress").hidden = true;
  } finally { state.uploading = false; updateStart(); }
  if (bid) watchBatch(bid);
});

async function loadBatches() {
  let list;
  try { list = await api("/api/verify/batches"); } catch (e) { return; /* not a verifier */ }
  state.batches = list;
  $("#batches").innerHTML = list.length ? list.map((b) => `
    <div class="item${state.batch?.id === b.id ? " current" : ""}" data-batch="${b.id}">
      <div><b>${esc(b.label || "Batch " + b.id)}</b>${b.locked ? ` <span class="lock" title="${esc(LOCK_TIP)}">🔒</span>` : ""}<div class="muted small">${esc(b.created_at.replace("T", " ").slice(0, 16))} · ${plural(b.total, "file")}</div></div>
      <div class="small">${b.status !== "done" ? `${b.done}/${b.total}` :
        `${(b.counts.high_risk || 0) ? `<span class="chip high_risk">${b.counts.high_risk}</span> ` : ""}${(b.counts.review || 0) ? `<span class="chip review">${b.counts.review}</span>` : ""}`}</div>
    </div>`).join("") : '<p class="muted">No batches yet.</p>';
  $$("#batches [data-batch]").forEach((el) => el.addEventListener("click", () => { state.filter = "all"; watchBatch(+el.dataset.batch); }));
  const sel = $("#batch-target"), keep = sel.value;
  sel.innerHTML = '<option value="">A new batch</option>' + list.filter((b) => !readOnly(b)).map((b) =>
    `<option value="${b.id}">Add to “${esc(b.label || "Batch " + b.id)}” (${plural(b.total, "file")})</option>`).join("");
  sel.value = list.some((b) => String(b.id) === keep && !readOnly(b)) ? keep : "";
  updateStart();
}

function watchBatch(id) {
  clearInterval(state.poll);
  const tick = async () => {
    let b;
    try { b = await api(`/api/verify/batches/${id}`); } catch (e) { clearInterval(state.poll); return; }
    state.batch = b;
    const pct = b.total ? (100 * b.done) / b.total : 100;
    if (b.status !== "done") setProgress(pct, `Checking ${b.done} / ${b.total}`);
    else if (!state.uploading) $("#progress").hidden = true;
    renderBatch(b);
    if (b.status === "done") { clearInterval(state.poll); loadBatches(); }
  };
  tick(); state.poll = setInterval(tick, 1500);
}

function studentLabel(r) {
  if (state.privacy) return `Student ${r.position + 1}`;
  return r.student_name || "—";
}

function renderBatch(b) {
  $("#results-card").hidden = false;
  $("#results-title").textContent = `${b.label || "Batch " + b.id} — ${b.done}/${b.total} checked`;
  const ro = readOnly(b);
  ["#b-add", "#b-rename", "#b-delete"].forEach((sel) => { $(sel).hidden = ro; });
  $("#batch-lock").hidden = !ro;
  $("#csv").href = withToken(`/api/verify/batches/${b.id}/report.csv`);
  const counts = b.counts || {};
  const order = ["all", "high_risk", "review", "consistent", "unregistered", "error"];
  if (state.filter !== "all" && !counts[state.filter]) state.filter = "all";
  $("#filters").innerHTML = order.filter((k) => k === "all" || counts[k]).map((k) =>
    `<button data-f="${k}" class="${state.filter === k ? "on" : ""}">${k === "all" ? "All" : VERDICT[k]} ${k === "all" ? b.results.length : counts[k]}</button>`).join("");
  $$("#filters button").forEach((el) => el.addEventListener("click", () => { state.filter = el.dataset.f; renderBatch(b); }));
  const rows = b.results.filter((r) => state.filter === "all" || r.verdict === state.filter);
  $("#results").innerHTML = rows.map((r) => `
    <tr data-r="${r.id}">
      <td><span class="risknum">${r.verdict === "error" ? "—" : r.risk}</span><div class="riskbar"><div style="width:${r.risk}%;background:${RISKCOL(r.risk)}"></div></div></td>
      <td><span class="chip ${r.verdict}">${VERDICT[r.verdict] || r.verdict}</span></td>
      <td><b>${esc(studentLabel(r))}</b>${state.privacy ? "" : `<div class="file">${esc(r.filename)}</div>`}</td>
      <td>${esc(r.event_name || "—")}</td>
      <td class="why">${esc(state.privacy ? r.summary.replace(/ for [^(:]+?(?= \(|:)/, "") : r.summary)}</td>
      <td class="rm">${ro || readOnly(r) ? "" : `<button type="button" class="icon" data-rm="${r.id}" title="Remove this certificate from the batch">✕</button>`}</td>
    </tr>`).join("") || `<tr><td colspan="6" class="muted">${b.total ? "Nothing here yet." : "This batch is empty - add certificates to it."}</td></tr>`;
  $$("#results tr[data-r]").forEach((el) => el.addEventListener("click", () => openResult(+el.dataset.r)));
  $$("#results [data-rm]").forEach((btn) => btn.addEventListener("click", async (e) => {
    e.stopPropagation();
    const r = b.results.find((x) => x.id === +btn.dataset.rm);
    if (!confirm(`Remove ${state.privacy ? studentLabel(r) : r.filename} from this batch?`)) return;
    try { const nb = await api(`/api/verify/results/${r.id}`, { method: "DELETE" }); state.batch = nb; renderBatch(nb); loadBatches(); } catch (err) { alert(err.message); }
  }));
}

$("#b-add").addEventListener("click", async () => {
  if (!state.batch) return;
  await loadBatches();
  $("#batch-target").value = String(state.batch.id); updateStart();
  $("#batch-picker").scrollIntoView({ behavior: "smooth", block: "center" }); batchPicker.flash();
});
$("#b-rename").addEventListener("click", async () => {
  const b = state.batch;
  if (!b) return;
  const label = prompt("Batch name", b.label || "");
  if (label === null) return;
  try { state.batch = await api(`/api/verify/batches/${b.id}`, { method: "PATCH", json: { label } }); renderBatch(state.batch); loadBatches(); } catch (err) { alert(err.message); }
});
$("#b-delete").addEventListener("click", async () => {
  const b = state.batch;
  if (!b || !confirm(`Delete “${b.label || "Batch " + b.id}” and all ${plural(b.total, "result")}? The uploaded files and evidence images are deleted too.`)) return;
  try {
    await api(`/api/verify/batches/${b.id}`, { method: "DELETE" });
    clearInterval(state.poll); state.batch = null;
    $("#results-card").hidden = true; $("#progress").hidden = true;
    loadBatches();
  } catch (err) { alert(err.message); }
});

/* ------------------------------------------------------------ result detail */
$("#d-close").addEventListener("click", () => $("#detail").close());
$("#detail").addEventListener("click", (e) => { if (e.target.id === "detail") $("#detail").close(); });

async function openResult(id) {
  const r = await api(`/api/verify/results/${id}`);
  const pos = (state.batch?.results || []).find((x) => x.id === id)?.position ?? 0;
  const who = state.privacy ? `Student ${pos + 1}` : (r.student_name || r.filename);
  $("#d-title").innerHTML = `${esc(who)} <span class="chip ${r.verdict}">${VERDICT[r.verdict] || r.verdict}</span> <span class="muted small">risk ${r.risk}/100</span>`;
  $("#d-sub").textContent = state.privacy ? (r.event_name || "") : `${r.filename}${r.event_name ? " · " + r.event_name : ""}`;
  if (r.error) { $("#d-body").innerHTML = `<p class="error">${esc(r.summary)}</p>`; $("#detail").showModal(); return; }
  const m = r.metadata || {};
  const flags = (r.flags || []).filter((f) => f.weight > 0 || f.severity === "info");
  const meta = m.format === "pdf" ? [
    ["Made with", [m.creator, m.producer].filter(Boolean).join(" / ") || "— (empty)"],
    ["Internal title", state.privacy ? "(hidden)" : (m.title || "—")],
    ["Page size", (m.page_size || []).join(" × ") + " pt"],
    ["Fonts", (m.fonts || []).join(", ") || "none (picture only)"],
    ["Save layers", m.save_layers], ["Text layer", m.has_text_layer ? "yes" : "no (image only)"],
    ["Modified", m.mod_date || "—"],
  ] : [
    ["Format", `${(m.format || "").toUpperCase()} ${m.width}×${m.height}`],
    ["Software (EXIF)", (m.exif || {}).Software || "—"],
    ["Content Credentials", m.c2pa ? Object.entries(m.c2pa).map(([k, v]) => `${k}: ${v}`).join("; ") : "none"],
    ["Screenshot", m.is_screenshot ? "yes" : "no"], ["Colour profile", m.icc_profile || "—"],
  ];
  const cands = (r.match?.candidates || []).slice(0, 3).map((c) =>
    `${esc(c.event_name)} — ${Math.round(100 * (c.score ?? 0))}% (wording ${Math.round(100 * c.text)}%, look ${Math.round(100 * c.look)}%${c.geometry !== undefined ? `, layout ${Math.round(100 * c.geometry)}%` : ""})`).join("<br>");
  $("#d-body").innerHTML = `
    <img class="evidence" alt="Evidence image" src="${withToken(`/api/verify/results/${id}/evidence.png${state.privacy ? "?private=1" : ""}`)}">
    <p class="summary">${esc(state.privacy ? r.summary.replace(/ for [^(:]+?(?= \(|:)/, "") : r.summary)}</p>
    ${r.explanation ? `<div class="explain">🤖 ${esc(r.explanation)}</div>` : ""}
    <h2>Findings</h2>
    <div class="findings">${flags.length ? flags.map((f) => `
      <div class="finding ${f.severity}"><div class="t"><span>${esc(f.title)}</span><span class="w">${f.weight ? "+" + f.weight : "info"}</span></div>
      <div class="dtl">${esc(state.privacy ? f.detail.replace(/“[^”]*”/g, "“…”") : f.detail)}</div></div>`).join("") : '<p class="muted">No problems found.</p>'}</div>
    <div class="grid2">
      <div><h2>Read from the certificate</h2><div class="kv">
        <div>Name printed</div><div>${esc(state.privacy ? "(hidden)" : (r.name || "—"))}</div>
        <div>USN printed</div><div>${esc(state.privacy ? "(hidden)" : (r.usn || "—"))}</div>
        <div>Handed in by</div><div>${esc(state.privacy ? "(hidden)" : (r.student_name || "—"))} <span class="muted small">(${esc(r.student_source || "")})</span></div>
        <div>Matched event</div><div>${esc(r.event_name || "none")}</div>
        <div>Alignment</div><div>${r.alignment ? `${esc(r.alignment.method)} (${r.alignment.inliers} matching points)` : "—"}</div>
        <div>Closest events</div><div class="small">${cands || "—"}</div>
      </div></div>
      <div><h2>File details</h2><div class="kv">${meta.map(([k, v]) => `<div>${esc(k)}</div><div>${esc(v)}</div>`).join("")}</div></div>
    </div>
    <details class="more"><summary>Raw result (JSON)</summary><pre class="json">${esc(JSON.stringify(r, null, 2))}</pre></details>`;
  $("#detail").showModal();
}

/* ------------------------------------------------------------ events: register by attaching a certificate */
const eventPicker = filePicker($("#event-picker"), (n) => {
  $("#ev-register").disabled = !n;
  $("#ev-register").textContent = n ? `Register from ${plural(n, "certificate")}` : "Register";
});
const ACTION = {
  created: ["🆕", "New event"],
  added: ["➕", "Added as another genuine sample of"],
  already: ["✔️", "Already a sample of"],
  skipped: ["⛔", "Not added: it belongs to"],
};
function prettyDate(d) {
  if (!d) return "";
  const t = new Date(`${d}T00:00:00`);
  return Number.isNaN(t.getTime()) ? d : t.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

$("#ev-register").addEventListener("click", async () => {
  const files = eventPicker.files();
  if (!files.length) return;
  $("#ev-register").disabled = true; $("#ev-report").innerHTML = "";
  $("#ev-msg").textContent = "Uploading…";
  // a few certificates per request, so a slow connection or proxy never times out
  const r = { files: [], warnings: [] };
  const parts = chunked(files, 4);
  try {
    for (let i = 0; i < parts.length; i++) {
      const fd = new FormData();
      parts[i].forEach(({ file, name }) => fd.append("files", file, name));
      if (can("admin") && $("#ev-club").value.trim()) fd.append("club", $("#ev-club").value.trim());
      const from = i * 4 + 1, to = Math.min(files.length, (i + 1) * 4);
      const label = files.length > 4 ? ` ${from}–${to} of ${files.length}` : "";
      try {
        const out = await upload("/api/events/from-certificates", fd, (f) => {
          $("#ev-msg").textContent = f < 1 ? `Uploading certificates${label}… ${Math.round(100 * f)}%`
            : `Reading the event name off certificates${label} and learning each design…`;
        });
        r.files.push(...out.files); r.warnings.push(...out.warnings);
      } catch (err) {
        if (/log in/i.test(err.message)) throw err;
        r.warnings.push(err.message);
      }
    }
    eventPicker.clear(); $("#ev-msg").textContent = "";
    $("#ev-report").innerHTML = r.files.map((f) => {
      const [icon, what] = ACTION[f.action] || ["•", f.action];
      const d = f.detected || {};
      return `<div class="report-item ${f.action}"><span class="ic">${icon}</span><div>
        ${esc(what)} <b>${esc(f.event_name || "—")}</b>${f.action === "created" && d.date ? ` <span class="muted">(${esc(prettyDate(d.date))})</span>` : ""}
        <div class="muted small">${esc(state.privacy ? "certificate" : f.file)} · ${esc(f.how)}</div></div></div>`;
    }).join("")
      + (r.files.some((f) => f.action === "created") ? '<p class="small muted">Name not quite right? Use <b>Edit</b> on the event below.</p>' : "")
      + (r.warnings.length ? `<div class="warnings">${r.warnings.map((w) => `<div>⚠️ ${esc(w)}</div>`).join("")}</div>` : "");
    loadEvents();
  } catch (err) {
    $("#ev-msg").textContent = err.message;
  } finally { $("#ev-register").disabled = !eventPicker.files().length; }
});

async function loadEvents() {
  const list = await api("/api/events");
  const mine = (ev) => can("admin") || (can("club_head") && (state.user.club || "").toLowerCase() === ev.club.toLowerCase());
  $("#events").innerHTML = list.map((ev) => {
    const s = ev.summary || {};
    const editable = mine(ev) && !readOnly(ev);
    return `<div class="card event" data-ev="${ev.id}">
      ${ev.status === "ready" ? `<img loading="lazy" alt="Learned design" src="${withToken(`/api/events/${ev.id}/preview.png${state.privacy ? "?private=1" : ""}`)}">` : `<img alt="">`}
      <div class="body">
        <h3>${esc(ev.name)} <span class="chip ${ev.status}">${ev.status === "ready" ? "ready" : "needs samples"}</span>${ev.locked ? ` <span class="chip lock" title="${esc(LOCK_TIP)}">🔒 demo</span>` : ""}</h3>
        <div class="meta">${esc(ev.club)}${ev.event_date ? " · " + esc(prettyDate(ev.event_date)) : ""}${ev.detected ? ' · <span title="Read off the first certificate uploaded">name read from the certificate</span>' : ""}</div>
        <form class="edit" hidden>
          <label>Event name <input name="name" required minlength="2" value="${esc(ev.name)}"></label>
          <label>Date <input name="date" type="date" value="${esc(ev.event_date || "")}"></label>
          <div class="row"><button class="primary" type="submit">Save</button><button type="button" data-act="cancel">Cancel</button></div>
        </form>
        ${ev.status === "ready" ? `<div class="facts">
          <b>${s.samples}</b> genuine sample(s) · fixed design <b>${s.fixed_area_percent}%</b> · ${s.name_fields} name field(s)<br>
          Made with: ${esc((s.made_with || []).join(", ") || "—")}${(s.name_fonts || []).length ? `<br>Name font: ${esc(s.name_fonts.join(", "))}` : ""}<br>
          Sample lock: <span class="hash">${esc((ev.manifest_sha256 || "").slice(0, 16))}…</span></div>` : ""}
        <div class="actions">
          ${ev.status === "ready" ? `<button data-act="integrity">Verify lock</button>
          <a class="button" target="_blank" href="${withToken(`/api/events/${ev.id}/qr.png`)}">QR code</a>
          <a class="button" target="_blank" href="${withToken(`/api/events/${ev.id}/fingerprint`)}">Fingerprint JSON</a>` : ""}
          ${editable ? `<button data-act="edit">Edit</button><button class="danger" data-act="delete">Delete</button>` : ""}
        </div>
        <div class="integrity small"></div>
        ${editable ? `<div class="upload">
          <label>Add more genuine certificates <input type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.webp,.bmp,.tif,.tiff,.zip" data-up></label>
          <button data-act="upload">Upload &amp; learn</button> <span class="small muted" data-msg></span>
        </div>` : ""}
      </div></div>`;
  }).join("") || '<p class="muted">No events yet.</p>';

  $$("#events [data-ev]").forEach((card) => {
    const id = +card.dataset.ev;
    const form = card.querySelector("form.edit");
    card.querySelector('[data-act="integrity"]')?.addEventListener("click", async () => {
      const r = await api(`/api/events/${id}/integrity`);
      card.querySelector(".integrity").innerHTML = r.ok
        ? `✅ All ${r.samples.length} genuine samples match their recorded SHA-256 hashes.`
        : `❌ The reference set was changed: ${r.samples.filter((x) => !x.ok).map((x) => esc(x.filename)).join(", ") || "manifest hash differs"}`;
    });
    card.querySelector('[data-act="edit"]')?.addEventListener("click", () => { form.hidden = !form.hidden; if (!form.hidden) form.name.focus(); });
    form.querySelector('[data-act="cancel"]').addEventListener("click", () => { form.hidden = true; });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api(`/api/events/${id}`, { method: "PATCH", json: { name: form.name.value.trim(), event_date: form.date.value || null } });
        loadEvents();
      } catch (err) { alert(err.message); }
    });
    card.querySelector('[data-act="delete"]')?.addEventListener("click", async () => {
      if (!confirm("Delete this event and its genuine samples?")) return;
      await api(`/api/events/${id}`, { method: "DELETE" }); loadEvents();
    });
    card.querySelector('[data-act="upload"]')?.addEventListener("click", async () => {
      const files = card.querySelector("[data-up]").files;
      if (!files.length) return;
      const fd = new FormData();
      [...files].forEach((f) => fd.append("files", f, f.name));
      const msg = card.querySelector("[data-msg]"); msg.textContent = "Learning…";
      try {
        const r = await upload(`/api/events/${id}/samples`, fd);
        msg.textContent = r.warnings?.length ? "Skipped: " + r.warnings.join("; ") : "Done"; setTimeout(loadEvents, 600);
      } catch (err) { msg.textContent = err.message; }
    });
  });
}

/* ------------------------------------------------------------ users */
$("#user-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/users", { method: "POST", json: { username: $("#u-name").value.trim(), password: $("#u-pass").value,
      role: $("#u-role").value, display_name: $("#u-display").value || null, club: $("#u-club").value || null,
      demo: $("#u-demo").checked } });
    $("#user-msg").textContent = "Account created."; e.target.reset(); loadUsers();
  } catch (err) { $("#user-msg").textContent = err.message; }
});
async function loadUsers() {
  const list = await api("/api/users");
  $("#users").innerHTML = list.map((u) => `<tr><td>${esc(u.username)}${u.demo ? ' <span class="chip draft" title="Listed on the login page">demo</span>' : ""}</td>
    <td>${esc(ROLE[u.role] || u.role)}</td><td>${esc(u.club || "")}</td>
    <td>${u.id !== state.user.id ? `<button class="danger" data-del="${u.id}">Delete</button>` : ""}</td></tr>`).join("");
  $$("#users [data-del]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("Delete this account?")) return;
    await api(`/api/users/${b.dataset.del}`, { method: "DELETE" }); loadUsers();
  }));
}

/* ------------------------------------------------------------ start */
(async () => {
  loadDemoAccounts();
  try {  // a public site can ask for Privacy mode to start switched on
    const h = await (await fetch("/api/health")).json();
    if (h.privacy_default) { $("#privacy").checked = true; state.privacy = true; document.body.classList.add("privacy"); }
  } catch (e) { /* offline */ }
  const t = recall("cg_token");
  if (!t) return;
  state.token = t;
  try { startSession(t, await api("/api/auth/me")); } catch (e) { logout(); }
})();
