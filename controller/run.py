#!/usr/bin/env python3
"""Launcher for the campus controller.

os-ken 5.x no longer ships the ``osken-manager`` command, so this does the same
job: parse options, enable LLDP link discovery, and run our app (os-ken pulls
in its OpenFlow handler and topology discovery service automatically).

    .venv/bin/python controller/run.py [--campus-policy baseline|load_aware]
                                       [--campus-rest-port 8080]
                                       [--ofp-tcp-listen-port 6653] [--verbose]
"""
import logging
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "topology"))


def main():
    argv = sys.argv[1:]
    verbose = "--verbose" in argv
    argv = [a for a in argv if a != "--verbose"]
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s.%(msecs)03d %(levelname)-5s %(name)s: %(message)s",
                        datefmt="%H:%M:%S")

    from os_ken import cfg
    from os_ken.base import app_manager  # noqa: F401  (import first: avoids a circular import)
    import os_ken.controller.controller  # noqa: F401  registers --ofp-* options
    import os_ken.topology.switches      # noqa: F401  registers --observe-links
    import campus_router                 # noqa: F401  registers --campus-* options

    if not any(a.startswith("--ofp-tcp-listen-port") for a in argv):
        argv += ["--ofp-tcp-listen-port", "6653"]
    if "--observe-links" not in argv:
        argv.append("--observe-links")
    cfg.CONF(args=argv, project="os_ken")

    from os_ken.base.app_manager import AppManager
    AppManager.run_apps(["campus_router"])


if __name__ == "__main__":
    main()
