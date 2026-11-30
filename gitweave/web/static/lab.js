// gw lab front end. Polls /api/state, renders it, and drives the sandbox through
// small POST actions. All text that came from peers or git goes through esc().

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const short = (oid) => (oid ? oid.slice(0, 7) : "–");
const kb = (n) => (n == null ? "–" : n >= 1024 ? `${(n / 1024).toFixed(1)} KiB` : `${Math.round(n)} B`);
const hhmmss = (t) => new Date(t * 1000).toLocaleTimeString([], { hour12: false });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const PEER_COLORS = ["#3E7CB1", "#E07A3F", "#3BA272", "#8E6CC0", "#D0546B", "#2A9D9F",
  "#B8902A", "#5C6BC0", "#C0712B", "#4F8A5B", "#A0569A", "#3F8FB8"];
const pc = (i) => (i == null ? "#9AA3AD" : PEER_COLORS[i % PEER_COLORS.length]);

// A stable colour per commit, so "same colour = same commit" across tables and graph.
function oidStyle(oid) {
  if (!oid) return "background:#F1F3F5;color:#9AA3AD";
  const h = parseInt(oid.slice(0, 6), 16) % 360;
  return `background:hsl(${h} 60% 90%);color:hsl(${h} 45% 28%)`;
}
const oidChip = (oid) => `<span class="oid" style="${oidStyle(oid)}" title="${esc(oid || "")}">${esc(short(oid))}</span>`;

let S = { peers: [], events: [], log: [], rid: null };
let selected = 0;
let panelKey = "";

async function getJSON(url) {
  const r = await fetch(url, { cache: "no-store" });
  const d = await r.json();
  if (!r.ok) throw new Error(d.error || r.statusText);
  return d;
}

async function post(url, body) {
  const r = await fetch(url, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
  });
  const d = await r.json();
  if (!r.ok) throw new Error(d.error || r.statusText);
  return d;
}

const peerByNid = (nid) => S.peers.find((p) => p.nid === nid);
const nameOf = (nid) => (peerByNid(nid) || {}).alias || nid.slice(0, 8) + "…";
const who = (i) => (i == null ? `<span class="who"><span class="dot" style="background:${pc(null)}"></span>?</span>`
  : `<span class="who" style="color:${pc(i)}"><span class="dot" style="background:${pc(i)}"></span>${esc(S.peers[i]?.alias ?? "peer" + i)}</span>`);

// -------------------------------------------------------------------------- refresh

async function refresh() {
  try {
    S = await getJSON("/api/state");
  } catch (e) {
    $("summary").innerHTML = `<span class="chip bad">lab server not reachable: ${esc(e.message)}</span>`;
    return;
  }
  if (selected >= S.peers.length) selected = 0;
  if (S.job && lastJob[S.job.exp] !== S.job.id && EXPS.length) {
    lastJob[S.job.exp] = S.job.id;
    const jobEl = $(`exp-${S.job.exp}`)?.querySelector(".job");
    if (jobEl) { jobEl.hidden = false; pollJob(S.job.exp, S.job.id); }
  }
  renderSummary();
  renderTopology();
  renderCards();
  renderPanel();
  renderRepo();
  renderFeed();
  renderGraph();
}

function repoVerdict() {
  const withRepo = S.peers.filter((p) => p.repo && !p.repo.error);
  if (!S.rid) return { cls: "none", text: "No repository yet. Select a peer below and create one, or run the guided demo." };
  if (!withRepo.length) return { cls: "info", text: "Repository created; waiting for peers to hold it." };
  const div = withRepo.filter((p) => p.repo.diverged);
  if (div.length) {
    const c = div[0].repo.candidates.map((o) => oidChip(o)).join(" and ");
    return { cls: "warn", text: `<b>Diverged</b> on ${div.length} of ${withRepo.length} peers: delegate heads ${c}
      do not descend from each other. Canonical is held at their merge-base, so no work is lost.
      A delegate has to merge and push.` };
  }
  const heads = new Set(withRepo.map((p) => p.repo.canonical));
  const followers = S.peers.filter((p) => p.follows).length;
  if (heads.size === 1 && withRepo.length === followers) {
    return { cls: "ok", text: `<b>In agreement.</b> All ${withRepo.length} peers that follow the repo
      compute the same canonical <code>${esc(withRepo[0].repo.branch)}</code> = ${oidChip([...heads][0])}.` };
  }
  return { cls: "info", text: `<b>Converging.</b> ${withRepo.length} of ${followers} following peers hold
    the repo; ${heads.size} different canonical heads seen. Announcements and anti-entropy will close the gap.` };
}

function renderSummary() {
  const on = S.peers.filter((p) => p.running).length;
  const v = repoVerdict();
  const chips = [
    `<span class="chip ${on ? "ok" : ""}">${on} of ${S.peers.length} peers online</span>`,
    S.rid ? `<span class="chip ${v.cls === "ok" ? "ok" : v.cls === "warn" ? "warn" : "info"}">${
      v.cls === "ok" ? "repository in agreement" : v.cls === "warn" ? "repository diverged" : "repository syncing"}</span>`
      : `<span class="chip">no repository</span>`,
  ];
  if (S.job) chips.push(`<span class="chip info">running ${esc(S.job.exp)}…</span>`);
  $("summary").innerHTML = chips.join("");
}

// -------------------------------------------------------------------------- network

