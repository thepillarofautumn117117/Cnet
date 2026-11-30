"use strict";
/* Control plane on the canvas: the SDN controller, its OpenFlow channel to every
   router/switch, and the messages they exchange (from /api/of).

   Realtime   - messages fly as envelopes as they happen; data packets of active
                flows travel along their paths.
   Simulation - messages are captured into an event list (Packet Tracer style)
                and replayed one at a time with Play / Back / Forward. */

const CTRL = "controller";

/* message types: display name and envelope colour */
const MSG = {
  PACKET_IN: ["Packet-In", "var(--m-in)"],
  PACKET_OUT: ["Packet-Out", "var(--m-out)"],
  FLOW_MOD: ["Flow-Mod", "var(--m-mod)"],
  FLOW_REMOVED: ["Flow-Removed", "var(--m-rem)"],
  PORT_STATUS: ["Port-Status", "var(--m-port)"],
  ROUTE: ["Path decision", "var(--m-mod)"],
  HELLO: ["Hello", "var(--m-hello)"],
  FEATURES_REPLY: ["Features", "var(--m-hello)"],
  ECHO_REQUEST: ["Echo request", "var(--m-stats)"],
  ECHO_REPLY: ["Echo reply", "var(--m-stats)"],
  PORT_STATS_REQUEST: ["Port-Stats req", "var(--m-stats)"],
  PORT_STATS_REPLY: ["Port-Stats reply", "var(--m-stats)"],
  FLOW_STATS_REQUEST: ["Flow-Stats req", "var(--m-stats)"],
  FLOW_STATS_REPLY: ["Flow-Stats reply", "var(--m-stats)"],
  LLDP: ["LLDP", "var(--m-lldp)"],
  LINK_FOUND: ["Link found", "var(--m-lldp)"],
  LINK_UP: ["Link up", "var(--m-lldp)"],
  LINK_LOST: ["Link lost", "var(--m-port)"],
  FLUSH: ["Flush", "var(--m-rem)"],
  SWITCH_LOST: ["Switch lost", "var(--m-port)"],
  DISCONNECTED: ["Disconnected", "var(--m-port)"],
  ERROR: ["Error", "var(--m-port)"],
};
const msgName = (m) => (MSG[m.type] || [m.type])[0] + (m.type === "FLOW_MOD" ? (m.command === "add" ? " (add)" : " (delete)") : "");
const msgColor = (m) => (m.type === "FLOW_MOD" && m.command !== "add" ? "var(--m-del)" : (MSG[m.type] || [0, "var(--m-stats)"])[1]);

/* event-list filters (like Packet Tracer's "Edit filters") */
const GROUPS = [["ARP", "ARP"], ["ICMP", "ICMP"], ["TCP", "TCP"], ["UDP", "UDP"],
  ["ports", "Ports/links"], ["setup", "Setup"], ["stats", "Stats"], ["lldp", "LLDP"]];
S.filters = { ARP: true, ICMP: true, TCP: true, UDP: true, ports: true, setup: true, stats: false, lldp: false };
const PORT_TYPES = new Set(["PORT_STATUS", "LINK_FOUND", "LINK_LOST", "LINK_UP", "SWITCH_LOST", "DISCONNECTED", "ERROR"]);
function groupOf(m) {
  if (["ARP", "ICMP", "TCP", "UDP"].includes(m.proto)) return m.proto;
  if (m.type === "LLDP") return "lldp";
  if (/STATS|ECHO/.test(m.type)) return "stats";
  if (PORT_TYPES.has(m.type)) return "ports";
  return "setup";
}
const passes = (m) => !!S.filters[groupOf(m)];
const isChatter = (m) => /STATS|ECHO/.test(m.type) || m.type === "LLDP";

const OF = { seq: 0, primed: false, buf: [], bySeq: new Map(), rate: null };
const SIM = { list: [], idx: -1, playing: false, timer: null, speed: 1, t0: 0, fromSeq: 0, drawn: "" };
const RT = { cursor: 0, flowNext: {} };

/* ------------------------------------------------------------------ geometry */
function ctrlPos(m) {
  const xs = m.nodes.filter((n) => FWD.has(n.type)).map((n) => n.x);
  const x = xs.length ? (Math.min(...xs) + Math.max(...xs)) / 2 : 500;
  return { id: CTRL, x: Math.round(x), y: -82 };
}
function pointAlong(pts, t) {
  const segs = [];
  let total = 0;
  for (let i = 1; i < pts.length; i++) {
    const d = Math.hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y);
    segs.push(d); total += d;
  }
  let want = t * total;
  for (let i = 0; i < segs.length; i++) {
    if (want <= segs[i] || i === segs.length - 1) {
      const k = segs[i] ? Math.min(1, want / segs[i]) : 1;
      return { x: pts[i].x + (pts[i + 1].x - pts[i].x) * k, y: pts[i].y + (pts[i + 1].y - pts[i].y) * k };
    }
    want -= segs[i];
  }
  return pts[pts.length - 1];
}
const ease = (t) => (t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2);

