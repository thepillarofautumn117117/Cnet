"""JSON REST API + dashboard server (stdlib http.server in its own thread).

GET  /                        dashboard (dashboard/index.html)
GET  /api/topology            discovered switches, links (state, load), hosts, policy
GET  /api/flows               active flows with class, policy and current path
GET  /api/switch/<name>       one device: ports, forwarding table, counters
GET  /api/policy              current mode + tunables
POST /api/policy              {"mode": "baseline"|"load_aware", "flush": true}
POST /api/flush               remove all installed flows
GET  /api/events?since=T      link / reroute / host / policy event log
GET  /api/of?since=SEQ        OpenFlow messages between controller and switches
                              (&chatter=0 hides stats/echo/LLDP, &limit=N)
GET  /api/controller          controller summary + message counters by type
GET  /api/design              deployed topology document + template names
GET  /api/templates/<name>    a template topology
POST /api/design/check        {"topology": doc} -> validated doc + what deploying it does
GET  /api/lab/state           lab agent state (failed links, traffic tests)
POST /api/lab/deploy          {"topology": doc}
POST /api/lab/link            {"a", "b", "up"}
POST /api/lab/traffic         {"src", "dst", "kind": "ping"|"bulk", "seconds"}
POST /api/lab/traffic/stop    {"id"}

Every POST must carry the header ``X-Campus: 1`` and the Host header must be
the dashboard's own address. Browsers cannot add custom headers to cross-site
requests without a CORS preflight (which this server never approves), so a
web page you happen to visit cannot drive the controller or the root-level lab.
"""
import ipaddress
import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import topo_doc

LOG = logging.getLogger("campus.rest")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DASHBOARD = os.path.join(ROOT, "dashboard")
STATIC = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js",
          "/control.js": "control.js", "/windows.js": "windows.js", "/style.css": "style.css"}
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8"}
LAB_POSTS = {"/api/lab/link": "/link", "/api/lab/traffic": "/traffic",
             "/api/lab/traffic/stop": "/traffic/stop"}


def host_allowed(host, allowed_hosts, port):
    """Known names, or any IP-address literal on our port. DNS rebinding needs a
    hostname, so IP literals are safe - and they let the dashboard be opened via
    the machine's address (e.g. WSL's IP from Windows, or another PC on the LAN)."""
    host = (host or "").lower()
    if host in allowed_hosts:
        return True
    name, _, p = host.rpartition(":")
    if p != str(port):
        return False
    try:
        ipaddress.ip_address(name.strip("[]"))
        return True
    except ValueError:
        return False


def make_handler(app, allowed_hosts, port):
    class Handler(BaseHTTPRequestHandler):
        server_version = "CampusSDN/1.0"

        def log_message(self, fmt, *args):  # keep the controller log readable
            LOG.debug(fmt, *args)

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self):
            return host_allowed(self.headers.get("Host"), allowed_hosts, port)

        def _json_body(self):
            n = min(int(self.headers.get("Content-Length") or 0), 1_000_000)
            if not n:
                return {}
            try:
                body = json.loads(self.rfile.read(n))
            except ValueError:
                return None
            return body if isinstance(body, dict) else None

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "unexpected Host header"})
            url = urlparse(self.path)
            q = parse_qs(url.query)
            path = url.path
            try:
                if path in STATIC:
                    fn = STATIC[path]
                    with open(os.path.join(DASHBOARD, fn), "rb") as fh:
                        return self._send(200, fh.read(), TYPES[os.path.splitext(fn)[1]])
                if path == "/api/topology":
                    return self._send(200, app.api_topology())
                if path == "/api/flows":
                    return self._send(200, app.api_flows())
                if path == "/api/policy":
                    return self._send(200, app.api_policy())
                if path == "/api/events":
                    return self._send(200, app.api_events(float(q.get("since", ["0"])[0])))
                if path == "/api/of":
                    return self._send(200, app.api_of(
                        int(q.get("since", ["0"])[0]), limit=min(int(q.get("limit", ["500"])[0]), 2000),
                        chatter=q.get("chatter", ["1"])[0] != "0"))
                if path == "/api/controller":
                    return self._send(200, app.api_controller())
                if path.startswith("/api/switch/"):
                    info = app.api_switch(unquote(path[len("/api/switch/"):]))
                    return self._send(200 if info else 404, info or {"error": "unknown device"})
                if path == "/api/design":
                    return self._send(200, app.api_design())
                if path.startswith("/api/templates/"):
                    doc = app.api_template(unquote(path[len("/api/templates/"):]))
                    return self._send(200 if doc else 404, doc or {"error": "no such template"})
                if path == "/api/lab/state":
                    return self._send(*app.lab_call("GET", "/state"))
                return self._send(404, {"error": "not found"})
            except Exception as exc:  # never kill the server thread
                LOG.exception("GET %s failed", self.path)
                return self._send(500, {"error": str(exc)})

        def do_POST(self):
            if not self._host_ok() or self.headers.get("X-Campus") != "1":
                return self._send(403, {"error": "missing X-Campus header or bad Host"})
            path = urlparse(self.path).path
            body = self._json_body()
            if body is None:
                return self._send(400, {"error": "expected a JSON object"})
            try:
                if path == "/api/policy":
                    ok, msg = app.set_mode(body.get("mode"), flush=body.get("flush", True))
                    return self._send(200 if ok else 400,
                                      app.api_policy() if ok else {"error": msg})
                if path == "/api/flush":
                    return self._send(200, {"flushed": app.flush_flows(reason="api")})
                if path == "/api/design/check":
                    return self._send(200, app.check_design(body.get("topology")))
                if path == "/api/lab/deploy":
                    return self._send(*app.lab_deploy(body.get("topology")))
                if path in LAB_POSTS:
                    return self._send(*app.lab_call("POST", LAB_POSTS[path], body))
                return self._send(404, {"error": "not found"})
            except topo_doc.TopologyError as exc:
                return self._send(400, {"error": "invalid topology", "problems": exc.problems})
            except Exception as exc:
                LOG.exception("POST %s failed", self.path)
                return self._send(500, {"error": str(exc)})

    return Handler


class RestServer:
    def __init__(self, app, host="127.0.0.1", port=8080):
        allowed = {"127.0.0.1:%d" % port, "localhost:%d" % port, "%s:%d" % (host, port)}
        self.httpd = ThreadingHTTPServer((host, port), make_handler(app, allowed, port))
        self.httpd.daemon_threads = True

    def serve_forever(self):
        self.httpd.serve_forever()