function renderTopology() {
  const n = S.peers.length;
  if (!n) {
    $("topology").innerHTML = `<div class="empty">No peers yet. Click <b>+ Add peer</b>, or run the guided demo.</div>`;
    return;
  }
  const r = n === 1 ? 0 : Math.min(115, 40 + n * 14);
  const W = 900, H = 2 * r + 70, cx = W / 2, cy = H / 2 + 4;
  const pos = S.peers.map((p, i) => {
    const a = -Math.PI / 2 + (2 * Math.PI * i) / n;
    return { x: cx + r * 1.9 * Math.cos(a), y: cy + r * Math.sin(a) };
  });
  const idx = Object.fromEntries(S.peers.map((p) => [p.nid, p.idx]));
  const seen = new Set();
  let edges = "";
  S.peers.forEach((p) => {
    if (!p.running) return;
    p.known.forEach((nid) => {
      const j = idx[nid];
      if (j == null) return;
      const key = [p.idx, j].sort().join("-");
      if (seen.has(key)) return;
      seen.add(key);
      const live = S.peers[j].running;
      edges += `<line x1="${pos[p.idx].x}" y1="${pos[p.idx].y}" x2="${pos[j].x}" y2="${pos[j].y}"
        stroke="${live ? "#C9CED6" : "#E5E7EB"}" stroke-width="1.5" ${live ? "" : 'stroke-dasharray="3 4"'}/>`;
    });
  });
  // Recent fetches flash as coloured arrows from the source peer.
  const now = Date.now() / 1000;
  let flows = "";
  S.events.filter((e) => e.from != null && e.t > now - 5 && pos[e.from] && pos[e.to]).forEach((e) => {
    const a = pos[e.from], b = pos[e.to];
    const dx = b.x - a.x, dy = b.y - a.y, L = Math.hypot(dx, dy) || 1, k = 30 / L;
    flows += `<line class="pulse" x1="${a.x + dx * k}" y1="${a.y + dy * k}" x2="${b.x - dx * k}" y2="${b.y - dy * k}"
      stroke="${pc(e.from)}" stroke-width="3" marker-end="url(#arrow${e.from % PEER_COLORS.length})"/>`;
  });
  const markers = PEER_COLORS.map((c, i) => `<marker id="arrow${i}" viewBox="0 0 10 10" refX="8" refY="5"
    markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="${c}"/></marker>`).join("");
  const delegates = new Set();
  S.peers.forEach((p) => p.repo && !p.repo.error && p.repo.delegates.forEach((d) => delegates.add(d)));
  const nodes = S.peers.map((p, i) => {
    const { x, y } = pos[i];
    const col = p.running ? pc(i) : "#C3C9D0";
    const isDel = delegates.has(p.did);
    const div = p.repo && !p.repo.error && p.repo.diverged;
    return `<g class="peer-node" data-peer="${i}">
      ${i === selected ? `<circle cx="${x}" cy="${y}" r="31" fill="none" stroke="${pc(i)}" stroke-width="2" opacity="0.45"/>` : ""}
      <circle cx="${x}" cy="${y}" r="24" fill="${p.running ? col : "#fff"}" stroke="${col}" stroke-width="2.5"
        ${p.running ? "" : 'stroke-dasharray="4 3"'}/>
      <text x="${x}" y="${y + 5}" text-anchor="middle" font-size="14" font-weight="700"
        fill="${p.running ? "#fff" : "#9AA3AD"}">${esc(p.alias[0].toUpperCase())}</text>
      <text x="${x}" y="${y + 44}" text-anchor="middle" font-size="13" font-weight="600" fill="${p.running ? pc(i) : "#9AA3AD"}">${esc(p.alias)}</text>
      <text x="${x}" y="${y + 59}" text-anchor="middle" font-size="11" fill="#6A737D">${
        p.running ? (isDel ? "★ delegate" : "follower") : "offline"}${div ? " · diverged" : ""}</text>
    </g>`;
  }).join("");
  $("topology").innerHTML = `<svg viewBox="0 0 ${W} ${H + 40}" role="img" aria-label="Peer network">
    <defs>${markers}</defs>${edges}${flows}${nodes}</svg>`;
}

function renderCards() {
  $("peer-cards").innerHTML = S.peers.map((p, i) => {
    const st = p.running ? `<span class="tag ok">online</span>` : `<span class="tag warn">offline</span>`;
    const wc = p.wc ? `${oidChip(p.wc.head)}${Object.keys(p.wc.conflicts).length ? ' <span class="tag bad">conflict</span>' : ""}`
      : `<span class="dim">no working copy</span>`;
    return `<div class="peer-card ${i === selected ? "sel" : ""}" data-peer="${i}" style="--peer:${pc(i)}">
      <div class="name">${esc(p.alias)} ${st}</div>
      <div class="meta">${wc}</div>
      <div class="meta">gossip ${kb(p.gossip_in)} in · ${kb(p.gossip_out)} out</div>
    </div>`;
  }).join("");
}

// -------------------------------------------------------------------------- selected peer

function renderPanel() {
  const p = S.peers[selected];
  if (!p) { $("panel").innerHTML = ""; panelKey = ""; return; }
  const conflictKey = p.wc ? Object.keys(p.wc.conflicts).join(",") : "";
  const key = [selected, S.rid, !!p.wc, S.peers.length, conflictKey].join("|");
  if (key !== panelKey) { buildPanel(p); panelKey = key; }
  const status = $("p-status");
  if (status) {
    status.className = "tag " + (p.running ? "ok" : "warn");
    status.textContent = p.running ? "online" : "offline (partitioned)";
    $("p-start").disabled = p.running;
    $("p-stop").disabled = !p.running;
    const isDel = p.repo && !p.repo.error && p.repo.delegates.includes(p.did);
    $("p-role").textContent = !S.rid ? "" : isDel ? "★ delegate" : "follower";
    const wcInfo = $("p-wc");
    if (wcInfo && p.wc) {
      const own = p.repo && !p.repo.error && (p.repo.namespaces.find((n) => n.self) || {}).head;
      const pending = own && own !== p.wc.head;
      wcInfo.innerHTML = `working copy at ${oidChip(p.wc.head)} <span class="dim">${esc(p.wc.subject)}</span>
        ${pending ? '<span class="tag warn">not pushed yet</span>' : own ? '<span class="tag ok">published</span>' : ""}`;
    }
  }
}

