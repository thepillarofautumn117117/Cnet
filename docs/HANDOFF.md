# Handoff: project context and status

Read this first when picking the project up again (human or Claude). It records what the
assignment asks, every decision taken and why, what has been verified, and what is still open.
The full conversation is in `docs/session-transcript.zip` (exported from Claude Code).
Last updated: 2026-11-22.

## 1. The assignment

From the course's project table (it's the user's brother's assignment):

| Field | Content |
|---|---|
| Title | **Software-Defined Campus Network with Dynamic Routing** |
| Build | A topology with alternative paths. Implement topology discovery, path calculation, forwarding-rule installation and link-failure recovery in a controller. |
| Deliverable | An emulated campus network with a controller view showing active paths and link status |
| Evaluate | Compare a **baseline** path policy with a **load-aware** policy. Fail a link during an active transfer and measure **recovery time, packet loss and throughput**. |
| Also | Route **interactive** and **bulk** traffic using different policies |
| Tools | Mininet; Open vSwitch; an instructor-approved OpenFlow controller framework |
| Rule | Students implement the routing policy. Following a controller tutorial without modifying its behaviour does not satisfy the project. |

## 2. Decisions (and why)

| Decision | Why |
|---|---|
| Controller framework: **os-ken 5.x** (OpenStack's maintained fork of Ryu, same app API) | The machine had Python 3.14; classic Ryu doesn't install there. os-ken 5 dropped `osken-manager` and the WSGI module, so `controller/run.py` is our own launcher and the REST server is stdlib `http.server`. **Check with the instructor that os-ken counts as "Ryu"**: the code is plain Ryu-style. |
| Mininet + OVS from **apt**, controller in a project **venv** | Simplest; Mininet runs with system python3 as root, the controller unprivileged. |
| **Web dashboard** served by the controller, no external JS/CSS libraries | Works offline in a lab; one page, `dashboard/{index.html,style.css,app.js,control.js,windows.js}`. |
| Light theme, icons over text, **Packet Tracer-like** layout (tools left, canvas centre, panels right) | User feedback on the first, dark text-heavy version. |
| **Router symbols** for OpenFlow devices, hover shows their forwarding table | User's request. Underneath, routers and switches are both Open vSwitch, because in SDN they only forward and the controller routes. Role (core/distribution/access/datacenter/edge) only sets the icon. |
| Topology **builder with Edit → Deploy** | PC/server changes apply live (shows host join/leave); router/switch/link changes rebuild Mininet (~10 s). |
| Separate root **lab agent** (`topology/lab.py`, 127.0.0.1:8081) behind the controller's `/api/lab/*` | Mininet needs root, the controller doesn't. The agent only executes actions derived from a validated topology document (`topo_doc.normalise`), never request text. |
| POSTs need header `X-Campus: 1`; Host must be ours or an IP literal | Blocks cross-site requests / DNS rebinding from driving the root-level lab. |

## 3. How it works (short)

* **Discovery**: LLDP (`--observe-links`) → `EventLinkAdd/Delete`; hosts learned from ARP/IP packet-ins
  on edge ports only; PortStatus for instant failure and host-leave detection.
* **Loop safety**: proxy ARP from the controller; unknown destinations flooded only to edge ports;
  duplicate ARP copies dropped (1 s window).
* **Flows**: per 5-tuple (ICMP keyed on src/dst/proto). Rules installed egress → ingress, priority 100,
  idle timeout 10 s, cookie = flow id, SEND_FLOW_REM on the ingress rule only. Flows are created
  **only at the source host's edge switch**; packet-ins elsewhere are forwarded (packet-out) without touching
  the flow (this fixed a packet-in storm seen on real Mininet).
* **Policies** (`controller/policies.py`):
  * classify: TCP/UDP ports 5201–5299, 20, 21, 873 = **bulk**; everything else (ICMP, SSH, DNS, HTTP…) = **interactive**.
  * `baseline`: fewest hops, ties → lowest DPID sequence.
  * `load_aware`, interactive: min Σ(1 + 0.5·delay_ms + 4·util + 10·[util>0.8] + 3·bulk_flows_on_link) over 8 shortest paths.
  * `load_aware`, bulk: widest path, expected share = min(cap/(bulk_flows+1), cap − non-bulk load).
    New bulk flows with no stats yet count as **0.5** flow (iperf3 opens a short control connection first).
    A flow being re-placed has its own measured rate booked so it isn't mistaken for foreign load.
* **Rebalance** (load_aware, every 5 s and on link-up): moves at most one long-lived bulk flow per pass
  if the new path is ≥1.3× + 1 Mbps wider; 10 s hold-down; won't return to the path it just left for 60 s.
* **Interactive protection**: when a bulk flow lands on an interactive flow's links (at placement and every
  second), the interactive flow moves if its cost drops by more than 1 (3 s hold-down).
* **Failure**: PortStatus → mark both directions down → recompute affected flows → install new path;
  old-path rules removed after a **2 s drain window** (make-before-break). Logged as `detect_to_install_ms`.
* **Monitoring**: port + flow stats every 1 s, EWMA rates; per-device flow tables kept for hover cards.
* **OpenFlow message log** (`controller/oflog.py`): every message sent/received (`_send`, `of_in`) plus
  controller decisions (`ROUTE`, `LINK_FOUND`…). Messages logged while one event is handled are committed
  together (`oflog.batch()`), later ones carry `cause` = the triggering message's seq; `decide(text)` attaches
  the controller's decision to the trigger. Stats/echo/LLDP go to a separate smaller buffer (`CHATTER`).
  Served at `/api/of`; drives the envelopes, the Simulation event list and the device windows.
