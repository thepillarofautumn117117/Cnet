#!/usr/bin/env python3
"""The lab: runs the emulated network and takes actions from the dashboard.

    sudo python3 topology/lab.py                    # last deployed topology (campus at first)
    sudo python3 topology/lab.py --template ring    # start from a template

Mininet needs root, the controller does not, so this is a separate process.
It listens on 127.0.0.1:8081 only; the controller forwards /api/lab/* to it.
It accepts a fixed set of actions, and every name, address and number it uses
comes from a topology document that topo_doc.normalise() has validated -
nothing from a request is ever passed to a shell as-is.

  GET  /state                    deployed topology, failed links, traffic tests
  POST /deploy   {topology}      apply a topology (PC changes live, otherwise rebuild)
  POST /link     {a, b, up}      fail / restore a link
  POST /traffic  {src, dst, kind: ping|bulk, seconds}
  POST /traffic/stop {id}
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import campus_spec as spec  # noqa: E402
import topo_doc  # noqa: E402

JOB_DIR = "/tmp/campus-lab"
BULK_PORTS = range(5250, 5290)        # inside the controller's bulk class (5201-5299)
MAX_JOBS = 30


class LabError(Exception):
    pass


class Lab:
    def __init__(self, controller_ip, controller_port):
        self.ctrl = (controller_ip, controller_port)
        self.lock = threading.RLock()     # Mininet is not thread-safe: one action at a time
        self.net = None
        self.doc = None
        self.down = set()                 # frozenset({a, b}) of failed links
        self.jobs = {}
        self.next_job = 1

    # ---------------------------------------------------------------- network
    def start(self, doc):
        from campus_topo import build_net, quiet_ipv6, start_servers
        spec.load(doc)
        self.net = build_net(*self.ctrl)
        self.net.start()
        quiet_ipv6(self.net)
        start_servers(self.net)
        self.doc, self.down = doc, set()
        topo_doc.save_active(doc)

    def stop(self):
        self.stop_all_jobs()
        if self.net:
            self.net.stop()
            self.net = None

    def deploy(self, raw):
        doc = topo_doc.normalise(raw)
        with self.lock:
            plan = topo_doc.diff(self.doc, doc)
            t0 = time.time()
            if plan["rebuild"]:
                previous = self.doc
                self.stop()
                try:
                    self.start(doc)
                except Exception:
                    # never leave the lab without a network: bring the old one back
                    from mininet.clean import cleanup
                    self.net = None
                    cleanup()
                    self.start(previous)
                    raise
            else:
                from campus_topo import add_host_live, remove_host_live
                for h in plan["remove"]:
                    self._stop_jobs_of(h)
                    remove_host_live(self.net, h)
                spec.load(doc)
                for h in plan["add"]:
                    host = add_host_live(self.net, h)
                    peer = next((ip for n, (ip, *_r) in spec.HOSTS.items() if n != h), None)
                    if peer:   # say hello so the controller learns the new host right away
                        host.cmd("ping -c1 -W1 %s >/dev/null 2>&1 &" % peer)
                self.doc = doc
                topo_doc.save_active(doc)
            plan["seconds"] = round(time.time() - t0, 1)
            return plan

    def _linked(self, a, b):
        return any({l["a"], l["b"]} == {a, b} for l in self.doc["links"])

    def set_link(self, a, b, up):
        with self.lock:
            if not self._linked(a, b):
                raise LabError("%s and %s are not linked" % (a, b))
            self.net.configLinkStatus(a, b, "up" if up else "down")
            (self.down.discard if up else self.down.add)(frozenset((a, b)))

    # ---------------------------------------------------------------- traffic
    def traffic(self, src, dst, kind, seconds):
        if kind not in ("ping", "bulk"):
            raise LabError("kind must be ping or bulk")
        seconds = int(min(max(int(seconds), 1), 60))
        with self.lock:
            if src not in spec.HOSTS or dst not in spec.HOSTS or src == dst:
                raise LabError("pick two different PCs/servers")
            if sum(1 for j in self.jobs.values() if j["proc"].poll() is None) >= 8:
                raise LabError("too many tests running")
            jid = self.next_job
            self.next_job += 1
            os.makedirs(JOB_DIR, exist_ok=True)
            out = os.path.join(JOB_DIR, "job-%d.txt" % jid)
            s, d = self.net.get(src), self.net.get(dst)
            dst_ip = spec.HOSTS[dst][0]
            server = None
            with open(out, "w") as fh:
                if kind == "ping":
                    proc = s.popen(["ping", "-n", "-i", "0.2", "-w", str(seconds), dst_ip],
                                   stdout=fh, stderr=subprocess.STDOUT)
                else:
                    port = BULK_PORTS[jid % len(BULK_PORTS)]
                    server = d.popen(["iperf3", "-s", "-1", "-p", str(port)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    time.sleep(0.3)
                    proc = s.popen(["iperf3", "-c", dst_ip, "-p", str(port), "-t", str(seconds),
                                    "-J"], stdout=fh, stderr=subprocess.STDOUT)
            self.jobs[jid] = {"id": jid, "src": src, "dst": dst, "kind": kind,
                              "seconds": seconds, "started": time.time(), "proc": proc,
                              "server": server, "out": out}
            for old in sorted(self.jobs)[:-MAX_JOBS]:
                self._kill(self.jobs.pop(old))
            return jid

    def _kill(self, job):
        for p in (job["proc"], job["server"]):
            if p and p.poll() is None:
                p.terminate()

    def stop_job(self, jid):
        with self.lock:
            job = self.jobs.get(int(jid))
            if job:
                self._kill(job)

    def _stop_jobs_of(self, host):
        for j in self.jobs.values():
            if host in (j["src"], j["dst"]):
                self._kill(j)

    def stop_all_jobs(self):
        for j in self.jobs.values():
            self._kill(j)

    @staticmethod
    def _result(job):
        try:
            with open(job["out"]) as fh:
                text = fh.read()
        except OSError:
            return {}
        if job["kind"] == "ping":
            rtts = [float(x) for x in re.findall(r"time=([\d.]+) ms", text)]
            m = re.search(r"(\d+) packets transmitted, (\d+) received", text)
            res = {"replies": len(rtts)}
            if rtts:
                res.update(rtt_avg=round(sum(rtts) / len(rtts), 2), rtt_last=rtts[-1])
            if m:
                sent, got = int(m.group(1)), int(m.group(2))
                res["loss_pct"] = round(100.0 * (sent - got) / sent, 1) if sent else 0.0
            return res
        try:
            j = json.loads(text)
        except ValueError:
            return {}
        if "error" in j:
            return {"error": j["error"]}
        end = j.get("end", {}).get("sum_received", {})
        res = {"mbps": round(end.get("bits_per_second", 0) / 1e6, 2)} if end else {}
        res["retransmits"] = j.get("end", {}).get("sum_sent", {}).get("retransmits")
        return res

    def state(self):
        with self.lock:
            jobs = []
            for j in sorted(self.jobs.values(), key=lambda x: -x["id"]):
                running = j["proc"].poll() is None
                jobs.append({"id": j["id"], "src": j["src"], "dst": j["dst"], "kind": j["kind"],
                             "seconds": j["seconds"], "running": running,
                             "elapsed": round(time.time() - j["started"], 1),
                             "result": {} if running and j["kind"] == "bulk" else self._result(j)})
            return {"doc": self.doc, "down": [sorted(p) for p in self.down], "jobs": jobs}


def make_handler(lab):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/state":
                return self._send(200, lab.state())
            self._send(404, {"error": "not found"})

        def do_POST(self):
            try:
                n = min(int(self.headers.get("Content-Length") or 0), 1_000_000)
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise LabError("expected a JSON object")
                if self.path == "/deploy":
                    return self._send(200, lab.deploy(body.get("topology")))
                if self.path == "/link":
                    lab.set_link(str(body.get("a")), str(body.get("b")), bool(body.get("up")))
                    return self._send(200, {"ok": True})
                if self.path == "/traffic":
                    jid = lab.traffic(str(body.get("src")), str(body.get("dst")),
                                      body.get("kind"), body.get("seconds", 10))
                    return self._send(200, {"id": jid})
                if self.path == "/traffic/stop":
                    lab.stop_job(body.get("id", 0))
                    return self._send(200, {"ok": True})
                return self._send(404, {"error": "not found"})
            except topo_doc.TopologyError as exc:
                return self._send(400, {"error": "invalid topology", "problems": exc.problems})
            except (LabError, ValueError, TypeError) as exc:
                return self._send(400, {"error": str(exc)})
            except Exception as exc:   # keep the agent alive
                return self._send(500, {"error": "%s: %s" % (type(exc).__name__, exc)})

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--template", help="start from topology/topologies/<name>.json")
    ap.add_argument("--port", type=int, default=8081)
    ap.add_argument("--controller-ip", default="127.0.0.1")
    ap.add_argument("--controller-port", type=int, default=6653)
    ap.add_argument("--userspace", action="store_true",
                    help="userspace Open vSwitch (no kernel module needed, e.g. WSL)")
    args = ap.parse_args()
    if args.userspace:
        os.environ["CAMPUS_OVS_DATAPATH"] = "user"
    if os.geteuid() != 0:
        raise SystemExit("run with sudo (Mininet needs root)")

    from mininet.clean import cleanup
    from mininet.log import setLogLevel
    setLogLevel("critical")
    cleanup()
    setLogLevel("warning")

    doc = (topo_doc.load(os.path.join(topo_doc.TEMPLATES, args.template + ".json"))
           if args.template else topo_doc.load_active())
    lab = Lab(args.controller_ip, args.controller_port)
    lab.start(doc)
    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(lab))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print("lab up: %s - %d routers/switches, %d PCs/servers"
          % (doc["name"], len(spec.SWITCHES), len(spec.HOSTS)))
    print("open http://127.0.0.1:8080/  (Ctrl+C stops the network)")

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *a: stop.set())
    try:
        while not stop.wait(1):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        print("\nstopping network")
        httpd.shutdown()
        with lab.lock:
            lab.stop()


if __name__ == "__main__":
    main()