function buildPanel(p) {
  const i = p.idx;
  const others = S.peers.filter((q) => q.idx !== i);
  let repoGroup;
  if (!S.rid) {
    repoGroup = `<div class="group"><div class="group-title">Repository</div>
      <div class="row"><input id="r-name" class="field grow" value="demo" aria-label="name">
        <label class="mini">commits<input id="r-commits" class="field num" type="number" value="3" min="1" max="50"></label></div>
      <div class="row">Delegates: ${S.peers.map((q) => `<label class="check" style="color:${pc(q.idx)}">
        <input type="checkbox" class="r-del" value="${q.idx}" ${q.idx === i || (q.idx === 1 && i === 0) ? "checked" : ""}>${esc(q.alias)}</label>`).join(" ")}</div>
      <div class="row"><label class="mini">threshold<input id="r-thr" class="field num" type="number" value="1" min="1"></label>
        <button class="btn primary" data-act="create">Create repository</button></div>
      <p class="hint">Writes an identity document listing the delegates and threshold; the repo ID is its hash.
        Every other peer starts following it.</p></div>`;
  } else if (!p.wc) {
    repoGroup = `<div class="group"><div class="group-title">Repository</div>
      <button class="btn primary" data-act="clone">Clone ${esc(S.rid.slice(0, 14))}…</button>
      <p class="hint">Fetch the delegates' namespaces from a peer, verify their signed refs, then check
        out the canonical branch.</p></div>`;
  } else {
    repoGroup = `<div class="group"><div class="group-title">Work</div>
      <p id="p-wc" class="hint" style="margin:0 0 8px"></p>
      <div class="row"><input id="c-file" class="field" value="${esc(p.alias)}.txt" aria-label="file" style="width:130px">
        <input id="c-text" class="field grow" placeholder="line to append (optional)"></div>
      <div class="row"><input id="c-msg" class="field grow" placeholder="commit message (optional)">
        <button class="btn" data-act="commit">Commit</button>
        <button class="btn primary" data-act="push">Push</button></div>
      <p class="hint"><b>Commit</b> is local Git. <b>Push</b> copies your branches into your own namespace,
        signs a new sigrefs record (its parent is your previous one) and announces it.
        Two peers editing <code>README.md</code> will conflict.</p></div>`;
  }
  const mergeGroup = p.wc ? `<div class="group"><div class="group-title">Merge</div>
      <div class="row">take work from
        <select id="m-from" class="field">${others.map((q) => `<option value="${q.idx}">${esc(q.alias)}</option>`).join("")}</select>
        <button class="btn" data-act="merge">Merge</button></div>
      <p class="hint">Plain <code>git merge</code> of that peer's verified branch into your working copy:
        fast-forward if possible, a merge commit otherwise. Push afterwards to publish it.</p>
      <div id="p-conflict"></div></div>` : "";
  $("panel").innerHTML = `<div class="panel" style="--peer:${pc(i)}">
    <div class="panel-head"><span class="dot" style="background:${pc(i)};width:14px;height:14px"></span>
      <h3>${esc(p.alias)}</h3><span id="p-status" class="tag"></span><span id="p-role" class="tag"></span>
      <span class="mono dim" title="${esc(p.did)}">${esc(p.did.slice(0, 22))}…</span></div>
    <div class="groups">
      <div class="group"><div class="group-title">Network</div>
        <div class="row"><button id="p-start" class="btn" data-act="start">Bring online</button>
          <button id="p-stop" class="btn" data-act="stop">Take offline</button>
          <button class="btn" data-act="sync">Sync now</button></div>
        <p class="hint">Offline = partitioned: the peer can still commit and sign, but neither serves nor
          fetches. <b>Sync</b> runs one anti-entropy round: compare signed-ref digests, fetch on mismatch.</p></div>
      ${repoGroup}
      ${mergeGroup}
      <div class="group"><div class="group-title">Gossip settings</div>
        <div class="row">
          <label class="mini">fanout<input id="g-fan" class="field num" type="number" min="1" max="16" value="${p.fanout}"></label>
          <label class="mini">drop %<input id="g-drop" class="field num" type="number" min="0" max="100" value="${Math.round(p.drop_rate * 100)}"></label>
          <label class="mini">anti-entropy s<input id="g-ae" class="field num" type="number" min="0.5" step="0.5" value="${p.antientropy_interval}"></label>
          <button class="btn" data-act="config">Apply</button></div>
        <p class="hint">Fanout = peers each announcement goes to. Drop = share of incoming announcements
          ignored (R-EXP-4). Applying restarts the node.</p></div>
    </div></div>`;
  const conf = p.wc ? p.wc.conflicts : {};
  if (Object.keys(conf).length) {
    $("p-conflict").innerHTML = `<div class="conflict"><b>Merge conflict.</b>
      <span class="dim">Edit each file: keep what you want and delete the <code>&lt;&lt;&lt;&lt;&lt;&lt;&lt;</code>,
      <code>=======</code>, <code>&gt;&gt;&gt;&gt;&gt;&gt;&gt;</code> lines.</span>
      ${Object.entries(conf).map(([f, txt]) => `<div class="mono" style="margin-top:10px">${esc(f)}</div>
        <textarea class="c-file" data-file="${esc(f)}">${esc(txt)}</textarea>`).join("")}
      <div class="row"><button class="btn primary" data-act="resolve">Commit resolution</button>
        <button class="btn" data-act="abort">Abort merge</button></div></div>`;
  }
}