/* ------------------------------------------------------------------ drawing */
const ctlKeyed = new Map();
let ctrlNode = null;

function renderControl(m) {
  if (!L.plane.firstChild) {
    el("rect", { class: "plane-band", x: -600, y: -400, width: 2200, height: 386 }, L.plane);
    el("line", { class: "plane-sep", x1: -600, y1: -14, x2: 1600, y2: -14 }, L.plane);
    el("text", { class: "plane-lbl", x: 12, y: -130 }, L.plane).textContent = "CONTROL PLANE";
    el("text", { class: "plane-lbl", x: 12, y: 4 }, L.plane).textContent = "DATA PLANE";
  }
  const c = ctrlPos(m);
  const live = S.mode === "monitor";
  const connected = new Set(S.ctrl?.connected || []);
  // OpenFlow channels: one per router/switch
  const seen = new Set();
  for (const n of m.nodes) {
    if (!FWD.has(n.type)) continue;
    seen.add(n.id);
    let g = ctlKeyed.get(n.id);
    if (!g) {
      g = el("g", {}, L.ctl);
      el("line", { class: "wire" }, g);
      el("line", { class: "hit" }, g);
      g.addEventListener("pointerenter", () => hoverOn({ kind: "ctl", id: g.dataset.id }));
      g.addEventListener("pointerleave", hoverOff);
      g.addEventListener("pointerdown", (e) => {
        e.stopPropagation();
        if (S.mode === "monitor") { hoverOff(); openWin({ kind: "node", id: g.dataset.id, tab: "openflow" }); }
      });
      ctlKeyed.set(n.id, g);
    }
    g.dataset.id = n.id;
    const pos = { x1: c.x, y1: c.y, x2: n.x, y2: n.y };
    set(g.children[0], pos);
    set(g.children[1], pos);
    const st = !live ? "planned" : connected.has(n.id) ? "up" : "off";
    set(g, { class: "ctl-link " + st + (S.hover?.kind === "ctl" && S.hover.id === n.id ? " hl" : "") });
  }
  for (const [k, g] of ctlKeyed) if (!seen.has(k)) { g.remove(); ctlKeyed.delete(k); }

  // the controller itself
  if (!ctrlNode) {
    ctrlNode = el("g", {}, L.nodes);
    el("circle", { class: "ring", r: 36 }, ctrlNode);
    el("circle", { class: "pulse", r: 30 }, ctrlNode);
    el("use", { href: "#dev-controller", x: -27, y: -27, width: 54, height: 54 }, ctrlNode);
    el("circle", { class: "badge", cx: 22, cy: -21, r: 5 }, ctrlNode);
    el("text", { y: 42 }, ctrlNode).textContent = "SDN Controller";
    el("text", { class: "sub", y: 54 }, ctrlNode);
    ctrlNode.addEventListener("pointerenter", () => hoverOn({ kind: "controller", id: CTRL }));
    ctrlNode.addEventListener("pointerleave", hoverOff);
    ctrlNode.addEventListener("pointerdown", (e) => {
      e.stopPropagation();
      if (S.mode === "monitor") { hoverOff(); openWin({ kind: "controller" }); }
    });
  }
  if (L.nodes.lastChild !== ctrlNode) L.nodes.appendChild(ctrlNode);   // on top of the devices
  set(ctrlNode, { transform: `translate(${c.x},${c.y})` });
  const sub = live ? `os-ken · OpenFlow 1.3 · ${S.ctrl ? S.ctrl.listen.replace("tcp:", "port ") : "offline"}`
    : "added automatically";
  if (ctrlNode.children[5].textContent !== sub) ctrlNode.children[5].textContent = sub;
  const ok = live && S.ctl;
  set(ctrlNode.children[3], { class: "badge " + (ok ? "ok" : "off") });
  ctrlNode.children[3].style.display = live ? "" : "none";
  const cls = ["node", "t-controller"];
  if (live && !S.ctl) cls.push("unseen");
  if (S.focus === CTRL) cls.push("focus");
  if (S.win?.kind === "controller") cls.push("selected");
  if (!ctrlNode.classList.contains("busy")) set(ctrlNode, { class: cls.join(" ") });
}

function pulseCtrl() {
  if (!ctrlNode) return;
  ctrlNode.classList.remove("busy");
  void ctrlNode.getBBox();
  ctrlNode.classList.add("busy");
  clearTimeout(pulseCtrl.t);
  pulseCtrl.t = setTimeout(() => ctrlNode.classList.remove("busy"), 650);
}
function flashNode(id, cls = "flash") {
  const g = keyed.nodes.get(id);
  if (!g) return;
  g.classList.add(cls);
  setTimeout(() => g.classList.remove(cls), 600);
}
function flashLink(a, b) {
  const g = keyed.links.get(pairKey(a, b));
  if (!g) return;
  g.classList.add("flash");
  setTimeout(() => g.classList.remove("flash"), 900);
}
function flashCtl(id) {
  const g = ctlKeyed.get(id);
  if (!g) return;
  g.classList.add("active");
  clearTimeout(g._t);
  g._t = setTimeout(() => g.classList.remove("active"), 700);
}

