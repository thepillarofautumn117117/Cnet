#!/usr/bin/env python3
"""Automated experiments for the campus SDN project.

Prerequisite: the controller is running (./run_controller.sh) on this machine.
Run as root because Mininet needs it:

    sudo python3 experiments/run_experiment.py                 # everything, 3 repeats
    sudo python3 experiments/run_experiment.py --scenario failure --repeats 5

Scenarios (each runs once per policy: baseline and load_aware):

  policy   Baseline vs load-aware. Three staggered iperf3 bulk transfers to
           srv_bulk (h1, h2 from the Library, h3 from CS) plus an interactive
           ping stream h4 -> srv_web. Metrics: per-flow and aggregate
           throughput, interactive RTT/loss, chosen paths.

  failure  Link failure during an active transfer. A bulk transfer from h1
           (TCP, and separately a constant-rate UDP stream) plus a 10 ms ping
           probe. After 8 s, the first link on the bulk flow's path is taken
           down. Metrics: recovery time (UDP loss / packet rate, TCP throughput
           gap, ping gap, controller detect->reinstall), packet loss,
           throughput before/during/after.

  classes  Interactive vs bulk on the same access switch: one bulk transfer
           h1 -> srv_bulk while h2 pings srv_web. Metrics: interactive RTT
           (avg/p95/max) and loss with and without per-class routing.

Results: results/<scenario>_<policy>_r<N>.json (+ raw iperf/ping logs in results/raw/).
Then run:  python3 experiments/analyze.py
"""
import argparse
import json
import os
import re
import statistics
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "topology"))

import campus_spec as spec  # noqa: E402
import topo_doc  # noqa: E402

RESULTS = os.path.join(ROOT, "results")
RAW = os.path.join(RESULTS, "raw")
POLICIES = ("baseline", "load_aware")
API = "http://127.0.0.1:8080"