async function act(name, btn) {
  const i = selected;
  const p = S.peers[i];
  const v = (id) => $(id)?.value;
  const calls = {
    start: () => post("/api/peer/start", { peer: i }),
    stop: () => post("/api/peer/stop", { peer: i }),
    sync: () => post("/api/sync", { peer: i }),
    create: () => post("/api/repo/create", {
      peer: i, name: v("r-name") || "demo", commits: +v("r-commits") || 3, threshold: +v("r-thr") || 1,
      delegates: [...document.querySelectorAll(".r-del:checked")].map((c) => +c.value),
    }),
    clone: () => post("/api/clone", { peer: i }),
    commit: () => post("/api/commit", { peer: i, file: v("c-file"), text: v("c-text"), message: v("c-msg") })
      .then((r) => { $("c-text").value = ""; $("c-msg").value = ""; return r; }),
    push: () => post("/api/push", { peer: i }),
    merge: () => post("/api/merge", { peer: i, from: +v("m-from") }),
    resolve: () => post("/api/resolve", { peer: i, files: Object.fromEntries(
      [...document.querySelectorAll(".c-file")].map((t) => [t.dataset.file, t.value])) }),
    abort: () => post("/api/abort", { peer: i }),
    config: () => post("/api/peer/config", { peer: i, fanout: +v("g-fan"),
      drop_rate: (+v("g-drop") || 0) / 100, antientropy_interval: +v("g-ae") }),
  };
  if (!calls[name] || !p) return;
  await withBusy(btn, $("pg-msg"), calls[name]);
}

async function withBusy(btn, msgEl, fn) {
  if (btn) { btn.classList.add("busy"); btn.disabled = true; }
  msgEl.className = msgEl.className.replace(/\b(err|ok)\b/g, "").trim();
  try {
    const r = await fn();
    if (r && r.conflict) { msgEl.textContent = "Conflict: resolve it in the editor below."; msgEl.classList.add("err"); }
    else msgEl.textContent = "";
    panelKey = "";
    await refresh();
    return r;
  } catch (e) {
    msgEl.textContent = e.message;
    msgEl.classList.add("err");
    throw e;
  } finally {
    if (btn) { btn.classList.remove("busy"); btn.disabled = false; }
  }
}

// -------------------------------------------------------------------------- repository

