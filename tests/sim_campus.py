#!/usr/bin/env python3
"""Controller test without Mininet: a tiny simulated OpenFlow data plane.

Fake switches keep the FlowMods the real controller app sends, forward
packets by those rules, and raise PacketIn to the app on a table miss -- so
ARP handling, path installation, both policies, link-failure rerouting and
rebalancing are exercised end-to-end with real os-ken messages/packets.

    .venv/bin/python tests/sim_campus.py        (no root needed)
"""
import os
import sys
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "controller"), os.path.join(ROOT, "topology")]
# never touch the real deployed topology from tests
import tempfile  # noqa: E402
_TMP = tempfile.mkdtemp(prefix="campus-test-")
os.environ.setdefault("CAMPUS_ACTIVE_TOPOLOGY", os.path.join(_TMP, "active.json"))

from os_ken.base import app_manager  # noqa: E402,F401
from os_ken import cfg  # noqa: E402
from os_ken.lib import hub  # noqa: E402
from os_ken.lib.packet import arp, ethernet, ether_types, icmp, ipv4, packet, tcp, udp  # noqa: E402
from os_ken.ofproto import ofproto_v1_3 as ofp, ofproto_v1_3_parser as parser  # noqa: E402
from os_ken.topology import event as topo_event  # noqa: E402

import campus_spec as spec  # noqa: E402

hub.spawn = lambda *a, **k: types.SimpleNamespace(wait=lambda: None)  # no background threads
import campus_router  # noqa: E402
import policies  # noqa: E402

cfg.CONF(args=["--campus-rest-port", "18099"], project="os_ken")

NS = types.SimpleNamespace


# --------------------------------------------------------------- data plane
class FakeSwitch:
    def __init__(self, net, name, dpid):
        self.net, self.name, self.id = net, name, dpid
        self.ofproto, self.ofproto_parser = ofp, parser
        self.rules = []           # [priority, match(dict), out_port|None, cookie, flags, idle, added]
        self.ports = {}           # port -> ("sw", name, port) | ("host", name)
        self.port_up = {}
        self.xid = 0

    def set_xid(self, msg):
        self.xid += 1
        msg.set_xid(self.xid)

    def send_msg(self, msg):
        if isinstance(msg, parser.OFPFlowMod):
            self._flow_mod(msg)
        elif isinstance(msg, parser.OFPPacketOut):
            for a in msg.actions:
                self.net.emit(self, a.port, msg.data)

    def _flow_mod(self, m):
        match = dict(m.match.items())
        if m.command == ofp.OFPFC_ADD:
            out = None
            for inst in m.instructions:
                for a in inst.actions:
                    out = a.port
            self.rules = [r for r in self.rules if not (r[0] == m.priority and r[1] == match)]
            self.rules.append([m.priority, match, out, m.cookie, m.flags, m.idle_timeout, time.time()])
        elif m.command == ofp.OFPFC_DELETE_STRICT:
            self.rules = [r for r in self.rules if not (r[0] == m.priority and r[1] == match)]
        elif m.command == ofp.OFPFC_DELETE:
            self.rules = [r for r in self.rules
                          if not all(r[1].get(k) == v for k, v in match.items())]

    def lookup(self, fields):
        best = None
        for r in self.rules:
            if all(fields.get(k) == v for k, v in r[1].items()):
                if best is None or r[0] > best[0]:
                    best = r
        return best


def fields_of(data):
    pkt = packet.Packet(data)
    eth = pkt.get_protocol(ethernet.ethernet)
    f = {"eth_type": eth.ethertype, "eth_src": eth.src, "eth_dst": eth.dst}
    ip = pkt.get_protocol(ipv4.ipv4)
    if ip:
        f.update(ipv4_src=ip.src, ipv4_dst=ip.dst, ip_proto=ip.proto)
        t = pkt.get_protocol(tcp.tcp)
        u = pkt.get_protocol(udp.udp)
        if t:
            f.update(tcp_src=t.src_port, tcp_dst=t.dst_port)
        if u:
            f.update(udp_src=u.src_port, udp_dst=u.dst_port)
    return pkt, f


