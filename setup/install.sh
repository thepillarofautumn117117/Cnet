#!/usr/bin/env bash
# One-time setup for the SDN campus project (Ubuntu 22.04+, also inside WSL2).
#   - Mininet, Open vSwitch, iperf3 from apt (run with the system python3)
#   - os-ken (maintained Ryu fork) + networkx in a project venv for the controller
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

echo "==> Installing Mininet, Open vSwitch, iperf3, matplotlib (needs sudo)"
sudo apt-get update
sudo apt-get install -y mininet openvswitch-switch iperf3 python3-venv \
    python3-matplotlib python3-numpy
# Open vSwitch: systemd if it's there, otherwise the service script (WSL without systemd)
if ! sudo systemctl enable --now openvswitch-switch 2>/dev/null; then
    sudo service openvswitch-switch start || sudo /usr/share/openvswitch/scripts/ovs-ctl start
fi
if grep -qi microsoft /proc/version; then
    echo "==> WSL detected - checking kernel features (see docs/WINDOWS_WSL.md)"
    bash "$ROOT/setup/wsl_check.sh" || true
fi

echo "==> Creating controller venv at $ROOT/.venv"
python3 -m venv "$ROOT/.venv"
"$ROOT/.venv/bin/pip" install --upgrade pip
"$ROOT/.venv/bin/pip" install -r "$ROOT/requirements.txt"

echo "==> Checking installation"
"$ROOT/.venv/bin/python" -c "import os_ken, networkx; print('os-ken + networkx OK')"
python3 -c "import mininet.net; print('mininet OK')"
sudo ovs-vsctl --version | head -1
iperf3 --version | head -1

echo
echo "Done. Start the controller with:   ./run_controller.sh"
echo "Then start the network with:       sudo python3 topology/lab.py"
echo "Dashboard:                         http://127.0.0.1:8080/"