function renderRepo() {
  const v = repoVerdict();
  $("repo-banner").className = "banner " + v.cls;
  $("repo-banner").innerHTML = v.text;
  const base = S.peers.find((p) => p.repo && !p.repo.error);
  if (!base) { $("matrix").innerHTML = ""; return; }
  const dels = base.repo.namespaces.filter((n) => n.delegate).map((n) => n.nid);
  base.repo.delegates.forEach((d) => {
    const nid = d.replace("did:key:", "");
    if (!dels.includes(nid)) dels.push(nid);
  });
  const head = `<thead><tr><th>Peer</th><th>Node</th><th>Canonical</th>
    ${dels.map((d) => `<th>${who(peerByNid(d)?.idx)}'s head <span class="dim">as seen</span></th>`).join("")}
    <th>Working copy</th><th>Signatures</th></tr></thead>`;
  const rows = S.peers.map((p, i) => {
    const r = p.repo;
    if (!r || r.error) {
      return `<tr><td>${who(i)}</td><td>${p.running ? '<span class="tag ok">online</span>' : '<span class="tag warn">offline</span>'}</td>
        <td colspan="${dels.length + 3}" class="dim">${r ? esc(r.error) : p.follows ? "follows, not fetched yet" : "does not follow"}</td></tr>`;
    }
    const cells = dels.map((d) => {
      const ns = r.namespaces.find((n) => n.nid === d);
      return `<td>${ns ? oidChip(ns.head) : '<span class="dim">not received</span>'}</td>`;
    }).join("");
    const bad = r.namespaces.filter((n) => !n.verified).length;
    return `<tr><td>${who(i)}</td>
      <td>${p.running ? '<span class="tag ok">online</span>' : '<span class="tag warn">offline</span>'}</td>
      <td>${oidChip(r.canonical)} ${r.diverged ? '<span class="tag warn">diverged</span>' : ""}</td>${cells}
      <td>${p.wc ? oidChip(p.wc.head) : '<span class="dim">–</span>'}</td>
      <td>${bad ? `<span class="tag bad">${bad} unverified</span>` : `<span class="tag ok">${r.namespaces.length} verified</span>`}</td></tr>`;
  }).join("");
  $("matrix").innerHTML = head + `<tbody>${rows}</tbody>`;
}

let graphKey = "";
async function renderGraph() {
  const p = S.peers[selected];
  $("graph-who").textContent = p ? `as seen by ${p.alias}` : "";
  if (!p || !p.repo || p.repo.error) { $("graph").innerHTML = '<p class="note">Nothing to show yet.</p>'; graphKey = ""; return; }
  const ns = p.repo.namespaces.map((n) => n.head).join(",");
  const key = [selected, ns, p.repo.canonical].join("|");
  if (key === graphKey) return;
  graphKey = key;
  let g;
  try { g = await getJSON(`/api/graph?peer=${selected}`); } catch (e) { return; }
  drawGraph($("graph"), g);
}

function drawGraph(el, g) {
  if (!g.commits.length) { el.innerHTML = ""; return; }
  const ROW = 28, LANE = 18, X0 = 14, Y0 = 18;
  const lanes = [], pos = {};
  g.commits.forEach((c, i) => {
    let lane = lanes.indexOf(c.oid);
    if (lane < 0) { lane = lanes.indexOf(null); if (lane < 0) lane = lanes.length; }
    lanes.forEach((o, j) => { if (o === c.oid) lanes[j] = null; });
    lanes[lane] = c.parents[0] || null;
    c.parents.slice(1).forEach((q) => {
      if (!lanes.includes(q)) { const f = lanes.indexOf(null); lanes[f < 0 ? lanes.length : f] = q; }
    });
    pos[c.oid] = { x: X0 + lane * LANE, y: Y0 + i * ROW, lane };
  });
  const byAlias = Object.fromEntries(S.peers.map((p) => [p.alias, p.idx]));
  const width = Math.max(...Object.values(pos).map((q) => q.x)) + 26;
  let edges = "", nodes = "", labels = "";
  g.commits.forEach((c) => {
    const a = pos[c.oid];
    const col = pc(byAlias[c.author]);
    c.parents.forEach((q) => {
      const b = pos[q];
      if (!b) return;
      edges += `<path d="M${a.x},${a.y} C${a.x},${a.y + ROW / 2} ${b.x},${b.y - ROW / 2} ${b.x},${b.y}"
        fill="none" stroke="${c.parents.length > 1 ? "#B8BEC6" : col}" stroke-opacity="0.55" stroke-width="2.2"/>`;
    });
    const isCanon = c.oid === g.canonical;
    nodes += `<circle cx="${a.x}" cy="${a.y}" r="${isCanon ? 7 : 5}" fill="${isCanon ? col : "#fff"}" stroke="${col}" stroke-width="2.4"/>`;
    const tips = (g.tips[c.oid] || []).map((nid) => {
      const q = peerByNid(nid);
      return `<tspan dx="8" fill="${pc(q?.idx)}" font-weight="600">● ${esc(q ? q.alias : nid.slice(0, 8))}</tspan>`;
    }).join("");
    labels += `<text x="${width + 8}" y="${a.y + 4}" font-size="12.5">
      <tspan style="font-family:ui-monospace,monospace" fill="#6A737D">${esc(short(c.oid))}</tspan>
      <tspan dx="10" fill="#212529">${esc(c.subject.slice(0, 60))}</tspan>
      <tspan dx="8" fill="${col}" font-size="11">${esc(c.author)}</tspan>
      ${isCanon ? `<tspan dx="10" fill="#1F5C40" font-weight="700">◆ canonical</tspan>` : ""}${tips}</text>`;
  });
  const h = Y0 + g.commits.length * ROW;
  el.innerHTML = `<svg width="1040" height="${h}" role="img" aria-label="Commit graph">${edges}${nodes}${labels}</svg>
    <p class="hint">Dots are coloured by author; ● marks the head of each peer's namespace;
      ◆ is the canonical commit this peer computes. Filled dot = canonical.</p>`;
}

// -------------------------------------------------------------------------- activity

function renderFeed() {
  const items = [
    ...S.log.map((l) => ({ t: l.t, cls: l.kind, k: "action", peer: l.peer, text: esc(l.text) })),
    ...S.events.map((e) => {
      if (e.kind) {
        const label = { dropped: "dropped an announcement (simulated loss)", gossip_reject: "rejected a gossip message",
          fetch_error: "fetch failed" }[e.kind] || e.kind;
        return { t: e.t, cls: e.kind === "dropped" ? "warn" : "bad", k: "gossip", peer: e.to,
          text: `${esc(label)} <span class="dim">${esc(e.detail)}</span>` };
      }
      const rej = Object.keys(e.rejected || {}).length;
      return { t: e.t, cls: rej ? "bad" : "", k: "fetch", peer: e.to,
        text: `fetched from ${who(e.from)}: ${kb(e.bytes_in)} in, ${kb(e.bytes_out)} out,
          ${(e.seconds * 1000).toFixed(0)} ms · ${e.accepted} namespace${e.accepted === 1 ? "" : "s"} accepted
          ${rej ? ` · <b>${rej} rejected</b>: ${esc(Object.values(e.rejected).join("; "))}` : ""}` };
    }),
  ].sort((a, b) => b.t - a.t).slice(0, 60);
  $("feed").innerHTML = items.length ? items.map((it) => `<li class="${it.cls || ""}">
      <span class="time">${hhmmss(it.t)}</span><span class="k"><span class="tag">${it.k}</span></span>
      <span>${it.peer == null ? "" : it.k === "action"
        ? `<span class="dot" style="background:${pc(it.peer)};margin-right:6px"></span>` : who(it.peer) + " "}<span class="text">${it.text}</span></span></li>`).join("")
    : `<li class="dim">Nothing yet.</li>`;
}

// -------------------------------------------------------------------------- guided demo

async function waitFor(pred, secs, what) {
  const end = Date.now() + secs * 1000;
  while (Date.now() < end) {
    await refresh();
    if (pred(S)) return;
    await sleep(500);
  }
  throw new Error(`timed out after ${secs} s waiting for ${what}`);
}
const nsHead = (p, ownerIdx) => {
  const owner = S.peers[ownerIdx];
  return p.repo && !p.repo.error && owner ? (p.repo.namespaces.find((n) => n.nid === owner.nid) || {}).head : null;
};