class Net:
    def __init__(self, app):
        self.app = app
        self.sw = {n: FakeSwitch(self, n, d[0]) for n, d in spec.SWITCHES.items()}
        self.by_dpid = {s.id: s for s in self.sw.values()}
        self.host_port = {}
        self.inbox = {h: [] for h in spec.HOSTS}
        self.packet_ins = 0
        nextp = {n: 1 for n in self.sw}
        for a, b, *_ in spec.SWITCH_LINKS:             # same port numbering as Mininet
            pa, pb = nextp[a], nextp[b]
            nextp[a] += 1
            nextp[b] += 1
            self.sw[a].ports[pa] = ("sw", b, pb)
            self.sw[b].ports[pb] = ("sw", a, pa)
        for h, (_ip, _mac, s, _r) in spec.HOSTS.items():
            p = nextp[s]
            nextp[s] += 1
            self.sw[s].ports[p] = ("host", h)
            self.host_port[h] = (s, p)
        for s in self.sw.values():
            s.port_up = {p: True for p in s.ports}

    # -- controller bootstrap
    def connect(self):
        for s in self.sw.values():
            self.app.on_switch_features(NS(msg=NS(datapath=s)))
            self.app.on_state_change(NS(datapath=s, state=campus_router.MAIN_DISPATCHER))
            ports = [NS(port_no=p) for p in s.ports]
            self.app.on_switch_enter(topo_event.EventSwitchEnter(NS(dp=s, ports=ports)))
        for s in self.sw.values():
            for p, peer in s.ports.items():
                if peer[0] == "sw":
                    self.link_event(s.name, p, peer[1], peer[2], add=True)

    def link_event(self, a, pa, b, pb, add):
        link = NS(src=NS(dpid=self.sw[a].id, port_no=pa), dst=NS(dpid=self.sw[b].id, port_no=pb))
        if add:
            self.app.on_link_add(topo_event.EventLinkAdd(link))
        else:
            self.app.on_link_delete(topo_event.EventLinkDelete(link))

    def port_of(self, a, b):
        return next(p for p, peer in self.sw[a].ports.items() if peer[:2] == ("sw", b))

    def set_link(self, a, b, up):
        pa, pb = self.port_of(a, b), self.port_of(b, a)
        self.sw[a].port_up[pa] = self.sw[b].port_up[pb] = up
        if not up:
            for s, p in ((a, pa), (b, pb)):
                desc = NS(port_no=p, state=ofp.OFPPS_LINK_DOWN, config=0)
                self.app.on_port_status(NS(msg=NS(datapath=self.sw[s],
                                                  reason=ofp.OFPPR_MODIFY, desc=desc)))
        else:
            self.link_event(a, pa, b, pb, add=True)
            self.link_event(b, pb, a, pa, add=True)

    # -- forwarding
    def emit(self, sw, port, data, hops=0):
        if hops > 40:
            raise AssertionError("forwarding loop")
        if not sw.port_up.get(port, False):
            return
        peer = sw.ports[port]
        if peer[0] == "host":
            self.inbox[peer[1]].append(data)
        else:
            self.receive(self.sw[peer[1]], peer[2], data, hops + 1)

    def receive(self, sw, in_port, data, hops=0):
        pkt, f = fields_of(data)
        if f["eth_type"] == ether_types.ETH_TYPE_IP:
            self.trail.append(sw.name)
        rule = sw.lookup(f)
        if rule is None:
            return
        out = rule[2]
        if out == ofp.OFPP_CONTROLLER:
            self.packet_ins += 1
            msg = NS(datapath=sw, match={"in_port": in_port}, data=data)
            self.app.on_packet_in(NS(msg=msg))
        elif out is not None:
            self.emit(sw, out, data, hops)

    def send(self, host, data):
        self.trail = []
        s, p = self.host_port[host]
        self.receive(self.sw[s], p, data)
        return list(self.trail)


# ------------------------------------------------------------------ packets
def H(name):
    ip, mac, *_ = spec.HOSTS[name]
    return ip, mac


def arp_request(src, dst):
    sip, smac = H(src)
    dip, _ = H(dst)
    p = packet.Packet()
    p.add_protocol(ethernet.ethernet(dst="ff:ff:ff:ff:ff:ff", src=smac,
                                     ethertype=ether_types.ETH_TYPE_ARP))
    p.add_protocol(arp.arp(opcode=arp.ARP_REQUEST, src_mac=smac, src_ip=sip,
                           dst_mac="00:00:00:00:00:00", dst_ip=dip))
    p.serialize()
    return p.data


