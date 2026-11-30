"use strict";
/* Packet Tracer-style device windows. Click a router/switch, PC/server, link or the
   controller (Inspect tool) to open one; drag it by its title bar.

   router/switch : Overview · Ports · Flow table · OpenFlow · CLI (ovs-ofctl style)
   PC/server     : Config · Desktop (Command Prompt with ping / iperf / ipconfig)
   link          : Overview (ports at both ends, load per direction, fail/restore)
   controller    : Overview · Messages · Routing policy */

const WIN_TABS = {
  fwd: [["overview", "i-info", "Overview"], ["ports", "i-port", "Ports"], ["flows", "i-table", "Flow table"],
    ["openflow", "i-brain", "OpenFlow"], ["cli", "i-term", "CLI"]],
  host: [["overview", "i-info", "Config"], ["desktop", "i-desktop", "Desktop"]],
  link: [["overview", "i-info", "Overview"]],
  controller: [["overview", "i-info", "Overview"], ["messages", "i-mail", "Messages"], ["policy", "i-route", "Routing policy"]],
};
const TERM = {};                 // terminal scrollback per window, survives tab switches
let winPos = null;               // where the user dragged the window to
let ctrlInfo = { t: 0, data: null };

function winKind(w) {
  if (w.kind !== "node") return w.kind;
  const n = model().byId[w.id];
  return !n ? null : FWD.has(n.type) ? "fwd" : "host";
}

function openWin(w) {
  const k = winKind(w);
  if (!k) return;
  const tabs = WIN_TABS[k];
  const tab = tabs.some((t) => t[0] === w.tab) ? w.tab : tabs[0][0];
  S.win = { kind: w.kind, id: w.id, tab, k };
  drawWin();
  render();
}

function closeWin() {
  if (!S.win) return;
  S.win = null;
  $("#win").hidden = true;
  render();
}

function winTitle(w) {
  const m = model();
  if (w.k === "controller") return [devIcon("controller"), "SDN Controller", "os-ken (Ryu API) · OpenFlow 1.3"];
  if (w.k === "link") {
    const [a, b] = w.id.split("|");
    return [icon("i-cable"), `${a} ↔ ${b}`, "Link"];
  }
  const n = m.byId[w.id];
  const what = { router: "OpenFlow router", switch: "OpenFlow switch", pc: "PC", server: "Server" }[n.type];
  return [devIcon(n.type), n.label, [what, n.id !== n.label ? n.id : "", n.ip || ""].filter(Boolean).join(" · ")];
}

function drawWin() {
  const w = S.win, box = $("#win");
  const [ic, title, sub] = winTitle(w);
  box.innerHTML = `<div class="win-head" id="win-head">${ic}<div class="grow"><b>${esc(title)}</b><div class="sub">${esc(sub)}</div></div>
      <button class="iconbtn" id="win-close" title="Close (Esc)">${icon("i-x")}</button></div>
    <div class="win-tabs">${WIN_TABS[w.k].map(([id, ti, label]) =>
      `<button data-tab="${id}" class="${id === w.tab ? "on" : ""}">${icon(ti, "ic sm")}<span>${label}</span></button>`).join("")}</div>
    <div class="win-body" id="win-body"></div>`;
  box.hidden = false;
  if (winPos) { box.style.left = winPos.x + "px"; box.style.top = winPos.y + "px"; box.style.right = "auto"; }
  $("#win-close").onclick = closeWin;
  box.querySelectorAll("[data-tab]").forEach((b) => (b.onclick = () => { S.win.tab = b.dataset.tab; drawWin(); }));
  dragWin($("#win-head"), box);
  renderWinBody(true);
}

function dragWin(handle, box) {
  handle.onpointerdown = (e) => {
    if (e.target.closest("button")) return;
    const r = box.getBoundingClientRect(), sr = stage.getBoundingClientRect();
    const dx = e.clientX - r.left, dy = e.clientY - r.top;
    handle.setPointerCapture(e.pointerId);
    handle.onpointermove = (ev) => {
      const x = Math.max(0, Math.min(ev.clientX - dx - sr.left, sr.width - 120));
      const y = Math.max(0, Math.min(ev.clientY - dy - sr.top, sr.height - 40));
      winPos = { x, y };
      box.style.left = x + "px"; box.style.top = y + "px"; box.style.right = "auto";
    };
    handle.onpointerup = () => { handle.onpointermove = null; };
  };
}

