// gitweave web UI: polls the local JSON API and renders the page.
// All peer-supplied text (commit subjects, aliases) goes through esc().

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const short = (oid) => (oid ? oid.slice(0, 10) : "–");
const shortNid = (nid) => (nid ? nid.slice(0, 8) + "…" + nid.slice(-4) : "");
const ago = (t) => {
  if (!t) return "never";
  const s = Math.max(0, Date.now() / 1000 - t);
  if (s < 60) return `${Math.round(s)} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  return `${Math.round(s / 3600)} h ago`;
};
const kb = (n) => (n >= 1024 ? `${(n / 1024).toFixed(1)} KiB` : `${n} B`);

let aliases = {};   // nid -> alias, from the peer table
let following = new Set();

async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error((await r.json()).error || r.statusText);
  return r.json();
}

async function post(url, body) {
  const r = await fetch(url, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}

function label(nid, selfNid) {
  if (nid === selfNid) return "you";
  return aliases[nid] || shortNid(nid);
}

function renderNode(n) {
  const state = $("node-state");
  state.textContent = n.running ? "node running" : "node stopped";
  state.className = "pill " + (n.running ? "ok" : "warn");
  $("alias").textContent = n.alias || shortNid(n.nid);
  $("did").textContent = n.did;
  const facts = [
    ["Gossip", `${n.host}:${n.gossip_port}`],
    ["Git daemon", `git://${n.host}:${n.git_port}/`],
    ["Seeds", n.seeds.length ? n.seeds.map((s) => `${s.host}:${s.gossip_port}`).join(", ") : "none"],
    ["Gossip traffic", n.running ? `${kb(n.gossip_bytes_in)} in, ${kb(n.gossip_bytes_out)} out` : "–"],
  ];
  $("facts").innerHTML = facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");

  aliases = {};
  n.peers.forEach((p) => { if (p.alias) aliases[p.nid] = p.alias; });
  following = new Set(n.following);
  $("peers").innerHTML = n.peers.length ? n.peers.map((p) => `
    <tr>
      <td>${esc(p.alias || "–")} <span class="mono dim">${esc(shortNid(p.nid))}</span>
          ${p.seed ? '<span class="pill small">seed</span>' : ""}</td>
      <td class="mono">${esc(p.host)}:${p.gossip_port}</td>
      <td class="dim">${esc(ago(p.last_seen))}</td>
      <td class="dim">${p.inventory.length} repo${p.inventory.length === 1 ? "" : "s"}</td>
    </tr>`).join("")
    : `<tr><td colspan="4" class="dim">${n.running ? "No peers yet." : "Start the node to see peers."}</td></tr>`;
  return n;
}

function renderRepo(r, selfNid) {
  if (r.error) {
    return `<div class="card"><div class="card-head"><h3>${esc(r.rid)}</h3></div>
      <p class="note">${esc(r.error)}</p></div>`;
  }
  const status = r.diverged
    ? `<span class="pill warn">diverged: ${r.candidates.map(short).join(" vs ")}</span>`
    : `<span class="pill ok">in agreement</span>`;
  const follow = following.has(r.rid)
    ? `<button class="pill action small" data-unfollow="${esc(r.rid)}">Unfollow</button>`
    : `<button class="pill action small" data-follow="${esc(r.rid)}">Follow</button>`;
  const rows = r.namespaces.map((ns) => `
    <tr>
      <td>${esc(label(ns.nid, selfNid))} <span class="mono dim">${esc(shortNid(ns.nid))}</span></td>
      <td>${ns.delegate ? "delegate" : '<span class="dim">follower</span>'}</td>
      <td class="mono">${esc(short(ns.head))}</td>
      <td>${ns.verified ? "verified" : '<span class="pill warn small">unverified</span>'}</td>
    </tr>`).join("");
  return `<div class="card">
    <div class="card-head"><h3>${esc(r.name)}</h3><span class="rid mono">${esc(r.rid)}</span>
      <span class="spacer"></span>${follow}</div>
    <p class="note">${r.delegates.length} delegate${r.delegates.length === 1 ? "" : "s"},
      threshold ${r.threshold} · canonical <code>${esc(r.branch)}</code> =
      <code>${esc(short(r.canonical))}</code> ${status}</p>
    <table><thead><tr><th>Namespace</th><th>Role</th><th>${esc(r.branch)}</th><th>Signed refs</th></tr></thead>
      <tbody>${rows}</tbody></table>
    <div class="graph" id="graph-${esc(r.rid.slice(4))}"></div>
  </div>`;
}

