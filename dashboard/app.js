"use strict";
/* Campus SDN dashboard: Monitor (live controller view + lab actions) and
   Build (topology editor that deploys through the lab). No dependencies. */

const $ = (s, r = document) => r.querySelector(s);
const NS = "http://www.w3.org/2000/svg";
const svg = $("#canvas"), stage = $(".stage");
const L = {
  plane: $("#l-plane"), ctl: $("#l-ctl"), links: $("#l-links"), path: $("#l-path"),
  rubber: $("#l-rubber"), nodes: $("#l-nodes"), pdu: $("#l-pdu"),
};

const S = {
  mode: "monitor", tool: "select",
  design: null, draft: null, dirty: false, check: null,
  topo: null, flows: [], events: [], lastEv: 0, ctl: false, policy: null,
  ctrl: null,           // controller summary (from /api/topology)
  lab: { online: false, down: [], jobs: [] },
  sel: null,            // {kind: "node"|"link", id}
  selFlow: null, hoverFlow: null,
  pending: null,        // first node picked for link / traffic tools
  hover: null, pinned: false, drag: null, mouse: { x: 0, y: 0 },
  swCache: {}, busy: false, tick: 0,
  sim: false,           // Realtime (false) or Simulation (true)
  showCtl: true, showPorts: true,
  win: null,            // open device window {kind, id, tab}
};

const TOOLS = {
  monitor: [
    { id: "select", icon: "i-select", tip: "Inspect: click a device or link to open it", label: "Inspect" }, "sep",
    { id: "fail", icon: "i-unlink", tip: "Fail / restore a link", lab: true, label: "Cut link" },
    { id: "ping", icon: "i-ping", tip: "Ping (interactive traffic)", lab: true, label: "Ping" },
    { id: "bulk", icon: "i-bulk", tip: "Bulk transfer (iperf3)", lab: true, label: "Bulk" },
  ],
  build: [
    { id: "select", icon: "i-select", tip: "Select & move", label: "Select" }, "sep",
    { id: "router", dev: "router", tip: "OpenFlow router", label: "Router" },
    { id: "switch", dev: "switch", tip: "OpenFlow switch", label: "Switch" },
    { id: "pc", dev: "pc", tip: "PC", label: "PC" },
    { id: "server", dev: "server", tip: "Server", label: "Server" }, "sep",
    { id: "link", icon: "i-cable", tip: "Connect two devices", label: "Cable" },
    { id: "delete", icon: "i-trash", tip: "Delete", label: "Delete" },
  ],
};
const HINTS = {
  select: "",
  fail: "Click a link to fail or restore it",
  ping: "Pick the source PC", bulk: "Pick the source PC",
  router: "Click to place a router", switch: "Click to place a switch",
  pc: "Click to place a PC", server: "Click to place a server",
  link: "Click two devices to connect them", delete: "Click a device or link to delete it",
};
const ROLES = ["core", "distribution", "access", "datacenter", "edge"];
const FWD = new Set(["router", "switch"]);
const isHost = (n) => n && !FWD.has(n.type);

/* ------------------------------------------------------------------ utils */
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = (id, cls = "ic") => `<svg class="${cls}"><use href="#${id}"/></svg>`;
const devIcon = (t) => `<svg class="dev t-${t}" viewBox="0 0 48 48"><use href="#dev-${t}"/></svg>`;
const pairKey = (a, b) => (a < b ? a + "|" + b : b + "|" + a);
const clone = (o) => JSON.parse(JSON.stringify(o));
const fmt = (v, d = 1) => (v == null ? "–" : Number(v).toFixed(d));
const time = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour12: false });

function el(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
function set(e, attrs) { for (const k in attrs) if (e.getAttribute(k) !== String(attrs[k])) e.setAttribute(k, attrs[k]); }

async function api(path, body) {
  const opt = body === undefined ? {} : {
    method: "POST", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-Campus": "1" },
  };
  try {
    const r = await fetch(path, opt);
    let data = {};
    try { data = await r.json(); } catch (_) { /* empty */ }
    return { ok: r.ok, status: r.status, data };
  } catch (_) {
    return { ok: false, status: 0, data: { error: "controller unreachable" } };
  }
}

let toastTimer;
function toast(text, bad = false, ic = bad ? "i-alert" : "i-up") {
  const t = $("#toast");
  t.className = "toast" + (bad ? " bad" : "");
  t.innerHTML = icon(ic) + `<span>${esc(text)}</span>`;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), bad ? 6000 : 3000);
}
function hint(text) {
  const h = $("#hint");
  h.textContent = text || "";
  h.classList.toggle("show", !!text);
}

function svgPoint(evt) {
  const pt = svg.createSVGPoint();
  pt.x = evt.clientX; pt.y = evt.clientY;
  return pt.matrixTransform(svg.getScreenCTM().inverse());
}
function stagePx(x, y) {
  const m = svg.getScreenCTM(), r = stage.getBoundingClientRect();
  return { x: m.a * x + m.e - r.left, y: m.d * y + m.f - r.top };
}

/* ------------------------------------------------------------------ model */
function doc() { return S.mode === "build" ? S.draft : S.design; }

function liveLinks() {
  const m = {};
  for (const l of (S.topo?.links || [])) m[l.src_name + ">" + l.dst_name] = l;
  return m;
}

/* nodes and links to draw, merged with what the controller currently knows */
function model() {
  const d = doc();
  if (!d) return { nodes: [], links: [], byId: {} };
  const live = S.mode === "monitor";
  const sw = new Set((S.topo?.switches || []).map((s) => s.name));
  const hosts = new Set((S.topo?.hosts || []).map((h) => h.name));
  const ll = liveLinks();
  const labDown = new Set(S.lab.down.map(([a, b]) => pairKey(a, b)));
  const byId = {};
  const nodes = d.nodes.map((n) => {
    const o = { ...n };
    if (live) o.seen = FWD.has(n.type) ? sw.has(n.id) : hosts.has(n.id);
    byId[n.id] = o;
    return o;
  });
  // host link load from flows (switch links come from port stats)
  const hostLoad = {};
  if (live) for (const f of S.flows) {
    hostLoad[f.src + ">" + f.path_names[0]] = (hostLoad[f.src + ">" + f.path_names[0]] || 0) + f.rate_mbps;
    const last = f.path_names[f.path_names.length - 1];
    hostLoad[last + ">" + f.dst] = (hostLoad[last + ">" + f.dst] || 0) + f.rate_mbps;
  }
  const links = d.links.filter((l) => byId[l.a] && byId[l.b]).map((l) => {
    const o = { ...l, key: pairKey(l.a, l.b), host: isHost(byId[l.a]) || isHost(byId[l.b]) };
    if (live) {
      const ab = ll[l.a + ">" + l.b], ba = ll[l.b + ">" + l.a];
      o.cap = l.bw;
      o.ab = ab ? ab.util_mbps : hostLoad[l.a + ">" + l.b] || 0;
      o.ba = ba ? ba.util_mbps : hostLoad[l.b + ">" + l.a] || 0;
      o.discovered = o.host || !!(ab || ba);
      o.down = labDown.has(o.key) || (ab && !ab.up) || (ba && !ba.up);
      o.ratio = Math.max(o.ab, o.ba) / (l.bw || 1);
    }
    return o;
  });
  return { nodes, links, byId, ports: portMap(d) };
}

