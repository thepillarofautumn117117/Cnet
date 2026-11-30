# Plan: Software-Defined Campus Network with Dynamic Routing

## Context
Course project (from the assignment table): build an emulated campus network with redundant paths, write our **own** SDN controller app that does topology discovery, path calculation, forwarding-rule installation and link-failure recovery, and show active paths + link status in a controller view. Then (1) compare a **baseline** path policy with a **load-aware** policy, (2) fail a link during an active transfer and measure recovery time, packet loss and throughput, and (3) route **interactive** and **bulk** traffic with different policies. Copying a tutorial controller unchanged does not pass, so the routing logic must be ours.

Decisions made with the user:
- Controller: **os-ken** (maintained fork of Ryu, same app API) — the machine has Python 3.14 where classic Ryu won't install.
- Mininet + Open vSwitch installed **natively via apt** (Ubuntu 26.04). Project folder `/home/izdeliye/AbdurRahmanCNET` is currently empty; nothing SDN-related is installed.
- Controller view: **web dashboard** served by the controller (REST + HTML/JS).

## Project layout (all new files)
```
AbdurRahmanCNET/
  README.md                  setup, run, demo + experiment steps
  setup/install.sh           apt: mininet openvswitch-switch iperf3 python3-matplotlib
                             uv venv (Python 3.12 fallback if os-ken/eventlet breaks on 3.14)
                             pip: os-ken networkx
  topology/campus_topo.py    Mininet campus topology (also usable via `mn --custom`)
  controller/
    campus_router.py         main os-ken app (wires everything, PacketIn, flow install)
    topo_graph.py            networkx graph: switches, links, ports, hosts, link state
    monitor.py               port-stats polling → per-link utilization (Mbps, %)
    policies.py              baseline + load-aware path selection, traffic classifier
    rest_api.py              WSGI REST endpoints + serves dashboard
  dashboard/index.html       live topology view (vis-network from cdnjs, polls REST)
  experiments/
    run_experiment.py        automated scenarios (sudo), writes results/*.json
    analyze.py               tables + matplotlib plots into results/
  results/                   generated data/plots for the report
```

## 1. Campus topology (`topology/campus_topo.py`)
Three-tier campus with alternative paths, OpenFlow 1.3, `RemoteController(127.0.0.1:6653)`, `TCLink` with bandwidth limits so congestion actually happens:
- **Core:** `c1`, `c2` (linked, 100 Mbps)
- **Distribution:** `d1..d4`, each dual-homed to `c1` and `c2` (50 Mbps)
- **Access/buildings:** `a1..a4` (e.g. Library, CS Dept, Admin, Hostel), each dual-homed to two distribution switches (20 Mbps); 2 hosts each
- **Data centre:** `dc` switch dual-homed to both cores; servers `srv_web`, `srv_bulk`
- Small per-link delays (1–5 ms) so path choice is visible in RTT.
- Fixed DPIDs/MACs/IPs (10.0.0.x/24) for reproducible results.

## 2. Controller app (os-ken)
**Topology discovery** (`topo_graph.py`, run with `--observe-links`): `EventSwitchEnter/Leave`, `EventLinkAdd/Delete` (LLDP) build a networkx `DiGraph` with port numbers and capacity on each edge. Hosts learned from ARP/IP PacketIn on ports that are not inter-switch links. **`EventOFPPortStatus`** (port down/up) is handled directly for fast failure detection, rather than waiting for the LLDP timeout.

**Loop safety:** the topology has loops, so no blind flooding. The controller answers ARP itself (proxy ARP from the learned host table). Unknown-destination broadcasts go out only on edge (host-facing) ports. LLDP and IPv6 multicast are dropped/punted by table-miss rules.

**Traffic classifier** (`policies.py`): **interactive** = ICMP, TCP/UDP 22/53/80/443 and a demo port 5001; **bulk** = iperf3 5201 and a configurable bulk port range. Unmatched traffic counts as interactive.

**Path policies** (`policies.py`, our own code — the core of the grade):
- `baseline`: hop-count shortest path (Dijkstra, deterministic tie-break by DPID), ignores load.
- `load_aware`: compute k-shortest simple paths (`nx.shortest_simple_paths`, k≈4). Cost = hops + α·Σ(util/capacity), with a penalty for any link above 80% utilization. Pick the lowest-cost path.
- **Per-class policy** (in `load_aware` mode): interactive picks the lowest-latency/least-congested path; bulk picks the widest path (max bottleneck residual bandwidth) and is steered away from links carrying interactive flows.
- Mode can be switched at runtime via REST (`POST /api/policy`) so the experiments can run both without restarting.