// Lane layout for a topo-ordered commit list (newest first).
function drawGraph(el, g, selfNid) {
  if (!g.commits.length) { el.innerHTML = ""; return; }
  const ROW = 26, LANE = 16, X0 = 12, Y0 = 16;
  const lanes = [];               // lane -> oid expected next
  const pos = {};
  g.commits.forEach((c, i) => {
    let lane = lanes.indexOf(c.oid);
    if (lane < 0) { lane = lanes.indexOf(null); if (lane < 0) lane = lanes.length; }
    // Free other lanes waiting for this commit (merge point).
    lanes.forEach((o, j) => { if (o === c.oid) lanes[j] = null; });
    lanes[lane] = c.parents[0] || null;
    c.parents.slice(1).forEach((p) => {
      if (!lanes.includes(p)) { const f = lanes.indexOf(null); lanes[f < 0 ? lanes.length : f] = p; }
    });
    pos[c.oid] = { x: X0 + lane * LANE, y: Y0 + i * ROW };
  });
  const width = Math.max(...Object.values(pos).map((p) => p.x)) + 24;
  const textX = width + 8;
  let edges = "", nodes = "", labels = "";
  g.commits.forEach((c) => {
    const a = pos[c.oid];
    c.parents.forEach((p) => {
      const b = pos[p];
      if (!b) return;
      edges += `<path d="M${a.x},${a.y} C${a.x},${a.y + ROW / 2} ${b.x},${b.y - ROW / 2} ${b.x},${b.y}"
        fill="none" stroke="#C9CED6" stroke-width="2"/>`;
    });
    const isCanon = c.oid === g.canonical;
    nodes += `<circle cx="${a.x}" cy="${a.y}" r="${isCanon ? 6 : 4.5}" fill="${isCanon ? "#24476b" : "#fff"}"
      stroke="#24476b" stroke-width="2"/>`;
    const tips = (g.tips[c.oid] || []).map((n) => label(n, selfNid));
    if (isCanon) tips.unshift("canonical");
    labels += `<text x="${textX}" y="${a.y + 4}"><tspan class="meta">${esc(short(c.oid))}</tspan>
      <tspan dx="10">${esc(c.subject.slice(0, 70))}</tspan>
      ${tips.length ? `<tspan dx="10" class="tip">← ${esc(tips.join(", "))}</tspan>` : ""}</text>`;
  });
  const h = Y0 + g.commits.length * ROW;
  el.innerHTML = `<svg width="980" height="${h}"
    role="img" aria-label="Commit graph">${edges}${nodes}${labels}</svg>`;
}

function renderEvents(evs) {
  $("events").innerHTML = evs.length ? evs.map((e) => {
    const acc = Object.keys(e.accepted).length, rej = Object.keys(e.rejected).length;
    const result = rej ? `<span class="pill warn small">${rej} rejected</span>` : `${acc} namespace${acc === 1 ? "" : "s"}`;
    return `<tr>
      <td class="dim">${esc(new Date(e.t * 1000).toLocaleTimeString())}</td>
      <td class="mono">${esc(e.rid.slice(0, 14))}…</td>
      <td class="mono">${esc(e.peer)}</td>
      <td class="num">${kb(e.bytes_in)}</td><td class="num">${kb(e.bytes_out)}</td>
      <td class="num">${(e.seconds * 1000).toFixed(0)} ms</td>
      <td>${result}</td></tr>`;
  }).join("") : `<tr><td colspan="7" class="dim">No fetches yet.</td></tr>`;
}

async function refresh() {
  try {
    const node = renderNode(await getJSON("/api/node"));
    const repos = await getJSON("/api/repos");
    $("repos").innerHTML = repos.length ? repos.map((r) => renderRepo(r, node.nid)).join("")
      : `<p class="note">No repositories yet. Follow one below, or run <code>gw repo init</code>.</p>`;
    for (const r of repos) {
      if (r.error) continue;
      const el = $("graph-" + r.rid.slice(4));
      if (el) drawGraph(el, await getJSON("/api/graph?rid=" + encodeURIComponent(r.rid)), node.nid);
    }
    renderEvents(await getJSON("/api/events?limit=20"));
  } catch (err) {
    $("node-state").textContent = "UI error: " + err.message;
    $("node-state").className = "pill warn";
  }
}

document.addEventListener("click", async (ev) => {
  const t = ev.target;
  try {
    if (t.id === "sync") { await post("/api/sync"); $("form-msg").textContent = "Sync requested."; }
    else if (t.dataset.follow) await post("/api/follow", { rid: t.dataset.follow });
    else if (t.dataset.unfollow) await post("/api/unfollow", { rid: t.dataset.unfollow });
    else return;
    refresh();
  } catch (err) { $("form-msg").textContent = err.message; }
});

$("follow-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const rid = $("follow-rid").value.trim();
  if (!rid) return;
  try {
    await post("/api/follow", { rid });
    $("form-msg").textContent = `Following ${rid}. The node fetches it on the next sync.`;
    $("follow-rid").value = "";
    refresh();
  } catch (err) { $("form-msg").textContent = err.message; }
});

refresh();
setInterval(refresh, 3000);