function flowRoute(f) {
  const seq = [f.src, ...f.path_names, f.dst];
  return { seq, keys: new Set(seq.slice(1).map((n, i) => pairKey(seq[i], n))) };
}

/* Port numbers: "a>b" -> port on a that leads to b. Live from the controller where
   it knows them; otherwise the numbers Mininet will assign (it numbers each device's
   ports in link order: switch-to-switch links first, then PCs/servers). */
function portMap(d) {
  const ports = {};
  if (!d) return ports;
  const byId = Object.fromEntries(d.nodes.map((n) => [n.id, n]));
  const next = {};
  const bump = (n) => (next[n] = (next[n] || 0) + 1);
  const ordered = [...d.links.filter((l) => !isHost(byId[l.a]) && !isHost(byId[l.b])),
    ...d.links.filter((l) => isHost(byId[l.a]) || isHost(byId[l.b]))];
  for (const l of ordered) {
    if (!byId[l.a] || !byId[l.b]) continue;
    for (const [x, y] of [[l.a, l.b], [l.b, l.a]]) ports[x + ">" + y] = isHost(byId[x]) ? 0 : bump(x);
  }
  if (S.mode === "monitor" && S.topo) {
    for (const l of S.topo.links) ports[l.src_name + ">" + l.dst_name] = l.src_port;
    for (const h of S.topo.hosts) ports[h.switch + ">" + h.name] = h.port;
  }
  return ports;
}
const ifName = (node, port) => (port == null ? "" : `eth${port}`);

/* ------------------------------------------------------------------ canvas */
const keyed = { links: new Map(), nodes: new Map() };

function render() {
  const m = model();
  const flow = S.flows.find((f) => f.id === (S.hoverFlow ?? S.selFlow));
  const route = flow ? flowRoute(flow) : null;
  const problems = problemIds();
  renderControl(m);
  renderLinks(m, route, problems);
  renderNodes(m, route, problems);
  renderPath(m, route);
  renderRubber(m);
  stage.classList.toggle("mode-build", S.mode === "build");
  stage.classList.toggle("no-ports", !S.showPorts);
  stage.classList.toggle("no-ctl", !S.showCtl);
}

/* point `dist` px from a towards b, shifted `side` px to the left of the line */
function along(a, b, dist, side = 0) {
  const dx = b.x - a.x, dy = b.y - a.y, len = Math.hypot(dx, dy) || 1;
  const ux = dx / len, uy = dy / len;
  return { x: a.x + ux * dist - uy * side, y: a.y + uy * dist + ux * side };
}

function linkWidth(l) {
  if (l.host) return 2;
  return l.bw >= 100 ? 6 : l.bw >= 50 ? 4.5 : 3;
}

function renderLinks(m, route, problems) {
  const seen = new Set();
  for (const l of m.links) {
    const a = m.byId[l.a], b = m.byId[l.b];
    seen.add(l.key);
    let g = keyed.links.get(l.key);
    if (!g) {
      g = el("g", { class: "link" }, L.links);
      g.dataset.key = l.key;
      el("line", { class: "base" }, g);
      el("line", { class: "flowdash" }, g);
      el("line", { class: "hit" }, g);
      const x = el("g", { class: "x" }, g);
      el("circle", { r: 8 }, x);
      el("path", { d: "M-3.5 -3.5 3.5 3.5M3.5 -3.5 -3.5 3.5" }, x);
      el("circle", { class: "light", r: 3.6 }, g);
      el("circle", { class: "light", r: 3.6 }, g);
      el("text", { class: "port" }, g);
      el("text", { class: "port" }, g);
      g.addEventListener("pointerenter", () => hoverOn({ kind: "link", id: g.dataset.key }));
      g.addEventListener("pointerleave", hoverOff);
      g.addEventListener("pointerdown", (e) => { e.stopPropagation(); onLink(g.dataset.key); });
      keyed.links.set(l.key, g);
    }
    const [base, dash, hit, x, la, lb, ta, tb] = g.children;
    const pos = { x1: a.x, y1: a.y, x2: b.x, y2: b.y };
    set(base, { ...pos, "stroke-width": linkWidth(l) });
    set(hit, pos);
    const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
    set(x, { transform: `translate(${mx},${my})` });
    x.style.display = l.down ? "" : "none";
    // Packet Tracer-style link lights and port names at both ends
    const lightCls = S.mode !== "monitor" ? "off" : l.down ? "down" : l.discovered ? "up" : "wait";
    const len = Math.hypot(b.x - a.x, b.y - a.y);
    const dl = Math.min(29, len * 0.3), dt = Math.min(52, len * 0.42);
    for (const [light, text, from, to] of [[la, ta, a, b], [lb, tb, b, a]]) {
      const p = along(from, to, dl), q = along(from, to, dt, 9);
      set(light, { cx: p.x.toFixed(1), cy: p.y.toFixed(1), class: "light " + lightCls });
      set(text, { x: q.x.toFixed(1), y: (q.y + 3).toFixed(1) });
      const port = m.ports[from.id + ">" + to.id];
      const t = ifName(from, port);
      if (text.textContent !== t) text.textContent = t;
    }
    const busy = S.mode === "monitor" && !l.down && Math.max(l.ab || 0, l.ba || 0) > 0.05;
    if (busy) {
      const fwd = (l.ab || 0) >= (l.ba || 0);
      set(dash, fwd ? pos : { x1: b.x, y1: b.y, x2: a.x, y2: a.y });
      set(dash, { "stroke-width": Math.max(1.5, linkWidth(l) - 2) });
      dash.style.animationDuration = (2.2 - 1.7 * Math.min(l.ratio, 1)).toFixed(2) + "s";
    }
    dash.style.display = busy ? "" : "none";
    const cls = ["link"];
    if (S.mode === "monitor") {
      if (l.down) cls.push("down");
      else if (busy) cls.push(l.ratio > 0.8 ? "hot" : l.ratio > 0.5 ? "warm" : "busy");
      if (route && !route.keys.has(l.key)) cls.push("dim");
      if (!l.discovered && !l.down) cls.push("dim");
    }
    if (S.sel?.kind === "link" && S.sel.id === l.key) cls.push("selected");
    if (S.win?.kind === "link" && S.win.id === l.key) cls.push("selected");
    if (problems.has(l.a) && problems.has(l.b)) cls.push("problem");
    if (g.classList.contains("flash")) cls.push("flash");
    set(g, { class: cls.join(" ") });
  }
  for (const [k, g] of keyed.links) if (!seen.has(k)) { g.remove(); keyed.links.delete(k); }
}