/* data tabs refresh every poll; terminals only change when you type */
function refreshWin() {
  if (!S.win || ["cli", "desktop"].includes(S.win.tab)) return;
  renderWinBody(false);
}

async function renderWinBody(fresh) {
  const w = S.win, body = $("#win-body");
  if (!w || !body) return;
  const keep = body.scrollTop;
  let html = "";
  if (w.k === "fwd") {
    if (w.tab === "cli") return termView(body, w);
    const info = await fetchSwitch(w.id);
    if (S.win !== w) return;
    const n = model().byId[w.id];
    if (!n) return closeWin();
    html = !info ? `<div class="empty-big">${icon("i-alert")}<span>${esc(n.label)} is not connected to the controller.</span></div>`
      : w.tab === "overview" ? fwdOverview(n, info) : w.tab === "ports" ? fwdPorts(n, info)
        : w.tab === "flows" ? fwdFlows(n, info) : fwdOpenflow(n, info);
  } else if (w.k === "host") {
    const n = model().byId[w.id];
    if (!n) return closeWin();
    if (w.tab === "desktop") return termView(body, w);
    html = hostOverview(n);
  } else if (w.k === "link") {
    const l = model().links.find((x) => x.key === w.id);
    if (!l) return closeWin();
    html = linkOverview(l);
  } else {
    if (w.tab === "messages" || w.tab === "overview" || w.tab === "policy") {
      if (fresh || Date.now() - ctrlInfo.t > 1500) {
        const r = await api("/api/controller");
        if (r.ok) ctrlInfo = { t: Date.now(), data: r.data };
      }
      if (S.win !== w) return;
    }
    html = w.tab === "overview" ? ctrlOverview() : w.tab === "messages" ? ctrlMessages() : ctrlPolicy();
  }
  body.innerHTML = html;
  body.scrollTop = fresh ? 0 : keep;
  body.querySelectorAll("[data-act]").forEach((b) => (b.onclick = () => winAction(b.dataset)));
}

function winAction(d) {
  if (d.act === "link") toggleLink(d.a, d.b).then(() => renderWinBody(false));
  if (d.act === "policy") setPolicy(d.mode).then(() => renderWinBody(true));
  if (d.act === "open") openWin({ kind: d.kind, id: d.id, tab: d.tab });
  if (d.act === "flow") { S.selFlow = +d.flow; renderFlows(); render(); }
  if (d.act === "sim") { setSim(true); simJump(+d.seq); }
}

/* ------------------------------------------------------------------ helpers */
const field = (k, v, cls = "") => `<div class="f ${cls}"><span>${esc(k)}</span><b>${v}</b></div>`;
const light = (state) => `<i class="light-dot ${state}"></i>`;
const devLink = (id, tab) => {
  const n = model().byId[id];
  return n ? `<button class="linkbtn" data-act="open" data-kind="node" data-id="${esc(id)}" data-tab="${tab || ""}">${esc(id)}</button>` : esc(id ?? "–");
};
const mbps = (v) => (v == null ? "–" : v >= 10 ? v.toFixed(0) : v >= 1 ? v.toFixed(1) : v.toFixed(2));
function utilBar(v, cap) {
  const r = cap ? v / cap : 0;
  return `<span class="bar wide"><i style="width:${Math.min(100, 100 * r)}%;background:${loadColor(r)}"></i></span>`;
}