const DEMO = [
  { title: "Start three peers",
    explain: "alice, bob and carol each generate an Ed25519 key; the peer ID is a did:key. alice is the first seed; peer exchange finds the rest.",
    run: async () => {
      await post("/api/reset");
      for (let k = 0; k < 3; k++) await post("/api/peer/add");
      await waitFor((s) => s.peers.length === 3 && s.peers.every((p) => p.known.length >= 2), 20, "peers to find each other");
    } },
  { title: "alice creates a repository with two delegates",
    explain: "Delegates alice and bob, threshold 1: either one's head can move the canonical branch. The repo ID is the hash of this identity document.",
    run: async () => {
      selected = 0;
      await post("/api/repo/create", { peer: 0, name: "demo", commits: 3, delegates: [0, 1], threshold: 1 });
    } },
  { title: "bob and carol clone it",
    explain: "They fetch alice's namespace, verify her signed refs, and check out the canonical branch. bob pushes once, so his namespace exists too.",
    run: async () => {
      await post("/api/clone", { peer: 1 });
      await post("/api/clone", { peer: 2 });
      await post("/api/push", { peer: 1 });
      await waitFor((s) => s.peers.every((p) => p.repo && !p.repo.error && p.repo.namespaces.length >= 2), 30, "everyone to hold both namespaces");
    } },
  { title: "Partition: alice and bob go offline",
    explain: "Their node processes stop. They can still commit and sign, but they neither serve nor fetch.",
    run: async () => { await post("/api/peer/stop", { peer: 0 }); await post("/api/peer/stop", { peer: 1 }); } },
  { title: "Both commit and push while disconnected",
    explain: "Each signs a new sigrefs record locally. With the conflict option they both edit README.md; otherwise different files.",
    run: async () => {
      const conflict = $("demo-conflict").checked;
      for (const i of [0, 1]) {
        const name = S.peers[i].alias;
        await post("/api/commit", { peer: i, file: conflict ? "README.md" : `${name}.txt`,
          text: `${name} worked offline on this line`, message: `${name}: offline work` });
        await post("/api/push", { peer: i });
      }
    } },
  { title: "Heal: both come back, divergence is detected",
    explain: "Announcements and anti-entropy exchange the new records. Neither head descends from the other, so every peer reports divergence and holds canonical at the merge-base.",
    run: async () => {
      await post("/api/peer/start", { peer: 0 });
      await post("/api/peer/start", { peer: 1 });
      await waitFor((s) => s.peers.every((p) => p.repo && !p.repo.error && p.repo.diverged), 45, "all peers to see the divergence");
    } },
  { title: "alice merges bob's work and pushes",
    explain: "A plain Git merge in alice's working copy. If the edits conflict, the step pauses: fix the file in the editor in ② and press Continue.",
    run: async () => {
      selected = 0; panelKey = "";
      const r = await post("/api/merge", { peer: 0, from: 1 });
      if (r.conflict) return "pause";
      await post("/api/push", { peer: 0 });
    },
    resume: async () => {
      await refresh();
      if (S.peers[0].wc && Object.keys(S.peers[0].wc.conflicts).length) {
        const files = {};
        document.querySelectorAll(".c-file").forEach((t) => { files[t.dataset.file] = t.value; });
        await post("/api/resolve", { peer: 0, files });
      }
      await post("/api/push", { peer: 0 });
    } },
  { title: "bob fast-forwards; everyone converges",
    explain: "Once bob has fetched alice's merge he fast-forwards to it and pushes. Both delegates now agree, so every peer computes the same canonical head.",
    run: async () => {
      await waitFor(() => nsHead(S.peers[1], 0) === S.peers[0].wc.head, 30, "bob to receive alice's merge");
      await post("/api/merge", { peer: 1, from: 0 });
      await post("/api/push", { peer: 1 });
      const target = S.peers[0].wc.head;
      await waitFor((s) => s.peers.every((p) => p.repo && !p.repo.error && !p.repo.diverged && p.repo.canonical === target),
        45, "all peers to agree");
    } },
];
let demoAt = 0, demoPaused = false, demoBusy = false;

function renderSteps(state = {}) {
  $("steps").innerHTML = DEMO.map((s, i) => {
    let cls = i < demoAt ? "done" : i === demoAt ? "current" : "";
    if (state[i]) cls = state[i];
    return `<li class="${cls}"><b>${esc(s.title)}</b><span>${esc(s.explain)}</span></li>`;
  }).join("");
  $("demo-next").textContent = demoAt >= DEMO.length ? "Done ✓" : demoPaused ? "Continue" : `Run step ${demoAt + 1}`;
  $("demo-next").disabled = demoAt >= DEMO.length || demoBusy;
  $("demo-all").disabled = demoAt >= DEMO.length || demoBusy;
}