# ------------------------------------------------------------------ REST
def api(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data,
                                 headers={"Content-Type": "application/json", "X-Campus": "1"},
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def wait_for_topology(timeout=90):
    want_links = 2 * len(spec.SWITCH_LINKS)
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            c = api("/api/topology")["counts"]
            if c["switches"] == len(spec.SWITCHES) and c["links_up"] == want_links:
                print("    topology ready: %d switches, %d directed links" % (c["switches"], want_links))
                return True
        except OSError:
            pass
        time.sleep(1)
    raise SystemExit("controller did not discover the full topology in %ds "
                     "(is ./run_controller.sh running?)" % timeout)


def set_policy(mode):
    api("/api/policy", {"mode": mode, "flush": True})
    time.sleep(1.0)


def find_flow(flows, src, dst, proto=None, dport=None):
    sip, dip = spec.HOSTS[src][0], spec.HOSTS[dst][0]
    for f in flows:
        if f["src_ip"] == sip and f["dst_ip"] == dip and \
                (proto is None or f["proto"] == proto) and (dport is None or f["dport"] == dport):
            return f
    return None


# ------------------------------------------------------------- traffic
def iperf(host, dst, port, duration, outfile, interval=0.5, udp_rate=None):
    ip = spec.HOSTS[dst][0]
    extra = "-u -b %s -l 1200" % udp_rate if udp_rate else ""
    host.cmd("iperf3 -c %s -p %d -t %d -i %s %s -J --get-server-output > %s 2>&1 &"
             % (ip, port, duration, interval, extra, outfile))


def ping(host, dst, interval, duration, outfile):
    host.cmd("ping -D -n -i %s -w %d %s > %s 2>&1 &"
             % (interval, duration, spec.HOSTS[dst][0], outfile))


def wait_clients(net, timeout):
    t0 = time.time()
    h = net.hosts[0]
    while time.time() - t0 < timeout:
        if not h.cmd("pgrep -f 'iperf3 -c|ping -D' || true").strip():
            return
        time.sleep(0.5)
    h.cmd("pkill -f 'iperf3 -c' ; pkill -f 'ping -D' ; true")


# -------------------------------------------------------------- parsing
def parse_iperf(path):
    try:
        with open(path) as fh:
            j = json.load(fh)
    except (OSError, ValueError):
        return {"error": "unreadable iperf output", "file": os.path.basename(path)}
    if "error" in j and not j.get("intervals"):
        return {"error": j["error"], "file": os.path.basename(path)}
    udp = j.get("start", {}).get("test_start", {}).get("protocol", "TCP").upper() == "UDP"
    # receiver-side intervals show what actually arrived (the client side of a UDP
    # test always shows the configured send rate, even during an outage)
    srv = j.get("server_output_json") or {}
    ivs = srv.get("intervals") or j.get("intervals", [])
    series = [(iv["sum"]["start"], iv["sum"]["end"], iv["sum"]["bits_per_second"] / 1e6)
              for iv in ivs]
    end = j.get("end", {})
    out = {"series": series, "file": os.path.basename(path), "proto": "udp" if udp else "tcp",
           "series_side": "receiver" if srv.get("intervals") else "sender"}
    if udp:
        s = end.get("sum") or {}
        r = end.get("sum_received") or s
        out.update(mbps=r.get("bits_per_second", 0) / 1e6,
                   lost_packets=r.get("lost_packets", s.get("lost_packets")),
                   packets=r.get("packets", s.get("packets")),
                   lost_percent=r.get("lost_percent", s.get("lost_percent")),
                   jitter_ms=r.get("jitter_ms", s.get("jitter_ms")),
                   seconds=r.get("seconds", s.get("seconds")))
    else:
        out["mbps"] = end.get("sum_received", {}).get("bits_per_second", 0) / 1e6
        out["retransmits"] = end.get("sum_sent", {}).get("retransmits")
    return out


PING_RE = re.compile(r"^\[(?P<ts>[\d.]+)\].*icmp_seq=(?P<seq>\d+).*time=(?P<rtt>[\d.]+) ms")


def parse_ping(path, interval):
    replies = []
    sent = None
    with open(path) as fh:
        for line in fh:
            m = PING_RE.match(line)
            if m:
                replies.append((float(m["ts"]), int(m["seq"]), float(m["rtt"])))
            m2 = re.search(r"(\d+) packets transmitted, (\d+) received", line)
            if m2:
                sent = int(m2.group(1))
    if not replies:
        return {"error": "no replies", "file": os.path.basename(path)}
    rtts = sorted(r[2] for r in replies)
    seqs = sorted({r[1] for r in replies})
    gaps = [(b - a - 1) for a, b in zip(seqs, seqs[1:])]
    max_gap = max(gaps) if gaps else 0
    sent = sent or (seqs[-1])
    return {
        "file": os.path.basename(path), "sent": sent, "received": len(seqs),
        "loss_pct": 100.0 * (sent - len(seqs)) / sent if sent else 0.0,
        "rtt_avg": statistics.mean(rtts), "rtt_p50": rtts[len(rtts) // 2],
        "rtt_p95": rtts[min(len(rtts) - 1, int(0.95 * len(rtts)))], "rtt_max": rtts[-1],
        "max_gap_pkts": max_gap, "max_gap_ms": max_gap * interval * 1000,
        "rtts": [round(r, 3) for r in rtts],
        "first_ts": replies[0][0],
        "timeline": [(round(r[0], 3), r[1], r[2]) for r in replies],
    }


def window_mean(series, t0, t1):
    vals = [m for s, e, m in series if s >= t0 and e <= t1]
    return statistics.mean(vals) if vals else None


def disruption_s(series, pre, rel_fail, threshold=0.8):
    """Length of the throughput disruption caused by the failure, in seconds.

    From the first receiver interval (near the failure) below threshold*pre
    to the first later interval back at or above it. 0.0 means the failure
    left no visible dip at the 0.1 s reporting resolution; None means the
    transfer never recovered before the test ended."""
    bad = [i for i, (st, en, x) in enumerate(series)
           if rel_fail - 0.5 <= st <= rel_fail + 3.0 and x < threshold * pre]
    if not bad:
        return 0.0
    first = bad[0]
    for st, en, x in series[first + 1:]:
        if x >= threshold * pre:
            return st - series[first][0]
    return None


# ------------------------------------------------------------ scenarios
def run_policy(net, mode, rep, duration):
    tag = "policy_%s_r%d" % (mode, rep)
    raw = os.path.join(RAW, tag)
    os.makedirs(raw, exist_ok=True)
    set_policy(mode)
    h = {n: net.get(n) for n in spec.HOSTS}
    ping(h["h4"], "srv_web", 0.05, duration + 6, os.path.join(raw, "ping_h4.txt"))
    time.sleep(1)
    bulk = [("h1", 5201), ("h2", 5202), ("h3", 5203)]
    for i, (src, port) in enumerate(bulk):
        iperf(h[src], "srv_bulk", port, duration, os.path.join(raw, "iperf_%s.json" % src))
        time.sleep(2)
    time.sleep(duration / 2 - 2)
    flows = api("/api/flows")["flows"]
    wait_clients(net, duration + 15)
    result = {"scenario": "policy", "policy": mode, "repeat": rep, "duration": duration,
              "bulk": {}, "paths": {}}
    for src, port in bulk:
        result["bulk"][src] = parse_iperf(os.path.join(raw, "iperf_%s.json" % src))
        f = find_flow(flows, src, "srv_bulk", "tcp", port)
        result["paths"]["%s->srv_bulk" % src] = f["path_names"] if f else None
    f = find_flow(flows, "h4", "srv_web", "icmp")
    result["paths"]["h4->srv_web (ping)"] = f["path_names"] if f else None
    result["aggregate_mbps"] = sum(v.get("mbps", 0) for v in result["bulk"].values())
    result["ping"] = parse_ping(os.path.join(raw, "ping_h4.txt"), 0.05)
    return tag, result


def run_failure(net, mode, rep, duration, proto):
    tag = "failure_%s_%s_r%d" % (proto, mode, rep)
    raw = os.path.join(RAW, tag)
    os.makedirs(raw, exist_ok=True)
    set_policy(mode)
    h1 = net.get("h1")
    t_fail_after = 8.0
    ping_file = os.path.join(raw, "ping_h1.txt")
    iperf_file = os.path.join(raw, "iperf_h1_%s.json" % proto)
    ping(h1, "srv_bulk", 0.01, duration + 2, ping_file)
    time.sleep(0.5)
    t_launch = time.time()
    if proto == "udp":
        iperf(h1, "srv_bulk", 5204, duration, iperf_file, interval=0.1, udp_rate="10M")
    else:
        iperf(h1, "srv_bulk", 5201, duration, iperf_file, interval=0.1)
    time.sleep(t_fail_after)
    flows = api("/api/flows")["flows"]
    bulk = find_flow(flows, "h1", "srv_bulk", proto, 5204 if proto == "udp" else 5201)
    pingf = find_flow(flows, "h1", "srv_bulk", "icmp")
    if not bulk:
        raise RuntimeError("bulk flow not found in controller flow table")
    a, b = bulk["path_names"][0], bulk["path_names"][1]
    t_fail = time.time()
    net.configLinkStatus(a, b, "down")
    print("      %s: failed link %s-%s at t=%.1fs (bulk path %s)"
          % (tag, a, b, t_fail - t_launch, "-".join(bulk["path_names"])))
    time.sleep(2)
    after = find_flow(api("/api/flows")["flows"], "h1", "srv_bulk", proto,
                      5204 if proto == "udp" else 5201)
    wait_clients(net, duration + 15)
    net.configLinkStatus(a, b, "up")
    events = [e for e in api("/api/events?since=%f" % t_launch)["events"]
              if e["type"] == "link_down"]
    time.sleep(4)  # let LLDP re-discover the restored link before the next trial

    res = parse_iperf(iperf_file)
    rel_fail = t_fail - t_launch
    m = {"scenario": "failure", "proto": proto, "policy": mode, "repeat": rep,
         "duration": duration, "failed_link": "%s-%s" % (a, b),
         "path_before": bulk["path_names"], "path_after": after["path_names"] if after else None,
         "fail_at_s": rel_fail, "iperf": res, "controller_event": events[0] if events else None,
         "ping_path_before": pingf["path_names"] if pingf else None}
    m["ping_affected"] = bool(pingf and {a, b} <= set(pingf["path_names"]) and
                              abs(pingf["path_names"].index(a) - pingf["path_names"].index(b)) == 1)
    if "series" in res:
        s = res["series"]
        pre = window_mean(s, 2.0, rel_fail - 0.2)
        post = window_mean(s, rel_fail + 2.0, duration)
        dip = min((x for st, en, x in s if en > rel_fail - 0.1 and st < rel_fail + 2.0), default=None)
        m.update(pre_mbps=pre, post_mbps=post, min_mbps_after_fail=dip)
        if pre:
            m["recovery_s_throughput"] = disruption_s(s, pre, rel_fail)
        if proto == "udp" and res.get("packets"):
            pps = res["packets"] / (res.get("seconds") or duration)
            m["outage_ms_udp"] = 1000.0 * res["lost_packets"] / pps if pps else None
    m["ping"] = parse_ping(ping_file, 0.01)
    if "rtts" in m["ping"]:
        m["ping"].pop("rtts")
    return tag, m


def run_classes(net, mode, rep, duration):
    tag = "classes_%s_r%d" % (mode, rep)
    raw = os.path.join(RAW, tag)
    os.makedirs(raw, exist_ok=True)
    set_policy(mode)
    h1, h2 = net.get("h1"), net.get("h2")
    # idle reference RTT first
    ping(h2, "srv_web", 0.05, 4, os.path.join(raw, "ping_idle.txt"))
    time.sleep(5)
    set_policy(mode)
    iperf(h1, "srv_bulk", 5201, duration, os.path.join(raw, "iperf_h1.json"))
    time.sleep(2)
    ping(h2, "srv_web", 0.05, duration - 4, os.path.join(raw, "ping_h2.txt"))
    time.sleep(duration / 2)
    flows = api("/api/flows")["flows"]
    wait_clients(net, duration + 15)
    fb = find_flow(flows, "h1", "srv_bulk", "tcp", 5201)
    fp = find_flow(flows, "h2", "srv_web", "icmp")
    return tag, {
        "scenario": "classes", "policy": mode, "repeat": rep, "duration": duration,
        "bulk": parse_iperf(os.path.join(raw, "iperf_h1.json")),
        "ping_idle": parse_ping(os.path.join(raw, "ping_idle.txt"), 0.05),
        "ping": parse_ping(os.path.join(raw, "ping_h2.txt"), 0.05),
        "bulk_path": fb["path_names"] if fb else None,
        "ping_path": fp["path_names"] if fp else None,
        "shared_links": bool(fb and fp and set(zip(fb["path_names"], fb["path_names"][1:]))
                             & set(zip(fp["path_names"], fp["path_names"][1:]))),
    }


# ----------------------------------------------------------------- main
def save(tag, result):
    with open(os.path.join(RESULTS, tag + ".json"), "w") as fh:
        json.dump(result, fh, indent=1)


def summary_line(tag, r):
    if r["scenario"] == "policy":
        return "aggregate %.1f Mbps, ping avg %.1f ms p95 %.1f ms" % (
            r["aggregate_mbps"], r["ping"].get("rtt_avg", -1), r["ping"].get("rtt_p95", -1))
    if r["scenario"] == "failure":
        return "pre %.1f / post %.1f Mbps, recovery %s s, udp outage %s ms, ctl %s ms" % (
            r.get("pre_mbps") or 0, r.get("post_mbps") or 0, _fmt(r.get("recovery_s_throughput")),
            _fmt(r.get("outage_ms_udp")),
            _fmt((r.get("controller_event") or {}).get("detect_to_install_ms")))
    return "bulk %.1f Mbps, ping avg %.1f ms (idle %.1f) shared=%s" % (
        r["bulk"].get("mbps", 0), r["ping"].get("rtt_avg", -1),
        r["ping_idle"].get("rtt_avg", -1), r["shared_links"])


def _fmt(v):
    return "n/a" if v is None else "%.2f" % v


def chown_results():
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if not uid:
        return
    for d, _dirs, files in os.walk(RESULTS):
        os.chown(d, int(uid), int(gid))
        for f in files:
            os.chown(os.path.join(d, f), int(uid), int(gid))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scenario", choices=["all", "policy", "failure", "classes"], default="all")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--duration", type=int, default=20, help="seconds per transfer")
    ap.add_argument("--policies", default="baseline,load_aware")
    ap.add_argument("--userspace", action="store_true",
                    help="userspace Open vSwitch (no kernel module needed, e.g. WSL)")
    args = ap.parse_args()
    if args.userspace:
        os.environ["CAMPUS_OVS_DATAPATH"] = "user"
    if os.geteuid() != 0:
        raise SystemExit("run with sudo (Mininet needs root)")

    from mininet.clean import cleanup
    from mininet.log import setLogLevel
    from campus_topo import build_net, quiet_ipv6, start_servers

    os.makedirs(RAW, exist_ok=True)
    try:
        urllib.request.urlopen("http://127.0.0.1:8081/state", timeout=2)
        raise SystemExit("the lab (topology/lab.py) is running - stop it with Ctrl+C first; "
                         "experiments build their own campus network")
    except OSError:
        pass
    topo_doc.save_active(spec.use_campus())   # experiments always use the campus design
    setLogLevel("critical")
    cleanup()
    setLogLevel("warning")
    try:
        api("/api/policy")
    except OSError:
        raise SystemExit("controller REST API not reachable at %s - start ./run_controller.sh first" % API)

    net = build_net()
    net.start()
    try:
        quiet_ipv6(net)
        start_servers(net)
        print("==> waiting for LLDP discovery")
        wait_for_topology()
        print("==> learning hosts")
        for n in spec.HOSTS:
            if not n.startswith("srv"):
                net.get(n).cmd("ping -c1 -W1 10.0.0.101 >/dev/null; ping -c1 -W1 10.0.0.102 >/dev/null")
        loss = net.pingAll(timeout=1)
        print("    pingall loss: %.0f%%" % loss)

        failed = []
        policies = [p for p in args.policies.split(",") if p in POLICIES]
        scenarios = ["policy", "failure", "classes"] if args.scenario == "all" else [args.scenario]
        for rep in range(1, args.repeats + 1):
            for sc in scenarios:
                for mode in policies:
                    print("==> %s / %s / repeat %d" % (sc, mode, rep))
                    if sc == "policy":
                        trials = [lambda: run_policy(net, mode, rep, args.duration)]
                    elif sc == "failure":
                        trials = [lambda p=p: run_failure(net, mode, rep, args.duration, p)
                                  for p in ("tcp", "udp")]
                    else:
                        trials = [lambda: run_classes(net, mode, rep, args.duration)]
                    for trial in trials:
                        try:
                            tag, res = trial()
                        except OSError as exc:      # REST API gone
                            raise SystemExit("lost the controller REST API (%s) - is "
                                             "./run_controller.sh still running?" % exc)
                        except Exception as exc:    # one bad trial must not end the run
                            failed.append("%s/%s/r%d: %s" % (sc, mode, rep, exc))
                            print("    !! trial failed: %s" % exc)
                            net.get("h1").cmd("pkill -f 'iperf3 -c' ; pkill -f 'ping -D' ; true")
                            for a, b, *_ in spec.SWITCH_LINKS:
                                net.configLinkStatus(a, b, "up")
                            continue
                        save(tag, res)
                        print("    %-28s %s" % (tag, summary_line(tag, res)))
    finally:
        failed = locals().get("failed", [])
        net.get("srv_bulk").cmd("pkill iperf3; pkill -f 'http.server 80'; true")
        net.stop()
        chown_results()
    if failed:
        print("\n%d trial(s) failed:\n  %s" % (len(failed), "\n  ".join(failed)))
    print("\nDone. Now run:  python3 experiments/analyze.py")


if __name__ == "__main__":
    main()
