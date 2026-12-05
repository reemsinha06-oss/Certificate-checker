/* CertiGuard web console - plain JavaScript, no build step. Talks only to the API under /api. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const VERDICT = { consistent: "Matches genuine", review: "Needs a closer look", high_risk: "Likely edited or fake",
  unregistered: "Event not registered", error: "Could not read" };
const RISKCOL = (r) => (r >= 60 ? "var(--bad)" : r >= 30 ? "#f29900" : "var(--ok)");

const state = { token: null, user: null, privacy: false, batch: null, filter: "all", poll: null, files: [] };

function store(k, v) { try { v === null ? sessionStorage.removeItem(k) : sessionStorage.setItem(k, v); } catch (e) { /* storage may be blocked */ } }
function recall(k) { try { return sessionStorage.getItem(k); } catch (e) { return null; } }

async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  if (opts.json !== undefined) { headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(opts.json); }
  const res = await fetch(path, { ...opts, headers });
  if (res.status === 401) { logout(); throw new Error("Please log in again"); }
  if (!res.ok) {
    let msg = res.statusText;
    try { const j = await res.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch (e) { /* not JSON */ }
    throw new Error(msg);
  }
  return res.status === 204 ? null : res.json();
}
const withToken = (url) => `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(state.token)}`;
const can = (...roles) => state.user && roles.includes(state.user.role);

/* ------------------------------------------------------------ login */
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#login-error").textContent = "";
  try {
    const r = await api("/api/auth/login", { method: "POST", json: { username: $("#login-user").value, password: $("#login-pass").value } });
    startSession(r.access_token, r.user);
  } catch (err) { $("#login-error").textContent = err.message; }
});
$$("[data-demo]").forEach((b) => b.addEventListener("click", () => {
  const [u, p] = b.dataset.demo.split(":"); $("#login-user").value = u; $("#login-pass").value = p;
}));

function startSession(token, user) {
  state.token = token; state.user = user; store("cg_token", token);
  $("#login-screen").hidden = true; $("#app").hidden = false;
  $("#who").textContent = `${user.display_name || user.username} · ${user.role.replace("_", " ")}${user.club ? " · " + user.club : ""}`;
  $$("[data-roles]").forEach((el) => { el.hidden = !el.dataset.roles.split(",").includes(user.role); });
  const verifier = can("admin", "teacher", "hod", "proctor");
  $('[data-view="check"]').hidden = !verifier;
  show(verifier ? "check" : "events");
}
function logout() {
  state.token = null; state.user = null; store("cg_token", null); clearInterval(state.poll);
  $("#app").hidden = true; $("#login-screen").hidden = false;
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
  if (state.batch) renderBatch(state.batch);
  if (!$("#view-events").hidden) loadEvents();
});

