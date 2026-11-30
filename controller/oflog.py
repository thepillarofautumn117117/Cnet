"""OpenFlow message log: everything the controller and the switches say to each other.

Each message the controller app sends or receives is recorded with a short
summary (switch, direction, type, the packet inside, what the controller decided),
so the dashboard can show the controller *talking* to the devices: animated
envelopes on the control channels and a Packet Tracer-style event list.

Messages logged while one event is handled (e.g. a packet-in and the path,
flow-mods and packet-out it caused) are published together, in order, when the
handler finishes. Later messages carry ``cause`` = the seq of the message that
triggered them, so a client can replay the whole story step by step.
"""
import collections
import contextlib
import threading
import time

from os_ken.lib.packet import arp, ether_types, ethernet, icmp, ipv4, packet, tcp, udp

# routine background traffic: kept in a smaller buffer so it never pushes the
# interesting messages out of the history
CHATTER = {"PORT_STATS_REQUEST", "PORT_STATS_REPLY", "FLOW_STATS_REQUEST",
           "FLOW_STATS_REPLY", "ECHO_REQUEST", "ECHO_REPLY", "LLDP"}
IP_PROTOS = {1: "ICMP", 6: "TCP", 17: "UDP"}


class OFLog:
    def __init__(self, size=4000, chatter_size=1000):
        self.lock = threading.Lock()
        self.seq = 0
        self.main = collections.deque(maxlen=size)
        self.chatter = collections.deque(maxlen=chatter_size)
        self.counts = collections.defaultdict(collections.Counter)  # dpid -> "in:TYPE" -> n
        self.totals = collections.Counter()                          # "in" / "out" -> n
        self.started = time.time()
        self._local = threading.local()

    def add(self, dpid, direction, mtype, **info):
        """direction: "in" (switch -> controller), "out" (controller -> switch) or
        "ctl" (a decision inside the controller, e.g. a computed path)."""
        e = {"ts": time.time(), "dpid": dpid, "dir": direction, "type": mtype}
        e.update(info)
        pending = getattr(self._local, "batch", None)
        if pending is not None:
            pending.append(e)
        else:
            self._commit([e])
        return e

    @contextlib.contextmanager
    def batch(self):
        if getattr(self._local, "batch", None) is not None:   # nested: join the outer batch
            yield
            return
        self._local.batch = []
        try:
            yield
        finally:
            items, self._local.batch = self._local.batch, None
            self._commit(items)

    def _commit(self, items):
        if not items:
            return
        with self.lock:
            cause = None
            for i, e in enumerate(items):
                self.seq += 1
                e["seq"] = self.seq
                if i == 0:
                    cause = e["seq"] if len(items) > 1 else None
                else:
                    e["cause"] = cause
                (self.chatter if e["type"] in CHATTER else self.main).append(e)
                if e["dpid"] is not None and e["dir"] in ("in", "out"):
                    self.counts[e["dpid"]][e["dir"] + ":" + e["type"]] += 1
                self.totals[e["dir"]] += 1

    def since(self, seq, limit=500, chatter=True):
        with self.lock:
            out = [e for e in self.main if e["seq"] > seq]
            if chatter:
                out += [e for e in self.chatter if e["seq"] > seq]
            last = self.seq
            out = [dict(e) for e in out]
        out.sort(key=lambda e: e["seq"])
        return {"seq": last, "msgs": out[-limit:], "dropped": max(0, len(out) - limit),
                "ts": time.time()}

    def device_counts(self, dpid):
        with self.lock:
            c = self.counts.get(dpid, {})
            res = {"in": {}, "out": {}}
            for k, n in c.items():
                d, t = k.split(":", 1)
                res[d][t] = n
            return res

    def type_totals(self):
        with self.lock:
            res = {"in": collections.Counter(), "out": collections.Counter()}
            for c in self.counts.values():
                for k, n in c.items():
                    d, t = k.split(":", 1)
                    res[d][t] += n
            return {"in": dict(res["in"]), "out": dict(res["out"]),
                    "total_in": self.totals["in"], "total_out": self.totals["out"]}