/* a path the controller just computed, drawn for a moment */
function flashPath(names, ms = 1600) {
  const m = model();
  const pts = names.map((n) => m.byId[n]).filter(Boolean);
  if (pts.length < 2) return;
  const pl = el("polyline", { class: "fx-path", points: pts.map((p) => `${p.x},${p.y}`).join(" ") }, L.pdu);
  setTimeout(() => pl.remove(), ms);
}

/* ------------------------------------------------------------------ envelopes */
const PDU = { items: [], raf: 0 };

function spawn(at, pts, dur, color, opts = {}) {
  if (!S.showCtl && opts.ctl) return;
  if (PDU.items.length > 180 || pts.some((p) => !p)) return;
  const g = el("g", { class: "pdu" + (opts.small ? " small" : "") }, L.pdu);
  g.style.setProperty("--pdu", color);
  if (opts.small) el("circle", { r: 3.4 }, g);
  else el("use", { href: "#pdu", x: -10, y: -7, width: 20, height: 14 }, g);
  g.style.display = "none";
  PDU.items.push({ g, pts: pts.map((p) => ({ x: p.x, y: p.y })), at, dur, onStart: opts.onStart, onEnd: opts.onEnd, started: false });
  if (!PDU.raf) PDU.raf = requestAnimationFrame(tickPdu);
}

function tickPdu(now) {
  PDU.items = PDU.items.filter((it) => {
    if (now < it.at) return true;
    if (!it.started) { it.started = true; it.g.style.display = ""; if (it.onStart) it.onStart(); }
    const t = Math.min(1, (now - it.at) / it.dur);
    const p = pointAlong(it.pts, ease(t));
    it.g.setAttribute("transform", `translate(${p.x.toFixed(1)},${p.y.toFixed(1)})`);
    if (t >= 1) { it.g.remove(); if (it.onEnd) it.onEnd(); return false; }
    return true;
  });
  PDU.raf = PDU.items.length ? requestAnimationFrame(tickPdu) : 0;
}

function clearPdus() {
  for (const it of PDU.items) it.g.remove();
  PDU.items = [];
  L.pdu.querySelectorAll(".fx-path").forEach((e) => e.remove());
  RT.cursor = 0;
}

const BULK_PORT = (p) => (p >= 5201 && p <= 5299) || p === 20 || p === 21 || p === 873;
function dataColor(m) {
  if (m.proto === "ARP") return "var(--m-arp)";
  if ((m.proto === "TCP" || m.proto === "UDP") && (BULK_PORT(m.dport) || BULK_PORT(m.sport))) return "var(--bulk)";
  return "var(--inter)";
}

/* Animate one message starting at `at` (performance.now() ms). `k` stretches time.
   Returns how long to wait before the next message of the same story may start. */
function animateMsg(m, at, k = 1) {
  const mm = model(), c = ctrlPos(mm);
  const sw = m.sw && mm.byId[m.sw];
  const UP = 720 * k, HOP = 430 * k;
  const small = isChatter(m);
  if (m.dir === "in" && sw) {
    if (m.type === "PACKET_IN" && m.peer && mm.byId[m.peer]) {
      spawn(at, [mm.byId[m.peer], sw], HOP, dataColor(m));
      spawn(at + HOP, [sw, c], UP, msgColor(m), { ctl: true, onStart: () => flashCtl(m.sw), onEnd: pulseCtrl });
      return HOP + UP * 0.95;
    }
    spawn(at, [sw, c], UP, msgColor(m), { small, ctl: true, onStart: () => flashCtl(m.sw), onEnd: small ? null : pulseCtrl });
    return small ? 25 * k : UP * 0.6;
  }
  if (m.dir === "out" && sw) {
    spawn(at, [c, sw], UP, msgColor(m), { small, ctl: true, onStart: () => flashCtl(m.sw), onEnd: small ? null : () => flashNode(m.sw) });
    if (m.type === "PACKET_OUT" && m.next && mm.byId[m.next]) spawn(at + UP, [sw, mm.byId[m.next]], HOP, dataColor(m));
    if (small) return 25 * k;
    return m.type === "FLOW_MOD" ? 140 * k : m.type === "PACKET_OUT" ? 160 * k : UP * 0.5;
  }
  if (m.type === "ROUTE") {
    setTimeout(() => { pulseCtrl(); flashPath(m.path, 1500 * Math.max(1, k)); }, Math.max(0, at - performance.now()));
    return 420 * k;
  }
  if (m.a && m.b) {
    setTimeout(() => flashLink(m.a, m.b), Math.max(0, at - performance.now()));
    return 40 * k;
  }
  setTimeout(pulseCtrl, Math.max(0, at - performance.now()));
  return 120 * k;
}

