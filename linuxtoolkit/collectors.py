"""High-level snapshots assembled from :mod:`linuxtoolkit.sysapi`.

The UI only ever renders these dictionaries, which keeps the GTK code thin
and lets every collector be exercised from a plain terminal.
"""

from __future__ import annotations

import time

from . import sysapi as S


def overview() -> dict:
    """Everything the dashboard needs in one pass."""
    mem = S.meminfo()
    si = S.libc_sysinfo()
    swap = S.swapinfo()
    loads = S.loadavg()
    online, cores = S.cpu_count()
    temps = S.temperatures()
    batteries = S.battery()
    procs = S.processes()

    total_kb = mem.get("MemTotal", 0)
    avail_kb = mem.get("MemAvailable", mem.get("MemFree", 0))
    used_kb = max(0, total_kb - avail_kb)
    cached = mem.get("Cached", 0) + mem.get("SReclaimable", 0)
    dirty = mem.get("Dirty", 0)
    writeback = mem.get("Writeback", 0)

    return {
        "hostname": S.gethostname(),
        "distro": S.distro_name(),
        "kernel": S.uname()["release"],
        "arch": S.uname()["machine"],
        "uptime": S.uptime(),
        "boot_time": S.boot_time(),
        "loads": loads,
        "cpu_model": S.cpu_model(),
        "cpu_online": online,
        "cpu_cores": cores,
        "cpu_freqs": S.cpu_frequencies(),
        "governors": S.cpu_governors(),
        "mem_total": total_kb * 1024,
        "mem_used": used_kb * 1024,
        "mem_avail": avail_kb * 1024,
        "mem_cached": cached * 1024,
        "mem_dirty": (dirty + writeback) * 1024,
        "swap_total": swap["total"],
        "swap_used": swap["used"],
        "sysinfo_procs": si["procs"],
        "proc_total": len(procs),
        "top_procs": procs[:6],
        "temps": temps[:6],
        "battery": batteries,
        "failed_units": S.failed_units(),
        "session": {
            "type": os_environ("XDG_SESSION_TYPE"),
            "desktop": os_environ("XDG_CURRENT_DESKTOP"),
            "user": os_environ("USER"),
            "display": os_environ("DISPLAY"),
        },
    }


def os_environ(key: str) -> str:
    import os
    return os.environ.get(key, "-") or "-"


def cpu_snapshot(sampler: S.CpuSampler | None = None,
                 previous: dict | None = None) -> dict:
    """CPU + I/O rates; pass the previous result to compute deltas."""
    sampler = sampler or S.CpuSampler()
    per_cpu = sampler.sample()
    now = time.time()
    disks = S.diskstats()
    nets = S.interfaces()
    out = {
        "per_cpu": per_cpu,
        "total": per_cpu[0] if per_cpu else 0.0,
        "at": now,
        "freqs": S.cpu_frequencies(),
        "loads": S.loadavg(),
        "disks": [],
        "nets": [],
    }
    if previous:
        dt = max(1e-6, now - previous.get("at", now))
        out["disks"] = S.disk_io_delta(previous.get("diskstats", {}), disks, dt)
        prev_net = previous.get("nets_raw", {})
        for nic in nets:
            old = prev_net.get(nic["name"], {})
            nic = dict(nic)
            nic["rx_rate"] = max(0, nic.get("rx_bytes", 0) - old.get("rx_bytes", 0)) / dt
            nic["tx_rate"] = max(0, nic.get("tx_bytes", 0) - old.get("tx_bytes", 0)) / dt
            out["nets"].append(nic)
    else:
        out["nets"] = [dict(n, rx_rate=0.0, tx_rate=0.0) for n in nets]
    out["diskstats"] = disks
    out["nets_raw"] = {n["name"]: n for n in nets}
    return out


def storage() -> dict:
    mounts = S.mounts()
    real = [m for m in mounts if not m["fstype"] in
            ("proc", "sysfs", "devtmpfs", "devpts", "cgroup", "cgroup2", "pstore",
             "securityfs", "debugfs", "tracefs", "configfs", "fusectl", "mqueue",
             "hugetlbfs", "bpf", "autofs", "binfmt_misc", "efivarfs", "ramfs",
             "rpc_pipefs", "nsfs", "squashfs")]
    return {
        "mounts": real,
        "all_mounts": mounts,
        "devices": S.block_devices(),
        "swaps": S.swapinfo(),
        "total": sum(m["size"] for m in real),
    }


def network() -> dict:
    return {
        "interfaces": S.interfaces(),
        "routes": S.routes(),
        "arp": S.arp_table(),
        "sockets": S.sockets(),
        "resolv": S.resolver_config(),
        "hosts": S.hosts_file(),
    }


def kernel_view() -> dict:
    return {
        "uname": S.uname(),
        "cmdline": S.kernel_cmdline(),
        "sysctl_tree": S.sysctl_tree(),
        "modules": S.modules(),
        "limits": S.limits(),
        "distro": S.os_release(),
        "cpu": S.cpu_topology(),
    }


def hardware() -> dict:
    return {
        "cpu": S.cpu_topology(),
        "temps": S.temperatures(),
        "fans": S.fans(),
        "battery": S.battery(),
        "pci": S.lspci(),
        "usb": S.lsusb(),
        "disks": S.block_devices(),
        "packages": S.package_summary(),
        "os": S.os_release(),
        "uname": S.uname(),
    }


def users_view() -> dict:
    return {"users": S.users(), "groups": S.groups()}


def self_test() -> dict:
    """Cheap health check used by --selftest: proves the kernel layer works."""
    return {
        "hostname": S.gethostname(),
        "kernel": S.uname()["release"],
        "distro": S.distro_name(),
        "cpus": S.cpu_count(),
        "mem_kb": S.meminfo().get("MemTotal", 0),
        "loads": S.loadavg(),
        "sysinfo_ok": S.libc_sysinfo()["ok"],
        "processes": len(S.processes()),
        "mounts": len(S.mounts()),
        "interfaces": [i["name"] for i in S.interfaces()],
        "sockets": len(S.sockets()),
        "temps": len(S.temperatures()),
        "sysctls_ipv4": len(S.sysctl_list("net.ipv4")),
        "services": len(S.services()),
        "packages": S.package_summary()["total"],
    }
