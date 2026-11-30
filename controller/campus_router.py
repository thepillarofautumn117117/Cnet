"""Campus SDN controller app (os-ken / Ryu API, OpenFlow 1.3).

Responsibilities
  * topology discovery   - LLDP link events + switch/port events -> TopoGraph
  * host learning / ARP  - proxy ARP from the controller, no flooding loops
  * path calculation     - policies.PathPolicy (baseline or load-aware, per class)
  * rule installation    - per-flow (5-tuple) rules, installed egress -> ingress
  * failure recovery     - port-down / link-delete -> reroute affected flows
  * monitoring           - port + flow stats every second (monitor.StatsMonitor)
  * rebalancing          - long-lived bulk flows move when a much wider path frees up
  * REST + dashboard     - rest_api.RestServer

Start with ./run_controller.sh (see controller/run.py).
"""
import collections
import json
import logging
import time
import urllib.error
import urllib.request

from os_ken import cfg
from os_ken.base import app_manager
from os_ken.controller import ofp_event
from os_ken.controller.handler import (CONFIG_DISPATCHER, DEAD_DISPATCHER,
                                       MAIN_DISPATCHER, set_ev_cls)
from os_ken.lib import hub
from os_ken.lib.packet import arp, ether_types, ethernet, ipv4, packet, tcp, udp
from os_ken.ofproto import ofproto_v1_3
from os_ken.topology import event as topo_event
from os_ken.topology.switches import LLDPPacket

import campus_spec as spec
import topo_doc
from monitor import StatsMonitor
from oflog import OFLog, describe_match, describe_packet
from policies import (BULK, INTERACTIVE, LOAD_AWARE, MODES, PROTO_NAMES, EdgeLoad,
                      PathPolicy, classify, path_edges)
from rest_api import RestServer
from topo_graph import OFPP_MAX, TopoGraph

LOG = logging.getLogger("campus.router")

CONF = cfg.CONF
CONF.register_cli_opts([
    cfg.StrOpt("policy", default=LOAD_AWARE, help="initial routing policy: baseline|load_aware"),
    cfg.StrOpt("rest-host", default="127.0.0.1", help="REST/dashboard bind address"),
    cfg.IntOpt("rest-port", default=8080, help="REST/dashboard port"),
    cfg.FloatOpt("stats-interval", default=1.0, help="seconds between stats polls"),
    cfg.IntOpt("flow-idle-timeout", default=10, help="idle timeout of per-flow rules (s)"),
    cfg.BoolOpt("rebalance", default=True, help="periodically move bulk flows in load_aware mode"),
    cfg.IntOpt("lab-port", default=8081, help="port of the Mininet lab agent (topology/lab.py)"),
], group="campus")

FLOW_PRIORITY = 100
IPV6_DROP_PRIORITY = 1
ARP_DEDUP_SECONDS = 1.0
REBALANCE_EVERY = 5.0       # s
REBALANCE_MIN_AGE = 3.0     # s a bulk flow must have lived before it may move
REBALANCE_HOLD = 10.0       # s between two moves of the same flow
REBALANCE_GAIN = 1.3        # new bottleneck must be 30% better (and +1 Mbps)
REBALANCE_RETURN_HOLD = 60.0  # s before a flow may move back to the path it just left
DRAIN_SECONDS = 2.0         # old-path rules stay this long after a reroute
PROTECT_MARGIN = 1.0        # interactive flow moves only if its cost drops by more
PROTECT_HOLD = 3.0          # s before the same interactive flow may move again


def sw_name(dpid):
    return spec.DPID_TO_NAME.get(dpid, "s%d" % dpid)


def host_name(ip):
    return spec.IP_TO_HOST.get(ip, ip)


WHY = {"new": "new flow", "failure": "link failure", "rebalance": "rebalance (wider path)",
       "protect_interactive": "keep interactive traffic off bulk links"}


# routine discovery chatter: in the dashboard's event list, but only --verbose in the terminal
QUIET_EVENTS = {"switch_enter", "link_discovered", "host_learned"}


def describe_event(e):
    """One short human line per event for the terminal."""
    t = e["type"]
    if t == "link_down":
        s = "x  link %s down: %d flow(s) rerouted in %.1f ms" % (
            e["link"], e["rerouted"], e["detect_to_install_ms"])
        return s + (", %d unreachable" % e["unreachable"] if e.get("unreachable") else "")
    if t == "link_up":
        return "+  link %s up" % e["link"]
    if t in ("rebalance", "protect_interactive"):
        what = "bulk" if t == "rebalance" else "interactive"
        return "~  %s flow %s moved %s -> %s" % (what, e["flow"], e["old_path"], e["new_path"])
    if t == "policy_change":
        return "*  policy %s -> %s" % (e["old"], e["new"])
    if t == "host_left":
        return "-  %s left (%s), %d flow(s) removed" % (e["host"], e["port"], e["flows"])
    if t == "host_learned":
        return "+  host %s at %s:%s" % (e["host"], e["switch"], e["port"])
    if t == "topology_complete":
        return "*  network discovered: %d devices, %d links" % (e["devices"], e["links"])
    if t == "deploy":
        return "*  deployed '%s': %s" % (e["name"], e["change"])
    if t == "controller_start":
        return "*  controller up, policy %s, dashboard %s" % (e["policy"], e["url"])
    return "%s %s" % (t, " ".join("%s=%s" % kv for kv in e.items() if kv[0] not in ("ts", "type")))