def ip_packet(src, dst, proto="tcp", sport=40000, dport=80):
    sip, smac = H(src)
    dip, dmac = H(dst)
    p = packet.Packet()
    p.add_protocol(ethernet.ethernet(dst=dmac, src=smac, ethertype=ether_types.ETH_TYPE_IP))
    if proto == "icmp":
        p.add_protocol(ipv4.ipv4(src=sip, dst=dip, proto=1))
        p.add_protocol(icmp.icmp(data=icmp.echo(id_=1, seq=1)))
    elif proto == "udp":
        p.add_protocol(ipv4.ipv4(src=sip, dst=dip, proto=17))
        p.add_protocol(udp.udp(src_port=sport, dst_port=dport))
    else:
        p.add_protocol(ipv4.ipv4(src=sip, dst=dip, proto=6))
        p.add_protocol(tcp.tcp(src_port=sport, dst_port=dport))
    p.serialize()
    return p.data


# -------------------------------------------------------------------- tests
PASS = []


def check(cond, what):
    if not cond:
        raise AssertionError(what)
    PASS.append(what)
    print("  ok  " + what)


def fresh():
    app_manager.AppManager._instance = None
    app = campus_router.CampusRouter()
    app.rest.httpd.server_close()
    net = Net(app)
    net.connect()
    return app, net


def names(app, dpids):
    return [campus_router.sw_name(d) for d in dpids]


def learn_all(net):
    names = list(spec.HOSTS)
    for i, h in enumerate(names):               # every host announces itself once
        other = names[(i + 1) % len(names)]
        net.send(h, arp_request(h, other))
    for h in spec.HOSTS:
        net.inbox[h].clear()


def flow_for(app, src, dst, dport):
    for f in app.flows.values():
        if f["src_ip"] == H(src)[0] and f["dst_ip"] == H(dst)[0] and f["dport"] == dport:
            return f
    return None


def test_discovery_and_arp():
    print("discovery + ARP")
    app, net = fresh()
    snap = app.topo.snapshot()
    check(snap["counts"]["switches"] == 11, "11 switches discovered")
    check(snap["counts"]["links_up"] == 2 * len(spec.SWITCH_LINKS), "all directed links up")
    net.send("h1", arp_request("h1", "h3"))
    check(len(net.inbox["h3"]) == 1, "unknown-target ARP reaches h3 exactly once (no storm)")
    check(all(len(net.inbox[h]) <= 1 for h in spec.HOSTS), "flood is controller-driven, single copy")
    for h in spec.HOSTS:
        net.inbox[h].clear()
    # h3 replies -> controller delivers it straight to h1
    p = packet.Packet()
    p.add_protocol(ethernet.ethernet(dst=H("h1")[1], src=H("h3")[1], ethertype=ether_types.ETH_TYPE_ARP))
    p.add_protocol(arp.arp(opcode=arp.ARP_REPLY, src_mac=H("h3")[1], src_ip=H("h3")[0],
                           dst_mac=H("h1")[1], dst_ip=H("h1")[0]))
    p.serialize()
    net.send("h3", p.data)
    check(len(net.inbox["h1"]) == 1, "ARP reply delivered to h1")
    net.send("h2", arp_request("h2", "h3"))
    reply = packet.Packet(net.inbox["h2"][-1]).get_protocol(arp.arp)
    check(reply.opcode == arp.ARP_REPLY and reply.src_mac == H("h3")[1],
          "proxy ARP: controller answers for known h3")
    check(len(app.topo.hosts) == 3, "3 hosts learned on edge ports only")


def test_baseline_paths():
    print("baseline policy")
    app, net = fresh()
    app.set_mode(policies.BASELINE)
    learn_all(net)
    t1 = net.send("h1", ip_packet("h1", "srv_bulk", sport=40001, dport=5201))
    check(len(net.inbox["srv_bulk"]) == 1, "first packet delivered via packet-out + rules")
    t2 = net.send("h1", ip_packet("h1", "srv_bulk", sport=40001, dport=5201))
    check(len(net.inbox["srv_bulk"]) == 2 and t2 == ["a1", "d1", "c1", "dc"],
          "second packet forwarded purely by installed rules along a1-d1-c1-dc")
    pins = net.packet_ins
    net.send("h2", ip_packet("h2", "srv_bulk", sport=40002, dport=5202))
    f1, f2 = flow_for(app, "h1", "srv_bulk", 5201), flow_for(app, "h2", "srv_bulk", 5202)
    check(f1["path"] == f2["path"], "baseline: two bulk flows share the same shortest path")
    net.send("h2", ip_packet("h2", "srv_bulk", sport=40002, dport=5202))
    check(net.packet_ins == pins + 1, "one packet-in per new flow")
    del t1