/* ------------------------------------------------------------ upload a batch */
const drop = $("#drop");
drop.addEventListener("click", () => $("#files").click());
drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") $("#files").click(); });
["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (e) => setFiles([...e.dataTransfer.files]));
$("#files").addEventListener("change", (e) => setFiles([...e.target.files]));
function setFiles(files) {
  state.files = files.filter((f) => /\.(pdf|png|jpe?g|webp|bmp|tiff?)$/i.test(f.name));
  $("#drop-count").textContent = state.files.length ? `${state.files.length} file(s) ready` : "PDF, JPG, PNG, WEBP";
  $("#start").disabled = !state.files.length;
}
$("#start").addEventListener("click", async () => {
  const fd = new FormData();
  state.files.forEach((f) => fd.append("files", f, f.name));
  if ($("#roster").files[0]) fd.append("roster", $("#roster").files[0]);
  if ($("#batch-label").value) fd.append("label", $("#batch-label").value);
  $("#start").disabled = true;
  try {
    const b = await api("/api/verify/batch", { method: "POST", body: fd });
    setFiles([]); $("#files").value = "";
    watchBatch(b.id);
  } catch (err) { alert(err.message); $("#start").disabled = false; }
});

async function loadBatches() {
  try {
    const list = await api("/api/verify/batches");
    $("#batches").innerHTML = list.length ? list.map((b) => `
      <div class="item" data-batch="${b.id}">
        <div><b>${esc(b.label || "Batch " + b.id)}</b><div class="muted small">${esc(b.created_at.replace("T", " ").slice(0, 16))} · ${b.total} file(s)</div></div>
        <div class="small">${b.status !== "done" ? `${b.done}/${b.total}` :
          `${(b.counts.high_risk || 0) ? `<span class="chip high_risk">${b.counts.high_risk}</span> ` : ""}${(b.counts.review || 0) ? `<span class="chip review">${b.counts.review}</span>` : ""}`}</div>
      </div>`).join("") : '<p class="muted">No batches yet.</p>';
    $$("#batches [data-batch]").forEach((el) => el.addEventListener("click", () => watchBatch(+el.dataset.batch)));
  } catch (e) { /* not a verifier */ }
}

function watchBatch(id) {
  clearInterval(state.poll);
  const tick = async () => {
    const b = await api(`/api/verify/batches/${id}`);
    state.batch = b;
    const pct = b.total ? Math.round((100 * b.done) / b.total) : 100;
    $("#progress").hidden = b.status === "done";
    $("#progress .bar").style.width = `${pct}%`;
    $("#progress span").textContent = `Checking ${b.done} / ${b.total}`;
    renderBatch(b);
    if (b.status === "done") { clearInterval(state.poll); $("#start").disabled = !state.files.length; loadBatches(); }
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
  $("#csv").href = withToken(`/api/verify/batches/${b.id}/report.csv`);
  const counts = b.counts || {};
  const order = ["all", "high_risk", "review", "consistent", "unregistered", "error"];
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
    </tr>`).join("") || '<tr><td colspan="5" class="muted">Nothing here yet.</td></tr>';
  $$("#results tr[data-r]").forEach((el) => el.addEventListener("click", () => openResult(+el.dataset.r)));
}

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

/* ------------------------------------------------------------ events */
$("#event-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/events", { method: "POST", json: { name: $("#ev-name").value, event_date: $("#ev-date").value || null, club: $("#ev-club").value || null } });
    e.target.reset(); loadEvents();
  } catch (err) { alert(err.message); }
});

async function loadEvents() {
  const list = await api("/api/events");
  const mine = (ev) => can("admin") || (can("club_head") && (state.user.club || "").toLowerCase() === ev.club.toLowerCase());
  $("#events").innerHTML = list.map((ev) => {
    const s = ev.summary || {};
    return `<div class="card event" data-ev="${ev.id}">
      ${ev.status === "ready" ? `<img loading="lazy" alt="Learned design" src="${withToken(`/api/events/${ev.id}/preview.png${state.privacy ? "?private=1" : ""}`)}">` : `<img alt="">`}
      <div class="body">
        <h3>${esc(ev.name)} <span class="chip ${ev.status}">${ev.status === "ready" ? "ready" : "needs samples"}</span></h3>
        <div class="meta">${esc(ev.club)}${ev.event_date ? " · " + esc(ev.event_date) : ""}</div>
        ${ev.status === "ready" ? `<div class="facts">
          <b>${s.samples}</b> genuine sample(s) · fixed design <b>${s.fixed_area_percent}%</b> · ${s.name_fields} name field(s)<br>
          Made with: ${esc((s.made_with || []).join(", ") || "—")}${(s.name_fonts || []).length ? `<br>Name font: ${esc(s.name_fonts.join(", "))}` : ""}<br>
          Sample lock: <span class="hash">${esc((ev.manifest_sha256 || "").slice(0, 16))}…</span></div>` : ""}
        <div class="actions">
          ${ev.status === "ready" ? `<button data-act="integrity">Verify lock</button>
          <a class="button" target="_blank" href="${withToken(`/api/events/${ev.id}/qr.png`)}">QR code</a>
          <a class="button" target="_blank" href="${withToken(`/api/events/${ev.id}/fingerprint`)}">Fingerprint JSON</a>` : ""}
          ${mine(ev) ? `<button class="danger" data-act="delete">Delete</button>` : ""}
        </div>
        <div class="integrity small"></div>
        ${mine(ev) ? `<div class="upload">
          <label>Add genuine certificates <input type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.webp" data-up></label>
          <label>Recipient names, same order (optional) <input data-names placeholder="Asha Rao, Rahul N"></label>
          <button data-act="upload">Upload &amp; learn</button> <span class="small muted" data-msg></span>
        </div>` : ""}
      </div></div>`;
  }).join("") || '<p class="muted">No events yet.</p>';

  $$("#events [data-ev]").forEach((card) => {
    const id = +card.dataset.ev;
    card.querySelector('[data-act="integrity"]')?.addEventListener("click", async () => {
      const r = await api(`/api/events/${id}/integrity`);
      card.querySelector(".integrity").innerHTML = r.ok
        ? `✅ All ${r.samples.length} genuine samples match their recorded SHA-256 hashes.`
        : `❌ The reference set was changed: ${r.samples.filter((x) => !x.ok).map((x) => esc(x.filename)).join(", ") || "manifest hash differs"}`;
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
      const names = card.querySelector("[data-names]").value; if (names) fd.append("recipients", names);
      const msg = card.querySelector("[data-msg]"); msg.textContent = "Learning…";
      try {
        const r = await api(`/api/events/${id}/samples`, { method: "POST", body: fd });
        msg.textContent = r.warnings?.length ? "Skipped: " + r.warnings.join("; ") : "Done"; setTimeout(loadEvents, 600);
      } catch (err) { msg.textContent = err.message; }
    });
  });
}

/* ------------------------------------------------------------ users */
$("#user-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/users", { method: "POST", json: { username: $("#u-name").value, password: $("#u-pass").value,
      role: $("#u-role").value, display_name: $("#u-display").value || null, club: $("#u-club").value || null } });
    $("#user-msg").textContent = "Account created."; e.target.reset(); loadUsers();
  } catch (err) { $("#user-msg").textContent = err.message; }
});
async function loadUsers() {
  const list = await api("/api/users");
  $("#users").innerHTML = list.map((u) => `<tr><td>${esc(u.username)}</td><td>${esc(u.role)}</td><td>${esc(u.club || "")}</td>
    <td>${u.id !== state.user.id ? `<button class="danger" data-del="${u.id}">Delete</button>` : ""}</td></tr>`).join("");
  $$("#users [data-del]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("Delete this account?")) return;
    await api(`/api/users/${b.dataset.del}`, { method: "DELETE" }); loadUsers();
  }));
}

/* ------------------------------------------------------------ resume session */
(async () => {
  const t = recall("cg_token");
  if (!t) return;
  state.token = t;
  try { startSession(t, await api("/api/auth/me")); } catch (e) { logout(); }
})();