/* ------------------------------------------------------------------ feed */
async function pollOF() {
  // first call: history without the stats/LLDP chatter, which would crowd it out
  const r = await api(OF.primed ? `/api/of?since=${OF.seq}&limit=800` : "/api/of?since=0&limit=600&chatter=0");
  if (!r.ok) return r;
  if (r.data.seq < OF.seq) {                      // controller restarted
    OF.seq = r.data.seq; OF.buf = []; OF.bySeq.clear(); SIM.list = []; SIM.idx = -1;
    return r;
  }
  OF.seq = r.data.seq;
  const msgs = r.data.msgs;
  for (const m of msgs) { OF.buf.push(m); OF.bySeq.set(m.seq, m); }
  if (OF.buf.length > 3000) for (const m of OF.buf.splice(0, OF.buf.length - 3000)) OF.bySeq.delete(m.seq);
  if (!OF.primed) {                               // history: list it, don't animate it
    OF.primed = true;
    if (S.sim && !SIM.list.length) simPreload();
    return r;
  }
  if (S.mode !== "monitor" || document.hidden) return r;
  if (S.sim) simCapture(msgs); else realtime(msgs);
  return r;
}

function realtime(msgs) {
  const now = performance.now();
  if (RT.cursor < now) RT.cursor = now;
  let n = 0;
  for (const m of msgs) {
    if (!passes(m)) continue;
    const behind = RT.cursor - now;
    if (behind > 6000) break;                       // too much at once: skip the rest
    if (behind > 2500 && m.cause && m.type !== "ROUTE") continue;
    if (++n > 80) break;
    RT.cursor += animateMsg(m, RT.cursor, behind > 2500 ? 0.6 : 1);
  }
}

/* packets of active flows travelling along their paths (Realtime only) */
function dataTick() {
  if (S.mode !== "monitor" || S.sim || document.hidden || !S.flows.length) return;
  const now = performance.now(), mm = model();
  for (const f of S.flows) {
    if (f.rate_mbps < 0.005) continue;
    if ((RT.flowNext[f.id] || 0) > now) continue;
    const bulk = f.cls === "bulk";
    RT.flowNext[f.id] = now + (bulk ? 650 : 1300) + Math.random() * 150;
    const pts = flowRoute(f).seq.map((id) => mm.byId[id]);
    if (pts.some((p) => !p)) continue;
    spawn(now, pts, 330 * (pts.length - 1), bulk ? "var(--bulk)" : "var(--inter)");
  }
}
setInterval(dataTick, 200);

/* ------------------------------------------------------------------ realtime side card */
function renderOfLive() {
  const ul = $("#oflive");
  if (!ul) return;
  if (S.ctrl) {
    const now = performance.now(), prev = OF.rate;
    if (prev && now - prev.t > 900) {
      const dt = (now - prev.t) / 1000;
      OF.rateText = `${Math.round((S.ctrl.msgs_in - prev.i) / dt)} in · ${Math.round((S.ctrl.msgs_out - prev.o) / dt)} out /s`;
    }
    if (!prev || now - prev.t > 900) OF.rate = { t: now, i: S.ctrl.msgs_in, o: S.ctrl.msgs_out };
    $("#of-rate").textContent = OF.rateText || "";
  }
  const rows = [];
  for (let i = OF.buf.length - 1; i >= 0 && rows.length < 7; i--) {
    const m = OF.buf[i];
    if (isChatter(m) || m.type === "LINK_FOUND" || !passes(m)) continue;
    rows.push(m);
  }
  if (!rows.length) { ul.innerHTML = '<li class="empty">Waiting for messages…</li>'; return; }
  ul.innerHTML = rows.map((m) => `<li class="click" data-seq="${m.seq}" title="${esc(explain(m))}">
      <span class="mchip" style="--pdu:${msgColor(m)}">${esc(msgName(m).replace(/ \(.*\)/, ""))}</span>
      <span class="grow">${esc(route(m))} <span class="small-muted">${esc(shortWhat(m))}</span></span>
      <span class="meta">${esc(time(m.ts))}</span></li>`).join("");
  ul.querySelectorAll("[data-seq]").forEach((li) => (li.onclick = () => { setSim(true); simJump(+li.dataset.seq); }));
}

const route = (m) => (m.dir === "in" ? `${m.sw} → ctrl` : m.dir === "out" ? `ctrl → ${m.sw}` : "ctrl");
function shortWhat(m) {
  if (m.type === "PACKET_IN" || m.type === "PACKET_OUT") return m.proto === "ARP" ? `ARP ${m.arp_op}` : `${m.proto} ${m.src || ""}→${m.dst || ""}`;
  if (m.type === "FLOW_MOD") return m.match;
  if (m.type === "ROUTE") return m.path.join("›");
  if (m.type === "PORT_STATUS") return `eth${m.port} ${m.state}`;
  if (m.a) return `${m.a}–${m.b}`;
  return "";
}

