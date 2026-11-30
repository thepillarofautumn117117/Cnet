#!/usr/bin/env python3
"""Turn results/*.json (from run_experiment.py) into tables and plots.

    python3 experiments/analyze.py          (no root needed; needs matplotlib)

Writes into results/:
  summary.md, summary.csv         mean ± std per scenario and policy
  policy_throughput.png           per-flow + aggregate bulk throughput
  policy_rtt_cdf.png              interactive RTT CDF while bulk traffic runs
  classes_rtt_cdf.png             interactive vs bulk on the same access switch
  failure_timeline_tcp.png        receiver throughput around the link failure
  failure_timeline_udp.png
  failure_recovery.png            outage / recovery times per policy
"""
import csv
import glob
import json
import os
import statistics

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = os.path.join(ROOT, "results")
POLICIES = ("baseline", "load_aware")
LABEL = {"baseline": "Baseline (shortest path)", "load_aware": "Load-aware"}
# categorical slots 1-2 of the validated reference palette; neutral for references
COLOR = {"baseline": "#2a78d6", "load_aware": "#eb6834", "idle": "#8f8d87"}
INK, MUTED, GRID = "#0b0b0b", "#52514e", "#e4e3df"

plt.rcParams.update({
    "font.size": 10, "axes.edgecolor": GRID, "axes.labelcolor": MUTED,
    "xtick.color": MUTED, "ytick.color": MUTED, "axes.titlecolor": INK,
    "axes.titlesize": 11, "axes.titleweight": "bold", "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True,
    "axes.spines.top": False, "axes.spines.right": False, "legend.frameon": False,
    "figure.facecolor": "#fcfcfb", "axes.facecolor": "#fcfcfb", "savefig.dpi": 150,
})


def load():
    runs = []
    for path in sorted(glob.glob(os.path.join(RESULTS, "*.json"))):
        with open(path) as fh:
            runs.append(json.load(fh))
    return runs


def ms(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None, None, 0
    return statistics.mean(vals), (statistics.stdev(vals) if len(vals) > 1 else 0.0), len(vals)


def fmt(m, s, unit="", nd=1):
    if m is None:
        return "n/a"
    return ("%.*f ± %.*f%s" % (nd, m, nd, s, unit)) if s else ("%.*f%s" % (nd, m, unit))


def save(fig, name):
    fig.tight_layout()
    fig.savefig(os.path.join(RESULTS, name))
    plt.close(fig)
    print("  wrote results/%s" % name)


def cdf(ax, values, color, label):
    v = sorted(values)
    if not v:
        return
    y = [(i + 1) / len(v) for i in range(len(v))]
    ax.step(v, y, where="post", color=color, linewidth=2, label=label)


def bar_groups(ax, groups, series, values, errors, ylabel):
    width = 0.38
    for i, pol in enumerate(series):
        xs = [g + (i - 0.5) * (width + 0.02) for g in range(len(groups))]
        ax.bar(xs, values[pol], width, yerr=errors[pol], color=COLOR[pol], label=LABEL[pol],
               error_kw={"ecolor": MUTED, "elinewidth": 1, "capsize": 3})
    ax.set_xticks(range(len(groups)))
    ax.set_xticklabels(groups)
    ax.set_ylabel(ylabel)
    ax.grid(axis="x", visible=False)
    ax.legend(loc="upper left")


# ------------------------------------------------------------------ scenarios
def policy_scenario(runs, rows, md):
    rs = [r for r in runs if r["scenario"] == "policy"]
    if not rs:
        return
    md.append("## 1. Baseline vs load-aware (3 bulk flows + interactive ping)\n")
    md.append("| Policy | h1 Mbps | h2 Mbps | h3 Mbps | Aggregate Mbps | Ping avg ms | Ping p95 ms | Ping loss % | Paths (last run) |")
    md.append("|---|---|---|---|---|---|---|---|---|")
    groups = ["h1", "h2", "h3", "aggregate"]
    vals, errs = {}, {}
    fig2, ax2 = plt.subplots(figsize=(6.4, 3.8))
    for pol in POLICIES:
        pr = [r for r in rs if r["policy"] == pol]
        if not pr:
            vals[pol], errs[pol] = [0] * 4, [0] * 4
            continue
        stats = [ms([r["bulk"][h].get("mbps") for r in pr]) for h in ("h1", "h2", "h3")]
        agg = ms([r["aggregate_mbps"] for r in pr])
        rtt = ms([r["ping"].get("rtt_avg") for r in pr])
        p95 = ms([r["ping"].get("rtt_p95") for r in pr])
        loss = ms([r["ping"].get("loss_pct") for r in pr])
        vals[pol] = [s[0] or 0 for s in stats] + [agg[0] or 0]
        errs[pol] = [s[1] or 0 for s in stats] + [agg[1] or 0]
        paths = "; ".join("%s: %s" % (k, "-".join(v) if v else "?") for k, v in pr[-1]["paths"].items())
        md.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            LABEL[pol], *(fmt(*s[:2]) for s in stats), fmt(*agg[:2]), fmt(*rtt[:2]),
            fmt(*p95[:2]), fmt(*loss[:2], nd=2), paths))
        rows.append(["policy", pol, "aggregate_mbps", agg[0], agg[1], agg[2]])
        rows.append(["policy", pol, "ping_rtt_avg_ms", rtt[0], rtt[1], rtt[2]])
        rows.append(["policy", pol, "ping_rtt_p95_ms", p95[0], p95[1], p95[2]])
        cdf(ax2, [x for r in pr for x in r["ping"].get("rtts", [])], COLOR[pol], LABEL[pol])
    fig, ax = plt.subplots(figsize=(6.4, 3.8))
    bar_groups(ax, groups, [p for p in POLICIES if p in vals], vals, errs, "Throughput (Mbps)")
    ax.set_title("Bulk throughput with 3 concurrent transfers")
    save(fig, "policy_throughput.png")
    ax2.set_xlabel("Interactive RTT h4 → srv_web (ms)")
    ax2.set_ylabel("Fraction of pings")
    ax2.set_title("Interactive latency during bulk transfers")
    ax2.legend(loc="best")
    save(fig2, "policy_rtt_cdf.png")
    md.append("")


