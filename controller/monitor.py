"""Periodic OpenFlow statistics -> link utilisation and per-flow rates.

Every ``interval`` seconds a port-stats and a flow-stats request goes to every
connected switch. Replies are turned into rates here:

* port tx_bytes delta  -> Mbps leaving that port -> utilisation of the link
* flow byte_count delta (on the flow's ingress switch) -> per-flow Mbps
"""
import time

from topo_graph import OFPP_MAX


class StatsMonitor:
    def __init__(self, topo, interval=1.0):
        self.topo = topo
        self.interval = interval
        self._port_prev = {}   # (dpid, port) -> (tx_bytes, ts)
        self._flow_prev = {}   # cookie -> (byte_count, ts)

    def request(self, datapath):
        ofp, parser = datapath.ofproto, datapath.ofproto_parser
        datapath.send_msg(parser.OFPPortStatsRequest(datapath, 0, ofp.OFPP_ANY))
        datapath.send_msg(parser.OFPFlowStatsRequest(
            datapath, 0, ofp.OFPTT_ALL, ofp.OFPP_ANY, ofp.OFPG_ANY, 0, 0,
            parser.OFPMatch()))

    def on_port_stats(self, dpid, body):
        now = time.time()
        for stat in body:
            if stat.port_no >= OFPP_MAX:
                continue
            key = (dpid, stat.port_no)
            prev = self._port_prev.get(key)
            self._port_prev[key] = (stat.tx_bytes, now)
            if prev is None:
                continue
            dt = now - prev[1]
            delta = stat.tx_bytes - prev[0]
            if dt <= 0 or delta < 0:
                continue
            self.topo.update_port_rate(dpid, stat.port_no, delta * 8 / dt / 1e6)

    def on_flow_stats(self, dpid, body, flows_by_cookie):
        """Update rate_mbps/bytes of flows whose ingress switch is ``dpid``."""
        now = time.time()
        for stat in body:
            flow = flows_by_cookie.get(stat.cookie)
            if flow is None or not flow["path"] or flow["path"][0] != dpid:
                continue
            prev = self._flow_prev.get(stat.cookie)
            self._flow_prev[stat.cookie] = (stat.byte_count, now)
            flow["bytes"] = stat.byte_count
            if prev is None:
                continue
            dt = now - prev[1]
            delta = stat.byte_count - prev[0]
            if delta < 0:          # rule was re-added and counters reset
                delta = stat.byte_count
            if dt > 0:
                rate = delta * 8 / dt / 1e6
                flow["rate_mbps"] = 0.5 * rate + 0.5 * flow.get("rate_mbps", rate)

    def forget(self, cookie):
        self._flow_prev.pop(cookie, None)