function renderNodes(m, route, problems) {
  const seen = new Set();
  for (const n of m.nodes) {
    seen.add(n.id);
    let g = keyed.nodes.get(n.id);
    if (!g) {
      g = el("g", {}, L.nodes);
      el("circle", { class: "ring", r: 31 }, g);
      el("use", { x: -22, y: -22, width: 44, height: 44 }, g);
      el("circle", { class: "badge", cx: 18, cy: -18, r: 4.5 }, g);
      el("text", { y: 37 }, g);
      el("text", { class: "sub", y: 49 }, g);
      g.addEventListener("pointerenter", () => hoverOn({ kind: "node", id: g.dataset.id }));
      g.addEventListener("pointerleave", hoverOff);
      g.addEventListener("pointerdown", (e) => onNodeDown(g.dataset.id, e));
      keyed.nodes.set(n.id, g);
    }
    g.dataset.id = n.id;
    const [, use, badge, label, sub] = g.children;
    set(g, { transform: `translate(${n.x},${n.y})` });
    set(use, { href: "#dev-" + n.type });
    if (label.textContent !== n.label) label.textContent = n.label;
    const subText = isHost(n) ? n.ip || "" : n.dpid ? `${n.id} · DPID ${n.dpid}` : n.id;
    if (sub.textContent !== subText) sub.textContent = subText;
    const live = S.mode === "monitor";
    badge.style.display = live && FWD.has(n.type) ? "" : "none";
    set(badge, { class: "badge " + (n.seen ? "ok" : "off") });
    const cls = ["node", "t-" + n.type];
    if (live && !n.seen) cls.push("unseen");
    if (S.sel?.kind === "node" && S.sel.id === n.id) cls.push("selected");
    if (S.pending === n.id) cls.push("pending");
    if (problems.has(n.id)) cls.push("problem");
    if (route && !route.seq.includes(n.id)) cls.push("dim");
    if (S.focus === n.id) cls.push("focus");
    if (S.win?.kind === "node" && S.win.id === n.id) cls.push("selected");
    for (const c of ["flash"]) if (g.classList.contains(c)) cls.push(c);
    set(g, { class: cls.join(" ") });
  }
  for (const [k, g] of keyed.nodes) if (!seen.has(k)) { g.remove(); keyed.nodes.delete(k); }
}

function renderPath(m, route) {
  L.path.replaceChildren();
  if (!route || S.mode !== "monitor") return;
  const pts = route.seq.map((id) => m.byId[id]).filter(Boolean);
  if (pts.length < 2) return;
  el("polyline", { class: "pathline", points: pts.map((p) => `${p.x},${p.y}`).join(" ") }, L.path);
}

function renderRubber(m) {
  L.rubber.replaceChildren();
  const a = S.pending && m.byId[S.pending];
  if (a) el("line", { class: "rubber", x1: a.x, y1: a.y, x2: S.mouse.x, y2: S.mouse.y }, L.rubber);
}

/* ------------------------------------------------------------------ tools */
function renderRail() {
  const rail = $("#rail");
  rail.innerHTML = "";
  for (const t of TOOLS[S.mode]) {
    if (t === "sep") { rail.insertAdjacentHTML("beforeend", '<div class="sep"></div>'); continue; }
    const b = document.createElement("button");
    b.className = "tool" + (S.tool === t.id ? " on" : "");
    b.dataset.tip = t.tip + (t.lab && !S.lab.online ? " (start the lab)" : "");
    b.setAttribute("aria-label", t.tip);
    b.disabled = !!t.lab && !S.lab.online;
    b.innerHTML = (t.dev ? devIcon(t.dev) : icon(t.icon)) + `<span class="lbl">${esc(t.label)}</span>`;
    b.onclick = () => setTool(t.id);
    rail.appendChild(b);
  }
  const help = document.createElement("button");
  help.className = "tool bottom";
  help.dataset.tip = S.mode === "monitor"
    ? "Click a device to open it · hover for a quick look · Simulation (bottom right) steps through the controller's messages"
    : "Drag to move · Del deletes · Esc cancels";
  help.innerHTML = icon("i-help") + '<span class="lbl">Help</span>';
  rail.appendChild(help);
}

function setTool(id) {
  S.tool = id;
  S.pending = null;
  hint(HINTS[id]);
  renderRail();
  render();
}

/* ------------------------------------------------------------------ interactions */
function onNodeDown(id, e) {
  e.stopPropagation();
  const m = model(), n = m.byId[id];
  if (!n) return;
  if (S.mode === "monitor") {
    if (S.tool === "ping" || S.tool === "bulk") return pickTraffic(n);
    if (S.tool === "select") { S.sel = { kind: "node", id }; hoverOff(); openWin({ kind: "node", id }); render(); }
    return;
  }
  // build mode
  if (S.tool === "delete") return deleteNode(id);
  if (S.tool === "link") return pickLink(id);
  S.sel = { kind: "node", id };
  const p = svgPoint(e);
  S.drag = { id, dx: n.x - p.x, dy: n.y - p.y, moved: false };
  svg.setPointerCapture(e.pointerId);
  renderSide();
  render();
}

function onLink(key) {
  const [a, b] = key.split("|");
  if (S.mode === "monitor") {
    if (S.tool === "fail") return toggleLink(a, b);
    if (S.tool === "select") { S.sel = { kind: "link", id: key }; hoverOff(); openWin({ kind: "link", id: key }); render(); }
    return;
  }
  if (S.tool === "delete") return deleteLink(key);
  S.sel = { kind: "link", id: key };
  renderSide();
  render();
}

svg.addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  const p = svgPoint(e);
  if (S.mode === "build" && ["router", "switch", "pc", "server"].includes(S.tool)) {
    addNode(S.tool, p.x, p.y);
    return;
  }
  S.sel = null; S.pending = null; S.selFlow = null;
  unpin();
  hint(HINTS[S.tool]);
  renderSide();
  render();
});
svg.addEventListener("pointermove", (e) => {
  const p = svgPoint(e);
  S.mouse = { x: p.x, y: p.y };
  if (S.drag) {
    const n = S.draft.nodes.find((x) => x.id === S.drag.id);
    if (n) {
      n.x = Math.round(Math.min(Math.max(p.x + S.drag.dx, 20), 980));
      n.y = Math.round(Math.min(Math.max(p.y + S.drag.dy, 20), 580));
      S.drag.moved = true;
      render();
    }
  } else if (S.pending) {
    render();
  }
});
svg.addEventListener("pointerup", () => {
  if (S.drag?.moved) markDirty(false);
  S.drag = null;
});

