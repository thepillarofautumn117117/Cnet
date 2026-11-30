"""Traffic classification and path-selection policies.

Two routing modes:

* ``baseline``   - classic shortest path by hop count (deterministic tie-break
                   on DPID order). Load is ignored, so every flow between the
                   same two switches takes the same path.

* ``load_aware`` - per-class policy over the k shortest candidate paths:
    - interactive traffic (ICMP, SSH, DNS, HTTP, ...) minimises a latency /
      congestion cost: hops + propagation delay + measured utilisation, a big
      penalty for links above the congestion threshold, and a penalty for links
      that already carry bulk flows (bulk TCP fills queues => latency).
    - bulk traffic (iperf3, FTP, rsync) maximises the expected bottleneck
      bandwidth (widest path). Expected share of a link is
      min(capacity / (active_bulk_flows + 1), capacity - non_bulk_load),
      i.e. what a new TCP flow would get under fair sharing.
"""
import itertools
import time

import networkx as nx

INTERACTIVE = "interactive"
BULK = "bulk"

BASELINE = "baseline"
LOAD_AWARE = "load_aware"
MODES = (BASELINE, LOAD_AWARE)

# iperf3 (5201-5299), FTP data/control, rsync
BULK_PORTS = set(range(5201, 5300)) | {20, 21, 873}
# documented for the report; anything that is not bulk is treated as interactive
INTERACTIVE_PORTS = {22, 23, 53, 80, 443, 3389, 5001}

PROTO_NAMES = {1: "icmp", 6: "tcp", 17: "udp"}


def classify(ip_proto, sport, dport):
    if ip_proto in (6, 17) and (dport in BULK_PORTS or sport in BULK_PORTS):
        return BULK
    return INTERACTIVE


def path_edges(path):
    return list(zip(path, path[1:]))


class EdgeLoad:
    """Per-directed-edge flow counts derived from the controller's flow table.

    ``exclude`` is the flow being (re)placed: it is not counted as competition,
    but its measured rate is still booked as bulk traffic on its current links,
    because link utilisation still contains it -- otherwise a flow's own
    traffic would look like foreign load on its own path.
    """

    NEW_FLOW_WINDOW = 1.5   # s: a brand-new bulk flow counts before we have stats for it
    NEW_FLOW_WEIGHT = 0.5   # ...but only as half a flow: many new bulk connections are
                            # short-lived control channels (e.g. iperf3's) with no data
    ACTIVE_BULK_MBPS = 1.0  # bulk flows slower than this (e.g. ACK streams) don't count

    def __init__(self, flows, exclude=None, now=None):
        now = now or time.time()
        self.bulk = {}       # edge -> weighted number of active bulk flows
        self.bulk_rate = {}  # edge -> measured Mbps of bulk flows
        self.inter = {}      # edge -> number of interactive flows
        for f in flows:
            if not f.get("path"):
                continue
            rate = f.get("rate_mbps", 0.0)
            if f["cls"] == BULK:
                if rate >= self.ACTIVE_BULK_MBPS:
                    weight = 1.0
                elif now - f["created"] < self.NEW_FLOW_WINDOW:
                    weight = self.NEW_FLOW_WEIGHT
                else:
                    weight = 0.0
            for e in path_edges(f["path"]):
                if f["cls"] == BULK:
                    self.bulk_rate[e] = self.bulk_rate.get(e, 0.0) + rate
                    if f is not exclude and weight:
                        self.bulk[e] = self.bulk.get(e, 0.0) + weight
                elif f is not exclude:
                    self.inter[e] = self.inter.get(e, 0) + 1


class PathPolicy:
    def __init__(self, k=8, alpha=4.0, congestion_threshold=0.8,
                 congestion_penalty=10.0, bulk_penalty=3.0, delay_weight=0.5):
        self.k = k
        self.alpha = alpha
        self.congestion_threshold = congestion_threshold
        self.congestion_penalty = congestion_penalty
        self.bulk_penalty = bulk_penalty
        self.delay_weight = delay_weight

    def params(self):
        return {"k": self.k, "alpha": self.alpha,
                "congestion_threshold": self.congestion_threshold,
                "congestion_penalty": self.congestion_penalty,
                "bulk_penalty": self.bulk_penalty, "delay_weight": self.delay_weight}

    # ------------------------------------------------------------------ public
    def select(self, mode, g, src, dst, cls, load):
        """Return (path, info) or (None, {"reason": ...}) if dst is unreachable."""
        if src == dst:
            return [src], {"reason": "same switch"}
        if src not in g or dst not in g or not nx.has_path(g, src, dst):
            return None, {"reason": "no path"}
        if mode == BASELINE:
            return self.baseline(g, src, dst), {"metric": "hops"}
        if cls == BULK:
            return self.widest(g, src, dst, load)
        return self.least_cost(g, src, dst, load)

    def baseline(self, g, src, dst):
        return min(nx.all_shortest_paths(g, src, dst), key=tuple)

    def candidates(self, g, src, dst):
        paths = itertools.islice(nx.shortest_simple_paths(g, src, dst), self.k)
        return sorted(paths, key=lambda p: (len(p), tuple(p)))

    # -------------------------------------------------------- interactive cost
    def edge_cost(self, g, e, load):
        d = g.edges[e]
        ratio = d["ratio"]
        cost = 1.0 + self.delay_weight * d["delay"]
        cost += self.alpha * min(ratio, 1.5)
        if ratio > self.congestion_threshold:
            cost += self.congestion_penalty
        cost += self.bulk_penalty * load.bulk.get(e, 0)
        return cost

    def path_cost(self, g, path, load):
        return sum(self.edge_cost(g, e, load) for e in path_edges(path))

    def least_cost(self, g, src, dst, load):
        best = min(self.candidates(g, src, dst),
                   key=lambda p: (round(self.path_cost(g, p, load), 3), len(p), tuple(p)))
        return best, {"metric": "cost", "cost": round(self.path_cost(g, best, load), 3)}

    # ------------------------------------------------------------ bulk / widest
    def edge_share(self, g, e, load):
        d = g.edges[e]
        cap = d["capacity"]
        other = max(d["util"] - load.bulk_rate.get(e, 0.0), 0.0)
        fair = cap / (load.bulk.get(e, 0) + 1)
        return max(min(fair, cap - other), 0.0)

    def bottleneck(self, g, path, load):
        edges = path_edges(path)
        if not edges:
            return float("inf")
        return min(self.edge_share(g, e, load) for e in edges)

    def widest(self, g, src, dst, load):
        def key(p):
            inter = sum(load.inter.get(e, 0) for e in path_edges(p))
            return (-round(self.bottleneck(g, p, load), 0), len(p), inter, tuple(p))
        best = min(self.candidates(g, src, dst), key=key)
        return best, {"metric": "bottleneck_mbps",
                      "bottleneck_mbps": round(self.bottleneck(g, best, load), 2)}