def classes_scenario(runs, rows, md):
    rs = [r for r in runs if r["scenario"] == "classes"]
    if not rs:
        return
    md.append("## 3. Interactive vs bulk traffic (same access switch)\n")
    md.append("| Policy | Bulk Mbps | Ping avg ms | Ping p95 ms | Ping max ms | Idle avg ms | Shared links | Bulk path | Ping path |")
    md.append("|---|---|---|---|---|---|---|---|---|")
    fig, ax = plt.subplots(figsize=(6.4, 3.8))
    idle = []
    for pol in POLICIES:
        pr = [r for r in rs if r["policy"] == pol]
        if not pr:
            continue
        bulk = ms([r["bulk"].get("mbps") for r in pr])
        avg = ms([r["ping"].get("rtt_avg") for r in pr])
        p95 = ms([r["ping"].get("rtt_p95") for r in pr])
        mx = ms([r["ping"].get("rtt_max") for r in pr])
        idl = ms([r["ping_idle"].get("rtt_avg") for r in pr])
        shared = sum(1 for r in pr if r["shared_links"])
        last = pr[-1]
        md.append("| %s | %s | %s | %s | %s | %s | %d/%d runs | %s | %s |" % (
            LABEL[pol], fmt(*bulk[:2]), fmt(*avg[:2]), fmt(*p95[:2]), fmt(*mx[:2]),
            fmt(*idl[:2]), shared, len(pr), "-".join(last["bulk_path"] or []),
            "-".join(last["ping_path"] or [])))
        rows.append(["classes", pol, "ping_rtt_avg_ms", avg[0], avg[1], avg[2]])
        rows.append(["classes", pol, "ping_rtt_p95_ms", p95[0], p95[1], p95[2]])
        rows.append(["classes", pol, "bulk_mbps", bulk[0], bulk[1], bulk[2]])
        cdf(ax, [x for r in pr for x in r["ping"].get("rtts", [])], COLOR[pol], LABEL[pol])
        idle += [x for r in pr for x in r["ping_idle"].get("rtts", [])]
    cdf(ax, idle, COLOR["idle"], "Idle network (reference)")
    ax.set_xscale("log")
    ax.set_xlabel("Interactive RTT h2 → srv_web (ms, log scale)")
    ax.set_ylabel("Fraction of pings")
    ax.set_title("Interactive RTT while h1 runs a bulk transfer")
    ax.legend(loc="best")
    save(fig, "classes_rtt_cdf.png")
    md.append("")