document.addEventListener("keydown", (e) => {
  if (e.target.closest("input, select, textarea")) return;
  if (e.key === "Escape") {
    if (S.win) { closeWin(); return; }
    S.pending = null; S.sel = null; S.selFlow = null; unpin(); setTool("select");
  } else if ((e.key === "Delete" || e.key === "Backspace") && S.mode === "build" && S.sel) {
    e.preventDefault();
    if (S.sel.kind === "node") deleteNode(S.sel.id); else deleteLink(S.sel.id);
  }
});

/* ------------------------------------------------------------------ monitor actions */
function pickTraffic(n) {
  if (!isHost(n)) { hint("Pick a PC or server"); return; }
  if (!S.pending) {
    S.pending = n.id;
    hint("Now pick the destination");
    render();
    return;
  }
  if (S.pending === n.id) return;
  const src = S.pending, kind = S.tool;
  S.pending = null;
  hint(HINTS[S.tool]);
  render();
  startTraffic(src, n.id, kind);
}

async function startTraffic(src, dst, kind) {
  const r = await api("/api/lab/traffic", { src, dst, kind, seconds: kind === "ping" ? 10 : 15 });
  if (r.ok) toast(`${kind === "ping" ? "Ping" : "Bulk transfer"} ${src} → ${dst}`, false, kind === "ping" ? "i-ping" : "i-bulk");
  else toast(r.data.error || "could not start", true);
  pollLab();
}

function isDown(a, b) {
  const l = model().links.find((x) => x.key === pairKey(a, b));
  return !!(l && l.down);
}

async function toggleLink(a, b) {
  const up = isDown(a, b);
  const r = await api("/api/lab/link", { a, b, up });
  if (r.ok) toast(`${a}–${b} ${up ? "restored" : "failed"}`, false, up ? "i-up" : "i-down");
  else toast(r.data.error || "lab not running", true);
  await pollLab();
  render();
  if (S.pinned) showCard();
}

async function setPolicy(mode) {
  const r = await api("/api/policy", { mode, flush: true });
  if (r.ok) { S.policy = mode; renderHeader(); toast(mode === "baseline" ? "Shortest-path routing" : "Load-aware routing", false, mode === "baseline" ? "i-route" : "i-gauge"); }
}

/* ------------------------------------------------------------------ build actions */
const PREFIX = { router: "r", switch: "s", pc: "pc", server: "srv" };
function nextId(type) {
  const used = new Set(S.draft.nodes.map((n) => n.id));
  for (let i = 1; ; i++) if (!used.has(PREFIX[type] + i)) return PREFIX[type] + i;
}
function nextIp() {
  const used = new Set(S.draft.nodes.filter(isHost).map((n) => n.ip));
  for (let i = 1; i < 255; i++) if (!used.has("10.0.0." + i)) return "10.0.0." + i;
  return null;
}
function addNode(type, x, y) {
  const id = nextId(type);
  const n = { id, type, label: id.toUpperCase(), x: Math.round(x), y: Math.round(y) };
  if (FWD.has(type)) n.role = type === "router" ? "core" : "access";
  else n.ip = nextIp();
  S.draft.nodes.push(n);
  S.sel = { kind: "node", id };
  markDirty();
}
function pickLink(id) {
  if (!S.pending) { S.pending = id; hint("Now click the other end"); render(); return; }
  if (S.pending === id) return;
  const a = S.draft.nodes.find((n) => n.id === S.pending), b = S.draft.nodes.find((n) => n.id === id);
  S.pending = null;
  hint(HINTS.link);
  if (isHost(a) && isHost(b)) { toast("PCs and servers connect to a router or switch", true); render(); return; }
  if (S.draft.links.some((l) => pairKey(l.a, l.b) === pairKey(a.id, b.id))) { render(); return; }
  const host = isHost(a) || isHost(b);
  S.draft.links.push({ a: a.id, b: b.id, bw: host ? 100 : 20, delay: host ? "0ms" : "2ms" });
  S.sel = { kind: "link", id: pairKey(a.id, b.id) };
  markDirty();
}
function deleteNode(id) {
  S.draft.nodes = S.draft.nodes.filter((n) => n.id !== id);
  S.draft.links = S.draft.links.filter((l) => l.a !== id && l.b !== id);
  S.sel = null;
  markDirty();
}
function deleteLink(key) {
  S.draft.links = S.draft.links.filter((l) => pairKey(l.a, l.b) !== key);
  S.sel = null;
  markDirty();
}

let checkTimer;
function markDirty(redrawSide = true) {
  S.dirty = true;
  render();
  if (redrawSide) renderSide();
  renderHeader();
  clearTimeout(checkTimer);
  checkTimer = setTimeout(runCheck, 300);
}

async function runCheck() {
  if (!S.draft) return;
  const r = await api("/api/design/check", { topology: S.draft });
  if (r.ok) {
    S.check = { plan: r.data.plan, problems: [] };
    // adopt addresses the server assigned (only where the draft has none)
    const norm = Object.fromEntries(r.data.doc.nodes.map((n) => [n.id, n]));
    for (const n of S.draft.nodes) {
      const k = norm[n.id];
      if (!k) continue;
      if (isHost(n) && !n.ip) n.ip = k.ip;
      if (FWD.has(n.type) && !n.dpid) n.dpid = k.dpid;
    }
  } else {
    S.check = { plan: null, problems: r.data.problems || [r.data.error || "invalid"] };
  }
  renderDeploy();
  render();
}

function problemIds() {
  const ids = new Set();
  if (S.mode !== "build" || !S.check?.problems?.length || !S.draft) return ids;
  for (const p of S.check.problems)
    for (const n of S.draft.nodes)
      if (new RegExp(`(^|[^\\w])${n.id}([^\\w]|$)`).test(p)) ids.add(n.id);
  return ids;
}

async function loadTemplate(name) {
  const r = await api("/api/templates/" + encodeURIComponent(name));
  if (!r.ok) return toast("template not found", true);
  S.draft = r.data;
  S.sel = null; S.pending = null;
  markDirty();
}

function discard() {
  S.draft = clone(S.design);
  S.dirty = false; S.sel = null; S.check = null;
  renderSide(); render(); renderHeader();
}

async function deploy() {
  if (!S.draft) return;
  const rebuild = S.check?.plan?.rebuild;
  S.busy = true;
  $("#busy-text").textContent = rebuild ? "Rebuilding network…" : "Applying changes…";
  $("#busy").hidden = false;
  const r = await api("/api/lab/deploy", { topology: S.draft });
  $("#busy").hidden = true;
  S.busy = false;
  if (!r.ok) {
    const msg = r.data.problems ? r.data.problems.join(" · ") :
      r.data.error === "lab_offline" ? "Lab is not running" : r.data.error;
    return toast(msg || "deploy failed", true);
  }
  toast("Deployed · " + (r.data.summary || "done"), false, "i-deploy");
  const d = await api("/api/design");
  if (d.ok) S.design = d.data.doc;
  S.draft = null; S.dirty = false; S.check = null; S.sel = null;
  setMode("monitor");
}