def test_load_aware_paths():
    print("load-aware policy")
    app, net = fresh()
    app.set_mode(policies.LOAD_AWARE)
    learn_all(net)
    net.send("h1", ip_packet("h1", "srv_bulk", sport=40001, dport=5201))
    net.send("h2", ip_packet("h2", "srv_bulk", sport=40002, dport=5202))
    f1, f2 = flow_for(app, "h1", "srv_bulk", 5201), flow_for(app, "h2", "srv_bulk", 5202)
    check(f1["cls"] == "bulk" and f2["cls"] == "bulk", "iperf3 ports classified as bulk")
    check(f1["path"][1] != f2["path"][1],
          "load-aware: 2nd bulk flow uses the other uplink (%s vs %s)" %
          ("-".join(names(app, f1["path"])), "-".join(names(app, f2["path"]))))
    t = net.send("h2", ip_packet("h2", "srv_bulk", sport=40002, dport=5202))
    check(t == names(app, f2["path"]), "data plane follows the chosen path")
    net.send("h1", ip_packet("h1", "srv_web", proto="icmp"))
    fi = flow_for(app, "h1", "srv_web", 0)
    check(fi["cls"] == "interactive", "ICMP classified interactive")
    # mark both bulk flows as heavy and the a1 uplinks as busy
    for f in (f1, f2):
        f["rate_mbps"], f["created"] = 18.0, 0
    for e in policies.path_edges(f1["path"]) + policies.path_edges(f2["path"]):
        app.topo.links[e].util_mbps = app.topo.links[e].capacity * 0.9
    net.send("h3", ip_packet("h3", "srv_web", sport=40003, dport=80))
    fw = flow_for(app, "h3", "srv_web", 80)
    used = set(policies.path_edges(f1["path"]) + policies.path_edges(f2["path"]))
    check(not used.intersection(policies.path_edges(fw["path"])),
          "interactive flow avoids links carrying bulk traffic (%s)" % "-".join(names(app, fw["path"])))


def test_failure_recovery():
    print("link failure recovery")
    for mode in policies.MODES:
        app, net = fresh()
        app.set_mode(mode)
        learn_all(net)
        net.send("h1", ip_packet("h1", "srv_bulk", sport=40001, dport=5201))
        f = flow_for(app, "h1", "srv_bulk", 5201)
        before = names(app, f["path"])
        a, b = before[0], before[1]
        net.set_link(a, b, up=False)
        after = names(app, f["path"])
        check(b not in after[1:2] and f["reroutes"] == 1,
              "[%s] flow rerouted off %s-%s: %s -> %s" % (mode, a, b, "-".join(before), "-".join(after)))
        pins = net.packet_ins
        t = net.send("h1", ip_packet("h1", "srv_bulk", sport=40001, dport=5201))
        check(t == after and net.packet_ins == pins,
              "[%s] traffic flows on new path with no controller involvement" % mode)
        ev = [e for e in app.event_log if e["type"] == "link_down"]
        check(len(ev) == 1 and ev[0]["detected_by"] == "port_status" and ev[0]["rerouted"] == 1,
              "[%s] one link_down event (port_status, 1 flow rerouted, %.2f ms)" % (mode, ev[0]["reroute_ms"]))
        stale = [r for r in net.sw[b].rules if r[3] == f["id"]]
        check(stale and b not in after, "[%s] old-path rule on %s kept during drain window" % (mode, b))
        app.expire_old_rules(now=time.time() + 5)
        stale = [r for r in net.sw[b].rules if r[3] == f["id"]]
        check(not stale, "[%s] old-path rule removed from %s after draining" % (mode, b))
        # LLDP delete afterwards must be a no-op
        net.link_event(a, net.port_of(a, b), b, net.port_of(b, a), add=False)
        check(len([e for e in app.event_log if e["type"] == "link_down"]) == 1,
              "[%s] duplicate LLDP delete ignored" % mode)
        net.set_link(a, b, up=True)
        check(app.topo.links[(net.sw[a].id, net.sw[b].id)].up, "[%s] link restored via LLDP" % mode)