/* ------------------------------------------------------------------ router / switch */
function fwdOverview(n, info) {
  const up = info.ports.filter((p) => p.up).length;
  const rules = info.table.filter((r) => r.kind === "flow").length;
  return `<div class="fgrid">
      ${field("Device", esc(n.type === "router" ? "OpenFlow router" : "OpenFlow switch"))}
      ${field("Role", esc(n.role || "–"))}
      ${field("Datapath ID", `${info.dpid} <span class="small-muted">(${esc(info.dpid_hex)})</span>`)}
      ${field("OpenFlow", "version " + esc(info.openflow.version))}
      ${field("Controller", `${light(info.connected ? "up" : "down")}${esc(info.openflow.controller)} · ${info.connected ? "connected" : "not connected"}`)}
      ${field("Ports", `${up} up / ${info.ports.length}`)}
      ${field("Rules in flow table", `${rules} flow + ${info.table.length - rules} default`)}
      ${field("Flows passing through", info.flows_through)}
      ${field("Packet-ins sent", info.packet_ins)}
    </div>
    <div class="note">${icon("i-brain", "ic sm")}<span>This device runs <b>no routing protocol</b>. It forwards using its flow table only.
      When a packet matches no rule it asks the controller (<span class="mchip" style="--pdu:var(--m-in)">Packet-In</span>), and the controller
      answers by writing rules (<span class="mchip" style="--pdu:var(--m-mod)">Flow-Mod</span>) along the whole path.</span></div>`;
}

function fwdPorts(n, info) {
  if (!info.ports.length) return '<div class="empty-big">No ports reported yet.</div>';
  return `<table class="dt"><tr><th></th><th>Interface</th><th>Connected to</th><th>Type</th><th class="n">Speed</th><th class="n">TX Mbps</th><th>Load</th></tr>
    ${info.ports.map((p) => `<tr><td>${light(p.up ? (p.peer ? "up" : "wait") : "down")}</td>
      <td><b>eth${p.port}</b><div class="small-muted">${esc(p.name)}</div></td>
      <td>${p.peer ? devLink(p.peer) + (p.peer_port != null ? ` <span class="small-muted">eth${p.peer_port}</span>` : "") : '<span class="small-muted">nothing seen</span>'}</td>
      <td>${p.kind === "link" ? "to switch/router" : p.kind === "host" ? "to PC/server" : "–"}</td>
      <td class="n">${p.capacity_mbps ? mbps(p.capacity_mbps) + " Mb" : "–"}</td>
      <td class="n">${mbps(p.tx_mbps)}</td><td>${p.capacity_mbps ? utilBar(p.tx_mbps, p.capacity_mbps) : ""}</td></tr>`).join("")}</table>
    <div class="note small">${light("up")} up &nbsp; ${light("wait")} up, nothing discovered behind it yet &nbsp; ${light("down")} down</div>`;
}

