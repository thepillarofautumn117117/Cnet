#!/usr/bin/env python3
"""Dashboard demo without Mininet or root.

Runs the real controller app on the simulated data plane (tests/sim_campus.py)
plus a stand-in for the lab agent that speaks the same HTTP API as
topology/lab.py (it reuses lab.py's request handler and topology validation).
So Monitor *and* Build work: deploys, link failures, ping/bulk tests, PCs
joining and leaving - everything except real packets.

    .venv/bin/python tests/demo_dashboard.py      ->  http://127.0.0.1:8080/
"""
import os
import random
import sys
import threading
import time
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.argv = [sys.argv[0]]
import sim_campus as sim  # noqa: E402  (also points the active topology at a temp file)

from os_ken import cfg  # noqa: E402
from os_ken.topology import event as topo_event  # noqa: E402

import campus_spec as spec  # noqa: E402
import lab as lab_agent  # noqa: E402
import topo_doc  # noqa: E402

PORT = int(os.environ.get("PORT", 8080))
LAB_PORT = PORT + 1
cfg.CONF.set_override("rest_port", PORT, group="campus")
cfg.CONF.set_override("lab_port", LAB_PORT, group="campus")
NS = sim.NS


class FakeLab:
    """Same methods as lab.Lab, acting on the simulated network."""

    def __init__(self, app):
        self.app = app
        self.lock = app.lock
        self.doc = spec.DOC
        self.net = self._fresh_net()
        self.down = set()
        self.jobs = {}
        self.next_job = 1
        self.bytes = {}

    def _fresh_net(self):
        net = sim.Net(self.app)
        net.connect()
        sim.learn_all(net)
        return net

    # --- lab API -------------------------------------------------------
    def deploy(self, raw):
        doc = topo_doc.normalise(raw)
        with self.lock:
            plan = topo_doc.diff(self.doc, doc)
            if plan["rebuild"]:
                for sw in self.net.sw.values():
                    self.app.on_switch_leave(topo_event.EventSwitchLeave(NS(dp=sw, ports=[])))
                    self.app.on_state_change(NS(datapath=sw, state=sim.campus_router.DEAD_DISPATCHER))
                self.jobs.clear()
                topo_doc.save_active(doc)
                spec.maybe_reload()
                self.doc = doc
                time.sleep(1.0)                      # pretend Mininet takes a moment
                self.net = self._fresh_net()
            else:
                for h in plan["remove"]:
                    self._unplug(h)
                topo_doc.save_active(doc)
                spec.maybe_reload()
                for h in plan["add"]:
                    self._plug(h)
            self.doc, self.down = doc, set()
            return plan

    def _plug(self, h):
        ip, mac, swname, _t = spec.HOSTS[h]
        sw = self.net.sw[swname]
        port = max(sw.ports) + 1
        sw.ports[port] = ("host", h)
        sw.port_up[port] = True
        self.net.host_port[h] = (swname, port)
        self.net.inbox[h] = []
        self.app.on_port_status(NS(msg=NS(datapath=sw, reason=sim.ofp.OFPPR_ADD,
                                          desc=NS(port_no=port, state=0, config=0))))
        other = next(n for n in spec.HOSTS if n != h)
        self.net.send(h, sim.arp_request(h, other))

    def _unplug(self, h):
        swname, port = self.net.host_port.pop(h)
        sw = self.net.sw[swname]
        sw.ports.pop(port, None)
        sw.port_up.pop(port, None)
        self.app.on_port_status(NS(msg=NS(datapath=sw, reason=sim.ofp.OFPPR_DELETE,
                                          desc=NS(port_no=port, state=sim.ofp.OFPPS_LINK_DOWN,
                                                  config=0))))

    def set_link(self, a, b, up):
        with self.lock:
            if not any({l["a"], l["b"]} == {a, b} for l in self.doc["links"]):
                raise lab_agent.LabError("%s and %s are not linked" % (a, b))
            if a in self.net.sw and b in self.net.sw:
                self.net.set_link(a, b, up)
            (self.down.discard if up else self.down.add)(frozenset((a, b)))

    def traffic(self, src, dst, kind, seconds):
        with self.lock:
            if src not in spec.HOSTS or dst not in spec.HOSTS or src == dst:
                raise lab_agent.LabError("pick two different PCs/servers")
            jid = self.next_job
            self.next_job += 1
            self.jobs[jid] = {"id": jid, "src": src, "dst": dst, "kind": kind,
                              "seconds": int(seconds), "started": time.time(),
                              "port": 5250 + jid % 40, "rtts": [], "mbps": []}
            return jid

    def stop_job(self, jid):
        job = self.jobs.get(int(jid))
        if job:
            job["seconds"] = 0

    def state(self):
        with self.lock:
            out = []
            for j in sorted(self.jobs.values(), key=lambda x: -x["id"])[:20]:
                el = time.time() - j["started"]
                running = el < j["seconds"]
                res = {}
                if j["kind"] == "ping" and j["rtts"]:
                    res = {"rtt_avg": round(sum(j["rtts"]) / len(j["rtts"]), 2), "loss_pct": 0.0,
                           "rtt_last": j["rtts"][-1], "replies": len(j["rtts"])}
                elif j["kind"] == "bulk" and j["mbps"] and not running:
                    res = {"mbps": round(sum(j["mbps"]) / len(j["mbps"]), 2), "retransmits": 0}
                out.append({"id": j["id"], "src": j["src"], "dst": j["dst"], "kind": j["kind"],
                            "seconds": j["seconds"], "running": running,
                            "elapsed": round(min(el, j["seconds"]), 1), "result": res})
            return {"doc": self.doc, "down": [sorted(p) for p in self.down], "jobs": out}

    # --- simulated time step -----------------------------------------------
    def step(self):
        now = time.time()
        with self.lock:
            app, net = self.app, self.net
            for j in self.jobs.values():
                if now - j["started"] >= j["seconds"] or j["src"] not in net.host_port \
                        or j["dst"] not in net.host_port:
                    continue
                if j["kind"] == "ping":
                    for a, b in ((j["src"], j["dst"]), (j["dst"], j["src"])):
                        net.send(a, sim.ip_packet(a, b, proto="icmp"))
                else:
                    sport = 40000 + j["id"]
                    net.send(j["src"], sim.ip_packet(j["src"], j["dst"], sport=sport, dport=j["port"]))
                    net.send(j["dst"], sim.ip_packet(j["dst"], j["src"], sport=j["port"], dport=sport))
            # fair-share rates for bulk flows, a trickle for everything else
            share = {}
            bulk = [f for f in app.flows.values() if f["cls"] == "bulk" and f["dport"] >= 5250]
            for f in bulk:
                for e in sim.policies.path_edges(f["path"]):
                    share[e] = share.get(e, 0) + 1
            for f in app.flows.values():
                if f in bulk:
                    caps = [app.topo.links[e].capacity / share[e]
                            for e in sim.policies.path_edges(f["path"]) if e in app.topo.links]
                    f["rate_mbps"] = min(caps or [18.0]) * random.uniform(0.85, 0.97)
                else:
                    f["rate_mbps"] = random.uniform(0.02, 0.2)
            for link in app.topo.links.values():
                link.util_mbps = 0.0
            for f in app.flows.values():
                for e in sim.policies.path_edges(f["path"]):
                    if e in app.topo.links and app.topo.links[e].up:
                        app.topo.links[e].util_mbps += f["rate_mbps"]
            for j in self.jobs.values():
                if now - j["started"] >= j["seconds"]:
                    continue
                key = (spec.HOSTS[j["src"]][0], spec.HOSTS[j["dst"]][0])
                fl = [f for f in app.flows.values() if (f["src_ip"], f["dst_ip"]) == key
                      and (f["proto"] == 1) == (j["kind"] == "ping")]
                if j["kind"] == "ping" and fl:
                    hops = len(fl[0]["path"]) - 1
                    busy = sum(1 for e in sim.policies.path_edges(fl[0]["path"])
                               if e in app.topo.links and app.topo.links[e].util_ratio > 0.8)
                    j["rtts"].append(round(4 * hops + 1 + busy * random.uniform(60, 140), 2))
                elif fl:
                    j["mbps"].append(fl[0]["rate_mbps"])
            for f in app.flows.values():            # byte counters grow at the flow's rate
                self.bytes[f["id"]] = self.bytes.get(f["id"], 0) + int(f["rate_mbps"] * 1e6 / 8)
            for sw in net.sw.values():
                app.request_stats(sw)               # logged like the real monitor loop
                body = sim.flow_stats_of(sw)
                for st in body:
                    st.byte_count = self.bytes.get(st.cookie, 0)
                    st.packet_count = st.byte_count // 1200
                app.on_flow_stats(NS(msg=NS(datapath=sw, body=body)))
            app.expire_old_rules()
            app._check_complete()
            app.protect_all()
            if int(now) % 5 == 0:
                app.rebalance()


def main():
    sim.app_manager.AppManager._instance = None
    app = sim.campus_router.CampusRouter()
    threading.Thread(target=app.rest.serve_forever, daemon=True).start()
    fake = FakeLab(app)
    httpd = ThreadingHTTPServer(("127.0.0.1", LAB_PORT), lab_agent.make_handler(fake))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    fake.traffic("h1", "srv_bulk", "bulk", 3600)
    fake.traffic("h4", "srv_web", "ping", 3600)
    print("dashboard: http://127.0.0.1:%d/  (simulated network)" % PORT)
    while True:
        try:
            fake.step()
        except Exception as exc:  # keep the demo alive
            print("step failed:", exc)
        time.sleep(1)


if __name__ == "__main__":
    main()