def test_rebalance():
    print("rebalance after restore")
    app, net = fresh()
    app.set_mode(policies.LOAD_AWARE)
    learn_all(net)
    net.set_link("a1", "d2", up=False)                     # only a1-d1 left
    net.send("h1", ip_packet("h1", "srv_bulk", sport=40001, dport=5201))
    net.send("h2", ip_packet("h2", "srv_bulk", sport=40002, dport=5202))
    f1, f2 = flow_for(app, "h1", "srv_bulk", 5201), flow_for(app, "h2", "srv_bulk", 5202)
    check(f1["path"][1] == f2["path"][1] == spec.SWITCHES["d1"][0], "both bulk flows forced onto a1-d1")
    for f in (f1, f2):
        f["rate_mbps"], f["created"], f["moved_at"] = 10.0, 0, 0
    net.set_link("a1", "d2", up=True)                      # triggers a rebalance check
    check(f1["path"][1] != f2["path"][1], "one bulk flow moved to the restored a1-d2 uplink")
    check(any(e["type"] == "rebalance" for e in app.event_log), "rebalance event logged")
    moved = f1 if f1["reroutes"] else f2
    left = moved["prev_path"]
    for e in policies.path_edges(moved["path"]):          # make the new path look congested
        app.topo.links[e].util_mbps = 19.0
    moved["moved_at"] = time.time() - 20                   # past the normal hold-down
    app.rebalance()
    check(moved["path"] != left, "anti-flapping: no move back to the path it just left")


def test_unreachable():
    print("partition")
    app, net = fresh()
    learn_all(net)
    net.send("h1", ip_packet("h1", "srv_bulk", sport=40001, dport=5201))
    net.set_link("a1", "d1", up=False)
    net.set_link("a1", "d2", up=False)
    check(flow_for(app, "h1", "srv_bulk", 5201) is None, "flow dropped when a1 is isolated")
    ev = [e for e in app.event_log if e["type"] == "link_down"]
    check(sum(e["unreachable"] for e in ev) == 1, "unreachable flow reported")


def test_api():
    print("REST payloads")
    app, net = fresh()
    learn_all(net)
    net.send("h1", ip_packet("h1", "srv_bulk", sport=40001, dport=5201))
    import json
    json.dumps(app.api_topology())
    flows = app.api_flows()["flows"]
    check(flows and flows[0]["path_names"][0] == "a1", "api_flows serialisable with path names")
    check(len(app.api_topology()["hosts"]) == len(spec.HOSTS), "api_topology lists all hosts")
    ok, _ = app.set_mode("nonsense")
    check(not ok, "invalid policy rejected")
    n = app.flush_flows()
    check(n == 1 and not app.flows, "flush clears flows")


def test_transit_no_hijack():
    print("in-flight packets after a reroute (packet-in storm regression)")
    app, net = fresh()
    app.set_mode(policies.LOAD_AWARE)
    learn_all(net)
    pkt = ip_packet("h1", "srv_bulk", sport=40001, dport=5201)
    net.send("h1", pkt)
    f = flow_for(app, "h1", "srv_bulk", 5201)
    old = names(app, f["path"])
    f["rate_mbps"], f["created"] = 15.0, 0
    other = "d2" if old[1] == "d1" else "d1"
    app.topo.links[(net.sw["a1"].id, net.sw[old[1]].id)].util_mbps = 19.5
    app._recompute(f, reason="test")
    new = names(app, f["path"])
    check(new[1] == other, "flow moved %s -> %s" % ("-".join(old), "-".join(new)))
    # a packet that was queued on the old a1->old[1] link reaches old[1] now
    stray_port = net.port_of(old[1], "a1")
    before = len(net.inbox["srv_bulk"])
    pins = net.packet_ins
    net.receive(net.sw[old[1]], stray_port, pkt)
    check(len(net.inbox["srv_bulk"]) == before + 1 and net.packet_ins == pins,
          "queued packet drains through kept old-path rule (no packet-in)")
    app.expire_old_rules(now=time.time() + 5)
    for _ in range(20):                      # a burst of late stragglers after the drain
        net.receive(net.sw[old[1]], stray_port, pkt)
    check(names(app, f["path"]) == new and f["reroutes"] == 1,
          "stragglers at a transit switch never rewrite the flow")
    check(len(net.inbox["srv_bulk"]) == before + 21, "stragglers still delivered via packet-out")
    pins = net.packet_ins
    t = net.send("h1", pkt)
    check(t == new and net.packet_ins == pins, "ingress rules intact, no further packet-ins")