function fwdFlows(n, info) {
  const flows = info.table.filter((r) => r.kind === "flow");
  const sys = info.table.filter((r) => r.kind !== "flow");
  const age = info.table_age_s != null ? `read ${fmt(info.table_age_s, 0)} s ago` : "not read yet";
  return `<div class="note small">${icon("i-table", "ic sm")}<span>OpenFlow table 0 of ${esc(n.id)}, ${age}. Highest priority wins; every flow rule was written by the controller.</span></div>
    <table class="dt"><tr><th class="n">Pri</th><th>Match</th><th>Action</th><th class="n">Packets</th><th class="n">Bytes</th><th class="n">Idle</th><th class="n">Flow</th></tr>
    ${flows.map((r) => `<tr><td class="n">${r.priority}</td>
        <td><i class="dot ${esc(r.cls)}"></i>${esc(r.service)} <b>${esc(r.src)}</b> → <b>${esc(r.dst)}</b></td>
        <td>out eth${r.out_port} → ${devLink(r.next_hop)}</td>
        <td class="n">${r.packets}</td><td class="n">${bytesTxt(r.bytes)}</td><td class="n">${r.idle_timeout}s</td>
        <td class="n"><button class="linkbtn" data-act="flow" data-flow="${r.flow}">#${r.flow}</button></td></tr>`).join("") ||
      '<tr><td colspan="7" class="empty">No flow rules yet: they appear when traffic starts</td></tr>'}
    ${sys.map((r) => `<tr class="sys"><td class="n">${r.priority}</td><td>${esc(r.rule)}</td><td>${esc(r.action)}</td>
        <td class="n">${r.packets}</td><td class="n">${bytesTxt(r.bytes)}</td><td class="n">–</td><td class="n">default</td></tr>`).join("")}</table>`;
}

function fwdOpenflow(n, info) {
  const c = info.openflow.messages, types = new Set([...Object.keys(c.in), ...Object.keys(c.out)]);
  const order = Object.keys(MSG).filter((t) => types.has(t));
  const recent = OF.buf.filter((m) => m.sw === n.id && !isChatter(m)).slice(-14).reverse();
  return `<div class="note small">${icon("i-brain", "ic sm")}<span>Everything ${esc(n.id)} and the controller said to each other over
      the OpenFlow channel (TCP ${esc(info.openflow.controller.split(":").pop())}).</span></div>
    <div class="hc-title">Messages exchanged</div>
    <table class="dt"><tr><th>Type</th><th class="n">↑ to controller</th><th class="n">↓ from controller</th></tr>
      ${order.map((t) => `<tr><td><span class="sq" style="background:${(MSG[t] || [0, "var(--m-stats)"])[1]}"></span>${esc(MSG[t][0])}</td>
        <td class="n">${c.in[t] || ""}</td><td class="n">${c.out[t] || ""}</td></tr>`).join("") || '<tr><td colspan="3" class="empty">Nothing yet</td></tr>'}</table>
    <div class="hc-title">Latest (click to step through it in Simulation)</div>
    <ul class="list oflist">${recent.map((m) => `<li class="click" data-act="sim" data-seq="${m.seq}">
        <span class="mchip" style="--pdu:${msgColor(m)}">${esc(msgName(m).replace(/ \(.*\)/, ""))}</span>
        <span class="grow">${m.dir === "in" ? "↑" : "↓"} ${esc(shortWhat(m))}</span><span class="meta">${esc(time(m.ts))}</span></li>`).join("") ||
      '<li class="empty">No messages since the page opened</li>'}</ul>`;
}

/* ------------------------------------------------------------------ PC / server */
function hostOverview(n) {
  const h = (S.topo?.hosts || []).find((x) => x.name === n.id);
  const att = doc().links.find((l) => l.a === n.id || l.b === n.id);
  const sw = att ? (att.a === n.id ? att.b : att.a) : null;
  const port = sw ? model().ports[sw + ">" + n.id] : null;
  const mine = S.flows.filter((f) => f.src === n.id || f.dst === n.id);
  return `<div class="fgrid">
      ${field("IPv4 address", esc(n.ip || "auto"))}
      ${field("Subnet mask", "255.255.255.0")}
      ${field("MAC address", esc(h?.mac || n.mac || "–"))}
      ${field("Interface", `eth0 → ${sw ? devLink(sw) : "–"}${port != null ? " eth" + port : ""}`)}
      ${field("Default gateway", '<span class="small-muted">none needed</span>')}
      ${field("Seen by controller", h ? `${light("up")}yes` : `${light("wait")}not yet`)}
    </div>
    <div class="note">${icon("i-brain", "ic sm")}<span>Every host is in one 10.0.0.0/24 network. When this ${n.type === "server" ? "server" : "PC"} ARPs for another host,
      the controller answers for it (proxy ARP), so ARP broadcasts never loop around the redundant links.</span></div>
    <div class="hc-title">Flows from / to ${esc(n.id)}</div>
    <table class="dt"><tr><th>Flow</th><th>Path</th><th class="n">Mbps</th></tr>
      ${mine.map((f) => `<tr><td><i class="dot ${f.cls}"></i>#${f.id} ${esc(f.src)} → ${esc(f.dst)} <span class="small-muted">${esc(f.proto === "icmp" ? "ping" : f.proto + "/" + f.dport)}</span></td>
        <td>${esc(f.path_names.join(" › "))}</td><td class="n">${fmt(f.rate_mbps, 2)}</td></tr>`).join("") ||
      '<tr><td colspan="3" class="empty">No traffic. Try the Desktop tab → ping</td></tr>'}</table>`;
}

/* ------------------------------------------------------------------ link */
function linkOverview(l) {
  const m = model();
  const pa = m.ports[l.a + ">" + l.b], pb = m.ports[l.b + ">" + l.a];
  const flows = S.flows.filter((f) => flowRoute(f).keys.has(l.key));
  const state = l.down ? "down" : l.discovered ? "up" : "wait";
  const end = (id, p) => `<div class="end">${devIcon(m.byId[id].type)}<div>${devLink(id)}<div class="small-muted">${p != null ? "eth" + p : ""}</div></div></div>`;
  let html = `<div class="ends">${end(l.a, pa)}<div class="wire ${state}">${light(state)}<span>${fmt(l.bw, 0)} Mbps · ${esc(l.delay)}</span>${light(state)}</div>${end(l.b, pb)}</div>
    <div class="fgrid">
      ${field("State", `${light(state)}${l.down ? "down" : l.discovered ? "up (seen by LLDP)" : "up, not discovered yet"}`)}
      ${field("Kind", l.host ? "host link" : "switch-to-switch link")}
      ${field("Flows using it", flows.length)}
    </div>
    <div class="hc-title">Traffic</div>
    <div class="dirbar"><span>${esc(l.a)} → ${esc(l.b)}</span>${utilBar(l.ab || 0, l.bw)}<span class="n">${fmt(l.ab, 1)} Mbps</span></div>
    <div class="dirbar"><span>${esc(l.b)} → ${esc(l.a)}</span>${utilBar(l.ba || 0, l.bw)}<span class="n">${fmt(l.ba, 1)} Mbps</span></div>`;
  if (flows.length) {
    html += `<div class="hc-title">Flows</div><ul class="list">${flows.map((f) => `<li class="click" data-act="flow" data-flow="${f.id}">
      <span class="cls ${f.cls}">${icon(f.cls === "bulk" ? "i-bulk" : "i-chat", "ic sm")}</span><span class="grow">#${f.id} ${esc(f.src)} → ${esc(f.dst)}</span>
      <span class="meta">${fmt(f.rate_mbps, 1)} Mbps</span></li>`).join("")}</ul>`;
  }
  html += S.lab.online ? `<div class="btns"><button class="btn ${l.down ? "" : "danger"}" data-act="link" data-a="${esc(l.a)}" data-b="${esc(l.b)}">
      ${icon(l.down ? "i-up" : "i-unlink", "ic sm")}${l.down ? "Restore link" : "Fail link"}</button></div>`
    : `<div class="note small">${icon("i-alert", "ic sm")}<span>Start the lab to fail/restore links: sudo python3 topology/lab.py</span></div>`;
  return html;
}

/* ------------------------------------------------------------------ controller */
function ctrlOverview() {
  const c = ctrlInfo.data || S.ctrl;
  if (!c) return `<div class="empty-big">${icon("i-alert")}<span>Controller unreachable. Start it with ./run_controller.sh</span></div>`;
  const devs = model().nodes.filter((n) => FWD.has(n.type));
  const up = new Set(c.connected);
  const mins = Math.floor(c.uptime_s / 60), secs = Math.round(c.uptime_s % 60);
  return `<div class="fgrid">
      ${field("Application", "campus_router.py (our routing app)")}
      ${field("Framework", esc(c.framework))}
      ${field("OpenFlow", "version " + esc(c.openflow) + " · listening " + esc(c.listen))}
      ${field("Up for", `${mins} min ${secs} s`)}
      ${field("Routing policy", esc(POLICY_NAME[c.policy] || c.policy))}
      ${field("Hosts known", c.hosts)}
      ${field("Active flows", c.flows)}
      ${field("Packet-ins handled", c.packet_ins)}
      ${field("Messages", `${c.msgs_in} received · ${c.msgs_out} sent`)}
    </div>
    <div class="hc-title">Connected devices (${devs.filter((n) => up.has(n.id)).length} / ${devs.length})</div>
    <div class="chips">${devs.map((n) => `<button class="chip ${up.has(n.id) ? "on" : "off"}" data-act="open" data-kind="node" data-id="${esc(n.id)}" data-tab="openflow">
      ${light(up.has(n.id) ? "up" : "down")}${esc(n.id)}</button>`).join("")}</div>
    <div class="note">${icon("i-brain", "ic sm")}<span>The controller does what routers normally do themselves: it <b>discovers the topology</b> (LLDP),
      <b>computes paths</b> (shortest or load-aware), <b>installs forwarding rules</b> (Flow-Mod) and <b>reroutes around failures</b> (Port-Status).</span></div>`;
}

const MSG_HELP = {
  PACKET_IN: "switch → controller: a packet with no matching rule",
  PACKET_OUT: "controller → switch: send this packet out of a port",
  FLOW_MOD: "controller → switch: add or delete a forwarding rule",
  FLOW_REMOVED: "switch → controller: a rule expired",
  PORT_STATUS: "switch → controller: a port went up or down",
  HELLO: "connection set-up",
  FEATURES_REPLY: "switch identifies itself (DPID, tables)",
  ECHO_REQUEST: "keepalive", ECHO_REPLY: "keepalive answer",
  PORT_STATS_REQUEST: "ask for port counters (link load)", PORT_STATS_REPLY: "port counters",
  FLOW_STATS_REQUEST: "ask for the flow table", FLOW_STATS_REPLY: "flow table + counters",
  LLDP: "discovery probe received (proves a link)", ERROR: "switch rejected a message",
};
function ctrlMessages() {
  const t = ctrlInfo.data?.by_type;
  if (!t) return '<div class="empty-big">No data yet.</div>';
  const types = Object.keys(MSG).filter((k) => t.in[k] || t.out[k]);
  return `<table class="dt"><tr><th>Message</th><th class="n">Received</th><th class="n">Sent</th><th>What it is</th></tr>
    ${types.map((k) => `<tr><td><span class="sq" style="background:${MSG[k][1]}"></span>${esc(MSG[k][0])}</td>
      <td class="n">${t.in[k] || ""}</td><td class="n">${t.out[k] || ""}</td><td class="small-muted">${esc(MSG_HELP[k] || "")}</td></tr>`).join("")}
    <tr class="sys"><td><b>Total</b></td><td class="n"><b>${t.total_in}</b></td><td class="n"><b>${t.total_out}</b></td><td></td></tr></table>`;
}

function ctrlPolicy() {
  const c = ctrlInfo.data;
  const cur = c?.policy || S.policy;
  const p = c?.policy_params || {};
  const card = (mode, ic, title, text) => `<div class="pol ${cur === mode ? "on" : ""}">
      <div class="pol-head">${icon(ic)}<b>${title}</b>${cur === mode ? '<span class="tag">active</span>'
        : `<button class="btn" data-act="policy" data-mode="${mode}">Use</button>`}</div><p>${text}</p></div>`;
  return card("baseline", "i-route", "Shortest path (baseline)",
    "Every flow takes the path with the fewest hops (ties: lowest switch IDs). Load is ignored, so busy flows can pile onto the same links.") +
    card("load_aware", "i-gauge", "Load-aware (per traffic class)",
      "<b>Interactive</b> traffic (ping, web, ssh …) takes the cheapest path: short, quiet, away from bulk transfers. " +
      "<b>Bulk</b> transfers (iperf3 5201-5299, ftp, rsync) take the <i>widest</i> path, the one with the most free bandwidth. " +
      "Long bulk flows are moved when a clearly better path frees up.") +
    `<div class="fgrid">
      ${field("Rule idle timeout", (c?.idle_timeout ?? "–") + " s")}
      ${field("Rebalancing", c?.rebalance ? "on (every 5 s)" : "off")}
      ${field("Candidate paths (k)", p.k ?? "–")}
      ${field("Load weight α", p.alpha ?? "–")}
    </div><div class="note small">${icon("i-alert", "ic sm")}<span>Switching policy clears all flow rules; flows are set up again by their next packet.</span></div>`;
}

/* ------------------------------------------------------------------ terminals */
function termView(body, w) {
  const key = w.k + ":" + w.id;
  const host = w.k === "host";
  if (!TERM[key]) {
    TERM[key] = { lines: [], hist: [], hi: 0 };
    if (host) {
      termPrint(key, `Command Prompt on ${w.id}. Type help for commands.`, "muted");
    } else {
      termPrint(key, `${w.id} OpenFlow ${model().byId[w.id].type}. Type help for commands.`, "muted");
      setTimeout(() => runCmd(key, w, "dump-flows"), 0);
    }
  }
  const prompt = host ? `${w.id}:~$` : `${w.id}#`;
  body.innerHTML = (host ? `<div class="desk">
      <div class="app on">${icon("i-term")}<span>Command Prompt</span></div>
      <div class="app" title="Run ipconfig">${icon("i-info")}<span>IP Configuration</span></div></div>` : "") +
    `<div class="term"><pre id="term-out"></pre><div class="term-in"><span>${esc(prompt)}</span>
      <input id="term-cmd" spellcheck="false" autocomplete="off" placeholder="${host ? "ping srv_web" : "dump-flows"}"></div></div>`;
  const out = $("#term-out");
  out.innerHTML = TERM[key].lines.join("\n");
  out.scrollTop = out.scrollHeight;
  const inp = $("#term-cmd");
  inp.focus();
  inp.onkeydown = (e) => {
    const t = TERM[key];
    if (e.key === "Enter") {
      const cmd = inp.value.trim();
      inp.value = "";
      termPrint(key, `${prompt} ${cmd}`, "cmd");
      if (cmd) { t.hist.push(cmd); t.hi = t.hist.length; runCmd(key, w, cmd); }
    } else if (e.key === "ArrowUp" && t.hi > 0) { inp.value = t.hist[--t.hi]; e.preventDefault(); }
    else if (e.key === "ArrowDown") { t.hi = Math.min(t.hist.length, t.hi + 1); inp.value = t.hist[t.hi] || ""; e.preventDefault(); }
  };
  const ipapp = body.querySelectorAll(".desk .app")[1];
  if (ipapp) ipapp.onclick = () => { termPrint(key, `${prompt} ipconfig`, "cmd"); runCmd(key, w, "ipconfig"); };
}

