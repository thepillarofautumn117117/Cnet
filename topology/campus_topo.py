#!/usr/bin/env python3
"""Mininet network built from the active topology document (campus by default).

For the dashboard-driven lab use `sudo python3 topology/lab.py`. This script
is the plain Mininet-CLI way to run the same network:

    sudo python3 topology/campus_topo.py
    mininet> pingall
    mininet> link a1 d1 down
"""
import argparse
import os
import sys
from functools import partial

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mininet.cli import CLI  # noqa: E402
from mininet.link import TCIntf, TCLink  # noqa: E402
from mininet.log import setLogLevel  # noqa: E402
from mininet.net import Mininet  # noqa: E402
from mininet.node import OVSSwitch, RemoteController  # noqa: E402
from mininet.topo import Topo  # noqa: E402

import campus_spec as spec  # noqa: E402

SERVER_PORTS = range(5201, 5206)   # iperf3 servers on every "server" host


class QuietTCIntf(TCIntf):
    """TCIntf that drops tc's harmless 'sch_htb: quantum of class ... is big'
    warning (HTB's default r2q at 20-100 Mbps); real tc errors still print."""

    def tc(self, cmd, tc="tc"):
        out = super().tc(cmd, tc)
        return "\n".join(line for line in out.splitlines()
                         if "quantum of class" not in line).strip()


class CampusLink(TCLink):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("cls1", QuietTCIntf)
        kwargs.setdefault("cls2", QuietTCIntf)
        super().__init__(*args, **kwargs)


class CampusTopo(Topo):
    """Whatever campus_spec currently describes (routers and switches are both OVS)."""

    def build(self, queue_size=spec.QUEUE_SIZE):
        for name, (dpid, *_rest) in spec.SWITCHES.items():
            self.addSwitch(name, dpid=spec.dpid_str(dpid), protocols="OpenFlow13")
        for a, b, bw, delay in spec.SWITCH_LINKS:
            self.addLink(a, b, bw=bw, delay=delay, max_queue_size=queue_size)
        for name, (ip, mac, sw, _type) in spec.HOSTS.items():
            bw, delay = spec.HOST_LINKS[name]
            self.addHost(name, ip=ip + "/24", mac=mac)
            self.addLink(name, sw, bw=bw, delay=delay)


topos = {"campus": CampusTopo}


def build_net(controller_ip="127.0.0.1", controller_port=6653):
    # CAMPUS_OVS_DATAPATH=user runs Open vSwitch in userspace: slower, but needs no
    # openvswitch kernel module (useful on WSL kernels without it)
    datapath = os.environ.get("CAMPUS_OVS_DATAPATH", "kernel")
    switch = partial(OVSSwitch, datapath="user" if datapath == "user" else "kernel")
    net = Mininet(topo=CampusTopo(), switch=switch, link=CampusLink,
                  controller=None, autoSetMacs=False, autoStaticArp=False)
    net.addController("ctrl", controller=RemoteController,
                      ip=controller_ip, port=controller_port)
    return net


def _no_ipv6(node, intfs=("all", "default", "lo")):
    for key in intfs:
        node.cmd("sysctl -qw net.ipv6.conf.%s.disable_ipv6=1" % key)


def quiet_ipv6(net):
    """Disable IPv6 so hosts/switch ports don't spray ND/RS multicast."""
    for h in net.hosts:
        _no_ipv6(h)
    for sw in net.switches:
        _no_ipv6(sw, [i.name for i in sw.intfList() if i.name != "lo"])


def start_host_services(host):
    """iperf3 + HTTP servers on 'server' hosts."""
    if spec.HOSTS.get(host.name, (None, None, None, None))[3] != "server":
        return
    for port in SERVER_PORTS:
        host.cmd("iperf3 -s -D -i 0.1 -p %d" % port)
    host.cmd("cd /tmp && python3 -m http.server 80 >/dev/null 2>&1 &")


def start_servers(net):
    for h in net.hosts:
        start_host_services(h)


def add_host_live(net, name):
    """Plug a PC/server (already in campus_spec) into the running network."""
    ip, mac, switch, _type = spec.HOSTS[name]
    bw, delay = spec.HOST_LINKS[name]
    host = net.addHost(name, ip=ip + "/24", mac=mac)
    sw = net.get(switch)
    link = net.addLink(host, sw, bw=bw, delay=delay)
    sw.attach(link.intf2)                      # new OVS port -> PortStatus ADD
    host.configDefault()
    _no_ipv6(host)
    _no_ipv6(sw, [link.intf2.name])
    start_host_services(host)
    return host


def remove_host_live(net, name):
    """Unplug a PC/server: the switch port disappears (PortStatus DELETE)."""
    host = net.get(name)
    for link in [l for l in net.links if host in (l.intf1.node, l.intf2.node)]:
        far = link.intf2 if link.intf1.node is host else link.intf1
        if isinstance(far.node, OVSSwitch):
            far.node.detach(far)
        net.delLink(link)
    host.cmd("pkill -f 'iperf3 -s' ; true")
    net.delHost(host)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--controller-ip", default="127.0.0.1")
    parser.add_argument("--controller-port", type=int, default=6653)
    parser.add_argument("--userspace", action="store_true",
                        help="userspace Open vSwitch (no kernel module needed, e.g. WSL)")
    args = parser.parse_args()
    if args.userspace:
        os.environ["CAMPUS_OVS_DATAPATH"] = "user"
    setLogLevel("warning")
    net = build_net(args.controller_ip, args.controller_port)
    net.start()
    quiet_ipv6(net)
    start_servers(net)
    print("network up: %d switches/routers, %d hosts - dashboard http://127.0.0.1:8080/"
          % (len(net.switches), len(net.hosts)))
    CLI(net)
    net.stop()


if __name__ == "__main__":
    main()