class CampusRouter(app_manager.OSKenApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        opts = CONF.campus
        self.topo = TopoGraph()
        self.lock = self.topo.lock               # one lock for all controller state
        self.policy = PathPolicy()
        self.mode = opts.policy if opts.policy in MODES else LOAD_AWARE
        self.idle_timeout = opts.flow_idle_timeout
        self.rebalance_enabled = opts.rebalance
        self.datapaths = {}
        self.flows = {}                          # 5-tuple key -> flow dict
        self.by_cookie = {}                      # cookie -> flow dict
        self.next_cookie = 1
        self.event_log = collections.deque(maxlen=500)
        self.arp_seen = {}
        self.pending_deletes = []                # (due, dpid, flow) old-path rules to drain
        self.tables = {}                         # dpid -> (ts, flow stats) for device details
        self.packet_ins = collections.Counter()  # dpid -> packet-ins seen
        self.port_down = set()                   # (dpid, port) reported down
        self.quiet_until = 0.0
        self.complete = False
        self.oflog = OFLog()                     # every OpenFlow message, for the dashboard
        self._trigger = None                     # message being handled (gets the decision)
        self.started = time.time()
        try:
            self.of_port = CONF.ofp_tcp_listen_port or 6653
        except cfg.NoSuchOptError:
            self.of_port = 6653
        self.lab_url = "http://127.0.0.1:%d" % opts.lab_port
        self.monitor = StatsMonitor(self.topo, opts.stats_interval)
        self.rest = RestServer(self, opts.rest_host, opts.rest_port)
        self.threads.append(hub.spawn(self._monitor_loop))
        self.threads.append(hub.spawn(self.rest.serve_forever))
        self.log_event("controller_start", policy=self.mode,
                       url="http://%s:%d/" % (opts.rest_host, opts.rest_port))

    # =================================================================== events
    def log_event(self, etype, **detail):
        entry = {"ts": time.time(), "type": etype}
        entry.update(detail)
        with self.lock:
            self.event_log.append(entry)
        text = describe_event(entry)
        (LOG.debug if etype in QUIET_EVENTS else LOG.info)("%s", text)
        return entry

    def quiet(self):
        """True while a deploy rebuilds the network (expected churn, no events)."""
        return time.time() < self.quiet_until

    # ======================================================= OpenFlow message log
    def of_in(self, dpid, mtype, **info):
        """Log a message from a switch; it becomes the trigger that gets the decision."""
        e = self.oflog.add(dpid, "in", mtype, sw=sw_name(dpid), **info)
        self._trigger = e
        return e

    def decide(self, text):
        """What the controller did about the message being handled (for the event list)."""
        t = self._trigger
        if t is not None:
            t["action"] = text if not t.get("action") else t["action"] + "; " + text

    def _send(self, dp, msg, mtype, **info):
        self.oflog.add(dp.id, "out", mtype, sw=sw_name(dp.id), **info)
        dp.send_msg(msg)

    def _peer(self, dpid, port):
        if port is None:
            return None
        try:
            port = int(port)
        except (TypeError, ValueError):
            return None
        if port >= OFPP_MAX:
            return None
        peer, _kind = self._port_peer(dpid, port)
        return peer

    # ============================================================ switch setup
    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def on_switch_features(self, ev):
        msg = ev.msg
        dp = msg.datapath
        ofp, parser = dp.ofproto, dp.ofproto_parser
        with self.oflog.batch():
            self.oflog.add(dp.id, "in", "HELLO", sw=sw_name(dp.id), version="1.3",
                           port=self.of_port)
            self.of_in(dp.id, "FEATURES_REPLY", dpid_hex=spec.dpid_str(dp.id),
                       n_tables=getattr(msg, "n_tables", 254),
                       n_buffers=getattr(msg, "n_buffers", 0))
            self.decide("installed the default rules: unknown packets → controller, IPv6 → drop")
            # table-miss -> controller (whole packet, no buffering)
            self.add_flow(dp, 0, parser.OFPMatch(),
                          [parser.OFPActionOutput(ofp.OFPP_CONTROLLER, ofp.OFPCML_NO_BUFFER)],
                          note="table-miss: ask the controller about anything unknown")
            # IPv6 is not used in this lab; drop ND/RS chatter in the data plane
            self.add_flow(dp, IPV6_DROP_PRIORITY,
                          parser.OFPMatch(eth_type=ether_types.ETH_TYPE_IPV6), [],
                          note="IPv6 is not used in this lab: drop it in the switch")
            self._trigger = None

    @set_ev_cls(ofp_event.EventOFPStateChange, [MAIN_DISPATCHER, DEAD_DISPATCHER])
    def on_state_change(self, ev):
        dp = ev.datapath
        with self.lock:
            if ev.state == MAIN_DISPATCHER:
                self.datapaths[dp.id] = dp
            elif ev.state == DEAD_DISPATCHER and dp.id in self.datapaths:
                del self.datapaths[dp.id]
                self.oflog.add(dp.id, "in", "DISCONNECTED", sw=sw_name(dp.id))

    @set_ev_cls(ofp_event.EventOFPEchoRequest, [CONFIG_DISPATCHER, MAIN_DISPATCHER])
    def on_echo(self, ev):
        dpid = ev.msg.datapath.id
        with self.oflog.batch():
            self.oflog.add(dpid, "in", "ECHO_REQUEST", sw=sw_name(dpid))
            self.oflog.add(dpid, "out", "ECHO_REPLY", sw=sw_name(dpid))   # os-ken answers it

    @set_ev_cls(ofp_event.EventOFPErrorMsg, [CONFIG_DISPATCHER, MAIN_DISPATCHER])
    def on_error(self, ev):
        msg = ev.msg
        self.oflog.add(msg.datapath.id, "in", "ERROR", sw=sw_name(msg.datapath.id),
                       err_type=getattr(msg, "type", None), code=getattr(msg, "code", None))

    # ===================================================== topology discovery
    @set_ev_cls(topo_event.EventSwitchEnter)
    def on_switch_enter(self, ev):
        sw = ev.switch
        self.topo.add_switch(sw.dp.id, [p.port_no for p in sw.ports])
        self.log_event("switch_enter", switch=sw_name(sw.dp.id), ports=len(sw.ports))

    @set_ev_cls(topo_event.EventSwitchLeave)
    def on_switch_leave(self, ev):
        dpid = ev.switch.dp.id
        with self.lock, self.oflog.batch():
            down = [k for k, l in self.topo.links.items() if dpid in k and l.up]
            self.topo.remove_switch(dpid)
            self.tables.pop(dpid, None)
            if self.quiet():
                return
            self.oflog.add(None, "ctl", "SWITCH_LOST", sw="controller", proto="OF",
                           switch=sw_name(dpid), links=len(down))
            self.log_event("switch_leave", switch=sw_name(dpid))
            self._reroute_after_failure(down, detected_by="switch_leave",
                                        t_detect=time.time())

    @set_ev_cls(topo_event.EventLinkAdd)
    def on_link_add(self, ev):
        s, d = ev.link.src, ev.link.dst
        with self.lock, self.oflog.batch():
            was_down = (s.dpid, d.dpid) in self.topo.links and \
                not self.topo.links[(s.dpid, d.dpid)].up
            if self.topo.add_link(s.dpid, s.port_no, d.dpid, d.port_no):
                kind = "link_up" if was_down else "link_discovered"
                self.oflog.add(None, "ctl", "LINK_UP" if was_down else "LINK_FOUND",
                               sw="controller", proto="LLDP",
                               a=sw_name(s.dpid), a_port=s.port_no,
                               b=sw_name(d.dpid), b_port=d.port_no)
                self.log_event(kind, link="%s-%s" % (sw_name(s.dpid), sw_name(d.dpid)))
                if was_down and self.mode == LOAD_AWARE:
                    self.rebalance(force_check=True)

    @set_ev_cls(topo_event.EventLinkDelete)
    def on_link_delete(self, ev):
        s, d = ev.link.src, ev.link.dst
        with self.oflog.batch():
            self.oflog.add(None, "ctl", "LINK_LOST", sw="controller", proto="LLDP",
                           a=sw_name(s.dpid), a_port=s.port_no,
                           b=sw_name(d.dpid), b_port=d.port_no)
            self.link_down(s.dpid, d.dpid, detected_by="lldp", t_detect=time.time())

    @set_ev_cls(ofp_event.EventOFPPortStatus, MAIN_DISPATCHER)
    def on_port_status(self, ev):
        t_detect = time.time()
        msg = ev.msg
        dpid = msg.datapath.id
        ofp = msg.datapath.ofproto
        port = msg.desc.port_no
        if port >= OFPP_MAX:
            return
        reason = {ofp.OFPPR_ADD: "added", ofp.OFPPR_DELETE: "deleted",
                  ofp.OFPPR_MODIFY: "modified"}.get(msg.reason, str(msg.reason))
        is_down = (msg.reason == ofp.OFPPR_DELETE
                   or msg.desc.state & ofp.OFPPS_LINK_DOWN
                   or msg.desc.config & ofp.OFPPC_PORT_DOWN)
        with self.lock, self.oflog.batch():
            self.of_in(dpid, "PORT_STATUS", proto="OF", port=port, reason=reason,
                       state="down" if is_down else "up", peer=self._peer(dpid, port))
            try:
                self._port_status(dpid, port, msg, ofp, is_down, t_detect)
            finally:
                self._trigger = None

    def _port_status(self, dpid, port, msg, ofp, is_down, t_detect):
        if msg.reason == ofp.OFPPR_ADD:
            self.topo.add_port(dpid, port)
            self.decide("new port noted; waiting for traffic or LLDP to see what is plugged in")
            return
        (self.port_down.add if is_down else self.port_down.discard)((dpid, port))
        if is_down:
            key = self.topo.link_at_port(dpid, port)
            if key:
                self.link_down(key[0], key[1], detected_by="port_status",
                               t_detect=t_detect, port="%s:%d" % (sw_name(dpid), port))
            else:
                self.host_port_gone(dpid, port)
            if msg.reason == ofp.OFPPR_DELETE:
                self.topo.remove_port(dpid, port)
        else:
            self.decide("port is up again; the link is used once LLDP confirms it")
        # port up: wait for LLDP to confirm the link (EventLinkAdd) before using it

    def host_port_gone(self, dpid, port):
        """A PC/server was unplugged: forget it and remove every flow to/from it."""
        with self.lock:
            gone = [(m, h) for m, h in self.topo.hosts.items()
                    if (h["dpid"], h["port"]) == (dpid, port)]
            for mac, host in gone:
                ip = host["ip"]
                dead = [f for f in self.flows.values() if ip in (f["src_ip"], f["dst_ip"])]
                for f in dead:
                    for d in f["path"]:
                        self.delete_flow_rule(d, f, reason="host unplugged")
                    self._drop_flow(f)
                self.topo.forget_host(mac)
                self.decide("%s was unplugged: forgot it and removed %d flow(s)"
                            % (host_name(ip), len(dead)))
                if not self.quiet():
                    self.log_event("host_left", host=spec.IP_TO_HOST.get(ip, ip),
                                   port="%s:%d" % (sw_name(dpid), port), flows=len(dead))

    # ========================================================= failure recovery
    def link_down(self, src, dst, detected_by, t_detect, **extra):
        with self.lock:
            changed = self.topo.set_link_state(src, dst, up=False)
            if not changed or self.quiet():
                return
            self._reroute_after_failure(changed, detected_by, t_detect, **extra)

    def _reroute_after_failure(self, dead_edges, detected_by, t_detect, **extra):
        dead = set()
        for s, d in dead_edges:
            dead.add((s, d))
            dead.add((d, s))
        if not dead:
            return
        t0 = time.time()
        affected = [f for f in self.flows.values()
                    if f["path"] and dead.intersection(path_edges(f["path"]))]
        rerouted, lost = [], []
        for f in affected:
            if self._recompute(f, reason="failure"):
                rerouted.append(f["id"])
            else:
                lost.append(f["id"])
        t1 = time.time()
        names = sorted({"%s-%s" % tuple(sorted((sw_name(s), sw_name(d)))) for s, d in dead})
        self.decide("link %s marked down: %d flow(s) rerouted%s in %.1f ms" % (
            ",".join(names), len(rerouted), ", %d unreachable" % len(lost) if lost else "",
            (t1 - t_detect) * 1000))
        self.log_event("link_down", link=",".join(names), detected_by=detected_by,
                       flows_affected=len(affected), rerouted=len(rerouted),
                       unreachable=len(lost),
                       reroute_ms=round((t1 - t0) * 1000, 2),
                       detect_to_install_ms=round((t1 - t_detect) * 1000, 2), **extra)
        # after the timed recovery: keep interactive flows off links bulk just moved onto
        for f in affected:
            if f["cls"] == BULK and self.flows.get(f["key"]) is f:
                self.protect_interactive(f)

    # =============================================================== packet-in
    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def on_packet_in(self, ev):
        msg = ev.msg
        dp = msg.datapath
        in_port = msg.match["in_port"]
        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocol(ethernet.ethernet)
        if eth is None or eth.ethertype == ether_types.ETH_TYPE_IPV6:
            return
        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            return self._log_lldp(dp, in_port, msg.data)
        reason = getattr(msg, "reason", dp.ofproto.OFPR_NO_MATCH)
        with self.lock, self.oflog.batch():
            self.packet_ins[dp.id] += 1
            info = describe_packet(msg.data, host_name)
            self.of_in(dp.id, "PACKET_IN", in_port=in_port, peer=self._peer(dp.id, in_port),
                       reason="no matching rule" if reason == dp.ofproto.OFPR_NO_MATCH
                       else "rule says: send to controller", **info)
            try:
                a = pkt.get_protocol(arp.arp)
                if a is not None:
                    return self.handle_arp(dp, in_port, eth, a, msg.data)
                ip = pkt.get_protocol(ipv4.ipv4)
                if ip is not None:
                    return self.handle_ipv4(dp, in_port, eth, ip, pkt, msg.data)
                self.decide("ignored (not ARP or IPv4)")
            finally:
                self._trigger = None

    def _log_lldp(self, dp, in_port, data):
        """LLDP probes are the controller's own discovery packets coming back:
        one sent out of switch A port x that arrives at switch B port y proves a link."""
        try:
            src_dpid, src_port = LLDPPacket.lldp_parse(data)
        except Exception:  # not one of ours
            src_dpid = src_port = None
        self.oflog.add(dp.id, "in", "LLDP", sw=sw_name(dp.id), proto="LLDP", in_port=in_port,
                       src_sw=sw_name(src_dpid) if src_dpid else None, src_port=src_port)

    # ----------------------------------------------------------------- ARP
    def handle_arp(self, dp, in_port, eth, a, data):
        now = time.time()
        key = (a.src_mac, a.dst_ip, a.opcode)
        seen = self.arp_seen.get(key)
        if seen and now - seen[0] < ARP_DEDUP_SECONDS and seen[1:] != (dp.id, in_port):
            self.decide("dropped: a copy of an ARP already handled (loop guard)")
            return  # a copy of an ARP we already flooded; never let it loop
        self.arp_seen[key] = (now, dp.id, in_port)
        if len(self.arp_seen) > 5000:
            self.arp_seen = {k: v for k, v in self.arp_seen.items() if now - v[0] < 10}

        if self.topo.learn_host(a.src_mac, a.src_ip, dp.id, in_port):
            self.decide("learned %s is at %s port %d" % (host_name(a.src_ip), sw_name(dp.id),
                                                         in_port))
            self.log_event("host_learned", host=spec.IP_TO_HOST.get(a.src_ip, a.src_ip),
                           switch=sw_name(dp.id), port=in_port)

        if a.opcode == arp.ARP_REQUEST:
            if a.src_ip == a.dst_ip:
                self.decide("gratuitous ARP: nothing to answer")
                return  # gratuitous ARP: learning was all we needed
            mac, _host = self.topo.host_by_ip(a.dst_ip)
            if mac:
                self.decide("proxy ARP: answered for %s (%s) itself, no broadcast"
                            % (host_name(a.dst_ip), mac))
                return self.send_arp_reply(dp, in_port, a, mac)
            self.decide("%s unknown yet: sent the request to every host port" % a.dst_ip)
            return self.flood_edges(data, exclude=(dp.id, in_port))

        if a.opcode == arp.ARP_REPLY:
            host = self.topo.hosts.get(a.dst_mac)
            if host:
                self.decide("delivered the reply to %s" % host_name(host["ip"]))
                return self.packet_out(self.datapaths.get(host["dpid"]), host["port"], data)
            self.decide("receiver unknown: sent the reply to every host port")
            return self.flood_edges(data, exclude=(dp.id, in_port))

    def send_arp_reply(self, dp, port, req, target_mac):
        reply = packet.Packet()
        reply.add_protocol(ethernet.ethernet(ethertype=ether_types.ETH_TYPE_ARP,
                                             dst=req.src_mac, src=target_mac))
        reply.add_protocol(arp.arp(opcode=arp.ARP_REPLY, src_mac=target_mac,
                                   src_ip=req.dst_ip, dst_mac=req.src_mac,
                                   dst_ip=req.src_ip))
        reply.serialize()
        self.packet_out(dp, port, reply.data)

    def flood_edges(self, data, exclude=None):
        """Controller-driven flood: only to host-facing ports of every switch."""
        for dpid, dp in list(self.datapaths.items()):
            for port in self.topo.edge_ports(dpid):
                if (dpid, port) != exclude:
                    self.packet_out(dp, port, data)

    # ---------------------------------------------------------------- IPv4
    def handle_ipv4(self, dp, in_port, eth, ip, pkt, data):
        if self.topo.learn_host(eth.src, ip.src, dp.id, in_port):
            self.decide("learned %s is at %s port %d" % (host_name(ip.src), sw_name(dp.id),
                                                         in_port))
            self.log_event("host_learned", host=spec.IP_TO_HOST.get(ip.src, ip.src),
                           switch=sw_name(dp.id), port=in_port)
        dst_mac, dst_host = self.topo.host_by_ip(ip.dst)
        if dst_host is None:
            # unknown destination: let it reach the hosts so it answers/ARPs
            self.decide("destination %s not known yet: sent to every host port" % ip.dst)
            return self.flood_edges(data, exclude=(dp.id, in_port))

        sport = dport = 0
        l4 = pkt.get_protocol(tcp.tcp) or pkt.get_protocol(udp.udp)
        if l4 is not None:
            sport, dport = l4.src_port, l4.dst_port
        key = (ip.src, ip.dst, ip.proto, sport, dport)

        flow = self.flows.get(key)
        if flow and flow["path"] and dp.id in flow["path"] and \
                flow["path"][-1] == dst_host["dpid"]:
            # rule missing on this hop (race/idle timeout): repair this hop only
            i = flow["path"].index(dp.id)
            out = self._hop_out_port(flow, i)
            if out is not None:
                self.decide("flow #%d already has a path; re-installed the missing rule here"
                            % flow["id"])
                self._install_hop(flow, i)
                return self.packet_out(dp, out, data)

        src_host = self.topo.hosts.get(eth.src)
        at_ingress = (src_host is not None and src_host["dpid"] == dp.id
                      and src_host["port"] == in_port)
        if not at_ingress:
            # Transit packet: still in flight on an old path after a reroute, or it
            # overtook its own rule installation. Flows are only (re)created at the
            # source's edge switch -- creating one here would hijack the flow and
            # delete the ingress rules (packet-in storm). Just forward this packet.
            self.decide("packet in transit (path just changed): forwarded it, no new rules")
            return self._forward_transit(dp, dst_host, data)

        flow = self.new_flow(key, eth.src, dst_mac, dp.id, dst_host["dpid"])
        if flow is None:
            self.decide("no path to %s: dropped" % host_name(ip.dst))
            return
        self.decide("new %s flow #%d: path %s, %d rule(s) installed, then sent the packet on"
                    % (flow["cls"], flow["id"], " → ".join(sw_name(d) for d in flow["path"]),
                       len(flow["path"])))
        self.packet_out(dp, self._hop_out_port(flow, 0), data)

    def _forward_transit(self, dp, dst_host, data):
        """Packet-out one stray packet one hop towards its destination (no rules)."""
        if dp.id == dst_host["dpid"]:
            return self.packet_out(dp, dst_host["port"], data)
        g = self.topo.graph()
        if dp.id not in g or dst_host["dpid"] not in g:
            return
        try:
            path = self.policy.baseline(g, dp.id, dst_host["dpid"])
        except Exception:  # no path (partitioned): drop
            return
        self.packet_out(dp, self.topo.out_port(path[0], path[1]), data)

    # ============================================================ flow handling
    def new_flow(self, key, src_mac, dst_mac, ingress, egress):
        src_ip, dst_ip, proto, sport, dport = key
        cls = classify(proto, sport, dport)
        g = self.topo.graph()
        load = EdgeLoad(self.flows.values())
        path, info = self.policy.select(self.mode, g, ingress, egress, cls, load)
        if path is None:
            LOG.warning("no path %s -> %s for %s", sw_name(ingress), sw_name(egress), key)
            return None
        old = self.flows.get(key)
        cookie = old["id"] if old else self._alloc_cookie()
        flow = {
            "id": cookie, "key": key, "src_ip": src_ip, "dst_ip": dst_ip,
            "proto": proto, "sport": sport, "dport": dport, "cls": cls,
            "src_mac": src_mac, "dst_mac": dst_mac, "path": path,
            "policy": self.mode, "metric": info, "created": time.time(),
            "moved_at": 0.0, "reroutes": 0, "rate_mbps": 0.0, "bytes": 0,
        }
        self.flows[key] = flow
        self.by_cookie[cookie] = flow
        self._log_route(flow, "new")
        self.install_path(flow, old_path=old["path"] if old else None)
        LOG.debug("flow %d %s %s:%d -> %s:%d [%s/%s] path %s", cookie, PROTO_NAMES.get(proto, proto),
                 src_ip, sport, dst_ip, dport, cls, self.mode,
                 "-".join(sw_name(d) for d in path))
        if cls == BULK:
            self.protect_interactive(flow)
        return flow

    def _alloc_cookie(self):
        c = self.next_cookie
        self.next_cookie += 1
        return c

    def _log_route(self, flow, why, old_path=None):
        """The controller's decision itself: which path, by which policy, and why."""
        self.oflog.add(None, "ctl", "ROUTE", sw="controller", flow=flow["id"],
                       proto={1: "ICMP", 6: "TCP", 17: "UDP"}.get(flow["proto"], "IP"),
                       cls=flow["cls"], policy=flow["policy"], why=WHY.get(why, why),
                       src=host_name(flow["src_ip"]), dst=host_name(flow["dst_ip"]),
                       path=[sw_name(d) for d in flow["path"]],
                       old_path=[sw_name(d) for d in old_path] if old_path else None,
                       metric=flow.get("metric"))

    def _match(self, parser, flow):
        kw = {"eth_type": ether_types.ETH_TYPE_IP, "ipv4_src": flow["src_ip"],
              "ipv4_dst": flow["dst_ip"], "ip_proto": flow["proto"]}
        if flow["proto"] == 6:
            kw.update(tcp_src=flow["sport"], tcp_dst=flow["dport"])
        elif flow["proto"] == 17:
            kw.update(udp_src=flow["sport"], udp_dst=flow["dport"])
        return parser.OFPMatch(**kw)

    def _hop_out_port(self, flow, i):
        path = flow["path"]
        if i < len(path) - 1:
            return self.topo.out_port(path[i], path[i + 1])
        _mac, host = self.topo.host_by_ip(flow["dst_ip"])
        return host["port"] if host else None

    def _install_hop(self, flow, i):
        dpid = flow["path"][i]
        dp = self.datapaths.get(dpid)
        out = self._hop_out_port(flow, i)
        if dp is None or out is None:
            return False
        ofp, parser = dp.ofproto, dp.ofproto_parser
        flags = ofp.OFPFF_SEND_FLOW_REM if i == 0 else 0
        n = len(flow["path"])
        self.add_flow(dp, FLOW_PRIORITY, self._match(parser, flow),
                      [parser.OFPActionOutput(out)], cookie=flow["id"],
                      idle_timeout=self.idle_timeout, flags=flags,
                      note="flow #%d, hop %d of %d%s" % (flow["id"], i + 1, n,
                                                         " (ingress)" if i == 0 else
                                                         " (egress)" if i == n - 1 else ""))
        return True

    def install_path(self, flow, old_path=None):
        """Install egress -> ingress so the first packets never meet a missing hop.
        Rules on switches that are only on the old path are removed after a short
        drain window, so packets already queued on the old path still get through
        (make-before-break) instead of bouncing to the controller."""
        path = flow["path"]
        for i in reversed(range(len(path))):
            self._install_hop(flow, i)
        due = time.time() + DRAIN_SECONDS
        for dpid in set(old_path or ()) - set(path):
            self.pending_deletes.append((due, dpid, flow))

    def expire_old_rules(self, now=None):
        """Delete drained old-path rules (called from the monitor loop)."""
        now = time.time() if now is None else now
        keep = []
        for due, dpid, flow in self.pending_deletes:
            if due > now:
                keep.append((due, dpid, flow))
                continue
            current = self.flows.get(flow["key"])
            if current and current["path"] and dpid in current["path"]:
                continue  # the flow has moved back through this switch
            self.delete_flow_rule(dpid, flow, reason="old path drained")
        self.pending_deletes = keep

    def delete_flow_rule(self, dpid, flow, reason="flow removed"):
        dp = self.datapaths.get(dpid)
        if dp is None:
            return
        ofp, parser = dp.ofproto, dp.ofproto_parser
        match = self._match(parser, flow)
        friendly, raw, proto = describe_match(dict(match.items()), host_name)
        self._send(dp, parser.OFPFlowMod(
            datapath=dp, command=ofp.OFPFC_DELETE_STRICT, priority=FLOW_PRIORITY,
            table_id=0, out_port=ofp.OFPP_ANY, out_group=ofp.OFPG_ANY,
            match=match), "FLOW_MOD", command="delete", priority=FLOW_PRIORITY,
            cookie=flow["id"], flow=flow["id"], match=friendly, ofctl=raw, proto=proto,
            note=reason)

    def _recompute(self, flow, reason):
        """Re-path an existing flow with the current policy. Returns True on success."""
        old_path = flow["path"]
        ingress, egress = old_path[0], old_path[-1]
        g = self.topo.graph()
        load = EdgeLoad(self.flows.values(), exclude=flow)
        path, info = self.policy.select(self.mode, g, ingress, egress, flow["cls"], load)
        if path is None:
            for dpid in old_path:
                self.delete_flow_rule(dpid, flow, reason="no path left")
            self._drop_flow(flow)
            return False
        # remembered only for rebalancer moves; a flow pushed off a failed link may go back
        flow["prev_path"] = old_path if reason == "rebalance" else None
        flow["path"], flow["metric"], flow["policy"] = path, info, self.mode
        flow["reroutes"] += 1
        flow["moved_at"] = time.time()
        self._log_route(flow, reason, old_path=old_path)
        self.install_path(flow, old_path=old_path)
        LOG.debug("reroute(%s) flow %d: %s -> %s", reason, flow["id"],
                 "-".join(sw_name(d) for d in old_path), "-".join(sw_name(d) for d in path))
        return True

    def _drop_flow(self, flow):
        self.flows.pop(flow["key"], None)
        self.by_cookie.pop(flow["id"], None)
        self.monitor.forget(flow["id"])

    @set_ev_cls(ofp_event.EventOFPFlowRemoved, MAIN_DISPATCHER)
    def on_flow_removed(self, ev):
        msg = ev.msg
        ofp = msg.datapath.ofproto
        dpid = msg.datapath.id
        why = {ofp.OFPRR_IDLE_TIMEOUT: "idle timeout", ofp.OFPRR_HARD_TIMEOUT: "hard timeout",
               ofp.OFPRR_DELETE: "deleted by the controller"}.get(msg.reason, str(msg.reason))
        with self.lock, self.oflog.batch():
            friendly, raw, proto = describe_match(dict(msg.match.items()), host_name)
            self.of_in(dpid, "FLOW_REMOVED", cookie=msg.cookie, flow=msg.cookie, reason=why,
                       match=friendly, ofctl=raw, proto=proto,
                       packets=getattr(msg, "packet_count", None),
                       bytes=getattr(msg, "byte_count", None),
                       duration=getattr(msg, "duration_sec", None))
            try:
                if msg.reason not in (ofp.OFPRR_IDLE_TIMEOUT, ofp.OFPRR_HARD_TIMEOUT):
                    return
                flow = self.by_cookie.get(msg.cookie)
                if flow and flow["path"] and flow["path"][0] == dpid:
                    self._drop_flow(flow)
                    self.decide("flow #%d ended (no packets for %ds); its other rules expire too"
                                % (msg.cookie, self.idle_timeout))
            finally:
                self._trigger = None

    # =============================================================== rebalance
    def rebalance(self, force_check=False):
        """Move a long-lived bulk flow to a clearly wider path (load_aware only).
        At most one flow moves per call; the monitor calls this every few seconds."""
        if self.mode != LOAD_AWARE or not self.rebalance_enabled:
            return
        now = time.time()
        g = self.topo.graph()
        for flow in sorted(self.flows.values(), key=lambda f: f["id"]):
            if flow["cls"] != BULK or not flow["path"] or len(flow["path"]) < 2:
                continue
            if flow.get("rate_mbps", 0) < EdgeLoad.ACTIVE_BULK_MBPS:
                continue
            if now - flow["created"] < REBALANCE_MIN_AGE or \
                    (not force_check and now - flow["moved_at"] < REBALANCE_HOLD):
                continue
            load = EdgeLoad(self.flows.values(), exclude=flow)
            path, _ = self.policy.select(LOAD_AWARE, g, flow["path"][0], flow["path"][-1],
                                         BULK, load)
            if not path or path == flow["path"]:
                continue
            if path == flow.get("prev_path") and now - flow["moved_at"] < REBALANCE_RETURN_HOLD:
                continue  # anti-flapping: measurements disagree, don't bounce back
            if not all(g.has_edge(*e) for e in path_edges(flow["path"])):
                cur = 0.0
            else:
                cur = self.policy.bottleneck(g, flow["path"], load)
            new = self.policy.bottleneck(g, path, load)
            if new >= cur * REBALANCE_GAIN + 1.0:
                old = "-".join(sw_name(d) for d in flow["path"])
                if self._recompute(flow, reason="rebalance"):
                    self.log_event("rebalance", flow=flow["id"], old_path=old,
                                   new_path="-".join(sw_name(d) for d in flow["path"]),
                                   old_bottleneck=round(cur, 1), new_bottleneck=round(new, 1))
                    self.protect_interactive(flow)
                    # one move per pass: link stats still include the moved flow on
                    # its old path, so further decisions now would be based on stale load
                    return

    def protect_interactive(self, bulk_flow):
        """Per-class policy: when a bulk flow lands on links an interactive flow
        uses, move the interactive flow to a path without bulk traffic if a
        clearly cheaper one exists (load_aware only)."""
        if self.mode != LOAD_AWARE or not bulk_flow.get("path"):
            return
        bulk_edges = set(path_edges(bulk_flow["path"]))
        for f in sorted(self.flows.values(), key=lambda x: x["id"]):
            if f["cls"] != INTERACTIVE or not f["path"] or len(f["path"]) < 2:
                continue
            if not bulk_edges.intersection(path_edges(f["path"])):
                continue
            if time.time() - f["moved_at"] < PROTECT_HOLD:
                continue
            g = self.topo.graph()
            if not all(g.has_edge(*e) for e in path_edges(f["path"])):
                continue
            load = EdgeLoad(self.flows.values(), exclude=f)
            new, _ = self.policy.select(LOAD_AWARE, g, f["path"][0], f["path"][-1],
                                        INTERACTIVE, load)
            if not new or new == f["path"]:
                continue
            cur_cost = self.policy.path_cost(g, f["path"], load)
            new_cost = self.policy.path_cost(g, new, load)
            if new_cost + PROTECT_MARGIN < cur_cost:
                old = "-".join(sw_name(d) for d in f["path"])
                if self._recompute(f, reason="protect_interactive"):
                    self.log_event("protect_interactive", flow=f["id"], old_path=old,
                                   new_path="-".join(sw_name(d) for d in f["path"]),
                                   bulk_flow=bulk_flow["id"])

    def protect_all(self):
        """Periodic check: new bulk flows are only estimated when placed; once
        stats show which ones really carry data, re-check interactive flows."""
        for f in sorted(list(self.flows.values()), key=lambda x: x["id"]):
            if f["cls"] == BULK and f.get("rate_mbps", 0.0) >= EdgeLoad.ACTIVE_BULK_MBPS \
                    and self.flows.get(f["key"]) is f:
                self.protect_interactive(f)

    # ================================================================ monitor
    def _monitor_loop(self):
        last_rebalance = time.time()
        while True:
            hub.sleep(self.monitor.interval)
            with self.lock:
                dps = list(self.datapaths.values())
            for dp in dps:
                try:
                    self.request_stats(dp)
                except Exception:  # switch went away mid-loop
                    LOG.debug("stats request to %s failed", dp.id, exc_info=True)
            if spec.maybe_reload():
                self.log_event("topology_loaded", name=spec.DOC["name"])
            with self.lock, self.oflog.batch():
                self.expire_old_rules()
                self._check_complete()
                try:
                    self.protect_all()
                except Exception:
                    LOG.exception("interactive protection failed")
            if time.time() - last_rebalance >= REBALANCE_EVERY:
                last_rebalance = time.time()
                with self.lock, self.oflog.batch():
                    try:
                        self.rebalance()
                    except Exception:
                        LOG.exception("rebalance failed")

    def request_stats(self, dp):
        ofp, parser = dp.ofproto, dp.ofproto_parser
        self._send(dp, parser.OFPPortStatsRequest(dp, 0, ofp.OFPP_ANY), "PORT_STATS_REQUEST",
                   proto="OF")
        self._send(dp, parser.OFPFlowStatsRequest(dp, 0, ofp.OFPTT_ALL, ofp.OFPP_ANY,
                                                  ofp.OFPG_ANY, 0, 0, parser.OFPMatch()),
                   "FLOW_STATS_REQUEST", proto="OF")

    @set_ev_cls(ofp_event.EventOFPPortStatsReply, MAIN_DISPATCHER)
    def on_port_stats(self, ev):
        dpid = ev.msg.datapath.id
        self.oflog.add(dpid, "in", "PORT_STATS_REPLY", sw=sw_name(dpid), proto="OF",
                       entries=sum(1 for s in ev.msg.body if s.port_no < OFPP_MAX))
        self.monitor.on_port_stats(dpid, ev.msg.body)

    @set_ev_cls(ofp_event.EventOFPFlowStatsReply, MAIN_DISPATCHER)
    def on_flow_stats(self, ev):
        dpid = ev.msg.datapath.id
        self.oflog.add(dpid, "in", "FLOW_STATS_REPLY", sw=sw_name(dpid), proto="OF",
                       entries=len(ev.msg.body))
        with self.lock:
            self.monitor.on_flow_stats(dpid, ev.msg.body, self.by_cookie)
            self.tables[dpid] = (time.time(), ev.msg.body)

    # ================================================================ helpers
    def _describe_actions(self, dp, actions):
        """("output eth3 → d1", out_port) for the dashboard."""
        if not actions:
            return "drop", None
        outs = [a.port for a in actions if hasattr(a, "port")]
        if not outs:
            return "modify", None
        out = outs[0]
        if out == dp.ofproto.OFPP_CONTROLLER:
            return "send to controller", out
        if out == dp.ofproto.OFPP_FLOOD:
            return "flood", out
        peer = self._peer(dp.id, out)
        return "output eth%d%s" % (out, " → " + peer if peer else ""), out

    def add_flow(self, dp, priority, match, actions, cookie=0, idle_timeout=0, flags=0,
                 note=None):
        ofp, parser = dp.ofproto, dp.ofproto_parser
        inst = [parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, actions)] if actions else []
        friendly, raw, proto = describe_match(dict(match.items()), host_name)
        action, out = self._describe_actions(dp, actions)
        self._send(dp, parser.OFPFlowMod(datapath=dp, cookie=cookie, priority=priority,
                                         match=match, instructions=inst,
                                         idle_timeout=idle_timeout, flags=flags),
                   "FLOW_MOD", command="add", priority=priority, cookie=cookie,
                   flow=cookie or None, match=friendly, ofctl=raw, proto=proto, action=action,
                   out_port=out if out is not None and out < OFPP_MAX else None,
                   next=self._peer(dp.id, out), idle_timeout=idle_timeout, note=note)

    def packet_out(self, dp, port, data):
        if dp is None or port is None:
            return
        ofp, parser = dp.ofproto, dp.ofproto_parser
        info = describe_packet(data, host_name)
        self._send(dp, parser.OFPPacketOut(datapath=dp, buffer_id=ofp.OFP_NO_BUFFER,
                                           in_port=ofp.OFPP_CONTROLLER,
                                           actions=[parser.OFPActionOutput(port)], data=data),
                   "PACKET_OUT", out_port=port, next=self._peer(dp.id, port), **info)

    # ============================================================ REST facade
    def set_mode(self, mode, flush=True):
        if mode not in MODES:
            return False, "mode must be one of %s" % (MODES,)
        with self.lock:
            old, self.mode = self.mode, mode
            n = self.flush_flows(reason="policy_change") if flush else 0
        self.log_event("policy_change", old=old, new=mode, flushed=n)
        return True, ""

    def flush_flows(self, reason="flush"):
        with self.lock, self.oflog.batch():
            n = len(self.flows)
            self.oflog.add(None, "ctl", "FLUSH", sw="controller", proto="OF", flows=n,
                           reason=reason)
            for dp in self.datapaths.values():
                ofp, parser = dp.ofproto, dp.ofproto_parser
                self._send(dp, parser.OFPFlowMod(
                    datapath=dp, command=ofp.OFPFC_DELETE, table_id=ofp.OFPTT_ALL,
                    out_port=ofp.OFPP_ANY, out_group=ofp.OFPG_ANY,
                    match=parser.OFPMatch(eth_type=ether_types.ETH_TYPE_IP)),
                    "FLOW_MOD", command="delete", priority=None, match="every IPv4 packet",
                    ofctl="ip", proto="OF", note="clear all flow rules (%s)" % reason)
            for f in list(self.flows.values()):
                self.monitor.forget(f["id"])
            self.flows.clear()
            self.by_cookie.clear()
            self.pending_deletes = []
        if reason != "policy_change":
            self.log_event("flush", flows=n, reason=reason)
        return n

    def api_topology(self):
        snap = self.topo.snapshot()
        snap["policy"] = self.mode
        snap["ts"] = time.time()
        snap["controller"] = self.controller_summary()
        return snap

    def controller_summary(self):
        with self.lock:
            connected = sorted(sw_name(d) for d in self.datapaths)
            n_flows = len(self.flows)
            hosts = len(self.topo.hosts)
        return {"app": "campus_router", "framework": "os-ken 5.0 (Ryu API)",
                "openflow": "1.3", "listen": "tcp:%d" % self.of_port, "policy": self.mode,
                "uptime_s": round(time.time() - self.started, 1), "connected": connected,
                "flows": n_flows, "hosts": hosts, "packet_ins": sum(self.packet_ins.values()),
                "msgs_in": self.oflog.totals["in"], "msgs_out": self.oflog.totals["out"],
                "seq": self.oflog.seq}

    def api_controller(self):
        out = self.controller_summary()
        out["by_type"] = self.oflog.type_totals()
        out["policy_params"] = self.policy.params()
        out["idle_timeout"] = self.idle_timeout
        out["rebalance"] = self.rebalance_enabled
        return out

    def api_of(self, since=0, limit=500, chatter=True):
        return self.oflog.since(since, limit=limit, chatter=chatter)

    def api_flows(self):
        now = time.time()
        with self.lock:
            out = []
            for f in sorted(self.flows.values(), key=lambda f: f["id"]):
                out.append({
                    "id": f["id"], "cls": f["cls"], "policy": f["policy"],
                    "proto": PROTO_NAMES.get(f["proto"], str(f["proto"])),
                    "src_ip": f["src_ip"], "dst_ip": f["dst_ip"],
                    "src": spec.IP_TO_HOST.get(f["src_ip"], f["src_ip"]),
                    "dst": spec.IP_TO_HOST.get(f["dst_ip"], f["dst_ip"]),
                    "sport": f["sport"], "dport": f["dport"],
                    "path": f["path"], "path_names": [sw_name(d) for d in f["path"]],
                    "metric": f["metric"], "rate_mbps": round(f.get("rate_mbps", 0.0), 3),
                    "bytes": f.get("bytes", 0), "age_s": round(now - f["created"], 1),
                    "reroutes": f["reroutes"],
                })
            return {"policy": self.mode, "flows": out, "ts": now}

    def _check_complete(self):
        """Log once when everything in the design has been discovered."""
        c = self.topo.snapshot()["counts"]
        done = (c["switches"] == len(spec.SWITCHES) and
                c["links_up"] == 2 * len(spec.SWITCH_LINKS) and c["switches"] > 0)
        if done and not self.complete:
            self.log_event("topology_complete", devices=c["switches"],
                           links=len(spec.SWITCH_LINKS))
        self.complete = done

    def api_policy(self):
        return {"mode": self.mode, "modes": list(MODES), "params": self.policy.params(),
                "idle_timeout": self.idle_timeout, "rebalance": self.rebalance_enabled}

    def api_events(self, since=0.0):
        with self.lock:
            return {"events": [e for e in self.event_log if e["ts"] > since], "ts": time.time()}

    # ============================================== device details (hover cards)
    def _port_peer(self, dpid, port):
        """(peer name, kind) for what is plugged into dpid:port."""
        key = self.topo.port_link.get((dpid, port))
        if key:
            return sw_name(key[1]), "link"
        for h in self.topo.hosts.values():
            if (h["dpid"], h["port"]) == (dpid, port):
                return spec.IP_TO_HOST.get(h["ip"], h["ip"]), "host"
        return None, None

    @staticmethod
    def _ofctl_line(stat, match, outs):
        """The rule the way `ovs-ofctl -O OpenFlow13 dump-flows` prints it."""
        _f, raw, _p = describe_match(match)
        if not outs:
            act = "drop"
        else:
            act = ",".join("CONTROLLER:65535" if o == 0xfffffffd else "output:%d" % o
                           for o in outs)
        parts = ["cookie=0x%x" % stat.cookie,
                 "duration=%ss" % getattr(stat, "duration_sec", 0), "table=0",
                 "n_packets=%d" % stat.packet_count, "n_bytes=%d" % stat.byte_count]
        if stat.idle_timeout:
            parts.append("idle_timeout=%d" % stat.idle_timeout)
        if match.get("eth_type") == ether_types.ETH_TYPE_LLDP:
            raw = "dl_type=0x88cc"
        prio = "priority=%d" % stat.priority + ("," + raw if raw else "")
        return " " + ", ".join(parts) + ", " + prio + " actions=" + act

    def _describe_rule(self, dpid, stat):
        match = dict(stat.match.items())
        outs = [a.port for inst in stat.instructions for a in getattr(inst, "actions", [])]
        row = {"priority": stat.priority, "packets": stat.packet_count,
               "bytes": stat.byte_count, "idle_timeout": stat.idle_timeout,
               "cookie": stat.cookie, "age_s": getattr(stat, "duration_sec", None),
               "ofctl": self._ofctl_line(stat, match, outs)}
        if stat.priority == FLOW_PRIORITY and "ipv4_dst" in match:
            flow = self.by_cookie.get(stat.cookie)
            proto = PROTO_NAMES.get(match.get("ip_proto"), str(match.get("ip_proto")))
            dport = match.get("tcp_dst") or match.get("udp_dst")
            out = outs[0] if outs else None
            nxt, _kind = self._port_peer(dpid, out) if out is not None else (None, None)
            row.update(kind="flow", flow=stat.cookie, cls=flow["cls"] if flow else None,
                       src=spec.IP_TO_HOST.get(match["ipv4_src"], match["ipv4_src"]),
                       dst=spec.IP_TO_HOST.get(match["ipv4_dst"], match["ipv4_dst"]),
                       dst_ip=match["ipv4_dst"], service="%s/%s" % (proto, dport) if dport else proto,
                       out_port=out, next_hop=nxt or "port %s" % out)
            return row
        if not match and outs == [0xfffffffd]:
            row.update(kind="system", rule="anything else", action="ask controller")
        elif match.get("eth_type") == ether_types.ETH_TYPE_IPV6:
            row.update(kind="system", rule="IPv6", action="drop")
        elif match.get("eth_type") == ether_types.ETH_TYPE_LLDP:
            row.update(kind="system", rule="LLDP discovery", action="send to controller")
        else:
            row.update(kind="system", rule=", ".join("%s=%s" % kv for kv in match.items()),
                       action="output %s" % ",".join(map(str, outs)) if outs else "drop")
        return row

    def api_switch(self, ident):
        with self.lock:
            dpid = next((d for d, n in spec.DPID_TO_NAME.items() if n == ident), None)
            if dpid is None:
                try:
                    dpid = int(ident)
                except ValueError:
                    return None
            name = sw_name(dpid)
            meta = spec.SWITCHES.get(name)
            ports = []
            for port in sorted(self.topo.switches.get(dpid, ())):
                peer, kind = self._port_peer(dpid, port)
                link = self.topo.links.get(self.topo.port_link.get((dpid, port)) or ())
                peer_port = None
                if kind == "link":
                    key = self.topo.port_link.get((dpid, port))
                    rev = self.topo.links.get((key[1], key[0])) if key else None
                    peer_port = rev.src_port if rev else None
                ports.append({"port": port, "name": "%s-eth%d" % (name, port),
                              "peer": peer, "kind": kind, "peer_port": peer_port,
                              "up": (link.up if link else (dpid, port) not in self.port_down),
                              "tx_mbps": round(self.topo.port_rate.get((dpid, port), 0.0), 2),
                              "capacity_mbps": link.capacity if link else None})
            ts, body = self.tables.get(dpid, (None, []))
            rows = sorted((self._describe_rule(dpid, s) for s in body),
                          key=lambda r: (r["kind"] != "flow", -r["priority"], r.get("dst", "")))
            return {"dpid": dpid, "dpid_hex": spec.dpid_str(dpid), "name": name,
                    "label": meta[2] if meta else name, "role": meta[1] if meta else None,
                    "type": meta[5] if meta else "switch",
                    "connected": dpid in self.datapaths, "ports": ports, "table": rows,
                    "table_age_s": round(time.time() - ts, 1) if ts else None,
                    "packet_ins": self.packet_ins.get(dpid, 0),
                    "flows_through": sum(1 for f in self.flows.values() if dpid in f["path"]),
                    "openflow": {"version": "1.3", "controller": "tcp:127.0.0.1:%d" % self.of_port,
                                 "messages": self.oflog.device_counts(dpid)}}

    # =========================================================== design & lab
    def api_design(self):
        return {"doc": spec.DOC, "templates": sorted(topo_doc.templates())}

    def api_template(self, name):
        return topo_doc.templates().get(name)

    def check_design(self, raw):
        """Validate a builder document and say what deploying it would do."""
        doc = topo_doc.normalise(raw)
        return {"doc": doc, "plan": topo_doc.diff(spec.DOC, doc)}

    def lab_call(self, method, path, body=None, timeout=10):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.lab_url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read())
            except ValueError:
                return exc.code, {"error": str(exc)}
        except (OSError, ValueError):
            return 503, {"error": "lab_offline"}

    def lab_deploy(self, raw):
        checked = self.check_design(raw)          # raises TopologyError
        doc, plan = checked["doc"], checked["plan"]
        if plan["rebuild"]:
            with self.lock:
                self.quiet_until = time.time() + 300
                self.flush_flows(reason="deploy")
        try:
            code, res = self.lab_call("POST", "/deploy", {"topology": doc}, timeout=180)
        finally:
            if plan["rebuild"]:
                self.quiet_until = time.time() + 5
        if code == 200:
            self.log_event("deploy", name=doc["name"], change=plan["summary"])
        return code, res