async function demoStep() {
  if (demoAt >= DEMO.length || demoBusy) return false;
  const step = DEMO[demoAt];
  demoBusy = true;
  renderSteps({ [demoAt]: "running" });
  $("demo-msg").className = "msg";
  $("demo-msg").textContent = `Running: ${step.title}…`;
  try {
    const r = demoPaused ? await step.resume() : await step.run();
    if (r === "pause") {
      demoPaused = true;
      $("demo-msg").className = "msg err";
      $("demo-msg").innerHTML = `Conflict. Scroll to <a href="#playground">② Playground</a>, edit the file in alice's panel, then press <b>Continue</b>.`;
      demoBusy = false;
      renderSteps({ [demoAt]: "paused" });
      return false;
    }
    demoPaused = false;
    demoAt += 1;
    $("demo-msg").className = "msg ok";
    $("demo-msg").textContent = demoAt >= DEMO.length ? "Demo complete: one canonical head on every peer, no work lost." : `Done: ${step.title}.`;
    return true;
  } catch (e) {
    $("demo-msg").className = "msg err";
    $("demo-msg").textContent = e.message;
    renderSteps({ [demoAt]: "failed" });
    return false;
  } finally {
    demoBusy = false;
    panelKey = "";
    await refresh();
    if (!$("steps").querySelector(".failed,.paused")) renderSteps();
  }
}

// -------------------------------------------------------------------------- experiments

const EXP_COLORS = ["#3E7CB1", "#E07A3F", "#3BA272", "#8E6CC0", "#9AA3AD", "#D0546B", "#2A9D9F", "#B8902A"];
let EXPS = [];
const lastJob = {};   // exp id -> job id

function fmtMetric(name, m) {
  if (!m) return "–";
  const sd = m.std == null ? "" : ` ± `;
  const f = (x) => {
    if (x == null) return "";
    if (name.endsWith("_bytes")) return kb(x);
    if (name.endsWith("_ms")) return `${x.toFixed(2)} ms`;
    if (name.endsWith("_s") || name === "seconds") return `${x.toFixed(3)} s`;
    if (["rejected", "intact", "fsck_ok"].includes(name)) return `${(x * 100).toFixed(0)} %`;
    if (name === "rss_mb") return `${x.toFixed(1)} MiB`;
    if (name === "cpu_pct") return `${x.toFixed(2)} %`;
    return x.toFixed(2);
  };
  return f(m.mean) + (m.std == null ? "" : sd + f(m.std));
}

async function loadExperiments() {
  EXPS = await getJSON("/api/experiments");
  $("exp-list").innerHTML = EXPS.map((e, k) => {
    const params = e.params.map((p) => p.type === "flag"
      ? `<label class="check"><input type="checkbox" data-param="${esc(p.name)}" ${p.default ? "checked" : ""}> ${esc(p.name)}</label>`
      : `<label class="mini" title="${esc(p.help)}">${esc(p.name)}${p.type.endsWith("s") ? " (list)" : ""}
          <input class="field" data-param="${esc(p.name)}" value="${esc(p.default)}" style="width:${p.type.endsWith("s") ? 130 : 80}px"></label>`).join("");
    return `<div class="exp" id="exp-${e.id}" style="--accent:${EXP_COLORS[k % EXP_COLORS.length]}">
      <div class="exp-head"><h3>${esc(e.title)}</h3><span class="req">${esc(e.req)}</span>
        <span class="spacer"></span><span class="dim" style="font-size:.82rem">${esc(e.est || "")}</span></div>
      <p class="what">${esc(e.what)}</p>
      ${e.runnable === false ? "" : `<div class="params">${params}
        <button class="btn primary" data-run="${e.id}">Run</button>
        <button class="btn" data-cancel="${e.id}" hidden>Cancel</button></div>`}
      <div class="job" hidden></div>
      ${figPanel(e)}</div>`;
  }).join("");
  // Bring back the latest run of each experiment (e.g. after a page reload).
  EXPS.forEach((e) => {
    if (e.last_job && lastJob[e.id] !== e.last_job) {
      lastJob[e.id] = e.last_job;
      $(`exp-${e.id}`).querySelector(".job").hidden = false;
      pollJob(e.id, e.last_job);
    }
  });
}

// Figure panel: "This run" (drawn by experiments/plot.py from the lab run's CSV) and
// "Reported result" (the committed 5-seed figure). Reported is the default.
function figPanel(e) {
  const reported = e.has_figure ? [e.figure, ...(e.id === "exp3" ? ["exp3_tail.png"] : [])] : [];
  if (!reported.length && !e.plottable) return "";   // nothing to show for this experiment
  return `<div class="figs">
    <div class="figtabs">
      <button class="tab" data-figtab="run" data-exp="${e.id}" hidden>This run</button>
      ${reported.length ? `<button class="tab active" data-figtab="reported" data-exp="${e.id}">Reported result (5 seeds)</button>` : ""}
      <span class="figcap dim"></span>
    </div>
    <div class="fig-run" hidden></div>
    ${reported.length ? `<div class="fig-reported">${reported.map((f) =>
      `<img alt="${esc(e.title)}: reported figure" loading="lazy" src="/figures/${esc(f)}">`).join("")}</div>` : ""}
  </div>`;
}

function showFigTab(id, which) {
  const card = $(`exp-${id}`);
  card.querySelectorAll("[data-figtab]").forEach((b) => b.classList.toggle("active", b.dataset.figtab === which));
  const run = card.querySelector(".fig-run"), rep = card.querySelector(".fig-reported");
  if (run) run.hidden = which !== "run";
  if (rep) rep.hidden = which !== "reported";
}

