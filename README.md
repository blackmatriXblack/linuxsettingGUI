# Linux Toolkit

A native GTK3 control panel for Linux. Everything it shows comes straight from
the kernel's own interfaces — `/proc`, `/sys`, direct syscalls and a handful of
`libc` calls through `ctypes` — so it works on any distribution with Python 3
and PyGObject. No daemon, no background service, no telemetry.

## Run

```bash
python3 -m linuxtoolkit          # launch the GUI
python3 -m linuxtoolkit --selftest   # print a JSON health check of the kernel layer
```

or use the launcher:

```bash
./linuxgui
```

Requirements: `python3-gi` (PyGObject) with GTK 3, `libgtk-3-0`.
Optional but used when present: `systemctl`, `journalctl`, `ip`, `ping`,
`lspci`, `dmesg`, `umount`, `modprobe`.

## Pages

| Page | Kernel/data source | Actions |
| --- | --- | --- |
| **System overview** | `/proc/meminfo`, `/proc/stat`, `/proc/uptime`, `sysinfo(2)`, `/sys/class/hwmon`, `/sys/class/thermal` | live CPU/memory/swap bars, per-CPU utilisation, busiest processes, sensors, failed units |
| **Processes** | `/proc/[pid]/stat`, `statm`, `status`, `cmdline`, `fd`, `cgroup` | SIGTERM/SIGKILL/SIGSTOP/SIGCONT, `nice`, CPU affinity, deep details |
| **systemd services** | `systemctl list-units` / `list-unit-files` | start, stop, restart, reload, enable, disable, status |
| **Storage** | `/proc/self/mounts`, `statvfs(3)`, `/sys/class/block`, `/proc/diskstats`, `/proc/swaps` | unmount, mount, `sync(2)` |
| **Networking** | `/sys/class/net`, `/proc/net/dev`, `/proc/net/route`, `/proc/net/arp`, `/proc/net/{tcp,udp}{,6}` | interface up/down, ping, DNS lookup |
| **Users & groups** | `getpwall`, `getgrall`, utmp via `who`/`last` | session and login history |
| **Kernel** | `/proc/sys`, `/proc/modules`, `getrlimit(2)`, `/proc/cmdline` | write runtime tunables, unload modules |
| **Hardware** | sysfs, `lspci`, `/sys/bus/usb`, package database | full hardware report |
| **Logs** | `journalctl`, `dmesg` | filter by unit, error-only view |
| **Session & power** | `systemctl`, `loginctl` | lock, suspend, hibernate, reboot, power off |
| **Command runner** | `/bin/sh` | run arbitrary commands and capture output |

## Layout

```
linuxtoolkit/
  sysapi.py      # /proc, /sys, libc/syscalls — no GUI imports, fully testable
  collectors.py  # aggregates sysapi into page-ready snapshots
  ui.py          # GTK3 window, one class per page
```

`sysapi` and `collectors` have no GTK dependency, so they can be imported,
scripted or tested from a plain terminal or a cron job:

```python
from linuxtoolkit import sysapi as S
print(S.loadavg(), S.meminfo()["MemAvailable"], S.processes()[:3])
S.set_priority(1234, 10)
S.sysctl_set("vm.swappiness", "10")
```

## Notes

* Pages refresh on demand; the overview and process list poll on a timer.
* Writes to `/proc/sys`, `umount`, `modprobe -r` and `systemctl` respect normal
  Unix permissions — the GUI reports `permission denied` rather than escalating.
* Power actions ask for confirmation before calling `systemctl`.