def test_iperf_control_channels():
    print("iperf3 control + data connections")
    app, net = fresh()
    app.set_mode(policies.LOAD_AWARE)
    learn_all(net)
    net.send("h1", ip_packet("h1", "srv_bulk", sport=40000, dport=5201))   # control
    net.send("h1", ip_packet("h1", "srv_bulk", sport=40001, dport=5201))   # data
    c1, d1 = flow_for_port(app, 40000), flow_for_port(app, 40001)
    c1["created"] -= 3                                                     # 3 s later:
    d1["created"] -= 3
    d1["rate_mbps"] = 18.0                                                 # data is busy
    net.send("h2", ip_packet("h2", "srv_bulk", sport=40010, dport=5202))   # h2 control
    net.send("h2", ip_packet("h2", "srv_bulk", sport=40011, dport=5202))   # h2 data
    d2 = flow_for_port(app, 40011)
    check(d1["path"][1] != d2["path"][1], "the two data connections use different uplinks "
          "(%s vs %s)" % ("-".join(names(app, d1["path"])), "-".join(names(app, d2["path"]))))


def flow_for_port(app, sport):
    return next(f for f in app.flows.values() if f["sport"] == sport)


def test_protect_interactive():
    print("interactive protection")
    app, net = fresh()
    app.set_mode(policies.LOAD_AWARE)
    learn_all(net)
    net.send("h4", ip_packet("h4", "srv_web", proto="icmp"))
    ping = flow_for(app, "h4", "srv_web", 0)
    ping["moved_at"] = 0
    net.send("h3", ip_packet("h3", "srv_bulk", sport=40000, dport=5203))   # control
    net.send("h3", ip_packet("h3", "srv_bulk", sport=40001, dport=5203))   # data
    ctl, data = flow_for_port(app, 40000), flow_for_port(app, 40001)
    # one second later the stats show which connection really carries data
    ctl["created"] -= 3
    data["created"] -= 3
    data["rate_mbps"] = 18.0
    for e in policies.path_edges(data["path"]):
        app.topo.links[e].util_mbps = 18.0
    app.protect_all()
    shared = set(policies.path_edges(ping["path"])) & set(policies.path_edges(data["path"]))
    check(not shared, "ping %s shares no link with bulk %s" % (
        "-".join(names(app, ping["path"])), "-".join(names(app, data["path"]))))
    t = net.send("h4", ip_packet("h4", "srv_web", proto="icmp"))
    check(t == names(app, ping["path"]), "ping forwarded on its protected path")


def flow_stats_of(sw):
    """What a real switch would answer to a flow-stats request."""
    out = []
    for prio, match, port, cookie, flags, idle, added in sw.rules:
        acts = [parser.OFPActionOutput(port)] if port is not None else []
        inst = [parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, acts)] if acts else []
        out.append(parser.OFPFlowStats(table_id=0, duration_sec=max(1, int(time.time() - added)),
                                       duration_nsec=0,
                                       priority=prio, idle_timeout=idle, hard_timeout=0, flags=flags,
                                       cookie=cookie, packet_count=7, byte_count=700,
                                       match=parser.OFPMatch(**match), instructions=inst))
    return out


def test_device_details():
    print("device details (hover card)")
    app, net = fresh()
    learn_all(net)
    net.send("h1", ip_packet("h1", "srv_bulk", sport=40001, dport=5201))
    f = flow_for(app, "h1", "srv_bulk", 5201)
    sw = net.sw["a1"]
    app.on_flow_stats(NS(msg=NS(datapath=sw, body=flow_stats_of(sw))))
    info = app.api_switch("a1")
    flows = [r for r in info["table"] if r["kind"] == "flow"]
    nxt = names(app, f["path"])[1]
    check(any(r["dst"] == "srv_bulk" and r["next_hop"] == nxt and r["cls"] == "bulk"
              and r["service"] == "tcp/5201" for r in flows),
          "a1 forwarding table: srv_bulk via %s (bulk, tcp/5201)" % nxt)
    sysrules = {r["rule"] for r in info["table"] if r["kind"] == "system"}
    check({"anything else", "IPv6"} <= sysrules, "system rules described (table-miss, IPv6 drop)")
    peers = {p["peer"] for p in info["ports"]}
    check({"d1", "d2", "h1", "h2"} <= peers, "ports show neighbours d1, d2, h1, h2")
    check(info["type"] == "switch" and app.api_switch("c1")["type"] == "router",
          "device types: a1 switch, c1 router")
    check(info["packet_ins"] > 0 and info["flows_through"] >= 1, "counters filled")


