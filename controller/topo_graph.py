"""Live network state: switches, inter-switch links, hosts and link load.

The controller fills this from LLDP discovery (EventLinkAdd/Delete), port
status messages and PacketIn host learning. Everything here is plain Python
and guarded by one lock, so the event thread, the stats poller and the REST
thread can all touch it safely.
"""
import threading
import time

import networkx as nx

import campus_spec as spec

OFPP_MAX = 0xFFFFFF00  # ports above this are reserved (LOCAL, CONTROLLER, ...)


class Link:
    """One direction of an inter-switch link (src_dpid:src_port -> dst_dpid:dst_port)."""

    __slots__ = ("src", "dst", "src_port", "dst_port", "up", "capacity",
                 "delay_ms", "util_mbps", "changed_at")

    def __init__(self, src, dst, src_port, dst_port):
        self.src, self.dst = src, dst
        self.src_port, self.dst_port = src_port, dst_port
        self.up = True
        self.capacity = spec.link_capacity(src, dst)
        self.delay_ms = spec.link_delay_ms(src, dst)
        self.util_mbps = 0.0
        self.changed_at = time.time()

    @property
    def util_ratio(self):
        return self.util_mbps / self.capacity if self.capacity else 0.0


class TopoGraph:
    def __init__(self):
        self.lock = threading.RLock()
        self.switches = {}      # dpid -> set(port_no)
        self.links = {}         # (src, dst) -> Link
        self.port_link = {}     # (dpid, port) -> (src, dst) of the link leaving that port
        self.hosts = {}         # mac -> {"ip", "dpid", "port", "seen"}
        self.ip_to_mac = {}
        self.port_rate = {}     # (dpid, port) -> tx Mbps (smoothed)

    # ---------------------------------------------------------------- switches
    def add_switch(self, dpid, ports):
        with self.lock:
            self.switches[dpid] = {p for p in ports if p < OFPP_MAX}

    def remove_switch(self, dpid):
        with self.lock:
            self.switches.pop(dpid, None)
            for key in [k for k in self.links if dpid in k]:
                self._drop_link(key)
            for mac in [m for m, h in self.hosts.items() if h["dpid"] == dpid]:
                self._forget_host(mac)

    def add_port(self, dpid, port):
        with self.lock:
            if dpid in self.switches and port < OFPP_MAX:
                self.switches[dpid].add(port)

    def remove_port(self, dpid, port):
        with self.lock:
            self.switches.get(dpid, set()).discard(port)
            self.port_rate.pop((dpid, port), None)

    # ------------------------------------------------------------------- links
    def add_link(self, src, src_port, dst, dst_port):
        """Returns True if this is a new link or a link that came back up."""
        with self.lock:
            key = (src, dst)
            link = self.links.get(key)
            if link and link.src_port == src_port and link.dst_port == dst_port:
                if link.up:
                    return False
                link.up = True
                link.changed_at = time.time()
                return True
            self.links[key] = Link(src, dst, src_port, dst_port)
            self.port_link[(src, src_port)] = key
            # a port that turned out to be an inter-switch port never has hosts
            for mac in [m for m, h in self.hosts.items()
                        if (h["dpid"], h["port"]) in ((src, src_port), (dst, dst_port))]:
                self._forget_host(mac)
            return True

    def set_link_state(self, src, dst, up):
        """Mark both directions of a physical link up/down. Returns changed keys."""
        changed = []
        with self.lock:
            for key in ((src, dst), (dst, src)):
                link = self.links.get(key)
                if link and link.up != up:
                    link.up = up
                    link.changed_at = time.time()
                    if not up:
                        link.util_mbps = 0.0
                    changed.append(key)
        return changed

    def link_at_port(self, dpid, port):
        """(src, dst) for the link attached to dpid:port in either direction."""
        with self.lock:
            key = self.port_link.get((dpid, port))
            if key:
                return key
            for k, link in self.links.items():
                if link.dst == dpid and link.dst_port == port:
                    return (link.dst, link.src)
            return None

    def _drop_link(self, key):
        link = self.links.pop(key, None)
        if link:
            self.port_link.pop((link.src, link.src_port), None)

    def is_switch_port(self, dpid, port):
        with self.lock:
            if (dpid, port) in self.port_link:
                return True
            return any(l.dst == dpid and l.dst_port == port for l in self.links.values())

    def edge_ports(self, dpid):
        """Host-facing ports of a switch (ports that are not inter-switch links)."""
        with self.lock:
            return sorted(p for p in self.switches.get(dpid, ())
                          if not self.is_switch_port(dpid, p))

    def out_port(self, src, dst):
        with self.lock:
            link = self.links.get((src, dst))
            return link.src_port if link else None

    def graph(self):
        """Directed networkx graph of the links that are currently UP."""
        with self.lock:
            g = nx.DiGraph()
            g.add_nodes_from(self.switches)
            for (s, d), link in self.links.items():
                if link.up and s in self.switches and d in self.switches:
                    g.add_edge(s, d, capacity=link.capacity, util=link.util_mbps,
                               ratio=link.util_ratio, delay=link.delay_ms)
            return g

    # ------------------------------------------------------------------- hosts
    def learn_host(self, mac, ip, dpid, port):
        """Learn/refresh a host. Returns True when the host is new or moved."""
        with self.lock:
            if self.is_switch_port(dpid, port):
                return False
            old = self.hosts.get(mac)
            entry = {"ip": ip or (old or {}).get("ip"), "dpid": dpid, "port": port,
                     "seen": time.time()}
            self.hosts[mac] = entry
            if entry["ip"]:
                self.ip_to_mac[entry["ip"]] = mac
            return old is None or (old["dpid"], old["port"]) != (dpid, port)

    def host_by_ip(self, ip):
        with self.lock:
            mac = self.ip_to_mac.get(ip)
            return (mac, self.hosts[mac]) if mac in self.hosts else (None, None)

    def forget_host(self, mac):
        with self.lock:
            self._forget_host(mac)

    def _forget_host(self, mac):
        h = self.hosts.pop(mac, None)
        if h and h.get("ip") and self.ip_to_mac.get(h["ip"]) == mac:
            del self.ip_to_mac[h["ip"]]

    # -------------------------------------------------------------------- load
    def update_port_rate(self, dpid, port, mbps, ewma=0.5):
        with self.lock:
            prev = self.port_rate.get((dpid, port))
            rate = mbps if prev is None else ewma * mbps + (1 - ewma) * prev
            self.port_rate[(dpid, port)] = rate
            key = self.port_link.get((dpid, port))
            if key and key in self.links and self.links[key].up:
                self.links[key].util_mbps = rate

    # ---------------------------------------------------------------- snapshot
    def snapshot(self):
        with self.lock:
            switches = []
            for dpid in sorted(self.switches):
                name = spec.DPID_TO_NAME.get(dpid, "s%d" % dpid)
                meta = spec.SWITCHES.get(name)
                switches.append({
                    "dpid": dpid, "name": name,
                    "type": meta[5] if meta else "switch",
                    "tier": meta[1] if meta else "unknown",
                    "label": meta[2] if meta else name,
                    "x": meta[3] if meta else None, "y": meta[4] if meta else None,
                })
            links = []
            for (s, d), l in sorted(self.links.items()):
                links.append({
                    "src": s, "dst": d, "src_port": l.src_port, "dst_port": l.dst_port,
                    "src_name": spec.DPID_TO_NAME.get(s, str(s)),
                    "dst_name": spec.DPID_TO_NAME.get(d, str(d)),
                    "up": l.up, "capacity_mbps": l.capacity,
                    "util_mbps": round(l.util_mbps, 3), "util_ratio": round(l.util_ratio, 4),
                    "changed_at": l.changed_at,
                })
            hosts = []
            for mac, h in sorted(self.hosts.items(), key=lambda kv: kv[1].get("ip") or ""):
                hosts.append({
                    "mac": mac, "ip": h["ip"], "dpid": h["dpid"], "port": h["port"],
                    "type": spec.HOSTS.get(spec.IP_TO_HOST.get(h["ip"]), (0, 0, 0, "pc"))[3],
                    "name": spec.IP_TO_HOST.get(h["ip"], mac),
                    "switch": spec.DPID_TO_NAME.get(h["dpid"], str(h["dpid"])),
                })
            return {"switches": switches, "links": links, "hosts": hosts,
                    "counts": {"switches": len(switches),
                               "links_up": sum(1 for l in links if l["up"]),
                               "links_total": len(links), "hosts": len(hosts)}}
