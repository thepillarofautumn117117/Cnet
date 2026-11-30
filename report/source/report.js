// Builds report/Campus_SDN_Report.docx
const fs = require("fs");
const path = require("path");
const {
  Document, Packer, Paragraph, TextRun, ImageRun, Table, TableRow, TableCell, Header, Footer,
  AlignmentType, HeadingLevel, LevelFormat, BorderStyle, WidthType, ShadingType, PageNumber,
  PageBreak, TabStopType, VerticalAlign,
} = require("docx");

const ROOT = path.resolve(__dirname, "..", "..");
const FIG = path.join(ROOT, "report/figures");
const OUT = path.join(ROOT, "report/Campus_SDN_Report.docx");

const FONT = "Arial", MONO = "Courier New";
const INK = "1D2433", MUTED = "5B6475", ACCENT = "5A2BB8", HEAD = "1F3A5F";
const CONTENT_W = 9026; // A4 (11906) minus 2 x 1440 margins

// ---------- inline markup: **bold**, *italic*, `code` ----------
function runs(text, base = {}) {
  const out = [];
  for (const part of text.split(/(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/)) {
    if (!part) continue;
    if (part.startsWith("**")) out.push(new TextRun({ ...base, text: part.slice(2, -2), bold: true }));
    else if (part.startsWith("`")) out.push(new TextRun({ ...base, text: part.slice(1, -1), font: MONO, size: (base.size || 22) - 2 }));
    else if (part.startsWith("*")) out.push(new TextRun({ ...base, text: part.slice(1, -1), italics: true }));
    else out.push(new TextRun({ ...base, text: part }));
  }
  return out;
}
const P = (text, opts = {}) => new Paragraph({ children: runs(text, opts.run), spacing: { after: 120, line: 288 }, ...opts.para });
const H1 = (t) => new Paragraph({ heading: HeadingLevel.HEADING_1, children: [new TextRun(t)] });
const H2 = (t) => new Paragraph({ heading: HeadingLevel.HEADING_2, children: [new TextRun(t)] });
const H3 = (t) => new Paragraph({ heading: HeadingLevel.HEADING_3, children: [new TextRun(t)] });
const B = (t, level = 0) => new Paragraph({ numbering: { reference: "bullets", level }, children: runs(t), spacing: { after: 60, line: 276 } });
const N = (t, ref = "num1") => new Paragraph({ numbering: { reference: ref, level: 0 }, children: runs(t), spacing: { after: 60, line: 276 } });
const pageBreak = () => new Paragraph({ children: [new PageBreak()] });
const code = (lines) => lines.map((l, i) => new Paragraph({
  children: [new TextRun({ text: l, font: MONO, size: 19 })],
  shading: { type: ShadingType.CLEAR, fill: "F3F4F6", color: "auto" },
  spacing: { after: i === lines.length - 1 ? 160 : 0, line: 260 },
  indent: { left: 200, right: 200 },
}));

let figN = 0, tabN = 0;
function figure(file, caption, widthPx = 600, numbered = true) {
  const buf = fs.readFileSync(path.join(FIG, file));
  const type = file.endsWith(".png") ? "png" : "jpg";
  // read pixel size from the file header
  let w, h;
  if (type === "png") { w = buf.readUInt32BE(16); h = buf.readUInt32BE(20); }
  else {
    let i = 2;
    while (i < buf.length) {
      const marker = buf[i + 1], len = buf.readUInt16BE(i + 2);
      if (marker >= 0xc0 && marker <= 0xc3) { h = buf.readUInt16BE(i + 5); w = buf.readUInt16BE(i + 7); break; }
      i += 2 + len;
    }
  }
  if (numbered) figN += 1;
  const label = numbered ? [new TextRun({ text: `Figure ${figN}. `, bold: true, size: 19, color: MUTED })] : [];
  return [
    new Paragraph({ alignment: AlignmentType.CENTER, spacing: { before: 120, after: 60 }, keepNext: true,
      children: [new ImageRun({ type, data: buf, transformation: { width: widthPx, height: Math.round(widthPx * h / w) },
        altText: { title: numbered ? `Figure ${figN}` : "Cover image", description: caption, name: file } })] }),
    new Paragraph({ alignment: AlignmentType.CENTER, spacing: { after: 220 },
      children: [...label, ...runs(caption, { size: 19, color: MUTED })] }),
  ];
}

const border = { style: BorderStyle.SINGLE, size: 4, color: "CBD2DC" };
const borders = { top: border, bottom: border, left: border, right: border };
function table(caption, headers, rows, widths, opts = {}) {
  const total = widths.reduce((a, b) => a + b, 0);
  tabN += 1;
  const cell = (text, w, head, i) => new TableCell({
    borders, width: { size: w, type: WidthType.DXA }, verticalAlign: VerticalAlign.CENTER,
    shading: head ? { fill: "E8EEF6", type: ShadingType.CLEAR, color: "auto" }
                  : (opts.zebra !== false && i % 2 === 1 ? { fill: "F8F9FB", type: ShadingType.CLEAR, color: "auto" } : undefined),
    margins: { top: 60, bottom: 60, left: 100, right: 100 },
    children: [new Paragraph({ spacing: { after: 0, line: 252 },
      children: runs(String(text), { size: opts.size || 19, bold: head ? true : undefined, color: head ? HEAD : INK }) })],
  });
  return [
    new Paragraph({ keepNext: true, spacing: { before: 160, after: 80 },
      children: [new TextRun({ text: `Table ${tabN}. `, bold: true, size: 19, color: MUTED }), ...runs(caption, { size: 19, color: MUTED })] }),
    new Table({
      width: { size: total, type: WidthType.DXA }, columnWidths: widths,
      rows: [new TableRow({ tableHeader: true, children: headers.map((h, j) => cell(h, widths[j], true, 0)) }),
             ...rows.map((r, i) => new TableRow({ cantSplit: true, children: r.map((c, j) => cell(c, widths[j], false, i)) }))],
    }),
    new Paragraph({ spacing: { after: 120 }, children: [] }),
  ];
}

// ---------- cover ----------
const coverField = (k, v) => new TableRow({ children: [
  new TableCell({ borders: { top: { style: BorderStyle.NONE, size: 0, color: "FFFFFF" }, left: { style: BorderStyle.NONE, size: 0, color: "FFFFFF" },
      right: { style: BorderStyle.NONE, size: 0, color: "FFFFFF" }, bottom: { style: BorderStyle.SINGLE, size: 4, color: "E1E5EB" } },
    width: { size: 2600, type: WidthType.DXA }, margins: { top: 90, bottom: 90, left: 0, right: 100 },
    children: [new Paragraph({ children: [new TextRun({ text: k, color: MUTED, size: 22 })] })] }),
  new TableCell({ borders: { top: { style: BorderStyle.NONE, size: 0, color: "FFFFFF" }, left: { style: BorderStyle.NONE, size: 0, color: "FFFFFF" },
      right: { style: BorderStyle.NONE, size: 0, color: "FFFFFF" }, bottom: { style: BorderStyle.SINGLE, size: 4, color: "E1E5EB" } },
    width: { size: 5400, type: WidthType.DXA }, margins: { top: 90, bottom: 90, left: 100, right: 0 },
    children: [new Paragraph({ children: [new TextRun({ text: v, size: 22, color: INK, bold: true })] })] }),
] });

const cover = [
  new Paragraph({ spacing: { before: 1800, after: 120 }, children: [new TextRun({ text: "COMPUTER NETWORKS · COURSE PROJECT", color: ACCENT, bold: true, size: 22, characterSpacing: 40 })] }),
  new Paragraph({ spacing: { after: 240 }, children: [new TextRun({ text: "Software-Defined Campus Network with Dynamic Routing", font: FONT, size: 56, bold: true, color: INK })] }),
  new Paragraph({ spacing: { after: 600 }, border: { bottom: { style: BorderStyle.SINGLE, size: 12, color: ACCENT, space: 12 } },
    children: [new TextRun({ text: "An OpenFlow controller with topology discovery, load-aware and per-class path selection, and sub-30 ms link-failure recovery, evaluated on an emulated campus network", size: 26, color: MUTED })] }),
  ...figure("dashboard_monitor.jpg", "The controller view: the SDN controller (top) and the campus network it controls, with live traffic.", 560, false),
  new Table({ width: { size: 8000, type: WidthType.DXA }, columnWidths: [2600, 5400], rows: [
    coverField("Prepared by", "[Student name(s)]"),
    coverField("Roll number(s)", "[Roll number(s)]"),
    coverField("Instructor", "[Instructor name]"),
    coverField("Date", "November 2026"),
  ] }),
  pageBreak(),
];

// ---------- body ----------
const body = [
  H1("Abstract"),
  P("Traditional campus networks spread routing decisions over every router, which makes them slow to adapt to congestion and failures. Software-Defined Networking (SDN) moves these decisions into one programmable controller. This project builds an emulated three-tier campus network with redundant paths (Mininet and Open vSwitch, OpenFlow 1.3) and our own controller application on the os-ken framework (the maintained fork of Ryu). The controller discovers the topology, installs per-flow forwarding rules egress-first, routes **interactive** and **bulk** traffic with different policies, and reroutes flows when a link fails, using make-before-break."),
  P("We compare a hop-count **baseline** with our **load-aware** policy on real Mininet runs (24 runs, 3 repeats per scenario and policy). With three concurrent bulk transfers, load-aware routing raised aggregate throughput from **40.2 to 57.0 Mbps** (+42%). It cut average interactive round-trip time from **132 ms to 21 ms**. When a bulk transfer and an interactive flow start at the same access switch, per-class routing keeps the interactive RTT at **10.4 ms**, the same as an idle network (10.8 ms), against 164 ms under the baseline. When a link on the active path fails, the controller installs the new path **20–30 ms** after the switch reports the port down. A constant-rate UDP stream loses 0.2–0.3% of its packets (an outage of 36–56 ms). A web dashboard, styled after Cisco Packet Tracer, shows active paths, link status and every OpenFlow message exchanged between the controller and the switches."),

  H1("1. Introduction"),
  P("A campus network connects buildings (library, departments, administration, hostels) to a data centre. It is normally built in three tiers (access, distribution and core), with two uplinks from every device so that a single failure does not cut a building off. Those redundant links only help if the routing uses them well. Classic shortest-path routing sends all traffic between two points over the same path, so one uplink can be saturated while its twin is idle. Reacting to a failure also depends on routers agreeing on a new view of the network."),
  P("In SDN, switches only forward packets according to a flow table, and a logically centralised **controller** programs those tables using the OpenFlow protocol. Because the controller sees the whole topology and its load, it can choose paths per flow, treat different kinds of traffic differently, and recompute paths immediately when a link fails."),
  H2("1.1 Objectives"),
  P("The assignment asks for an emulated campus network and a controller that we program ourselves. Using a tutorial controller unchanged does not satisfy it. Our objectives were to:"),
  N("Build a campus topology with alternative paths in Mininet with Open vSwitch."),
  N("Implement in the controller: topology discovery, path calculation, forwarding-rule installation and link-failure recovery."),
  N("Provide a controller view that shows active paths and link status."),
  N("Compare a baseline path policy with a load-aware policy."),
  N("Fail a link during an active transfer and measure recovery time, packet loss and throughput."),
  N("Route interactive and bulk traffic using different policies."),
  P("All routing logic (discovery handling, path policies, flow installation, failover and rebalancing) is our own code. The framework only provides the OpenFlow message parsing and the event loop."),

  H1("2. Background"),
  H2("2.1 Software-Defined Networking and OpenFlow"),
  P("SDN separates the **control plane** (deciding where traffic goes) from the **data plane** (moving packets). The data plane consists of OpenFlow switches, each holding a flow table of prioritised rules of the form *match → actions*, for example *TCP from 10.0.0.1:40001 to 10.0.0.102:5201 → output port 2*. When no rule matches, a **table-miss** rule sends the packet to the controller. The controller talks to each switch over a TCP connection (port 6653) using these OpenFlow messages:"),
  ...table("OpenFlow 1.3 messages used by the controller.", ["Message", "Direction", "Purpose in this project"], [
    ["Hello / Features", "switch ↔ controller", "connection set-up; the switch reports its datapath ID (DPID)"],
    ["Packet-In", "switch → controller", "a packet matched no rule (or the table-miss rule); the controller must decide"],
    ["Flow-Mod", "controller → switch", "add or delete a flow rule (match, actions, priority, idle timeout, cookie)"],
    ["Packet-Out", "controller → switch", "send a specific packet out of a port (e.g. the held first packet, an ARP reply)"],
    ["Port-Status", "switch → controller", "a port went down or up: the fastest failure signal"],
    ["Flow-Removed", "switch → controller", "a rule expired after its idle timeout"],
    ["Port / Flow stats", "both", "byte and packet counters, polled every second to measure load"],
  ], [1900, 2100, 5026]),
  H2("2.2 Tools"),
  ...table("Software used.", ["Component", "Version", "Role"], [
    ["Ubuntu", "26.04.1 LTS", "host operating system"],
    ["Mininet", "2.3.0", "emulates hosts, switches and links (TCLink bandwidth and delay limits) in one machine"],
    ["Open vSwitch", "3.7.1", "OpenFlow 1.3 software switches"],
    ["os-ken", "5.0.0", "controller framework (OpenStack's maintained fork of Ryu, same application API)"],
    ["Python / networkx", "3.14 / 3.7", "controller language / graph algorithms (k-shortest simple paths)"],
    ["iperf3, ping", "3.20", "traffic generation and measurement in the experiments"],
  ], [2000, 1700, 5326]),
  P("os-ken was chosen because classic Ryu does not install on Python 3.14. Its application API is the same, so the controller is ordinary Ryu-style code."),

  H1("3. System design"),
  H2("3.1 Architecture"),
  P("The system has four parts (Figure 1). The **controller** is our os-ken application, running as an ordinary user. It speaks OpenFlow to the switches and serves a REST API and the dashboard on port 8080. The **lab agent** runs as root because Mininet needs root. It builds the emulated network and carries out dashboard actions (deploy a topology, fail a link, run ping or iperf3). It only listens on 127.0.0.1:8081 and only executes actions derived from a validated topology document. The **web dashboard** is the controller view. The **data plane** is the Mininet network itself."),
  ...figure("architecture.png", "System architecture. Arrows show the interfaces between the parts; the controller modules are our code."),
  H2("3.2 Campus topology"),
  P("The campus (Figure 2 and Table 3) has 11 OpenFlow switches, 8 PCs and 2 servers connected by 29 links. Every access and distribution switch is dual-homed, and the data-centre switch connects to both cores. Every PC therefore has several loop-free paths to each server, with the same hop count, so the choice between them depends entirely on the routing policy. Link bandwidths are limited with Mininet's TCLink so that congestion is real: a single bulk TCP transfer can fill a 20 Mbps access uplink. All hosts share the subnet 10.0.0.0/24."),
  ...table("Campus tiers and links.", ["Tier", "Devices", "Uplinks", "Capacity / delay"], [
    ["Data centre", "dc (DPID 31) with srv_web 10.0.0.101, srv_bulk 10.0.0.102", "dc–c1, dc–c2", "50 Mbps / 1 ms"],
    ["Core", "c1, c2 (DPID 1, 2)", "c1–c2", "100 Mbps / 1 ms"],
    ["Distribution", "d1–d4 (DPID 11–14)", "each to c1 and c2", "50 Mbps / 2 ms"],
    ["Access (buildings)", "a1 Library, a2 CS Dept, a3 Admin, a4 Hostel (DPID 21–24)", "a1: d1, d2 · a2: d2, d3 · a3: d3, d4 · a4: d4, d1", "20 Mbps / 2 ms"],
    ["Hosts", "h1–h8 (10.0.0.1–8), two per access switch", "one link each", "100 Mbps"],
  ], [1600, 3300, 2300, 1826]),
  ...figure("build_mode.jpg", "The campus topology in the dashboard's Build mode (the controller is added automatically). Any other topology can be drawn and deployed here."),

  H1("4. Controller implementation"),
  P("The controller (`controller/`, about 1,970 lines of Python) consists of the modules in Figure 1: `campus_router.py` (event handlers and flow management), `topo_graph.py` (the discovered topology as a networkx graph), `policies.py` (traffic classifier and path policies), `monitor.py` (statistics), `oflog.py` (the OpenFlow message log) and `rest_api.py`."),
  H2("4.1 Topology discovery"),
  B("**Switches.** On connection each switch sends Features with its DPID. The controller installs two default rules: a priority-0 **table-miss** rule (send to controller) and a priority-1 rule that drops IPv6 packets (the network is IPv4-only; hosts would otherwise send IPv6 neighbour-discovery chatter)."),
  B("**Links.** With LLDP discovery enabled, every switch periodically sends an LLDP frame out of each port. When a neighbour receives it and passes it up as a Packet-In, the controller learns that *switch A port x* connects to *switch B port y*. Links are stored in both directions with their capacity."),
  B("**Hosts.** A host is learned from its first ARP or IP packet, but only on **edge ports** (ports with no switch behind them), so a packet that has crossed several switches is never mistaken for a host on the wrong port. When a host's port goes down, the host is forgotten."),
  B("**Failures.** Port-Status messages are handled directly for instant detection. The LLDP timeout only serves as a fallback."),
  H2("4.2 Loop-safe ARP"),
  P("A topology with redundant links contains loops, so flooding a broadcast would circulate forever (a broadcast storm). The controller therefore never floods between switches. It answers ARP requests itself (**proxy ARP**) from the learned host table and sends the reply with a Packet-Out. If the target is not known yet, the request is sent only to edge ports. Duplicate copies of the same ARP within one second are dropped."),
  H2("4.3 Flow set-up"),
  P("A flow is identified by its 5-tuple (protocol, source and destination IP and ports; ICMP flows by addresses only). Figure 3 shows the sequence for the first packet of a new flow:"),
  N("The access switch has no rule for the packet and sends a **Packet-In**.", "num2"),
  N("The controller classifies the flow and computes its path with the active policy (§4.4).", "num2"),
  N("It installs one rule per switch with **Flow-Mod**, starting at the **egress** switch and ending at the ingress switch. When the packet is released, every downstream switch already has its rule, so it is never sent back to the controller mid-path.", "num2"),
  N("It returns the held packet to the ingress switch with **Packet-Out**.", "num2"),
  N("All later packets are forwarded entirely in the data plane.", "num2"),
  P("Rules have priority 100, an idle timeout of 10 s and the flow's ID as their **cookie**, so all rules of a flow can be found and deleted together. Only the ingress rule asks for a Flow-Removed message, which tells the controller that the flow has ended. Flows are only created at the source host's own edge switch: a Packet-In at a transit switch (e.g. a packet already in flight during a reroute) is forwarded without creating or changing a flow. This rule fixed a Packet-In storm we observed after reroutes on real Mininet."),
  ...figure("new_flow_sequence.png", "OpenFlow messages for a new flow (H1 pings the web server). Rules are installed egress-first."),
  H2("4.4 Path policies"),
  P("Both policies are our own code in `policies.py`. Traffic is first classified: TCP/UDP ports 5201–5299 (iperf3), 20–21 (FTP) and 873 (rsync) are **bulk**; everything else (ICMP, SSH, DNS, HTTP/S…) is **interactive**."),
  H3("Baseline: shortest path"),
  P("Fewest hops, with ties broken deterministically by the lowest sequence of DPIDs. Load is ignored, so all flows between the same pair of switches share one path. This mimics static shortest-path routing and serves as the reference."),
  H3("Load-aware: per-class path selection"),
  P("The controller enumerates the 8 shortest loop-free paths (Yen's algorithm via `networkx.shortest_simple_paths`) and scores them according to the flow's class:"),
  B("**Interactive** flows minimise latency and avoid queues. The path cost is the sum over its links of `1 + 0.5·delay_ms + 4·u + 10·[u > 0.8] + 3·b`, where *u* is the link's utilisation and *b* the number of bulk flows on it. Interactive traffic is therefore kept away from links that bulk TCP is filling, and from their queues."),
  B("**Bulk** flows take the **widest path**: the one with the largest expected share at its bottleneck, `min(capacity / (bulk flows + 1), capacity − non-bulk load)`. Ties go to fewer hops, then to fewer interactive flows."),
  P("Three mechanisms keep the placement good over time:"),
  B("**Rebalancing** (every 5 s and when a failed link comes back): at most one long-lived bulk flow is moved per pass, and only if the new path is at least 1.3× (+1 Mbps) wider. A 10 s hold-down applies, and a flow does not return to the path it just left for 60 s, which prevents flapping."),
  B("**Interactive protection**: when a bulk flow lands on links an interactive flow uses, the interactive flow moves if its cost drops by more than 1 (3 s hold-down)."),
  B("**New bulk flows count as half a flow** until statistics arrive, because many bulk connections are short-lived control channels (iperf3 opens one before every data connection). A flow being re-placed has its own measured rate booked, so it is not mistaken for foreign load."),
  ...table("Policy parameters.", ["Parameter", "Value"], [
    ["Candidate paths", "8 shortest loop-free paths"],
    ["Statistics interval", "1 s (port and flow stats, exponentially weighted moving average)"],
    ["Congestion threshold", "80% utilisation"],
    ["Flow idle timeout", "10 s"],
    ["Rebalance", "every 5 s, ≥ 1.3× + 1 Mbps wider, 10 s hold-down, 60 s no-return"],
    ["Interactive protection", "cost gain > 1, 3 s hold-down"],
    ["Old-path drain window after reroute", "2 s"],
  ], [3600, 5426]),
  P("The policy can be switched at run time from the dashboard or with `POST /api/policy`. Switching flushes the per-flow rules, so every flow is placed again by the new policy."),
  H2("4.5 Load monitoring"),
  P("Every second the controller sends Port-Stats and Flow-Stats requests to every switch. The difference in transmitted bytes over time gives each link's rate in each direction, smoothed with an EWMA and divided by capacity for utilisation. Flow statistics give each flow's own rate, which the bulk policy and the rebalancer use. The same replies keep a copy of every switch's flow table for the dashboard."),
  H2("4.6 Link-failure recovery"),
  P("When a link goes down, both switches send **Port-Status**. The controller:"),
  N("marks the link down in both directions;", "num3"),
  N("finds every active flow whose path uses it;", "num3"),
  N("recomputes each one with the current policy and installs the new path egress-first;", "num3"),
  N("deletes the rules on switches that are only on the old path after a **2 s drain window** (make-before-break), so packets already queued on the old path are delivered instead of being bounced to the controller.", "num3"),
  P("The time from Port-Status arrival to the last new rule being sent is logged per failure (`detect_to_install_ms`) and shown in the dashboard. When the link comes back, it becomes available again for new flows and for the rebalancer."),
  H2("4.7 OpenFlow message log and REST API"),
  P("Every message the controller sends or receives is recorded with a short summary: the switch, direction, type, the packet inside, and the decision taken. Messages produced while handling one event (e.g. a Packet-In and the path, Flow-Mods and Packet-Out it caused) are committed together, and later messages carry `cause`, the sequence number of the message that triggered them. The REST API exposes the topology, flows, per-switch tables, the policy, events and this log (`/api/of`). POST requests require a custom header and a matching Host header, so a web page cannot drive the controller or the root-level lab through the browser."),

  H1("5. The controller view"),
  P("The assignment asks for a controller view of active paths and link status. Ours is a single-page web dashboard with no external libraries, laid out like Cisco Packet Tracer, so it is familiar to networking students. Unlike Packet Tracer, it shows the SDN controller itself (Figure 4). The controller sits in a *control plane* band above the network, with a dotted OpenFlow channel to every switch. Lights at both ends of each link show its state (green: discovered by LLDP; amber: up, nothing discovered behind it; red: down), and port names show the interfaces. Line colour shows load (green under 50%, amber 50–80%, red above 80%). Every OpenFlow message is animated as an envelope on the control channels: Packet-In amber, Flow-Mod purple, Packet-Out teal, Port-Status red."),
  ...figure("dashboard_monitor.jpg", "Monitor mode in Realtime: the controller, OpenFlow channels, link lights and port names, active flows (right) and the live message list."),
  P("**Simulation mode** (Figure 5) captures messages into an event list with time, previous device, current device and type. The user can step through them while the envelope moves on the canvas. The *PDU information* panel explains each message in plain language, lists its OpenFlow fields and the packet inside, and links to the message that caused it. This makes the controller's work for a new flow (Packet-In → path decision → Flow-Mods egress-first → Packet-Out) directly visible."),
  ...figure("sim_flowmod.jpg", "Simulation mode stepping through a new flow: a Flow-Mod is on its way to switch a1, with its match, action, priority, idle timeout and cookie explained on the right."),
  P("Clicking a device opens a Packet Tracer-style window. A switch window has tabs for the overview, ports, flow table (every rule the controller installed, with counters; Figure 6), OpenFlow message counts, and a CLI that prints `dump-flows` in `ovs-ofctl` format. PCs have a Command Prompt where `ping` and `iperf` run real tests in Mininet (Figure 7). Links can be failed and restored from their window or with the *Cut link* tool. **Build** mode (Figure 2) is a topology editor whose designs are deployed by the lab agent."),
  ...figure("switch_flow_table_window.jpg", "Flow table of access switch a1: two per-flow rules written by the controller (priority 100, idle timeout 10 s) above the two default rules.", 440),
  ...figure("pc_command_prompt_window.jpg", "Command Prompt on PC h3: a ping to the web server runs in the network and prints its results.", 360),
  P("Figure 8 shows a link failure as it appears in the dashboard. The failed link a1–d1 is marked with ✕ and red lights, both switches report Port-Status, the controller highlights the new path of the affected bulk flows, and Flow-Mods travel to every switch on it. The Events card records *“a1-d1 down · 2 rerouted”* with the controller's reaction time."),
  ...figure("failure_reroute.jpg", "Link a1–d1 fails during a bulk transfer: Port-Status, path decision and Flow-Mods to the switches of the new path a1–d2–c1–dc."),

  H1("6. Evaluation"),
  H2("6.1 Method"),
  P("The experiments (`experiments/run_experiment.py`) build the campus with Mininet's Python API while the controller runs, set the policy through the REST API, generate traffic with iperf3 and ping, and save every run as JSON. `experiments/analyze.py` computes means and standard deviations and draws the plots. Each scenario ran **3 times per policy**: 24 runs on 22 November 2026, on Ubuntu 26.04 with the versions in Table 2."),
  ...table("Experiment scenarios.", ["Scenario", "What happens", "Metrics"], [
    ["Policy comparison", "h1, h2 (Library) and h3 (CS Dept) start iperf3 bulk transfers to srv_bulk 2 s apart; h4 pings srv_web every 50 ms", "per-flow and aggregate throughput; interactive RTT (avg, p95) and loss; chosen paths"],
    ["Link failure", "h1 runs a TCP transfer (then a 10 Mbps UDP stream) and a 10 ms ping; at t = 8 s the first link of the bulk flow's path is taken down", "recovery time, packet loss, throughput before/after, controller detect → reinstall time"],
    ["Traffic classes", "h1 runs a bulk transfer while h2 (same access switch) pings srv_web; idle RTT measured first as a reference", "interactive RTT with and without per-class routing; whether the paths share links"],
  ], [1700, 4300, 3026]),
  P("Recovery is measured in several ways. *UDP outage* = lost packets ÷ packet rate of the constant 10 Mbps stream (the most precise measure). *TCP recovery* = time from the failure until the receiver's throughput is back to 80% of its pre-failure mean, at 0.1 s resolution. *Controller time* = Port-Status arrival → last new rule sent, from the controller's log."),

  H2("6.2 Baseline vs load-aware"),
  ...table("Three concurrent bulk transfers plus interactive ping (mean ± standard deviation over 3 runs).", ["Metric", "Baseline", "Load-aware"], [
    ["h1 / h2 / h3 throughput (Mbps)", "14.9 / 6.4 / 18.9", "19.1 / 18.9 / 19.0"],
    ["**Aggregate throughput (Mbps)**", "40.2 ± 0.3", "**57.0 ± 0.4**"],
    ["**Interactive RTT avg (ms)**", "132.2 ± 18.4", "**20.8 ± 7.6**"],
    ["Interactive RTT p95 (ms)", "222.7 ± 8.3", "91.2 ± 35.5"],
    ["Interactive loss (%)", "0.20 ± 0.20", "0.06 ± 0.11"],
    ["Bulk paths (last run)", "h1, h2: a1–d1–c1–dc; h3: a2–d2–c1–dc", "h1: a1–d1–c1–dc; h2: a1–d2–c1–dc; h3: a2–d2–c2–dc"],
  ], [3000, 3013, 3013]),
  P("Under the baseline, h1 and h2 both use a1–d1, the lowest-DPID shortest path. They share one 20 Mbps uplink (14.9 + 6.4 Mbps) while the parallel uplink a1–d2 stays idle. The load-aware policy gives each transfer its own access uplink, so all three reach about 19 Mbps, close to the 20 Mbps link limit. Aggregate throughput rises by 42% (Figure 9). Interactive pings no longer queue behind bulk traffic, and their average RTT falls by a factor of six (Figure 10). The p95 of 91 ms shows that the interactive flow still met queues some of the time."),
  ...figure("policy_throughput.png", "Per-flow and aggregate bulk throughput with three concurrent transfers.", 520),
  ...figure("policy_rtt_cdf.png", "Distribution of interactive RTT (h4 → srv_web) during the bulk transfers.", 520),

  H2("6.3 Link failure during an active transfer"),
  ...table("Link failure on the bulk flow's path (mean ± standard deviation over 3 runs).", ["Metric", "Baseline", "Load-aware"], [
    ["Failed link", "a1–d1", "a1–d2"],
    ["**Controller: Port-Status → new rules (ms)**", "22.2 ± 10.2 (TCP) · 30.3 ± 4.1 (UDP)", "21.0 ± 5.6 (TCP) · 20.3 ± 10.5 (UDP)"],
    ["**UDP outage (ms)**", "56 ± 7", "36 ± 15"],
    ["**UDP packet loss (%)**", "0.28 ± 0.03", "0.18 ± 0.08"],
    ["UDP throughput before / after (Mbps)", "10.0 / 10.0", "10.0 / 10.0"],
    ["TCP throughput before / after (Mbps)", "21.1 / 18.9", "21.0 / 18.4"],
    ["TCP recovery to 80% throughput (ms)", "300 ± 265", "333 ± 58"],
    ["TCP retransmissions", "236 ± 23", "23 ± 3"],
    ["Ping gap if the ping used the failed link (ms)", "127 ± 12", "40"],
  ], [3600, 2713, 2713]),
  P("Because failures are detected through Port-Status rather than LLDP time-outs, the controller installs the new path within **20–30 ms** under both policies (Figure 11). For a constant UDP stream, the whole interruption, including detection inside the switch, is **36–56 ms**, or 0.2–0.3% of the packets. The 0.1 s throughput samples show no drop at all, and throughput after recovery equals throughput before. TCP takes longer to return to full rate (about 300 ms, with high variance) because its own loss recovery and congestion control dominate after the brief outage, not the controller. In every run the transfer continued on the new path without being restarted."),
  ...figure("failure_recovery.png", "Recovery after a link failure: UDP outage, TCP recovery time and controller reaction time.", 520),

  H2("6.4 Interactive vs bulk traffic"),
  ...table("A bulk transfer and an interactive flow from the same access switch (mean over 3 runs).", ["Metric", "Baseline", "Load-aware"], [
    ["Bulk throughput (Mbps)", "19.1", "19.1"],
    ["**Interactive RTT avg (ms)**", "163.7 ± 0.5", "**10.4 ± 0.1**"],
    ["Interactive RTT p95 / max (ms)", "225.3 / 241.3", "10.6 / 24.9"],
    ["Idle-network RTT (reference, ms)", "10.8", "10.8"],
    ["Paths share links", "3 of 3 runs", "0 of 3 runs"],
    ["Bulk path / ping path", "a1–d1–c1–dc / a1–d1–c1–dc", "a1–d2–c1–dc / a1–d1–c2–dc"],
  ], [3200, 2913, 2913]),
  P("When h1 and h2 sit on the same access switch, the baseline sends the bulk transfer and the pings over the same uplink, and every ping waits behind a full queue (164 ms on average). Per-class routing sends the bulk flow over the widest path and the pings over a path with no bulk traffic. The interactive RTT then equals the idle-network value (Figure 12), with **no loss of bulk throughput**."),
  ...figure("classes_rtt_cdf.png", "Interactive RTT while h1 runs a bulk transfer, compared with an idle network.", 520),

  H1("7. Testing and verification"),
  B("**Simulated data plane** (`tests/sim_campus.py`, 85 checks, no root needed): the real controller application runs against fake OpenFlow switches that apply its Flow-Mods and Packet-Outs and raise Packet-Ins on table misses. The checks cover discovery, loop-free ARP, both policies, failover with the drain window, rebalancing and anti-flapping, network partition, a Packet-In-storm regression, iperf3 control/data placement, interactive protection, host leave, topology reload, REST request guards, and the OpenFlow message log (e.g. that a new flow is logged as Packet-In → path decision → Flow-Mods egress-first → Packet-Out)."),
  B("**Real Mininet runs** confirmed full discovery and 0% loss in `pingall`, and produced the measurements in §6."),
  B("**Dashboard**: every view was exercised in a browser against a demo that combines the real controller with the simulated network."),
  P("Running on real Mininet exposed four problems that the first version did not handle, and that are now fixed and covered by tests:"),
  B("a Packet-In storm after reroutes, fixed by creating flows only at the source edge switch;"),
  B("the rebalancer counting a flow's own traffic as foreign load;"),
  B("iperf3's short control connections skewing bulk placement, fixed by giving new bulk flows half weight;"),
  B("interactive flows sharing bulk links, fixed by interactive protection."),

  H1("8. Limitations and future work"),
  B("The network is one IP subnet. The router symbols mark device roles, but there is no inter-subnet routing or TTL handling."),
  B("Link capacities come from the topology file (TCLink limits) rather than being measured."),
  B("The controller is a single instance. A production deployment would need controller redundancy, and would install backup paths in advance (OpenFlow fast-failover groups) so that the data plane can recover without the controller."),
  B("The experiments used the campus topology and ran before the latest dashboard work. The routing code has changed only slightly since, so a re-run should give similar results."),
  B("Future work: fast-failover groups, flow-size-based classification instead of port numbers, and testing on larger topologies."),

  H1("9. Conclusion"),
  P("We built an emulated campus network with redundant paths and our own SDN controller. The controller discovers the topology, places every flow with a per-class load-aware policy, installs rules egress-first, and recovers from link failures with make-before-break. Compared with shortest-path routing, it delivered 42% more aggregate bulk throughput and cut interactive latency during bulk transfers by a factor of six. It also kept interactive traffic as fast as on an idle network while a bulk transfer ran from the same building. Link failures were repaired in 20–30 ms of controller time, costing a constant-rate stream only 0.2–0.3% of its packets. The Packet Tracer-style controller view shows the paths and link states and also every message between the controller and the switches, which makes the behaviour of SDN easy to follow."),

  pageBreak(),
  H1("Appendix A. Running the project"),
  P("Install once per machine (Mininet, Open vSwitch, iperf3 and a Python virtual environment with os-ken):"),
  ...code(["./setup/install.sh"]),
  P("Run in two terminals, then open http://127.0.0.1:8080/:"),
  ...code(["./run_controller.sh                 # terminal 1: the controller", "sudo python3 topology/lab.py        # terminal 2: the Mininet network"]),
  P("Experiments (stop the lab first, keep the controller running) and tests without Mininet:"),
  ...code(["sudo python3 experiments/run_experiment.py", "python3 experiments/analyze.py", ".venv/bin/python tests/sim_campus.py"]),
  P("`README.md` has the full instructions and a troubleshooting table, and `HOW_IT_WORKS.md` explains the project in plain language."),

  H1("Appendix B. Project layout"),
  ...table("Main files.", ["Path", "Contents"], [
    ["controller/campus_router.py", "the controller application: event handlers, discovery, ARP, flow set-up, failover, rebalancing"],
    ["controller/policies.py", "traffic classifier, baseline and load-aware path policies"],
    ["controller/topo_graph.py", "discovered topology, link state and load (networkx)"],
    ["controller/monitor.py", "statistics polling, link utilisation and flow rates"],
    ["controller/oflog.py", "OpenFlow message log"],
    ["controller/rest_api.py", "REST API and dashboard server"],
    ["dashboard/", "the controller view (HTML, CSS and JavaScript, no external libraries)"],
    ["topology/lab.py, topo_doc.py", "lab agent (runs Mininet) and topology document validation"],
    ["topology/topologies/campus.json", "the campus topology"],
    ["experiments/", "experiment runner and analysis; results in results/"],
    ["tests/", "simulated data-plane tests and dashboard demo"],
  ], [3300, 5726]),
];

// ---------- document ----------
const doc = new Document({
  creator: "Campus SDN project",
  title: "Software-Defined Campus Network with Dynamic Routing",
  description: "Course project report",
  styles: {
    default: { document: { run: { font: FONT, size: 22, color: INK } } },
    paragraphStyles: [
      { id: "Heading1", name: "Heading 1", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 32, bold: true, color: HEAD },
        paragraph: { spacing: { before: 360, after: 160 }, keepNext: true, keepLines: true, outlineLevel: 0 } },
      { id: "Heading2", name: "Heading 2", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 26, bold: true, color: ACCENT },
        paragraph: { spacing: { before: 280, after: 120 }, keepNext: true, keepLines: true, outlineLevel: 1 } },
      { id: "Heading3", name: "Heading 3", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 23, bold: true, color: HEAD },
        paragraph: { spacing: { before: 200, after: 80 }, keepNext: true, keepLines: true, outlineLevel: 2 } },
    ],
  },
  numbering: {
    config: [
      { reference: "bullets", levels: [{ level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT,
          style: { paragraph: { indent: { left: 540, hanging: 270 } } } },
        { level: 1, format: LevelFormat.BULLET, text: "–", alignment: AlignmentType.LEFT,
          style: { paragraph: { indent: { left: 1000, hanging: 270 } } } }] },
      ...["num1", "num2", "num3"].map((reference) => ({ reference, levels: [{ level: 0, format: LevelFormat.DECIMAL, text: "%1.",
          alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 540, hanging: 320 } } } }] })),
    ],
  },
  sections: [{
    properties: {
      page: { size: { width: 11906, height: 16838 }, margin: { top: 1440, right: 1440, bottom: 1440, left: 1440 } },
      titlePage: true,
    },
    headers: {
      default: new Header({ children: [new Paragraph({ alignment: AlignmentType.RIGHT,
        children: [new TextRun({ text: "Software-Defined Campus Network with Dynamic Routing", size: 17, color: "8A94A6" })] })] }),
      first: new Header({ children: [new Paragraph({ children: [] })] }),
    },
    footers: {
      default: new Footer({ children: [new Paragraph({ alignment: AlignmentType.CENTER,
        children: [new TextRun({ children: [PageNumber.CURRENT], size: 18, color: "8A94A6" })] })] }),
      first: new Footer({ children: [new Paragraph({ children: [] })] }),
    },
    children: [...cover, ...body],
  }],
});

Packer.toBuffer(doc).then((buf) => { fs.writeFileSync(OUT, buf); console.log("wrote", OUT, buf.length, "bytes"); });
