# Software-Defined Campus Network with Dynamic Routing

An emulated three-tier campus network (Mininet + Open vSwitch, OpenFlow 1.3) driven by our own
SDN controller app written on **os-ken** (the maintained fork of Ryu, same app API). The
controller discovers the topology, computes paths with a **baseline** or **load-aware**
policy, routes **interactive** and **bulk** traffic differently, installs per-flow rules,
recovers from link failures, and serves a live **web dashboard** of link status and active paths.

> **New to SDN?** Read [HOW_IT_WORKS.md](HOW_IT_WORKS.md) first. It explains the whole project in plain
> words, with a glossary. To just run it, see [Quick start](#quick-start) below.

```
                 srv_web ── dc ── srv_bulk          data centre
                          /    \
                        c1 ──── c2                  core        100 Mbps
                     /  |  \  /  |  \
                   d1   d2   d3   d4                distribution 50 Mbps to core
                   | \  / \  / \  / |
                   a1   a2   a3   a4                access       20 Mbps uplinks
                  h1 h2 h3 h4 h5 h6 h7 h8           (Library, CS, Admin, Hostel)
```
Every tier is dual-homed, so each host has several alternative paths to the data centre.

## Quick start

### 1. Install (once per machine)

Ubuntu 22.04 or newer (Windows: see [docs/WINDOWS_WSL.md](docs/WINDOWS_WSL.md)). From the project folder:

```bash
./setup/install.sh
```
This installs `mininet openvswitch-switch iperf3` with apt (needs sudo) and creates `.venv` with
`os-ken`, `networkx` and `matplotlib`. Note: os-ken 5.x no longer ships `osken-manager`, so
`controller/run.py` is our launcher.

**Skip this step if it was already done.** To check, both commands below should succeed: the first prints
three paths, the second prints `ok`. Run `install.sh` again only on a new machine, or if `.venv` was deleted
or moved.

```bash
which mn ovs-vsctl iperf3
```
```bash
.venv/bin/python -c "import os_ken, networkx; print('ok')"
```

### 2. Run (two terminals, both in the project folder)

Terminal 1, the controller (runs as you):
```bash
./run_controller.sh
```
Terminal 2, the network (runs as root and asks for your password):
```bash
sudo python3 topology/lab.py
```
Then open **http://127.0.0.1:8080/**. Both dots at the top right (**Controller**, **Lab**) should be green,
and within a few seconds every device turns solid and every link gets green lights.

The controller runs as you; the lab (`topology/lab.py`) runs the Mininet network as root and carries out
what you do in the dashboard (deploy, fail a link, ping). It starts with the last deployed topology (the
campus the first time); `sudo python3 topology/lab.py --template ring` starts from another template.

### 3. Stop

`Ctrl+C` in terminal 2 (stops the Mininet network), then `Ctrl+C` in terminal 1 (stops the controller).

### If something goes wrong

| Problem | Fix |
|---|---|
| The lab fails to start, or complains about existing interfaces/switches (usually after a crash) | Clean up Mininet, then start the lab again: `sudo mn -c` |
| `Address already in use` (ports 8080, 8081 or 6653) | Something from an earlier run is still running: an old controller, an old lab, or the demo (`tests/demo_dashboard.py`). Find it with the command below, then stop it with `Ctrl+C` in its terminal |
| The page doesn't load | Terminal 1 (controller) isn't running |
| The **Lab** dot is red; Deploy, Ping and Cut link don't work | Terminal 2 (lab) isn't running |
| `ModuleNotFoundError: os_ken` | `.venv` is missing or broken: run `./setup/install.sh` again |
| You want to check what the dashboard shows against the real switch | Compare a switch's **CLI** tab (`dump-flows`) with the second command below |

Which program is using the dashboard, lab or OpenFlow port:
```bash
ss -ltnp | grep -E ':(8080|8081|6653)\b'
```
The rules really installed on a switch (here `a1`), straight from Open vSwitch:
```bash
sudo ovs-ofctl -O OpenFlow13 dump-flows a1
```

## Requirement → implementation

| Requirement | Where |
|---|---|
| Topology with alternative paths | `topology/topologies/campus.json` (the campus as a topology document), built by `topology/campus_topo.py`; any other topology can be designed in the dashboard |
| Topology discovery | `controller/campus_router.py` – LLDP `EventSwitchEnter/LinkAdd/LinkDelete` + host learning from ARP/IP → `controller/topo_graph.py` (networkx graph) |
| Path calculation | `controller/policies.py` – `baseline` (hop-count shortest path) and `load_aware` (k-shortest candidates scored per traffic class) |
| Forwarding-rule installation | `campus_router.py` `install_path()` – per-flow 5-tuple rules installed egress → ingress, make-before-break on reroute |
| Link-failure recovery | `campus_router.py` `on_port_status()` / `link_down()` – port-down detected instantly, affected flows recomputed and reinstalled |
| Load awareness | `controller/monitor.py` – port + flow stats every 1 s → link utilisation and per-flow rates; periodic bulk-flow rebalancing |
| Interactive vs bulk policies | `policies.classify()` + `PathPolicy.least_cost()` (interactive: low latency, avoid congested/bulk links) vs `PathPolicy.widest()` (bulk: max expected bottleneck bandwidth) |
| Controller view of paths & link status | `dashboard/` (Monitor mode) served by `controller/rest_api.py` at http://127.0.0.1:8080/ |
| Testbed: build topologies, fail links, generate traffic | `dashboard/` (Build mode + toolbar) → controller `/api/lab/*` → `topology/lab.py` |
| Experiments (policy comparison, failure recovery, traffic classes) | `experiments/run_experiment.py`, `experiments/analyze.py` |

### Routing policies in detail

* **baseline** – fewest hops; ties broken by lowest DPID sequence, so it is deterministic. Load is ignored,
  so all flows between two switches stack onto one path (classic static shortest-path routing).
* **load_aware** – considers the 8 shortest loop-free candidate paths:
  * **interactive** traffic (ICMP, SSH, DNS, HTTP/S, anything not bulk) minimises
    `Σ 1 + 0.5·delay_ms + 4·utilisation + 10·[utilisation > 80%] + 3·(active bulk flows on link)`,
    so it stays off links that bulk TCP is filling (and their queues).
  * **bulk** traffic (iperf3 ports 5201–5299, FTP, rsync) picks the **widest path**: the one that
    maximises the expected bottleneck share `min(capacity/(bulk_flows+1), capacity − other_load)`.
    Ties go to fewer hops, then fewer interactive flows.
  * **Interactive protection**: when a bulk flow lands on a link an interactive flow uses (checked when it is
    placed and every second once stats show which connections carry data), the interactive flow moves to a
    clearly cheaper path (3 s hold-down).
  * New bulk connections count as half a flow until stats arrive, because many are short-lived control
    channels (iperf3 opens one before every data connection).
  * **Rebalancing**: every 5 s (and when a failed link comes back), one long-lived bulk flow moves at most,
    and only if the new path is ≥ 30 % (+1 Mbps) wider. A per-flow hold-down prevents flapping.

### Failure recovery

Mininet's `link X Y down` makes both switches send an OpenFlow **PortStatus** message. The controller marks
the link down and finds every flow whose path used it. It recomputes each flow with the current policy,
installs the new path egress → ingress, and removes the rules on switches that are only on the old path after
a 2 s drain window, so packets still queued on the old path get through instead of bouncing to the controller.
Packets that reach a transit switch without a rule are forwarded but never create or rewrite a flow. Flows are
only created at the source host's own edge switch. Recovery does not wait for the LLDP timeout, which is only a fallback. Each failure is logged with
`detect_to_install_ms` (shown in the dashboard and at `/api/events`).

## Dashboard

The page is laid out like Cisco Packet Tracer, with one addition: the **SDN controller is on the canvas**.
It sits in a *control plane* band above the network, joined to every router and switch by a dotted
**OpenFlow channel**. Everything the controller and the devices say to each other is drawn as an
**envelope** on those channels.

**Monitor** shows the network as the controller sees it:

| On the canvas | Meaning |
|---|---|
| SDN Controller (purple, top) | the os-ken app; dotted lines = OpenFlow channels (TCP 6653), red when a device disconnects |
| Router / switch symbol, `c1 · DPID 1` | an OpenFlow device (both are Open vSwitch; the symbol is the device's role) |
| PC / server, faded | not seen by the controller yet (it learns hosts from their first packet) |
| lights at both ends of a link, `eth2` labels | green = up, amber = up but nothing discovered behind it, red = down; the interface at each end |
| grey line | link up, idle; thicker = more capacity |
| green / amber / red line with moving envelopes | traffic, envelopes move along the flow's path; colour = load (<50%, 50–80%, >80%) |
| red dashed line with ✕ | link down |
| purple line | the path of the selected flow, or the path the controller just computed |

Envelope colours: **Packet-In** (amber, device → controller: "no rule matches this packet, what do I
do?"), **Flow-Mod** (purple, controller → device: "install this rule"), **Packet-Out** (teal: "send this
packet out of port N"), **Port-Status** (red: "my port went down/up"), LLDP discovery, stats. **Key**
(bottom left) shows them all; the two buttons above **Realtime / Simulation** hide the control plane or
the port labels.

**Realtime** animates messages as they happen; the *Controller ⇄ devices* card lists the latest ones.
**Simulation** (bottom right, as in Packet Tracer) captures messages into an **event list** (Time, Last
device, At device, Type). Play, step forward or back, or click a row: the envelope moves on the canvas and
**PDU information** explains it in plain words, with its OpenFlow fields, the packet inside, and the
message that caused it (e.g. Packet-In → Path decision → Flow-Mods egress-first → Packet-Out). Chips filter
by protocol (ARP, ICMP, TCP, UDP, port events, set-up, stats, LLDP).

**Click a device** (Inspect tool) to open its window:

* router / switch: **Overview** (DPID, controller connection, rules), **Ports** (interface, neighbour,
  speed, load), **Flow table** (every rule with match, action, counters), **OpenFlow** (messages exchanged
  with the controller), **CLI** (`dump-flows`, `dump-ports`, `show`, in `ovs-ofctl` format);
* PC / server: **Config** and **Desktop → Command Prompt** (`ipconfig`, `ping srv_web`, `iperf srv_bulk 10`,
  real results from the lab);
* link: state at both ends, load in each direction, **Fail / Restore**;
* controller: status, message counters with explanations, **Routing policy** (switch Shortest / Load-aware).

Hovering still shows the quick cards (forwarding table, address, link load). Toolbar: **Cut link** · **Ping**
and **Bulk** (click source, then destination; results appear under *Tests*). The header switches the routing
policy.

**Build** is a small topology editor: place routers, switches, PCs and servers, connect them, set link
bandwidth and delay, and **Deploy**. The controller is added automatically. PC/server changes are applied live (you can watch the controller see a
host join or leave); router/switch or link changes rebuild the network (~10 s). Problems (an unconnected PC,
a duplicate address...) are listed before you can deploy. Templates: Campus, Ring, Empty.

A view can be linked directly: `#mode=build`, `#pin=node:c1`, `#flow=3`, `#win=node:c1:flows`,
`#win=controller`, `#sim=1`.

## Without the dashboard

`sudo python3 topology/campus_topo.py` runs the same network with the classic Mininet CLI
(`pingall`, `link a1 d1 down`, `h1 iperf3 -c 10.0.0.102 -t 30`). Rules on a device:
`sudo ovs-ofctl -O OpenFlow13 dump-flows a1`. After a crash: `sudo mn -c`.

Controller options: `--campus-policy baseline`, `--campus-rest-port 8080`, `--campus-rest-host 0.0.0.0`
(dashboard from another machine), `--campus-flow-idle-timeout 10`, `--campus-norebalance`, `--verbose`
(per-flow log lines). By default the terminal shows one line per event that matters: link down/up and
how fast flows were rerouted, flows moved by the policy, hosts leaving, policy changes, deploys.

## REST API

| Method | Path | |
|---|---|---|
| GET | `/api/topology` | discovered switches, links (state, load), hosts, current policy |
| GET | `/api/flows` | active flows: class, policy, path, rate, reroute count |
| GET | `/api/switch/<name>` | one device: ports (with names and neighbours), forwarding table (incl. `ovs-ofctl` text), counters, OpenFlow message counts |
| GET | `/api/of?since=<seq>&limit=<n>&chatter=0\|1` | OpenFlow message log: every message between the controller and the devices, with what it carried, what the controller decided, and `cause` (the message that triggered it) |
| GET | `/api/controller` | controller status, message totals per type, policy parameters |
| GET/POST | `/api/policy` | read / set `{"mode": "baseline"\|"load_aware", "flush": true}` |
| POST | `/api/flush` | delete all per-flow rules |
| GET | `/api/events?since=<unix ts>` | link, reroute, host, policy and deploy events |
| GET | `/api/design`, `/api/templates/<name>` | deployed topology document, templates |
| POST | `/api/design/check` | validate a topology document and say what deploying it does |
| GET/POST | `/api/lab/state`, `/api/lab/deploy`, `/api/lab/link`, `/api/lab/traffic`, `/api/lab/traffic/stop` | forwarded to the lab |

POST requests need the header `X-Campus: 1`, and the `Host` header must be the dashboard's own address.
Browsers can't add that header to cross-site requests, so a web page you visit can't drive the
controller or the root-level lab. The lab itself only listens on 127.0.0.1:8081 and only runs actions
derived from a validated topology document (`topology/topo_doc.py`), never raw request text.

## Experiments

Stop the lab first (`Ctrl+C`), since the experiments build their own campus network. With the controller running:
```bash
sudo python3 experiments/run_experiment.py                 # all scenarios, both policies, 3 repeats (~15 min)
sudo python3 experiments/run_experiment.py --scenario failure --repeats 5
python3 experiments/analyze.py                             # tables + plots into results/
```

| Scenario | What happens | Metrics |
|---|---|---|
| `policy` | h1, h2 (Library) and h3 (CS) start iperf3 bulk transfers 2 s apart; h4 pings srv_web every 50 ms | per-flow + aggregate throughput, interactive RTT avg/p95/loss, chosen paths |
| `failure` | h1 runs a TCP transfer (then a 10 Mbps UDP stream) plus a 10 ms ping; at t = 8 s the first link of the bulk flow's path goes down | **recovery time** (disruption length in receiver throughput, UDP lost packets ÷ packet rate, ping gap, controller detect→reinstall), **packet loss**, **throughput** before/after |
| `classes` | h1 bulk transfer while h2 (same access switch) pings srv_web; idle RTT measured first as reference | interactive RTT with vs without per-class routing, whether paths share links |

Outputs: `results/*.json` (one per run), raw iperf3/ping logs in `results/raw/`, and from `analyze.py`:
`summary.md`, `summary.csv`, `policy_throughput.png`, `policy_rtt_cdf.png`, `failure_timeline_{tcp,udp}.png`,
`failure_recovery.png` and `classes_rtt_cdf.png`.

## Testing without Mininet

```bash
.venv/bin/python tests/sim_campus.py       # 85 checks: discovery, ARP, policies, failover, rebalance, OpenFlow log, API
PORT=8080 .venv/bin/python tests/demo_dashboard.py   # full dashboard on a simulated network
```
`sim_campus.py` runs the real controller app against a simulated OpenFlow data plane. Fake switches apply
the FlowMods and PacketOuts it sends and raise PacketIns on table misses. `demo_dashboard.py` adds a stand-in
lab speaking the same API as `lab.py`, so Monitor and Build (deploys, link failures, tests, PCs joining and
leaving) can be tried without root. The demo uses the same ports as the real thing (8080 for the dashboard,
8081 for the lab), so stop the real controller and lab before starting it, and stop the demo before starting
them. `sim_campus.py` also needs port 8081 free, so stop the demo or the lab before running the tests.

## Project layout

```
setup/install.sh              dependencies
setup/wsl_check.sh            checks a (WSL) kernel can run the lab, suggests options
HOW_IT_WORKS.md               the project explained in plain words (start here)
docs/                         Windows/WSL guide, handoff notes with full project context
run_controller.sh             starts controller/run.py in the venv
controller/run.py             os-ken launcher (LLDP discovery on)
controller/campus_router.py   the controller app
controller/topo_graph.py      discovered topology + link state/load
controller/policies.py        classifier and path policies
controller/monitor.py         stats polling -> utilisation, flow rates
controller/rest_api.py        REST API + dashboard server
controller/oflog.py           OpenFlow message log behind /api/of
dashboard/                    index.html, style.css, app.js (canvas, panels), control.js (controller,
                              OpenFlow envelopes, Simulation), windows.js (device windows, CLI) — no libraries
topology/lab.py               the lab: runs Mininet, takes dashboard actions (root)
topology/topo_doc.py          topology document format, validation, deploy diff
topology/campus_spec.py       the deployed topology as lookup tables
topology/campus_topo.py       Mininet build helpers (+ `mn --custom ... --topo campus`, CLI mode)
topology/topologies/          templates: campus.json, ring.json, empty.json
topology/active.json          last deployed topology (written by the lab)
experiments/                  experiment runner + analysis
tests/                        simulated data-plane tests + dashboard demo
```