/* ------------------------------------------------------------------ explanations */
const POLICY_NAME = { baseline: "shortest-path", load_aware: "load-aware" };
const portTxt = (sw, p) => (p == null ? "a port" : `port eth${p}`);
const bytesTxt = (b) => (b == null ? "–" : b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : b > 1e3 ? (b / 1e3).toFixed(1) + " kB" : b + " B");

function explain(m) {
  const dev = m.sw;
  switch (m.type) {
    case "PACKET_IN":
      return `${dev} got a packet (${m.what}) on ${portTxt(dev, m.in_port)}${m.peer ? " from " + m.peer : ""}. ` +
        (m.reason === "no matching rule" ? "Its flow table has no rule for it, " : "A rule says to ask the controller, ") +
        "so it sent the packet up to the controller in a Packet-In and asked what to do.";
    case "ROUTE":
      return `The controller picked a path for flow #${m.flow} (${m.src} → ${m.dst}, ${m.cls}) with the ${POLICY_NAME[m.policy] || m.policy} policy: ` +
        `${m.path.join(" → ")}.` + (m.old_path ? ` Before it went ${m.old_path.join(" → ")}. Reason: ${m.why}.` : "");
    case "FLOW_MOD":
      if (m.command === "add") {
        return `The controller wrote a rule into ${dev}'s flow table: packets matching “${m.match}” → ${m.action}.` +
          (m.idle_timeout ? ` It expires after ${m.idle_timeout} s without traffic.` : " It never expires.");
      }
      return `The controller deleted “${m.match}” from ${dev}'s flow table${m.note ? " (" + m.note + ")" : ""}.`;
    case "PACKET_OUT":
      return `The controller gave ${dev} a packet (${m.what}) to send out of ${portTxt(dev, m.out_port)}${m.next ? " to " + m.next : ""}.`;
    case "PORT_STATUS":
      return `${dev} told the controller that ${portTxt(dev, m.port)}${m.peer ? " (to " + m.peer + ")" : ""} is ${m.state} (port ${m.reason}).`;
    case "FLOW_REMOVED":
      return `${dev} removed rule #${m.cookie} (${m.reason}) and reported its final counters: ${m.packets ?? "–"} packets, ${bytesTxt(m.bytes)}.`;
    case "HELLO":
      return `${dev} connected to the controller (TCP ${m.port}) and both agreed on OpenFlow ${m.version}.`;
    case "FEATURES_REPLY":
      return `${dev} introduced itself: datapath ID ${m.dpid} (${m.dpid_hex}), ${m.n_tables} flow tables.`;
    case "PORT_STATS_REQUEST": return `The controller asked ${dev} for its port counters. It does this every second to measure link load.`;
    case "PORT_STATS_REPLY": return `${dev} sent the byte counters of ${m.entries} ports. Their growth per second is the link load.`;
    case "FLOW_STATS_REQUEST": return `The controller asked ${dev} for its flow table and per-rule counters.`;
    case "FLOW_STATS_REPLY": return `${dev} sent its flow table (${m.entries} rules) with packet/byte counters per rule.`;
    case "ECHO_REQUEST": return `${dev} checked that the controller is still alive (keepalive).`;
    case "ECHO_REPLY": return `The controller answered ${dev}'s keepalive.`;
    case "LLDP":
      return `An LLDP probe that the controller sent out of ${m.src_sw || "?"} eth${m.src_port ?? "?"} arrived at ${dev} eth${m.in_port}. ` +
        `That proves a cable between those two ports (topology discovery).`;
    case "LINK_FOUND": return `Topology discovery: the controller now knows ${m.a} eth${m.a_port} → ${m.b} eth${m.b_port}.`;
    case "LINK_UP": return `The link ${m.a} eth${m.a_port} → ${m.b} eth${m.b_port} works again and can carry traffic.`;
    case "LINK_LOST": return `LLDP probes stopped arriving over ${m.a} eth${m.a_port} → ${m.b} eth${m.b_port}: the controller treats the link as down.`;
    case "FLUSH": return `The controller removed every flow rule from every switch (${m.reason}); ${m.flows} flows will be set up again by their next packet.`;
    case "SWITCH_LOST": return `${m.switch} disappeared; ${m.links} links through it are down.`;
    case "DISCONNECTED": return `${dev} lost its OpenFlow connection to the controller.`;
    case "ERROR": return `${dev} rejected a message (OpenFlow error type ${m.err_type}, code ${m.code}).`;
    default: return msgName(m);
  }
}