def test_host_leaves():
    print("PC unplugged")
    app, net = fresh()
    learn_all(net)
    net.send("h8", ip_packet("h8", "srv_web", proto="icmp"))
    net.send("srv_web", ip_packet("srv_web", "h8", proto="icmp"))
    check(len([f for f in app.flows.values() if "10.0.0.8" in (f["src_ip"], f["dst_ip"])]) == 2,
          "two flows to/from h8")
    s, p = net.host_port["h8"]
    desc = NS(port_no=p, state=ofp.OFPPS_LINK_DOWN, config=0)
    app.on_port_status(NS(msg=NS(datapath=net.sw[s], reason=ofp.OFPPR_DELETE, desc=desc)))
    check(app.topo.host_by_ip("10.0.0.8") == (None, None), "h8 forgotten")
    check(not [f for f in app.flows.values() if "10.0.0.8" in (f["src_ip"], f["dst_ip"])],
          "its flows removed")
    check(not [r for sw in net.sw.values() for r in sw.rules if r[1].get("ipv4_dst") == "10.0.0.8"
               or r[1].get("ipv4_src") == "10.0.0.8"], "its rules deleted on every switch")
    check(p not in app.topo.switches[net.sw[s].id], "port removed from %s" % s)
    ev = [e for e in app.event_log if e["type"] == "host_left"]
    check(len(ev) == 1 and ev[0]["host"] == "h8", "host_left event")


def test_topology_reload():
    print("deployed topology picked up")
    import json
    import campus_spec
    import topo_doc
    ring = topo_doc.load(os.path.join(topo_doc.TEMPLATES, "ring.json"))
    with open(topo_doc.ACTIVE_FILE, "w") as fh:
        json.dump(ring, fh)
    os.utime(topo_doc.ACTIVE_FILE, (time.time() + 5, time.time() + 5))
    check(campus_spec.maybe_reload() and "r1" in campus_spec.SWITCHES, "ring loaded from active file")
    check(campus_spec.link_capacity(campus_spec.SWITCHES["r1"][0], campus_spec.SWITCHES["r2"][0]) == 20,
          "capacities from the deployed design")
    os.remove(topo_doc.ACTIVE_FILE)
    check(campus_spec.maybe_reload() and "c1" in campus_spec.SWITCHES, "falls back to campus")


def test_openflow_log():
    print("OpenFlow message log (dashboard event list)")
    app, net = fresh()
    msgs = app.api_of(0)["msgs"]
    hs = [m for m in msgs if m["type"] == "FEATURES_REPLY"]
    check(len(hs) == 11 and all(m.get("action") for m in hs),
          "handshake logged for 11 switches, with the controller's answer")
    miss = [m for m in msgs if m["type"] == "FLOW_MOD" and m["priority"] == 0]
    check(len(miss) == 11 and miss[0]["action"] == "send to controller", "table-miss rule per switch")
    learn_all(net)
    seq = app.oflog.seq
    net.send("h1", arp_request("h1", "h3"))
    new = app.api_of(seq)["msgs"]
    pin = new[0]
    check(pin["type"] == "PACKET_IN" and pin["proto"] == "ARP" and pin["sw"] == "a1"
          and pin["peer"] == "h1" and "proxy ARP" in pin.get("action", ""),
          "ARP request: PACKET_IN from a1 (from h1), answered by proxy ARP")
    po = [m for m in new if m["type"] == "PACKET_OUT"]
    check(len(po) == 1 and po[0]["sw"] == "a1" and po[0]["next"] == "h1" and po[0]["arp_op"] == "reply"
          and po[0]["cause"] == pin["seq"], "proxy reply: one PACKET_OUT back to h1, caused by it")
    seq = app.oflog.seq
    net.send("h1", ip_packet("h1", "srv_bulk", sport=40001, dport=5201))
    new = app.api_of(seq)["msgs"]
    f = flow_for(app, "h1", "srv_bulk", 5201)
    kinds = [m["type"] for m in new]
    check(kinds[0] == "PACKET_IN" and kinds[1] == "ROUTE" and kinds[-1] == "PACKET_OUT",
          "new flow: PACKET_IN -> ROUTE -> FLOW_MODs -> PACKET_OUT (%s)" % ",".join(kinds))
    mods = [m["sw"] for m in new if m["type"] == "FLOW_MOD"]
    check(mods == list(reversed(names(app, f["path"]))), "rules sent egress first: %s" % mods)
    check(all(m.get("cause") == new[0]["seq"] for m in new[1:]), "all caused by that packet-in")
    check(new[1]["path"] == names(app, f["path"]) and new[1]["cls"] == "bulk"
          and new[1]["why"] == "new flow", "ROUTE has path, class and reason")
    seq = app.oflog.seq
    a, b = names(app, f["path"])[:2]
    net.set_link(a, b, False)
    new = app.api_of(seq)["msgs"]
    ps = [m for m in new if m["type"] == "PORT_STATUS"]
    check(ps and ps[0]["state"] == "down" and "rerouted" in ps[0].get("action", ""),
          "PORT_STATUS down logged with the reroute decision")
    check(any(m["type"] == "ROUTE" and m["why"] == "link failure" and m["old_path"] for m in new),
          "failure reroute logged as ROUTE with old path")
    sw = net.sw["a1"]
    app.on_flow_stats(NS(msg=NS(datapath=sw, body=flow_stats_of(sw))))
    info = app.api_switch("a1")
    check(any("priority=0 actions=CONTROLLER:65535" in r["ofctl"] for r in info["table"]),
          "dump-flows text: table-miss -> CONTROLLER")
    check(info["openflow"]["messages"]["in"].get("PACKET_IN", 0) >= 2
          and info["ports"][0]["name"].startswith("a1-eth"), "per-device message counters + port names")
    c = app.api_controller()
    check(c["by_type"]["out"].get("FLOW_MOD", 0) > 20 and c["connected"] and c["listen"] == "tcp:6653",
          "controller summary with message totals")
    import json
    json.dumps(app.api_of(0))