function termPrint(key, text, cls = "") {
  const t = TERM[key];
  for (const line of String(text).split("\n")) t.lines.push(cls ? `<span class="${cls}">${esc(line)}</span>` : esc(line));
  if (t.lines.length > 400) t.lines.splice(0, t.lines.length - 400);
  const out = $("#term-out");
  if (out && S.win && key === S.win.k + ":" + S.win.id) { out.innerHTML = t.lines.join("\n"); out.scrollTop = out.scrollHeight; }
}

async function runCmd(key, w, cmd) {
  const say = (s, c) => termPrint(key, s, c);
  const words = cmd.split(/\s+/);
  const c0 = words[0].toLowerCase();
  if (c0 === "clear" || c0 === "cls") { TERM[key].lines = []; return termPrint(key, ""); }
  if (w.k === "host") return hostCmd(w.id, words, say);
  return switchCmd(w.id, words, say);
}

/* ovs-ofctl-like commands on a router/switch */
async function switchCmd(id, words, say) {
  const c = words.filter((x) => !["ovs-ofctl", "-O", "OpenFlow13", "sh", "show", id].includes(x)).join(" ").toLowerCase() || "show";
  if (["help", "?"].includes(c)) {
    return say("dump-flows    the flow table (rules the controller installed)\n" +
      "dump-ports    ports, neighbours and load\nshow          OpenFlow features and controller connection\nclear         clear the screen", "muted");
  }
  delete S.swCache[id];
  const info = await fetchSwitch(id);
  if (!info) return say(`${id}: not connected to the controller`, "err");
  if (["dump-flows", "flows", "flow"].includes(c)) {
    say(`OFPST_FLOW reply (OF1.3): ${info.table.length} rules`, "muted");
    return say(info.table.map((r) => r.ofctl).join("\n") || " (empty)");
  }
  if (["dump-ports", "ports", "interfaces", "int"].includes(c)) {
    say("PORT  NAME          STATE  PEER              SPEED   TX Mbps", "muted");
    return say(info.ports.map((p) => `${String(p.port).padEnd(5)} ${p.name.padEnd(13)} ${(p.up ? "up" : "DOWN").padEnd(6)} ` +
      `${((p.peer || "-") + (p.peer_port != null ? " eth" + p.peer_port : "")).padEnd(17)} ${(p.capacity_mbps ? p.capacity_mbps + "M" : "-").padEnd(7)} ${mbps(p.tx_mbps)}`).join("\n"));
  }
  if (["show", "features", "controller", "openflow"].includes(c)) {
    return say(`OFPT_FEATURES_REPLY: dpid:${info.dpid_hex}\n n_tables:254  ports:${info.ports.length}\n` +
      `Controller "${info.openflow.controller}"\n is_connected: ${info.connected}\n role: equal\n protocol: OpenFlow ${info.openflow.version}\n` +
      ` packet-ins sent: ${info.packet_ins}`);
  }
  say(`% Unknown command "${words.join(" ")}". Type help.`, "err");
}