* **Dashboard** (Packet Tracer style): controller node + OpenFlow channels on the canvas (`control.js`),
  Realtime/Simulation, device windows with tabs and a CLI / Command Prompt (`windows.js`).
* **Topology documents** (`topology/topo_doc.py`): JSON nodes/links; templates in `topology/topologies/`;
  the lab writes `topology/active.json` on every deploy; the controller reloads it within 1 s (`campus_spec.maybe_reload`).

File map: see "Project layout" in `README.md`.

## 4. Verified so far

* **Simulated data plane** (`tests/sim_campus.py`, 85 checks, no root): discovery, loop-free ARP, both
  policies, failover with drain window, rebalance + anti-flapping, partition, packet-in-storm regression,
  iperf3 control/data placement, interactive protection, forwarding-table API, host leaving, topology
  reload, REST guards, OpenFlow message log (handshake, ARP and new-flow message order, failure story).
* **Dashboard** in a real browser against `tests/demo_dashboard.py` (real controller + simulated network
  + stand-in lab): monitor view, hover cards, flow path highlight, fail link, ping/bulk tests, adding a PC
  and deploying it live, full rebuild to Ring and back to Campus, phone-width layout.
  Packet Tracer-style GUI (2026-11-29): controller on canvas, envelopes in Realtime, Simulation stepping
  (Packet-In → Path decision → Flow-Mod → Packet-Out), all device windows, CLI dump-flows, PC Command
  Prompt ping, link fail/restore from the link window, Build mode.
* **First real Mininet run** (before the bug fixes below; Ubuntu 26.04, os-ken 5.0, OVS 3.7.1):
  topology fully discovered, `pingall` 0% loss, baseline policy scenario: 40.4 Mbps aggregate and 122 ms
  average interactive RTT (p95 222 ms). A real link failure rerouted 6 flows in 25.7 ms.
  It also exposed the bugs that are now fixed: a packet-in storm after reroutes, rebalancer
  self-counting, iperf3 control channels skewing placement, and interactive traffic sharing bulk links.
* **Full experiment run on real Mininet with the fixed controller** (3 repeats × 2 policies, 24 runs,
  2026-11-22 15:29–15:41). Results are in `results/` (`summary.md`, plots, raw logs):

  | | Baseline | Load-aware |
  |---|---|---|
  | Aggregate bulk throughput (3 flows) | 40.2 Mbps | **57.0 Mbps** |
  | Interactive RTT during bulk, avg / p95 | 132 / 223 ms | **21 / 91 ms** |
  | Interactive RTT, same access switch as bulk | 164 ms | **10.4 ms** (idle: 10.8) |
  | Link failure: controller detect → new rules | 22–30 ms | 20–21 ms |
  | Link failure: UDP outage / loss | 56 ms / 0.28% | 36 ms / 0.18% |
  | Link failure: TCP disruption / retransmits | 300 ms / 236 | 333 ms / 23 |

  These ran before the topology builder and lab agent existed. The routing code has only changed
  slightly since (anti-flapping applies to rebalancer moves only, hosts leaving, IP-literal Host headers),
  so a re-run should give similar numbers.

## 5. Not verified yet (do these next)

1. **Re-run on real Mininet** with the fixed controller: `./run_controller.sh` and
   `sudo python3 topology/lab.py`, then try every dashboard action. `lab.py`'s live operations (deploy rebuild,
   live PC add/remove via `attach`/`detach`, ping/bulk via `popen`, link fail) have **never run on real
   Mininet**, only against the stand-in. The same goes for the OpenFlow message log and the Packet Tracer-style
   GUI: check the envelopes, Simulation list and switch CLI against `ovs-ofctl dump-flows` on real OVS.
2. Optionally **re-run the experiments** with the current code to confirm the numbers in section 4:
   `sudo python3 experiments/run_experiment.py` (lab stopped), then `python3 experiments/analyze.py`.
3. **WSL**: `setup/wsl_check.sh` and the `--userspace` fallback were written for the brother's Windows
   machine but are untested (no sudo where they were written).
4. Write the report from `results/summary.md` and the plots (`results/*.png`). Note in it that the
   "Recovery (throughput)" column is 0 for UDP because the outage (36–56 ms) is shorter than the
   0.1 s reporting interval; the UDP outage column is the precise measure.

## 6. Known limitations

* One IP subnet (10.0.0.0/24). "Routers" forward on IP 5-tuples but there is no inter-subnet routing or TTL handling.
* Each PC/server connects to exactly one device; names ≤ 8 chars (Mininet interface-name limit).
* Link capacities come from the topology file (TCLink limits), not measured.
* Experiments always use the campus template (they rewrite `active.json`).
* A rebuild flushes all flows; events are muted during it.
* The dashboard is designed for light mode only (per user preference).

## 7. Resume quickly

```bash
bash setup/install.sh                              # recreates .venv (not included in the archive)
.venv/bin/python tests/sim_campus.py               # should print ALL 85 CHECKS PASSED
PORT=8080 .venv/bin/python tests/demo_dashboard.py # dashboard without Mininet
```
Plain-language explanation of the whole project: `HOW_IT_WORKS.md`. Windows: `docs/WINDOWS_WSL.md`. Original implementation plan: `docs/original-plan.md`.

## 8. Working notes for whoever continues

* The user writes casually and tests things themselves in the browser. They valued being shown real
  screenshots and real test results, and asked for less text, more icons, and a light theme.
* Earlier dashboard versions (dark, text-heavy) were rejected; keep the current visual language.
* Always say plainly what was verified on real Mininet vs. in the simulator.