def test_rest_guards():
    print("REST API guards")
    import json
    import threading
    import urllib.error
    import urllib.request
    import topo_doc
    app_manager.AppManager._instance = None
    app = campus_router.CampusRouter()
    threading.Thread(target=app.rest.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:18099"

    def call(path, body=None, headers=None):
        req = urllib.request.Request(base + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    code, d = call("/api/design")
    check(code == 200 and d["doc"]["name"] == "Campus" and "ring" in d["templates"],
          "GET /api/design returns deployed doc + templates")
    check(call("/api/policy", {"mode": "baseline"})[0] == 403, "POST without X-Campus header refused")
    check(call("/api/policy", {"mode": "baseline"}, {"X-Campus": "1", "Host": "evil.example:18099"})[0] == 403,
          "POST with foreign Host header refused (DNS rebinding)")
    check(call("/api/policy", {"mode": "load_aware"}, {"X-Campus": "1", "Host": "172.20.1.5:18099"})[0] == 200,
          "IP-address Host accepted (dashboard via WSL/LAN address)")
    check(call("/api/design", headers={"Host": "172.20.1.5:9999"})[0] == 403, "wrong port refused")
    doc = topo_doc.load(topo_doc.CAMPUS_FILE)
    doc["nodes"].append({"id": "h9", "type": "pc", "x": 100, "y": 560})
    doc["links"].append({"a": "h9", "b": "a1"})
    code, d = call("/api/design/check", {"topology": doc}, {"X-Campus": "1"})
    check(code == 200 and d["plan"]["add"] == ["h9"] and not d["plan"]["rebuild"],
          "design check: +h9 applies live (%s)" % d["plan"]["summary"])
    doc["nodes"].append({"id": "h10", "type": "pc"})
    code, d = call("/api/design/check", {"topology": doc}, {"X-Campus": "1"})
    check(code == 400 and any("h10" in p for p in d["problems"]), "unconnected PC reported")
    code, d = call("/api/lab/state")
    check(code == 503 and d["error"] == "lab_offline", "lab offline reported as 503")
    code, d = call("/api/switch/c1")
    check(code == 200 and d["type"] == "router", "GET /api/switch/c1")
    code, d = call("/api/of?since=0&chatter=0")
    check(code == 200 and "msgs" in d and d["seq"] >= 0, "GET /api/of")
    app.rest.httpd.shutdown()
    app.rest.httpd.server_close()


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.WARNING)
    for t in (test_discovery_and_arp, test_baseline_paths, test_load_aware_paths,
              test_failure_recovery, test_rebalance, test_unreachable, test_api,
              test_transit_no_hijack, test_iperf_control_channels, test_protect_interactive,
              test_device_details, test_host_leaves, test_topology_reload, test_openflow_log,
              test_rest_guards):
        t()
    print("\nALL %d CHECKS PASSED" % len(PASS))