/* ------------------------------------------------------------------ hover cards */
function hoverOn(target) {
  if (S.pinned || S.drag) return;
  S.hover = target;
  showCard();
}
function hoverOff() {
  if (S.pinned) return;
  S.hover = null;
  $("#hover").hidden = true;
}
function pin(target) {
  S.hover = target;
  S.pinned = true;
  showCard();
}
function unpin() {
  S.pinned = false;
  S.hover = null;
  $("#hover").hidden = true;
}

async function fetchSwitch(id) {
  const c = S.swCache[id];
  if (c && Date.now() - c.t < 1500) return c.data;
  const r = await api("/api/switch/" + encodeURIComponent(id));
  if (r.ok) S.swCache[id] = { t: Date.now(), data: r.data };
  return r.ok ? r.data : null;
}

async function showCard() {
  const h = S.hover;
  if (!h) return;
  const m = model();
  const card = $("#hover");
  let html = "", anchor;
  if (h.kind === "controller" || h.kind === "ctl") {
    const c = ctrlPos(m), n = m.byId[h.id];
    anchor = h.kind === "controller" ? c : n ? { x: (c.x + n.x) / 2, y: (c.y + n.y) / 2 } : c;
    card.innerHTML = h.kind === "controller" ? controllerCard() : ctlCard(h.id);
    card.classList.toggle("pinned", S.pinned);
    place(card, anchor);
    return;
  }
  if (h.kind === "node") {
    const n = m.byId[h.id];
    if (!n) return unpin();
    anchor = n;
    if (FWD.has(n.type) && S.mode === "monitor") {
      card.innerHTML = nodeHead(n) + '<div class="kv"><div><span>Status</span><b>…</b></div></div>';
      place(card, anchor);
      const info = await fetchSwitch(n.id);
      if (S.hover !== h) return;
      html = switchCard(n, info);
    } else if (isHost(n)) {
      html = hostCard(n);
    } else {
      html = nodeHead(n) + `<div class="kv"><div><span>Links</span><b>${doc().links.filter((l) => l.a === n.id || l.b === n.id).length}</b></div>
        <div><span>Role</span><b>${esc(n.role)}</b></div></div>`;
    }
  } else {
    const l = m.links.find((x) => x.key === h.id);
    if (!l) return unpin();
    anchor = { x: (m.byId[l.a].x + m.byId[l.b].x) / 2, y: (m.byId[l.a].y + m.byId[l.b].y) / 2 };
    html = linkCard(l);
  }
  card.innerHTML = html;
  card.classList.toggle("pinned", S.pinned);
  place(card, anchor);
  card.querySelectorAll("[data-act]").forEach((b) => (b.onclick = () => cardAction(b.dataset)));
}

function place(card, anchor) {
  card.hidden = false;
  const p = stagePx(anchor.x, anchor.y), r = stage.getBoundingClientRect();
  const w = card.offsetWidth, hgt = card.offsetHeight;
  let x = p.x + 34, y = p.y - 30;
  if (x + w > r.width - 8) x = p.x - w - 34;
  x = Math.max(8, x);
  y = Math.max(8, Math.min(y, r.height - hgt - 8));
  card.style.left = x + "px";
  card.style.top = y + "px";
}

function nodeHead(n, sub) {
  const what = n.type === "router" ? "Router" : n.type === "switch" ? "Switch" : n.type === "pc" ? "PC" : "Server";
  return `<div class="hc-head">${devIcon(n.type)}<div><b>${esc(n.label)}</b>
    <div class="sub">${esc(sub || [what, n.role, n.id !== n.label ? n.id : ""].filter(Boolean).join(" · "))}</div></div></div>`;
}

function switchCard(n, info) {
  if (!info) return nodeHead(n) + '<div class="kv"><div><span>Status</span><b>offline</b></div></div>';
  const flows = info.table.filter((r) => r.kind === "flow");
  const sys = info.table.filter((r) => r.kind === "system");
  const rows = flows.slice(0, 8).map((r) => `<tr><td><i class="dot ${esc(r.cls)}"></i>${esc(r.dst)}</td>
    <td>${esc(r.service)}</td><td>${esc(r.next_hop)}</td><td class="n">${r.packets}</td></tr>`).join("");
  return nodeHead(n, `${n.type === "router" ? "Router" : "Switch"} · ${n.role || ""} · DPID ${info.dpid}`) +
    `<div class="kv">
      <div><span>Status</span><b style="color:${info.connected ? "var(--ok)" : "var(--bad)"}">${info.connected ? "connected" : "offline"}</b></div>
      <div><span>Ports</span><b>${info.ports.length}</b></div>
      <div><span>Flows</span><b>${info.flows_through}</b></div>
      <div><span>Packet-ins</span><b>${info.packet_ins}</b></div></div>
    <div class="hc-title">Forwarding table</div>` +
    (rows ? `<table class="ft"><tr><th>Destination</th><th>Match</th><th>Next hop</th><th class="n">Pkts</th></tr>${rows}</table>`
      : '<div class="kv small-muted">Empty — rules appear when traffic starts</div>') +
    (flows.length > 8 ? `<div class="kv small-muted">+${flows.length - 8} more</div>` : "") +
    (sys.length ? `<div class="kv small-muted">${sys.map((r) => esc(r.rule) + " → " + esc(r.action)).join(" · ")}</div>` : "");
}

function hostCard(n) {
  const live = S.mode === "monitor";
  const h = (S.topo?.hosts || []).find((x) => x.name === n.id);
  const mine = S.flows.filter((f) => f.src === n.id || f.dst === n.id);
  const att = doc().links.find((l) => l.a === n.id || l.b === n.id);
  const sw = att ? (att.a === n.id ? att.b : att.a) : "–";
  let html = nodeHead(n) + `<div class="kv">
    <div><span>IP</span><b>${esc(n.ip || "auto")}</b></div>
    <div><span>Connected to</span><b>${esc(sw)}${h ? ":" + h.port : ""}</b></div>
    ${live ? `<div><span>Controller</span><b style="color:${h ? "var(--ok)" : "var(--muted)"}">${h ? "seen" : "not seen yet"}</b></div>` : ""}</div>`;
  if (live && mine.length) {
    html += '<div class="hc-title">Flows</div><table class="ft">' + mine.slice(0, 5).map((f) =>
      `<tr><td><i class="dot ${f.cls}"></i>${esc(f.src)} → ${esc(f.dst)}</td><td>${esc(f.path_names.join("›"))}</td><td class="n">${fmt(f.rate_mbps, 2)}</td></tr>`).join("") + "</table>";
  }
  return html;
}