function findHost(x) {
  const m = model();
  return m.nodes.find((n) => isHost(n) && (n.id === x || n.ip === x || n.label.toLowerCase() === String(x).toLowerCase()));
}

async function hostCmd(id, words, say) {
  const n = model().byId[id];
  const c0 = words[0].toLowerCase();
  if (["help", "?"].includes(c0)) {
    return say("ping <host|ip> [-t seconds]   interactive traffic (ICMP echo)\n" +
      "iperf <host|ip> [seconds]     bulk transfer (iperf3, TCP 52xx)\nipconfig                      this host's address\nclear", "muted");
  }
  if (c0 === "ipconfig" || c0 === "ifconfig") {
    const h = (S.topo?.hosts || []).find((x) => x.name === id);
    return say(`eth0:\n   IPv4 Address . . . : ${n.ip}\n   Subnet Mask  . . . : 255.255.255.0\n   MAC Address  . . . : ${h?.mac || n.mac || "-"}\n` +
      "   Default Gateway  . : (none: one flat subnet; the SDN controller answers ARP)");
  }
  if (c0 !== "ping" && c0 !== "iperf" && c0 !== "iperf3") return say(`${words[0]}: command not found. Type help.`, "err");
  const dst = findHost(words[1]);
  if (!words[1]) return say(`usage: ${c0} <host|ip>`, "err");
  if (!dst) return say(`${c0}: unknown host ${words[1]}`, "err");
  if (dst.id === id) return say(`${c0}: that is this host`, "err");
  if (!S.lab.online) return say("Lab offline: start it with  sudo python3 topology/lab.py", "err");
  const ping = c0 === "ping";
  const ti = words.indexOf("-t");
  const secs = Math.max(1, Math.min(60, parseInt(ping ? (ti > 0 ? words[ti + 1] : 4) : words[2] || 10, 10) || (ping ? 4 : 10)));
  const r = await api("/api/lab/traffic", { src: id, dst: dst.id, kind: ping ? "ping" : "bulk", seconds: secs });
  if (!r.ok) return say(r.data.error || "could not start", "err");
  say(ping ? `PING ${dst.ip} (${dst.id}) for ${secs} s, 5 packets/s` : `Connecting to host ${dst.ip} (${dst.id}), iperf3 TCP for ${secs} s`, "muted");
  watchJob(r.data.id ?? r.data.job ?? null, ping, dst, secs, say);
  pollLab();
}