function pduFields(m) {
  const sec = [];
  const dirTxt = m.dir === "in" ? `${m.sw} → controller` : m.dir === "out" ? `controller → ${m.sw}` : "inside the controller";
  const of = [["Message", msgName(m)], ["Direction", dirTxt]];
  if (m.dpid != null) of.push(["Device", `${m.sw} (DPID ${m.dpid})`]);
  if (m.type === "PACKET_IN") of.push(["In port", `eth${m.in_port}${m.peer ? " ← " + m.peer : ""}`], ["Reason", m.reason]);
  if (m.type === "PACKET_OUT") of.push(["Out port", `eth${m.out_port}${m.next ? " → " + m.next : ""}`]);
  if (m.type === "FLOW_MOD") {
    of.push(["Command", m.command], ["Match", m.match]);
    if (m.ofctl) of.push(["OpenFlow match", m.ofctl]);
    if (m.action) of.push(["Action", m.action]);
    if (m.priority != null) of.push(["Priority", m.priority]);
    if (m.command === "add") of.push(["Idle timeout", m.idle_timeout ? m.idle_timeout + " s" : "none"]);
    if (m.cookie) of.push(["Cookie (flow)", "#" + m.cookie]);
    if (m.note) of.push(["Why", m.note]);
  }
  if (m.type === "FLOW_REMOVED") of.push(["Rule", m.match], ["Reason", m.reason], ["Counters", `${m.packets ?? "–"} packets, ${bytesTxt(m.bytes)}`]);
  if (m.type === "PORT_STATUS") of.push(["Port", `eth${m.port}${m.peer ? " ↔ " + m.peer : ""}`], ["State", m.state], ["Change", m.reason]);
  if (m.type === "ROUTE") {
    of.push(["Flow", `#${m.flow} ${m.src} → ${m.dst}`], ["Class", m.cls], ["Policy", POLICY_NAME[m.policy] || m.policy],
      ["Path", m.path.join(" → ")], ["Why", m.why]);
    if (m.old_path) of.push(["Old path", m.old_path.join(" → ")]);
    const mt = m.metric || {};
    if (mt.metric === "cost") of.push(["Path cost", mt.cost]);
    if (mt.metric === "bottleneck_mbps") of.push(["Expected Mbps", mt.bottleneck_mbps ?? mt.share]);
    if (mt.metric === "hops") of.push(["Metric", "fewest hops"]);
  }
  if (m.entries != null) of.push(["Entries", m.entries]);
  sec.push(["OpenFlow", of]);
  if (m.what) {
    const p = [["Packet", m.what]];
    if (m.eth_src) p.push(["Ethernet", `${m.eth_src} → ${m.eth_dst}`]);
    if (m.src_ip) p.push(["IP", `${m.src_ip}${m.src !== m.src_ip ? " (" + m.src + ")" : ""} → ${m.dst_ip}${m.dst !== m.dst_ip ? " (" + m.dst + ")" : ""}`]);
    if (m.sport != null) p.push(["Ports", `${m.sport} → ${m.dport}`]);
    if (m.ttl != null) p.push(["TTL", m.ttl]);
    sec.push(["Packet inside", p]);
  }
  if (m.action && m.type !== "FLOW_MOD") sec.push(["Controller decision", [["Did", m.action]]]);
  return sec;
}

/* ------------------------------------------------------------------ hover cards */
function controllerCard() {
  const c = S.ctrl;
  const head = `<div class="hc-head">${devIcon("controller")}<div><b>SDN Controller</b>
    <div class="sub">os-ken (Ryu API) · OpenFlow 1.3 · the brain that does all routing</div></div></div>`;
  if (!c) return head + '<div class="kv"><div><span>Status</span><b style="color:var(--bad)">unreachable</b></div></div>';
  const all = S.topo?.switches?.length || c.connected.length;
  return head + `<div class="kv">
      <div><span>Listening</span><b>${esc(c.listen)}</b></div>
      <div><span>Devices</span><b>${c.connected.length} connected</b></div>
      <div><span>Policy</span><b>${esc(POLICY_NAME[c.policy] || c.policy)}</b></div>
      <div><span>Flows</span><b>${c.flows}</b></div>
      <div><span>Packet-ins</span><b>${c.packet_ins}</b></div>
      <div><span>Messages</span><b>${c.msgs_in} in · ${c.msgs_out} out</b></div></div>
    <div class="kv small-muted">Switches forward; the controller decides every path. ${all ? "" : ""}Click for details.</div>`;
}

function ctlCard(id) {
  const c = S.ctrl, up = !!c && c.connected.includes(id);
  const mine = OF.buf.filter((m) => m.sw === id);
  const last = mine.slice(-4).reverse();
  return `<div class="hc-head">${icon("i-brain")}<div><b>OpenFlow channel · ${esc(id)}</b>
      <div class="sub">TCP ${c ? esc(c.listen.replace("tcp:", "")) : "6653"} · OpenFlow 1.3 · control traffic only</div></div></div>
    <div class="kv"><div><span>State</span><b style="color:${up ? "var(--ok)" : "var(--bad)"}">${up ? "connected" : "not connected"}</b></div>
      <div><span>Messages seen</span><b>${mine.length}</b></div></div>` +
    (last.length ? `<table class="ft">${last.map((m) => `<tr><td><span class="mchip" style="--pdu:${msgColor(m)}">${esc(msgName(m).replace(/ \(.*\)/, ""))}</span></td>
      <td>${m.dir === "in" ? "↑ to controller" : "↓ to " + esc(id)}</td><td class="n">${esc(time(m.ts))}</td></tr>`).join("")}</table>` : "");
}