function linkCard(l) {
  const head = `<div class="hc-head">${icon("i-cable")}<div><b>${esc(l.a)} ↔ ${esc(l.b)}</b>
    <div class="sub">${fmt(l.bw, 0)} Mbps · ${esc(l.delay)}</div></div></div>`;
  if (S.mode !== "monitor") return head;
  const bar = (from, to, v) => `<div class="dirbar"><span>${esc(from)} → ${esc(to)}</span>
    <div class="bar"><i style="width:${Math.min(100, (100 * v) / (l.bw || 1))}%;background:${loadColor(v / (l.bw || 1))}"></i></div><span class="n">${fmt(v, 1)} Mbps</span></div>`;
  const flows = S.flows.filter((f) => flowRoute(f).keys.has(l.key)).length;
  let html = head + `<div class="kv"><div><span>State</span><b style="color:${l.down ? "var(--bad)" : "var(--ok)"}">${l.down ? "down" : "up"}</b></div>
    <div><span>Flows</span><b>${flows}</b></div></div>` + bar(l.a, l.b, l.ab) + bar(l.b, l.a, l.ba);
  if (S.pinned && S.lab.online) {
    html += `<div class="hc-actions"><button class="btn ${l.down ? "" : "danger"}" data-act="link" data-a="${esc(l.a)}" data-b="${esc(l.b)}">
      ${icon(l.down ? "i-up" : "i-unlink", "ic sm")}${l.down ? "Restore link" : "Fail link"}</button></div>`;
  }
  return html;
}

function loadColor(r) {
  return r > 0.8 ? "var(--bad)" : r > 0.5 ? "var(--warn)" : "var(--ok)";
}

function cardAction(d) {
  if (d.act === "link") toggleLink(d.a, d.b);
}

/* ------------------------------------------------------------------ side panel */
function renderSide() {
  const side = $("#side");
  if (S.mode === "monitor" && S.sim) {
    if (side.dataset.mode !== "sim") { side.dataset.mode = "sim"; buildSimPanel(side); }
    renderSimPanel();
    return;
  }
  if (S.mode === "monitor") {
    if (!side.dataset.mode || side.dataset.mode !== "monitor") {
      side.dataset.mode = "monitor";
      side.innerHTML = `
        <section class="card"><header>${icon("i-flow")}Traffic <span class="count" id="n-flows"></span>
          <span class="act"><button class="iconbtn" id="flush" title="Clear all flow rules">${icon("i-eraser")}</button></span></header>
          <ul class="list" id="flows"></ul></section>
        <section class="card"><header>${icon("i-brain")}Controller ⇄ devices
          <span class="act"><span class="small-muted" id="of-rate" title="OpenFlow messages per second, in / out"></span></span></header>
          <ul class="list oflist" id="oflive"></ul></section>
        <section class="card" id="tests-card"><header>${icon("i-ping")}Tests</header><ul class="list" id="tests"></ul></section>
        <section class="card"><header>${icon("i-star")}Events</header><ul class="list" id="events"></ul></section>`;
      $("#flush").onclick = async () => { await api("/api/flush", {}); toast("Flows cleared", false, "i-eraser"); };
    }
    renderFlows(); renderOfLive(); renderTests(); renderEvents();
    return;
  }
  if (side.dataset.mode !== "build") {
    side.dataset.mode = "build";
    side.innerHTML = `
      <section class="card"><header>${icon("i-layers")}Design</header>
        <div class="form"><label>Name<input id="d-name" maxlength="40"></label></div>
        <div class="tpl" id="tpls"></div></section>
      <section class="card"><header>${icon("i-select")}Selected</header><div id="inspector"></div></section>
      <section class="card"><header>${icon("i-deploy")}Deploy</header><div id="deploy"></div></section>`;
    const name = $("#d-name");
    name.oninput = () => { S.draft.name = name.value; markDirty(false); };
    renderTemplates();
  }
  $("#d-name").value = S.draft?.name || "";
  renderInspector();
  renderDeploy();
}

async function renderTemplates() {
  const r = await api("/api/design");
  const box = $("#tpls");
  if (!r.ok || !box) return;
  box.innerHTML = r.data.templates.map((t) =>
    `<button class="btn" data-tpl="${esc(t)}" title="Load the ${esc(t)} template">${icon("i-layers", "ic sm")}${esc(t[0].toUpperCase() + t.slice(1))}</button>`).join("");
  box.querySelectorAll("[data-tpl]").forEach((b) => (b.onclick = () => loadTemplate(b.dataset.tpl)));
}

function renderFlows() {
  const ul = $("#flows");
  if (!ul) return;
  $("#n-flows").textContent = S.flows.length || "";
  if (!S.flows.length) { ul.innerHTML = '<li class="empty">No traffic</li>'; return; }
  ul.innerHTML = S.flows.map((f) => {
    const svc = f.proto === "icmp" ? "ping" : `${f.proto}/${f.dport}`;
    return `<li class="click${S.selFlow === f.id ? " on" : ""}" data-flow="${f.id}" title="${esc(svc + " · " + f.path_names.join(" → "))}">
      <span class="cls ${f.cls}">${icon(f.cls === "bulk" ? "i-bulk" : "i-chat", "ic sm")}</span>
      <span class="grow">${esc(f.src)} → ${esc(f.dst)}</span>
      ${f.reroutes ? `<span class="tag" title="rerouted ${f.reroutes}×">${icon("i-shuffle", "ic sm")}${f.reroutes}</span>` : ""}
      <span class="bar ${f.cls}"><i style="width:${Math.min(100, f.rate_mbps * 5)}%"></i></span>
      <span class="meta">${fmt(f.rate_mbps, 1)}</span></li>`;
  }).join("");
  ul.querySelectorAll("[data-flow]").forEach((li) => {
    const id = +li.dataset.flow;
    li.onclick = () => { S.selFlow = S.selFlow === id ? null : id; renderFlows(); render(); };
    li.onmouseenter = () => { S.hoverFlow = id; render(); };
    li.onmouseleave = () => { S.hoverFlow = null; render(); };
  });
}