def failure_scenario(runs, rows, md):
    rs = [r for r in runs if r["scenario"] == "failure"]
    if not rs:
        return
    md.append("## 2. Link failure during an active transfer\n")
    md.append("| Policy | Probe | Failed link | Pre Mbps | Post Mbps | Recovery (throughput) ms | UDP outage ms | UDP loss % | TCP retrans | Controller detect→reinstall ms | Ping gap ms (if on path) |")
    md.append("|---|---|---|---|---|---|---|---|---|---|---|")
    rec_vals, rec_errs, groups = {}, {}, ["UDP outage", "TCP recovery", "Controller"]
    for pol in POLICIES:
        rec_vals[pol], rec_errs[pol] = [0, 0, 0], [0, 0, 0]
        for proto in ("tcp", "udp"):
            pr = [r for r in rs if r["policy"] == pol and r["proto"] == proto]
            if not pr:
                continue
            pre = ms([r.get("pre_mbps") for r in pr])
            post = ms([r.get("post_mbps") for r in pr])
            rec = ms([r["recovery_s_throughput"] * 1000 if r.get("recovery_s_throughput") is not None
                      else None for r in pr])
            out = ms([r.get("outage_ms_udp") for r in pr])
            loss = ms([r["iperf"].get("lost_percent") for r in pr])
            retr = ms([r["iperf"].get("retransmits") for r in pr])
            ctl = ms([(r.get("controller_event") or {}).get("detect_to_install_ms") for r in pr])
            gap = ms([r["ping"].get("max_gap_ms") for r in pr if r.get("ping_affected")])
            links = ", ".join(sorted({r["failed_link"] for r in pr}))
            md.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                LABEL[pol], proto.upper(), links, fmt(*pre[:2]), fmt(*post[:2]),
                fmt(*rec[:2], nd=0), fmt(*out[:2], nd=0) if proto == "udp" else "–",
                fmt(*loss[:2], nd=2) if proto == "udp" else "–",
                fmt(*retr[:2], nd=0) if proto == "tcp" else "–", fmt(*ctl[:2], nd=2),
                fmt(*gap[:2], nd=0) if gap[2] else "ping not on failed link"))
            for name, v in (("pre_mbps", pre), ("post_mbps", post), ("recovery_ms", rec),
                            ("controller_ms", ctl)):
                rows.append(["failure_" + proto, pol, name, v[0], v[1], v[2]])
            if proto == "udp":
                rows.append(["failure_udp", pol, "outage_ms", out[0], out[1], out[2]])
                rec_vals[pol][0], rec_errs[pol][0] = out[0] or 0, out[1] or 0
                rec_vals[pol][2], rec_errs[pol][2] = ctl[0] or 0, ctl[1] or 0
            else:
                rec_vals[pol][1], rec_errs[pol][1] = rec[0] or 0, rec[1] or 0

        # timelines from the first repeat
    for proto in ("tcp", "udp"):
        fig, ax = plt.subplots(figsize=(7.2, 3.6))
        for pol in POLICIES:
            r = next((r for r in rs if r["policy"] == pol and r["proto"] == proto
                      and r["iperf"].get("series")), None)
            if not r:
                continue
            s = r["iperf"]["series"]
            ax.plot([e - r["fail_at_s"] for _, e, _ in s], [m for *_, m in s], color=COLOR[pol],
                    linewidth=2, label=LABEL[pol])
        ax.axvline(0, color=MUTED, linewidth=1, linestyle="--")
        ax.annotate("link fails", (0, ax.get_ylim()[1]), xytext=(4, -12),
                    textcoords="offset points", color=MUTED, fontsize=9)
        ax.set_xlabel("Time relative to link failure (s)")
        ax.set_ylabel("Received (Mbps)")
        ax.set_title("%s bulk transfer h1 → srv_bulk across a link failure" % proto.upper())
        ax.legend(loc="lower right")
        save(fig, "failure_timeline_%s.png" % proto)

    fig, ax = plt.subplots(figsize=(6.4, 3.8))
    bar_groups(ax, groups, list(POLICIES), rec_vals, rec_errs, "Milliseconds")
    ax.set_title("Recovery after link failure")
    save(fig, "failure_recovery.png")
    md.append("")
    md.append("*UDP outage* = lost packets ÷ packet rate of a constant 10 Mbps stream. "
              "*Recovery (throughput)* = time from failure until receiver throughput is back "
              "to 80% of its pre-failure mean (0.1 s resolution). *Controller* = PortStatus "
              "arrival → new rules sent.\n")


def main():
    runs = load()
    if not runs:
        raise SystemExit("no results/*.json yet - run: sudo python3 experiments/run_experiment.py")
    rows, md = [], ["# Experiment results\n", "Generated by experiments/analyze.py from %d runs. "
                    "Values are mean ± standard deviation across repeats.\n" % len(runs)]
    policy_scenario(runs, rows, md)
    failure_scenario(runs, rows, md)
    classes_scenario(runs, rows, md)
    with open(os.path.join(RESULTS, "summary.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["scenario", "policy", "metric", "mean", "std", "n"])
        w.writerows(rows)
    with open(os.path.join(RESULTS, "summary.md"), "w") as fh:
        fh.write("\n".join(md) + "\n")
    print("  wrote results/summary.md, results/summary.csv\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