/* ------------------------------------------------------------------ simulation */
function setSim(on) {
  if (S.sim === on) return;
  S.sim = on;
  simStop();
  clearPdus();
  S.focus = null;
  if (on) {
    simPreload();
    toast("Simulation: messages are captured · ▶ plays them one by one", false, "i-mail");
  }
  document.querySelectorAll("#simbar button").forEach((b) => b.classList.toggle("on", (b.dataset.sim === "1") === on));
  stage.classList.toggle("sim", on);
  renderSide();
  render();
}

/* start the capture with the last few interesting messages already listed */
function simPreload() {
  const recent = OF.buf.filter((m) => passes(m) && !isChatter(m)).slice(-40);
  SIM.fromSeq = recent.length ? recent[0].seq : OF.seq + 1;
  SIM.list = recent;
  SIM.idx = -1;
  SIM.t0 = recent.length ? recent[0].ts : Date.now() / 1000;
  SIM.drawn = "";
}

function simCapture(msgs) {
  for (const m of msgs) if (m.seq >= SIM.fromSeq && passes(m)) SIM.list.push(m);
  const over = SIM.list.length - 800;
  if (over > 0) { SIM.list.splice(0, over); SIM.idx = Math.max(-1, SIM.idx - over); }
}

function simRefilter() {
  const cur = SIM.list[SIM.idx]?.seq;
  SIM.list = OF.buf.filter((m) => m.seq >= SIM.fromSeq && passes(m));
  SIM.idx = cur == null ? -1 : SIM.list.findIndex((m) => m.seq >= cur);
  if (SIM.idx === -1 && cur != null) SIM.idx = SIM.list.length - 1;
}

function simGo(i) {
  if (i < 0 || i >= SIM.list.length) return false;
  SIM.idx = i;
  const m = SIM.list[i];
  clearPdus();
  animateMsg(m, performance.now(), 1.5 / SIM.speed);
  S.focus = m.dir === "in" ? CTRL : m.dir === "out" ? m.sw : CTRL;
  render();
  renderSimPanel(true);
  return true;
}
function simJump(seq) {
  let i = SIM.list.findIndex((m) => m.seq === seq);
  if (i < 0) {
    const m = OF.bySeq.get(seq);
    if (!m) return;
    if (!passes(m)) S.filters[groupOf(m)] = true;
    SIM.fromSeq = Math.min(SIM.fromSeq, seq);
    simRefilter();
    i = SIM.list.findIndex((x) => x.seq === seq);
  }
  simStop();
  simGo(i);
}
function simPlay() {
  if (SIM.playing) return simStop();
  SIM.playing = true;
  if (SIM.idx >= SIM.list.length - 1 && SIM.list.length) SIM.idx = -1;   // replay from the start
  const step = () => { if (SIM.idx < SIM.list.length - 1) simGo(SIM.idx + 1); };
  step();
  SIM.timer = setInterval(step, 1500 / SIM.speed);
  renderSimPanel(true);
}
function simStop() {
  SIM.playing = false;
  clearInterval(SIM.timer);
  SIM.timer = null;
  if ($("#sim-play")) renderSimPanel(true);
}

function buildSimPanel(side) {
  side.innerHTML = `
    <section class="card sim"><header>${icon("i-mail")}Simulation panel <span class="count" id="sim-count"></span>
      <span class="act"><button class="iconbtn" id="sim-reset" title="Reset: clear the event list and capture from now">${icon("i-reset")}</button></span></header>
      <div class="sim-ctl">
        <button class="iconbtn" id="sim-back" title="Back: previous event">${icon("i-prev")}</button>
        <button class="btn primary" id="sim-play"></button>
        <button class="iconbtn" id="sim-step" title="Forward: next event">${icon("i-next")}</button>
        <label class="speed" title="Play speed">${icon("i-clock", "ic sm")}<input type="range" id="sim-speed" min="0.25" max="3" step="0.25" value="${SIM.speed}"><span id="sim-speed-v"></span></label>
      </div>
      <div class="evwrap" id="sim-wrap"><table class="evtable"><thead><tr><th></th><th title="Seconds since capture started">Time</th><th>Last device</th><th>At device</th><th>Type</th></tr></thead>
        <tbody id="sim-rows"></tbody></table></div>
      <div class="filters" id="sim-filters" title="Which messages to capture and show"></div>
    </section>
    <section class="card"><header>${icon("i-info")}PDU information <span class="count" id="pdu-seq"></span></header><div id="pdu-info"></div></section>`;
  $("#sim-play").onclick = simPlay;
  $("#sim-step").onclick = () => { simStop(); simGo(SIM.idx + 1); };
  $("#sim-back").onclick = () => { simStop(); simGo(SIM.idx - 1); };
  $("#sim-reset").onclick = () => {
    simStop(); clearPdus();
    SIM.list = []; SIM.idx = -1; SIM.fromSeq = OF.seq + 1; SIM.t0 = Date.now() / 1000; S.focus = null;
    SIM.drawn = ""; renderSimPanel(true); render();
  };
  $("#sim-speed").oninput = (e) => {
    SIM.speed = +e.target.value;
    $("#sim-speed-v").textContent = SIM.speed + "×";
    if (SIM.playing) { clearInterval(SIM.timer); SIM.timer = setInterval(() => { if (SIM.idx < SIM.list.length - 1) simGo(SIM.idx + 1); }, 1500 / SIM.speed); }
  };
  $("#sim-speed-v").textContent = SIM.speed + "×";
  SIM.drawn = "";
}

