# Running on Windows (WSL2 + Ubuntu)

Mininet needs a Linux kernel, so on Windows everything runs inside **WSL2**; only the browser
is on Windows. Ubuntu **22.04 or newer** is required (Python 3.10+).

## 1. One-time Windows setup (PowerShell)

```powershell
wsl --install -d Ubuntu-24.04     # skip if Ubuntu is already installed
wsl --update                      # newer WSL kernels have the modules Mininet uses
wsl -l -v                         # VERSION must be 2
```
If it says version 1: `wsl --set-version Ubuntu-24.04 2`.

Recommended: enable systemd so Open vSwitch starts by itself. In Ubuntu:
```bash
printf '[boot]\nsystemd=true\n' | sudo tee /etc/wsl.conf
```
then in PowerShell `wsl --shutdown` and open Ubuntu again.

## 2. Copy the project into Ubuntu

Put the zip in the Linux file system (not under `/mnt/c`, where permissions and speed are poor):
```bash
sudo apt install -y unzip
cp /mnt/c/Users/<WindowsUser>/Downloads/campus-sdn-project.zip ~
cd ~ && unzip campus-sdn-project.zip && cd AbdurRahmanCNET
```

## 3. Install and check

```bash
bash setup/install.sh        # apt packages + Python venv (asks for the sudo password)
bash setup/wsl_check.sh      # tells you whether this WSL kernel can run the lab
```
The check prints the exact commands to use. If it reports **no openvswitch kernel module**, add
`--userspace` to the lab and experiment commands. Open vSwitch then runs in user space: slower,
but plenty for 20–100 Mbps links.

## 4. Run

Use two Ubuntu tabs in Windows Terminal:

```bash
./run_controller.sh
```
```bash
sudo python3 topology/lab.py              # add --userspace if the check said so
```
Open **http://localhost:8080/** in the Windows browser (WSL forwards localhost).

If localhost doesn't reach it (older WSL, or networking mode changed), start the controller with
`./run_controller.sh --campus-rest-host 0.0.0.0` and open `http://<WSL-IP>:8080/`, where `<WSL-IP>`
is the first address printed by `hostname -I`.

Experiments are the same as on Linux (stop the lab first):
```bash
sudo python3 experiments/run_experiment.py     # add --userspace if needed
python3 experiments/analyze.py
```
`results/` is readable from Windows at `\\wsl$\Ubuntu-24.04\home\<user>\AbdurRahmanCNET\results`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `ovs-vsctl: unix:/var/run/openvswitch/db.sock: database connection failed` | Open vSwitch isn't running: `sudo service openvswitch-switch start` (needed after every WSL restart without systemd) |
| `modprobe: FATAL: Module openvswitch not found` | use `--userspace` |
| tc errors mentioning `htb` or `netem` | the WSL kernel lacks traffic shaping: `wsl --update` in PowerShell, then `wsl --shutdown`. If it still fails, bandwidth limits won't apply, so the load-aware comparison won't show congestion. In that case use an Ubuntu VM (VirtualBox/Hyper-V) instead of WSL |
| dashboard shows "Lab offline" | `sudo python3 topology/lab.py` isn't running, or it exited with an error, so check its terminal |
| leftovers after a crash (`File exists`, `RTNETLINK answers`) | `sudo mn -c` |
| port 8080 already in use | `./run_controller.sh --campus-rest-port 8090` and open that port |