function renderTests() {
  const card = $("#tests-card"), ul = $("#tests");
  if (!ul) return;
  card.hidden = !S.lab.online;
  const jobs = S.lab.jobs.slice(0, 6);
  if (!jobs.length) { ul.innerHTML = `<li class="empty">${icon("i-ping", "ic sm")} or ${icon("i-bulk", "ic sm")} from the toolbar</li>`; return; }
  ul.innerHTML = jobs.map((j) => {
    const r = j.result || {};
    const res = j.running ? `${fmt(j.elapsed, 0)}/${j.seconds}s`
      : r.error ? "failed" : j.kind === "ping"
        ? (r.rtt_avg != null ? `${fmt(r.rtt_avg)} ms · ${fmt(r.loss_pct, 0)}% loss` : "no reply")
        : (r.mbps != null ? `${fmt(r.mbps)} Mbps` : "–");
    return `<li><span class="cls ${j.kind === "ping" ? "interactive" : "bulk"}">${icon(j.kind === "ping" ? "i-ping" : "i-bulk", "ic sm")}</span>
      <span class="grow">${esc(j.src)} → ${esc(j.dst)}</span><span class="meta">${esc(res)}</span>
      ${j.running ? `<button class="iconbtn" data-stop="${j.id}" title="Stop">${icon("i-stop", "ic sm")}</button>` : ""}</li>`;
  }).join("");
  ul.querySelectorAll("[data-stop]").forEach((b) => (b.onclick = async () => { await api("/api/lab/traffic/stop", { id: +b.dataset.stop }); pollLab(); }));
}

const EVENT_VIEW = {
  link_down: (e) => ["i-down", "ev-bad", `${e.link} down`, `${e.rerouted} rerouted · ${fmt(e.detect_to_install_ms)} ms`],
  link_up: (e) => ["i-up", "ev-ok", `${e.link} up`, ""],
  switch_leave: (e) => ["i-down", "ev-bad", `${e.switch} offline`, ""],
  rebalance: (e) => ["i-shuffle", "ev-move", `flow ${e.flow} → ${e.new_path}`, "bulk"],
  protect_interactive: (e) => ["i-shuffle", "ev-move", `flow ${e.flow} → ${e.new_path}`, "interactive"],
  policy_change: (e) => [e.new === "baseline" ? "i-route" : "i-gauge", "ev-info", e.new === "baseline" ? "Shortest path" : "Load-aware", "policy"],
  host_learned: (e) => ["i-plug", "ev-ok", `${e.host} joined`, `${e.switch}:${e.port}`],
  host_left: (e) => ["i-unplug", "ev-info", `${e.host} left`, `${e.flows} flows removed`],
  topology_complete: (e) => ["i-up", "ev-ok", "Network discovered", `${e.devices} devices`],
  deploy: (e) => ["i-deploy", "ev-info", `Deployed ${e.name}`, e.change],
  flush: () => ["i-eraser", "ev-info", "Flows cleared", ""],
};

function renderEvents() {
  const ul = $("#events");
  if (!ul) return;
  const rows = S.events.filter((e) => EVENT_VIEW[e.type]).slice(-40).reverse();
  if (!rows.length) { ul.innerHTML = '<li class="empty">Nothing yet</li>'; return; }
  ul.innerHTML = rows.map((e) => {
    const [ic, cls, text, meta] = EVENT_VIEW[e.type](e);
    return `<li title="${esc(time(e.ts))}"><span class="cls ${cls}">${icon(ic, "ic sm")}</span>
      <span class="grow">${esc(text)}</span><span class="meta">${esc(meta || time(e.ts))}</span></li>`;
  }).join("");
}

function renderInspector() {
  const box = $("#inspector");
  if (!box) return;
  const d = S.draft;
  if (!S.sel || !d) { box.innerHTML = '<ul class="list"><li class="empty">Nothing selected</li></ul>'; return; }
  if (S.sel.kind === "node") {
    const n = d.nodes.find((x) => x.id === S.sel.id);
    if (!n) { box.innerHTML = ""; return; }
    box.innerHTML = nodeHead(n) + `<div class="form">
      <div class="row2"><label>Name<input id="f-id" value="${esc(n.id)}" maxlength="8"></label>
        <label>Label<input id="f-label" value="${esc(n.label)}" maxlength="24"></label></div>
      ${FWD.has(n.type) ? `<div class="row2"><label>Symbol<select id="f-type">
          <option value="router"${n.type === "router" ? " selected" : ""}>Router</option>
          <option value="switch"${n.type === "switch" ? " selected" : ""}>Switch</option></select></label>
        <label>Role<select id="f-role">${ROLES.map((r) => `<option${r === n.role ? " selected" : ""}>${r}</option>`).join("")}</select></label></div>`
        : `<label>IP address<input id="f-ip" value="${esc(n.ip || "")}" placeholder="auto"></label>`}
    </div><div class="btns"><button class="btn danger" id="f-del">${icon("i-trash", "ic sm")}Delete</button></div>`;
    $("#f-label").oninput = (e) => { n.label = e.target.value; markDirty(false); };
    $("#f-id").onchange = (e) => renameNode(n, e.target.value.trim());
    if ($("#f-type")) $("#f-type").onchange = (e) => { n.type = e.target.value; markDirty(false); };
    if ($("#f-role")) $("#f-role").onchange = (e) => { n.role = e.target.value; markDirty(false); };
    if ($("#f-ip")) $("#f-ip").onchange = (e) => { n.ip = e.target.value.trim() || null; markDirty(false); };
    $("#f-del").onclick = () => deleteNode(n.id);
    return;
  }
  const l = d.links.find((x) => pairKey(x.a, x.b) === S.sel.id);
  if (!l) { box.innerHTML = ""; return; }
  const bws = [1, 10, 20, 50, 100, 1000];
  box.innerHTML = `<div class="hc-head">${icon("i-cable")}<div><b>${esc(l.a)} ↔ ${esc(l.b)}</b></div></div>
    <div class="form"><div class="row2">
      <label>Bandwidth<select id="f-bw">${bws.map((b) => `<option value="${b}"${+l.bw === b ? " selected" : ""}>${b} Mbps</option>`).join("")}
        ${bws.includes(+l.bw) ? "" : `<option selected value="${l.bw}">${l.bw} Mbps</option>`}</select></label>
      <label>Delay (ms)<input id="f-delay" type="number" min="0" max="500" value="${parseInt(l.delay, 10) || 0}"></label></div></div>
    <div class="btns"><button class="btn danger" id="f-del">${icon("i-trash", "ic sm")}Delete</button></div>`;
  $("#f-bw").onchange = (e) => { l.bw = +e.target.value; markDirty(false); };
  $("#f-delay").onchange = (e) => { l.delay = Math.max(0, Math.min(500, +e.target.value || 0)) + "ms"; markDirty(false); };
  $("#f-del").onclick = () => deleteLink(S.sel.id);
}

function renameNode(n, id) {
  if (id === n.id) return;
  if (!/^[A-Za-z][A-Za-z0-9_]{0,7}$/.test(id)) return toast("Name: up to 8 letters/digits, starting with a letter", true);
  if (S.draft.nodes.some((x) => x.id === id)) return toast(`${id} already exists`, true);
  for (const l of S.draft.links) { if (l.a === n.id) l.a = id; if (l.b === n.id) l.b = id; }
  if (n.label === n.id) n.label = id;
  n.id = id;
  S.sel = { kind: "node", id };
  markDirty();
}