function renderSimPanel(force = false) {
  const tb = $("#sim-rows");
  if (!tb) return;
  $("#sim-count").textContent = SIM.list.length ? `${SIM.idx + 1} / ${SIM.list.length}` : "";
  $("#sim-play").innerHTML = SIM.playing ? icon("i-pause", "ic sm") + "<span>Pause</span>" : icon("i-play", "ic sm") + "<span>Play</span>";
  const key = SIM.list.length + ":" + (SIM.list[0]?.seq ?? 0) + ":" + SIM.idx;
  if (force || key !== SIM.drawn) {
    SIM.drawn = key;
    const from = Math.max(0, SIM.list.length - 300);
    tb.innerHTML = SIM.list.slice(from).map((m, j) => {
      const i = from + j;
      const last = m.dir === "out" ? "Controller" : m.dir === "in" ? m.sw : "Controller";
      const at = m.dir === "in" ? "Controller" : m.dir === "out" ? m.sw : "Controller";
      return `<tr data-i="${i}" class="${i === SIM.idx ? "on" : ""}${i > SIM.idx ? " ahead" : ""}">
        <td>${i === SIM.idx ? icon("i-eye", "ic sm") : ""}</td><td class="n">${(m.ts - SIM.t0).toFixed(2)}</td>
        <td>${esc(last)}</td><td>${esc(at)}</td>
        <td><span class="sq" style="background:${msgColor(m)}"></span>${esc(msgName(m))}</td></tr>`;
    }).join("") || `<tr><td colspan="5" class="empty">Waiting for messages… start a ping from a PC.</td></tr>`;
    tb.querySelectorAll("tr[data-i]").forEach((tr) => (tr.onclick = () => { simStop(); simGo(+tr.dataset.i); }));
    const on = tb.querySelector("tr.on");
    if (on) on.scrollIntoView({ block: "nearest" });
    const f = $("#sim-filters");
    f.innerHTML = '<span class="small-muted">Show:</span>' + GROUPS.map(([k, label]) =>
      `<button class="chip${S.filters[k] ? " on" : ""}" data-f="${k}">${esc(label)}</button>`).join("");
    f.querySelectorAll("[data-f]").forEach((b) => (b.onclick = () => {
      S.filters[b.dataset.f] = !S.filters[b.dataset.f];
      simRefilter(); renderSimPanel(true);
    }));
    renderPdu();
  }
}

function renderPdu() {
  const box = $("#pdu-info");
  if (!box) return;
  const m = SIM.list[SIM.idx];
  if (!m) {
    box.innerHTML = `<div class="kv small-muted">Press ${icon("i-play", "ic sm")} to replay the captured messages, or click a row.
      Each step shows one OpenFlow message travelling between the controller and a device, and explains it here.</div>`;
    $("#pdu-seq").textContent = "";
    return;
  }
  $("#pdu-seq").textContent = "#" + m.seq;
  const cause = m.cause ? OF.bySeq.get(m.cause) : null;
  box.innerHTML = `<div class="pdu-head"><span class="sq big" style="background:${msgColor(m)}"></span>
      <div><b>${esc(msgName(m))}</b><div class="sub">${esc(route(m).replace("ctrl", "controller"))} · ${esc(time(m.ts))}</div></div></div>
    <p class="explain">${esc(explain(m))}</p>` +
    pduFields(m).map(([h, rows]) => `<div class="hc-title">${esc(h)}</div><table class="kvt">${rows.map(([k, v]) =>
      `<tr><th>${esc(k)}</th><td>${esc(v)}</td></tr>`).join("")}</table>`).join("") +
    (cause ? `<div class="kv small-muted">Caused by <button class="linkbtn" data-seq="${cause.seq}">#${cause.seq} ${esc(msgName(cause))} from ${esc(cause.sw || "controller")}</button></div>` : "");
  box.querySelectorAll("[data-seq]").forEach((b) => (b.onclick = () => simJump(+b.dataset.seq)));
}