**Load monitoring** (`monitor.py`): `OFPPortStatsRequest` to every switch each 1 s. Utilization = Δtx_bytes·8/Δt, smoothed with an EWMA, stored on graph edges.

**Flow installation** (`campus_router.py`): on the first packet of a flow (match: eth_type, ipv4 src/dst, ip_proto, L4 ports), compute the path and install rules **from the egress switch back to the ingress switch**, so packets never hit a missing rule. Then send the buffered packet out. Each flow gets a unique cookie and an idle_timeout (~10 s). The controller keeps a table `flow_id → {match, class, path, bytes}`. An optional periodic rebalance moves long-lived bulk flows when a much better path appears (with a hysteresis threshold).

**Failure recovery:** on port-down or link-delete: mark the edge down, find all active flows whose path uses it, recompute each with the current policy, install the new path egress-first, then delete the old rules by cookie (make-before-break). Log timestamps for detection → reinstall completion; these feed the recovery-time measurement. On link-up, the edge is restored and becomes available again for new flows and rebalancing.

**REST API** (`rest_api.py`, os-ken `WSGIApplication`): `GET /api/topology` (switches, hosts, links with up/down + utilization), `GET /api/flows` (active flows with class, policy and hop list), `GET/POST /api/policy`, `GET /api/events` (recent failure/reroute log), and `/` serves the dashboard.

## 3. Dashboard (`dashboard/index.html`)
Single page, vis-network from cdnjs, polls every 1 s: switches in tiers (core/dist/access/DC). Links are coloured by utilization (green→red) and drawn dashed grey when down. A flow table lists the active flows; clicking a flow highlights its path. It shows a policy toggle (baseline / load-aware) and an event log of failures and reroutes. This covers the "controller view showing active paths and link status" deliverable.

## 4. Experiments (`experiments/run_experiment.py`, run with sudo, controller already running)
Builds the topology with Mininet's Python API, sets the policy via REST, runs scenarios and saves JSON. Each scenario runs for both policies and is repeated ×5.
1. **Baseline vs load-aware:** 2–3 simultaneous iperf3 bulk flows from different buildings to `srv_bulk` plus interactive ping/HTTP from other hosts. Metrics: aggregate and per-flow throughput, interactive RTT (avg/p95) and loss. Expected result: under baseline, flows collide on the same shortest path; under load-aware they spread out.
2. **Link failure during transfer:** iperf3 bulk (`-i 0.1 --json`) plus `ping -i 0.01` on the same path. At t=10 s, take down a link on the active path (`net.configLinkStatus`). Metrics: **recovery time** (length of the zero-throughput gap, cross-checked against the ping-loss gap × 10 ms and the controller event log), **packet loss**, and **throughput** before/during/after.
3. **Interactive vs bulk:** a bulk transfer saturating a path while interactive traffic runs. Compare interactive RTT when both classes share a path (baseline) against per-class routing (load-aware).

`analyze.py` produces CSV summary tables and plots (throughput-over-time with the failure marked, RTT CDFs, bar charts of baseline vs load-aware) into `results/`.

## Implementation order
1. `install.sh` and environment check (mininet, OVS, os-ken imports; fall back to a py3.12 uv venv if needed)
2. Topology, then a minimal controller doing discovery + proxy ARP + baseline shortest path → `pingall` works
3. Monitor + load-aware + classifier
4. Failure recovery
5. REST + dashboard
6. Experiment and analysis scripts → run them → results
7. README with run instructions and how each requirement maps to code

## Verification
- `sudo mn -c`, then start the controller: `osken-manager --observe-links controller/campus_router.py`. Run `sudo python3 topology/campus_topo.py` and check that `pingall` gives 0% loss with no broadcast storm (CPU stays low).
- `sudo ovs-ofctl -O OpenFlow13 dump-flows <sw>` shows per-flow rules with cookies along the expected path.
- Dashboard at `http://127.0.0.1:8080/` shows all switches and links. Running iperf turns links coloured; `link a1 d1 down` in the Mininet CLI turns the link grey and the flow's path redraws.
- Run `experiments/run_experiment.py` for both policies and confirm load-aware spreads bulk flows (different hop lists in `/api/flows`) and recovery time is in the tens-of-ms range via PortStatus.
- `analyze.py` produces the plots/tables without errors.