function renderDeploy() {
  const box = $("#deploy");
  if (!box) return;
  const c = S.check;
  let plan;
  if (!S.dirty) plan = `<div class="plan">${icon("i-up", "ic sm")}<span>Matches the running network</span></div>`;
  else if (!c) plan = `<div class="plan"><div class="spinner" style="width:16px;height:16px;border-width:2px"></div><span>Checking…</span></div>`;
  else if (c.problems.length) plan = `<div class="plan bad">${icon("i-alert", "ic sm")}<ul>${c.problems.slice(0, 6).map((p) => `<li>${esc(p)}</li>`).join("")}</ul></div>`;
  else plan = `<div class="plan ok">${icon(c.plan.rebuild ? "i-layers" : "i-plug", "ic sm")}<span>${esc(c.plan.summary)}${c.plan.detail ? `<br><span class="small-muted">${esc(c.plan.detail)}</span>` : ""}</span></div>`;
  const can = S.dirty && c && !c.problems.length && S.lab.online;
  box.innerHTML = plan + `<div class="btns">
    <button class="btn primary" id="do-deploy" ${can ? "" : "disabled"} title="${S.lab.online ? "" : "Start the lab: sudo python3 topology/lab.py"}">${icon("i-deploy", "ic sm")}Deploy</button>
    <button class="btn" id="do-discard" ${S.dirty ? "" : "disabled"}>${icon("i-undo", "ic sm")}Discard</button></div>` +
    (S.lab.online ? "" : `<div class="kv small-muted">${icon("i-alert", "ic sm")} Lab offline: sudo python3 topology/lab.py</div>`);
  $("#do-deploy").onclick = deploy;
  $("#do-discard").onclick = discard;
}

/* ------------------------------------------------------------------ header & mode */
function renderHeader() {
  $("#design-name").textContent = (S.design?.name || "–") + (S.dirty ? " · edited" : "");
  document.querySelectorAll("#mode button").forEach((b) => b.classList.toggle("on", b.dataset.mode === S.mode));
  document.querySelectorAll("#policy button").forEach((b) => b.classList.toggle("on", b.dataset.policy === S.policy));
  const ctl = $("#st-ctl"), lab = $("#st-lab");
  ctl.className = "status " + (S.ctl ? "on" : "off");
  ctl.title = S.ctl ? "Controller connected" : "Controller unreachable: ./run_controller.sh";
  lab.className = "status " + (S.lab.online ? "on" : "off");
  lab.title = S.lab.online ? "Lab running" : "Lab offline: sudo python3 topology/lab.py";
}

function setMode(mode) {
  if (mode === S.mode) return;
  S.mode = mode;
  S.tool = "select"; S.pending = null; S.sel = null; S.selFlow = null;
  unpin(); hint(""); closeWin(); clearPdus();
  if (mode === "build") setSim(false);
  if (mode === "build" && !S.draft && S.design) { S.draft = clone(S.design); S.dirty = false; S.check = null; }
  renderRail(); renderSide(); renderHeader(); render();
}

document.querySelectorAll("#mode button").forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));
document.querySelectorAll("#policy button").forEach((b) => (b.onclick = () => setPolicy(b.dataset.policy)));
document.querySelectorAll("#simbar button").forEach((b) => (b.onclick = () => setSim(b.dataset.sim === "1")));
$("#vt-ctl").onclick = () => { S.showCtl = !S.showCtl; $("#vt-ctl").classList.toggle("on", S.showCtl); render(); };
$("#vt-ports").onclick = () => { S.showPorts = !S.showPorts; $("#vt-ports").classList.toggle("on", S.showPorts); render(); };
$("#lg-toggle").onclick = () => stage.classList.toggle("legend-open");
$("#st-ctl").onclick = () => { if (S.mode === "monitor") openWin({ kind: "controller" }); };

/* ------------------------------------------------------------------ polling */
async function pollLab() {
  const r = await api("/api/lab/state");
  const was = S.lab.online;
  S.lab = r.ok ? { online: true, down: r.data.down || [], jobs: r.data.jobs || [] } : { online: false, down: [], jobs: [] };
  if (was !== S.lab.online) { renderRail(); if (S.mode === "build") renderDeploy(); }
  renderTests();
}

async function poll() {
  if (S.busy) return;
  S.tick++;
  const [t, f, e] = await Promise.all([api("/api/topology"), api("/api/flows"), api(`/api/events?since=${S.lastEv}`),
    pollOF()]);
  S.ctl = t.ok;
  if (t.ok) { S.topo = t.data; S.policy = t.data.policy; S.ctrl = t.data.controller; }
  if (f.ok) S.flows = f.data.flows;
  if (e.ok && e.data.events.length) {
    S.events.push(...e.data.events);
    S.events = S.events.slice(-200);
    S.lastEv = e.data.events[e.data.events.length - 1].ts;
  }
  if (S.tick % 2 === 1) await pollLab();
  if (!S.design || S.tick % 3 === 0) {
    const d = await api("/api/design");
    if (d.ok) S.design = d.data.doc;
  }
  if (S.selFlow && !S.flows.some((x) => x.id === S.selFlow)) S.selFlow = null;
  renderHeader();
  if (!S.drag) render();
  if (S.mode === "monitor" && !S.sim) { renderFlows(); renderOfLive(); renderEvents(); }
  if (S.mode === "monitor" && S.sim) renderSimPanel();
  if (S.hover && !S.drag && (S.pinned || S.mode === "monitor")) showCard();
  if (S.win) refreshWin();
}

/* view state from the URL, e.g. #mode=build or #pin=node:c1 or #flow=3 */
async function applyHash() {
  const h = new URLSearchParams(location.hash.slice(1));
  setMode(h.get("mode") === "build" ? "build" : "monitor");
  if (h.get("flow")) { S.selFlow = +h.get("flow"); renderFlows(); }
  const p = h.get("pin");
  if (p) {
    const [kind, id] = [p.slice(0, p.indexOf(":")), p.slice(p.indexOf(":") + 1)];
    if (kind === "node") S.sel = { kind, id };
    if (S.mode === "build") renderSide(); else pin({ kind, id });
  }
  const w = h.get("win");          // e.g. #win=node:c1:flows  or  #win=controller
  if (w && S.mode === "monitor") {
    const [kind, id, tab] = w.split(":");
    openWin({ kind, id, tab });
  }
  if (h.get("sim") === "1" && S.mode === "monitor") setSim(true);
  render();
}

/* runs once every script (app.js, control.js, windows.js) has loaded */
window.addEventListener("DOMContentLoaded", () => {
  renderRail();
  renderSide();
  renderHeader();
  poll().then(applyHash);
  setInterval(poll, 1000);
  window.addEventListener("resize", () => { if (S.hover) showCard(); });
  window.addEventListener("hashchange", applyHash);
});