function showRunPlots(id, j) {
  const card = $(`exp-${id}`);
  const el = card.querySelector(".fig-run");
  if (!el || !j.plottable) return;          // no figure exists for this experiment
  const tab = card.querySelector('[data-figtab="run"]');
  const cap = card.querySelector(".figcap");
  const busy = j.rendering || j.plotted_rows < j.rows;
  cap.textContent = j.plots.length
    ? `job ${j.id} · plotted from ${j.plotted_rows} row${j.plotted_rows === 1 ? "" : "s"}${busy ? " · updating…" : ""}`
    : (j.rows ? "drawing…" : "");
  if (j.plot_error && !j.plots.length) cap.textContent = "could not draw this run: " + j.plot_error;
  if (!j.plots.length) return;
  const key = j.plots.join("|");
  if (el.dataset.key !== key) {
    el.innerHTML = j.plots.map((u) => `<img alt="figure drawn from this run" src="${u}">`).join("");
    el.dataset.key = key;
  }
  tab.hidden = false;
  if (card.dataset.autoTab !== String(j.id)) {   // switch to the new run once, then leave it to the user
    card.dataset.autoTab = String(j.id);
    showFigTab(id, "run");
  }
}

async function runExp(id, btn) {
  const card = $(`exp-${id}`);
  const args = {};
  card.querySelectorAll("[data-param]").forEach((el) => {
    args[el.dataset.param] = el.type === "checkbox" ? el.checked : el.value;
  });
  const jobEl = card.querySelector(".job");
  try {
    const r = await post("/api/job/start", { exp: id, args });
    lastJob[id] = r.id;
    jobEl.hidden = false;
    pollJob(id, r.id);
  } catch (e) {
    jobEl.hidden = false;
    jobEl.innerHTML = `<p class="msg err">${esc(e.message)}</p>`;
  }
}

async function pollJob(id, jid) {
  const card = $(`exp-${id}`);
  const exp = EXPS.find((e) => e.id === id);
  const jobEl = card.querySelector(".job");
  const runBtn = card.querySelector(`[data-run]`), cancelBtn = card.querySelector(`[data-cancel]`);
  let lines = [];
  for (;;) {
    let j;
    try { j = await getJSON(`/api/job?id=${jid}&since=${lines.length}`); } catch (e) { break; }
    lines = lines.concat(j.lines);
    const running = j.status === "running";
    runBtn.disabled = running; cancelBtn.hidden = !running;
    const pill = { running: "info", done: "ok", failed: "bad", cancelled: "warn" }[j.status];
    const table = j.summary.length ? `<div class="table-wrap"><table><thead><tr>
        ${exp.keys.map((k) => `<th>${esc(k)}</th>`).join("")}<th class="num">runs</th>
        ${exp.metrics.map((m) => `<th class="num">${esc(m)}</th>`).join("")}</tr></thead><tbody>
        ${j.summary.map((s) => `<tr>${exp.keys.map((k) => `<td>${esc(s.key[k])}</td>`).join("")}
          <td class="num">${s.n}</td>${exp.metrics.map((m) => `<td class="num">${fmtMetric(m, s.metrics[m])}</td>`).join("")}</tr>`).join("")}
        </tbody></table></div>
        <p class="hint">Mean ± standard deviation over the runs so far${j.summary.some((s) => s.n < 2) ? "; a single run has no spread and is not a result" : ""}.
          Raw rows: <code>${esc(j.csv)}</code></p>` : "";
    jobEl.innerHTML = `<div class="row" style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
        <span class="chip ${pill}">${esc(j.status)}${j.returncode && j.status === "failed" ? ` (exit ${j.returncode})` : ""}</span>
        <span class="dim">${j.elapsed.toFixed(0)} s · ${j.rows} row${j.rows === 1 ? "" : "s"} written</span></div>
      ${running ? '<div class="bar"><i></i></div>' : ""}
      <div class="cmd mono">${esc(j.cmd)}</div>
      <pre class="code">${esc(lines.slice(-14).join("\n")) || "starting…"}</pre>${table}`;
    showRunPlots(id, j);
    // Keep polling after the job ends until its last plot has been drawn.
    if (!running && !j.rendering && j.plotted_rows >= j.rows) break;
    await sleep(running ? 1000 : 700);
  }
  runBtn.disabled = false; cancelBtn.hidden = true;
  refresh();
}

// -------------------------------------------------------------------------- wiring

document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("button, .peer-card, .peer-node");
  if (!t) return;
  if (t.dataset.peer != null && !t.dataset.act) {
    selected = +t.dataset.peer; panelKey = ""; graphKey = "";
    renderTopology(); renderCards(); renderPanel(); renderGraph();
    return;
  }
  try {
    if (t.dataset.act) await act(t.dataset.act, t);
    else if (t.id === "add-peer") await withBusy(t, $("pg-msg"), () => post("/api/peer/add"));
    else if (t.id === "reset") {
      if (!confirm("Stop every sandbox peer and delete the sandbox?")) return;
      demoAt = 0; demoPaused = false; renderSteps();
      await withBusy(t, $("pg-msg"), () => post("/api/reset"));
    } else if (t.id === "demo-next") await demoStep();
    else if (t.id === "demo-all") { while (await demoStep()) { /* keep going */ } }
    else if (t.id === "demo-restart") { demoAt = 0; demoPaused = false; $("demo-msg").textContent = ""; renderSteps(); }
    else if (t.dataset.run) await runExp(t.dataset.run, t);
    else if (t.dataset.cancel) await post("/api/job/cancel", { id: lastJob[t.dataset.cancel] });
    else if (t.dataset.figtab) showFigTab(t.dataset.exp, t.dataset.figtab);
  } catch (e) { /* message already shown */ }
});

renderSteps();
loadExperiments().catch((e) => { $("exp-list").innerHTML = `<p class="msg err">${esc(e.message)}</p>`; });
refresh();
setInterval(() => { if (!demoBusy) refresh(); }, 1500);