def describe_packet(data, name_of=lambda ip: ip):
    """Short summary of an Ethernet frame: protocol, endpoints and one-line text."""
    try:
        pkt = packet.Packet(data)
    except Exception:  # truncated / unknown
        return {"proto": "?", "what": "unparsed packet"}
    eth = pkt.get_protocol(ethernet.ethernet)
    if eth is None:
        return {"proto": "?", "what": "not Ethernet"}
    out = {"eth_src": eth.src, "eth_dst": eth.dst}
    a = pkt.get_protocol(arp.arp)
    if a is not None:
        op = "request" if a.opcode == arp.ARP_REQUEST else "reply"
        out.update(proto="ARP", arp_op=op, src_ip=a.src_ip, dst_ip=a.dst_ip,
                   src=name_of(a.src_ip), dst=name_of(a.dst_ip))
        out["what"] = ("ARP who has %s? tell %s" % (a.dst_ip, a.src_ip) if op == "request"
                       else "ARP %s is at %s" % (a.src_ip, a.src_mac))
        return out
    ip = pkt.get_protocol(ipv4.ipv4)
    if ip is not None:
        proto = IP_PROTOS.get(ip.proto, "IP/%d" % ip.proto)
        out.update(proto=proto, src_ip=ip.src, dst_ip=ip.dst, ttl=ip.ttl,
                   src=name_of(ip.src), dst=name_of(ip.dst), size=ip.total_length)
        l4 = pkt.get_protocol(tcp.tcp) or pkt.get_protocol(udp.udp)
        if l4 is not None:
            out.update(sport=l4.src_port, dport=l4.dst_port)
            out["what"] = "%s %s:%d → %s:%d" % (proto, ip.src, l4.src_port, ip.dst, l4.dst_port)
        else:
            ic = pkt.get_protocol(icmp.icmp)
            kind = {0: "echo reply", 8: "echo request"}.get(getattr(ic, "type", None), "")
            out["what"] = ("%s %s %s → %s" % (proto, kind, ip.src, ip.dst)).replace("  ", " ")
        return out
    if eth.ethertype == ether_types.ETH_TYPE_LLDP:
        return {**out, "proto": "LLDP", "what": "LLDP discovery probe"}
    if eth.ethertype == ether_types.ETH_TYPE_IPV6:
        return {**out, "proto": "IPv6", "what": "IPv6 packet"}
    return {**out, "proto": "0x%04x" % eth.ethertype, "what": "Ethernet type 0x%04x" % eth.ethertype}


def describe_match(m, name_of=lambda ip: ip):
    """(friendly text, ovs-ofctl style text, protocol) for an OFPMatch as a dict."""
    if not m:
        return "anything (table-miss)", "", "OF"
    et = m.get("eth_type")
    if et == ether_types.ETH_TYPE_IPV6 and len(m) == 1:
        return "any IPv6 packet", "ipv6", "OF"
    if et == ether_types.ETH_TYPE_IP:
        proto = IP_PROTOS.get(m.get("ip_proto"), "IP")
        if "ipv4_src" not in m and "ipv4_dst" not in m:
            return "every IPv4 packet", "ip", "OF"
        sport = m.get("tcp_src") or m.get("udp_src")
        dport = m.get("tcp_dst") or m.get("udp_dst")
        src = name_of(m.get("ipv4_src", "*"))
        dst = name_of(m.get("ipv4_dst", "*"))
        friendly = "%s %s%s → %s%s" % (proto, src, ":%d" % sport if sport else "",
                                       dst, ":%d" % dport if dport else "")
        parts = [proto.lower() if proto != "IP" else "ip"]
        if "ipv4_src" in m:
            parts.append("nw_src=%s" % m["ipv4_src"])
        if "ipv4_dst" in m:
            parts.append("nw_dst=%s" % m["ipv4_dst"])
        if sport:
            parts.append("tp_src=%d" % sport)
        if dport:
            parts.append("tp_dst=%d" % dport)
        return friendly, ",".join(parts), proto
    text = ",".join("%s=%s" % kv for kv in sorted(m.items()))
    return text, text, "OF"