function watchJob(jid, ping, dst, secs, say) {
  let shown = 0, ticks = 0;
  const t = setInterval(async () => {
    ticks++;
    const r = await api("/api/lab/state");
    if (!r.ok) { clearInterval(t); return say("lab stopped", "err"); }
    const jobs = r.data.jobs || [];
    const j = jid != null ? jobs.find((x) => x.id === jid) : jobs.find((x) => x.dst === dst.id);
    if (!j) { if (ticks > 5) clearInterval(t); return; }
    const res = j.result || {};
    if (ping && res.replies > shown) {
      shown = res.replies;
      say(`64 bytes from ${dst.ip}: icmp_seq=${shown} ttl=64 time=${fmt(res.rtt_last ?? res.rtt_avg, 1)} ms`);
    } else if (!ping && j.running) {
      say(`[  5] ${fmt(j.elapsed, 0).padStart(2)}-${secs} s  transferring…`, "muted");
    }
    if (!j.running) {
      clearInterval(t);
      if (res.error) return say("error: " + res.error, "err");
      if (ping) {
        say(`--- ${dst.ip} ping statistics ---`, "muted");
        say(res.rtt_avg != null ? `${res.replies ?? "?"} received, ${fmt(res.loss_pct ?? 0, 0)}% packet loss, rtt avg ${fmt(res.rtt_avg, 2)} ms`
          : "no replies", res.rtt_avg != null ? "ok" : "err");
      } else {
        say(res.mbps != null ? `[SUM] 0.0-${secs}.0 sec  ${fmt(res.mbps, 1)} Mbits/sec  receiver${res.retransmits != null ? "  (" + res.retransmits + " retransmits)" : ""}`
          : "iperf3: no result", res.mbps != null ? "ok" : "err");
      }
    }
  }, 1000);
}
