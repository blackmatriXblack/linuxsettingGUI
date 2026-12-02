"""Low-level access to the Linux kernel's exported interfaces.

Everything here is plain Python: files under ``/proc`` and ``/sys``, direct
syscalls through :mod:`os`, and a few C library functions through
:mod:`ctypes`.  No third-party dependencies, so the module can be imported
and unit-tested without a display.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import pwd
import grp
import shutil
import socket
import struct
import subprocess
import time

# --------------------------------------------------------------------------
# generic helpers
# --------------------------------------------------------------------------


def read_text(path: str, default: str = "") -> str:
    """Read a (possibly binary) kernel file as UTF-8 text, never raising."""
    try:
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return default


def write_text(path: str, value: str) -> tuple[bool, str]:
    """Write to a kernel file (e.g. /proc/sys/...). Returns (ok, message)."""
    try:
        with open(path, "wb") as fh:
            fh.write(str(value).encode())
        return True, f"{path} = {value}"
    except PermissionError:
        return False, f"permission denied: {path} (needs root)"
    except OSError as exc:
        return False, f"{path}: {exc.strerror or exc}"


def read_int(path: str, default: int = -1) -> int:
    try:
        return int(read_text(path).strip())
    except (TypeError, ValueError):
        return default


def ls(path: str) -> list[str]:
    """Sorted directory listing, empty on error."""
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def run(cmd: list[str] | str, timeout: float = 20.0) -> tuple[int, str]:
    """Run an external tool; returns (exit code, stdout+stderr).

    127 means the tool is missing, 124 means it timed out.  Never raises.
    """
    if isinstance(cmd, str):
        cmd = ["/bin/sh", "-c", cmd]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except FileNotFoundError:
        return 127, "%s: command not found" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "%s: timed out after %ss" % (cmd[0], timeout)
    except OSError as exc:
        return 1, str(exc)


def have(tool: str) -> bool:
    return shutil.which(tool) is not None


def human_bytes(n: float, precision: int = 1) -> str:
    """1536 -> '1.5 KiB'."""
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(n) < 1024.0 or unit == "PiB":
            if unit == "B":
                return "%d B" % int(n)
            return "%.*f %s" % (precision, n, unit)
        n /= 1024.0
    return "%d B" % int(n)


def human_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append("%dd" % days)
    if hours or days:
        parts.append("%dh" % hours)
    if minutes or hours or days:
        parts.append("%dm" % minutes)
    parts.append("%ds" % secs)
    return " ".join(parts)


# --------------------------------------------------------------------------
# libc: uname, getloadavg, gethostname, sysinfo
# --------------------------------------------------------------------------

try:
    _libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
except OSError:  # pragma: no cover - exotic environments
    _libc = None

_SYSINFO_SIZE = 256  # comfortably larger than struct sysinfo (112 bytes on x86_64)


def libc_sysinfo() -> dict:
    """Call libc's sysinfo(2) and decode ``struct sysinfo``.

    Falls back to /proc/meminfo when the call is unavailable.
    """
    info = {"ok": False, "uptime": 0.0, "loads": (0.0, 0.0, 0.0),
            "totalram": 0, "freeram": 0, "sharedram": 0, "bufferram": 0,
            "totalswap": 0, "freeswap": 0, "procs": 0, "mem_unit": 1}
    if _libc is not None:
        buf = ctypes.create_string_buffer(_SYSINFO_SIZE)
        try:
            if _libc.sysinfo(buf) == 0:
                raw = buf.raw
                uptime = struct.unpack_from("q", raw, 0)[0]
                loads = struct.unpack_from("QQQ", raw, 8)
                totalram, freeram, sharedram, bufferram, totalswap, freeswap = (
                    struct.unpack_from("QQQQQQ", raw, 32)
                )
                procs = struct.unpack_from("H", raw, 80)[0]
                mem_unit = struct.unpack_from("I", raw, 104)[0] or 1
                info.update(
                    ok=True,
                    uptime=float(uptime),
                    loads=tuple(v / 65536.0 for v in loads),
                    totalram=totalram * mem_unit,
                    freeram=freeram * mem_unit,
                    sharedram=sharedram * mem_unit,
                    bufferram=bufferram * mem_unit,
                    totalswap=totalswap * mem_unit,
                    freeswap=freeswap * mem_unit,
                    procs=procs,
                    mem_unit=mem_unit,
                )
                return info
        except (ValueError, struct.error):
            pass
    ram = meminfo()
    info.update(
        ok=True,
        uptime=uptime(),
        loads=tuple(os.getloadavg()),
        totalram=ram.get("MemTotal", 0) * 1024,
        freeram=ram.get("MemFree", 0) * 1024,
        sharedram=ram.get("Shmem", 0) * 1024,
        bufferram=ram.get("Buffers", 0) * 1024,
        totalswap=ram.get("SwapTotal", 0) * 1024,
        freeswap=ram.get("SwapFree", 0) * 1024,
        procs=len(ls("/proc")),
    )
    return info


def libc_getloadavg() -> tuple[float, float, float]:
    if _libc is not None:
        arr = (ctypes.c_double * 3)()
        try:
            if _libc.getloadavg(arr, 3) == 3:
                return (arr[0], arr[1], arr[2])
        except AttributeError:
            pass
    try:
        return tuple(os.getloadavg())  # type: ignore[return-value]
    except OSError:
        return (0.0, 0.0, 0.0)


def gethostname() -> str:
    """gethostname(2) via libc, falling back to os.uname()."""
    if _libc is not None:
        buf = ctypes.create_string_buffer(256)
        try:
            if _libc.gethostname(buf, 256) == 0:
                return buf.value.decode("utf-8", "replace")
        except AttributeError:
            pass
    return socket.gethostname()


# --------------------------------------------------------------------------
# identity / release information
# --------------------------------------------------------------------------


def uname() -> dict:
    u = os.uname()
    return {
        "sysname": u.sysname,
        "nodename": u.nodename,
        "release": u.release,
        "version": u.version,
        "machine": u.machine,
    }


def os_release() -> dict:
    data = {}
    for line in read_text("/etc/os-release").splitlines():
        if "=" in line:
            key, _, value = line.partition("=")
            data[key.strip()] = value.strip().strip('"').strip("'")
    return data


def distro_name() -> str:
    rel = os_release()
    return rel.get("PRETTY_NAME") or rel.get("NAME") or uname()["sysname"]


def uid_name(uid: int) -> str:
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def gid_name(gid: int) -> str:
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return str(gid)


def users() -> list[dict]:
    out = []
    for entry in pwd.getpwall():
        out.append({
            "name": entry.pw_name,
            "uid": entry.pw_uid,
            "gid": entry.pw_gid,
            "group": gid_name(entry.pw_gid),
            "home": entry.pw_dir,
            "shell": entry.pw_shell,
            "gecos": entry.pw_gecos.split(",")[0],
        })
    return out


def groups() -> list[dict]:
    return [{"name": g.gr_name, "gid": g.gr_gid,
             "members": ", ".join(g.gr_mem) or "-"} for g in grp.getgrall()]


# --------------------------------------------------------------------------
# time, uptime, load
# --------------------------------------------------------------------------


def uptime() -> float:
    try:
        return float(read_text("/proc/uptime").split()[0])
    except (IndexError, ValueError):
        return 0.0


def boot_time() -> float:
    return time.time() - uptime()


def loadavg() -> tuple[float, float, float]:
    return libc_getloadavg()


def proc_stat_summary() -> dict:
    """Aggregate counters from /proc/stat."""
    out = {}
    for line in read_text("/proc/stat").splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "ctxt" and len(parts) > 1:
            out["context_switches"] = int(parts[1])
        elif parts[0] == "btime" and len(parts) > 1:
            out["boot_time"] = int(parts[1])
        elif parts[0] == "processes" and len(parts) > 1:
            out["forks"] = int(parts[1])
        elif parts[0] == "procs_running" and len(parts) > 1:
            out["running"] = int(parts[1])
        elif parts[0] == "procs_blocked" and len(parts) > 1:
            out["blocked"] = int(parts[1])
    return out


# --------------------------------------------------------------------------
# CPU
# --------------------------------------------------------------------------

_CPU_FIELDS = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")


def cpu_times() -> list[dict]:
    """Per-CPU jiffy counters from /proc/stat (index 0 = 'cpu' aggregate)."""
    rows = []
    for line in read_text("/proc/stat").splitlines():
        if not line.startswith("cpu"):
            continue
        parts = line.split()
        name = parts[0]
        values = [int(v) for v in parts[1:9]]
        values += [0] * (8 - len(values))
        row = dict(zip(_CPU_FIELDS, values))
        row["name"] = "total" if name == "cpu" else name[3:]
        row["total"] = sum(values)
        row["busy"] = row["total"] - row["idle"] - row["iowait"]
        rows.append(row)
    return rows


class CpuSampler:
    """Turns two /proc/stat snapshots into per-CPU utilisation percentages."""

    def __init__(self) -> None:
        self._prev = None

    def sample(self) -> list[float]:
        now = cpu_times()
        prev, self._prev = self._prev, now
        if not prev or len(prev) != len(now):
            return [0.0] * len(now)
        out = []
        for old, new in zip(prev, now):
            delta_total = new["total"] - old["total"]
            delta_busy = new["busy"] - old["busy"]
            out.append(100.0 * delta_busy / delta_total if delta_total > 0 else 0.0)
        return out


def cpu_model() -> str:
    text = read_text("/proc/cpuinfo")
    for line in text.splitlines():
        if line.lower().startswith(("model name", "hardware", "cpu model")):
            return line.split(":", 1)[1].strip()
    return uname()["machine"]


def cpu_count() -> tuple[int, int]:
    """(online logical CPUs, physical core count)."""
    online = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    cores = set()
    phys_id = core_id = 0
    text = read_text("/proc/cpuinfo")
    for line in text.splitlines():
        if line.startswith("physical id"):
            phys_id = line.split(":", 1)[1].strip()
        elif line.startswith("core id"):
            core_id = line.split(":", 1)[1].strip()
            cores.add((phys_id, core_id))
    return online, len(cores) or online


def cpu_frequencies() -> list[int]:
    """scaling_cur_freq in kHz for every CPU, empty when unavailable."""
    freqs = []
    for cpu in ls("/sys/devices/system/cpu"):
        if not cpu.startswith("cpu") or not cpu[3:].isdigit():
            continue
        freqs.append(read_int(f"/sys/devices/system/cpu/{cpu}/cpufreq/scaling_cur_freq"))
    return [f for f in freqs if f > 0]


def cpu_governors() -> dict[str, str]:
    out = {}
    for cpu in ls("/sys/devices/system/cpu"):
        if cpu.startswith("cpu") and cpu[3:].isdigit():
            gov = read_text(f"/sys/devices/system/cpu/{cpu}/cpufreq/scaling_governor").strip()
            if gov:
                out[cpu] = gov
    return out


def cpu_affinity(pid: int) -> list[int] | None:
    try:
        return sorted(os.sched_getaffinity(pid))
    except (OSError, AttributeError):
        return None


# --------------------------------------------------------------------------
# memory
# --------------------------------------------------------------------------


def meminfo() -> dict[str, int]:
    """All /proc/meminfo values in KiB."""
    out = {}
    for line in read_text("/proc/meminfo").splitlines():
        key, _, rest = line.partition(":")
        try:
            out[key.strip()] = int(rest.split()[0])
        except (IndexError, ValueError):
            continue
    return out


def swapinfo() -> dict:
    total = free = 0
    for line in read_text("/proc/swaps").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 4:
            total += int(parts[2]) * 1024
            free += int(parts[3]) * 1024
    return {"total": total, "free": free, "used": total - free,
            "devices": max(0, len(read_text("/proc/swaps").splitlines()) - 1)}


# --------------------------------------------------------------------------
# processes: /proc/[pid]
# --------------------------------------------------------------------------

CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
PAGE_SIZE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096


def _proc_fields(pid: str) -> dict | None:
    raw = read_text(f"/proc/{pid}/stat")
    if not raw:
        return None
    # comm may contain spaces and parentheses, so split around the last ')'.
    left = raw.find("(")
    right = raw.rfind(")")
    if left < 0 or right < 0:
        return None
    name = raw[left + 1:right]
    rest = raw[right + 2:].split()
    if len(rest) < 22:
        return None
    try:
        return {
            "pid": int(pid),
            "name": name,
            "state": rest[0],
            "ppid": int(rest[1]),
            "utime": int(rest[11]),
            "stime": int(rest[12]),
            "nice": int(rest[16]),
            "threads": int(rest[17]),
            "starttime": int(rest[19]),
            "vsize": int(rest[20]),
            "rss_pages": int(rest[21]),
        }
    except (IndexError, ValueError):
        return None


def processes() -> list[dict]:
    """Every visible process, straight from /proc."""
    total_jiffies = 0
    for row in cpu_times():
        if row["name"] == "total":
            total_jiffies = row["total"]
            break
    boot = boot_time()
    out = []
    for pip in ls("/proc"):
        if not pip.isdigit():
            continue
        info = _proc_fields(pip)
        if info is None:
            continue
        try:
            st = os.stat(f"/proc/{pip}")
            uid = st.st_uid
        except OSError:
            uid = 0
        cmdline = read_text(f"/proc/{pip}/cmdline").replace("\0", " ").strip()
        cpu = 100.0 * (info["utime"] + info["stime"]) / total_jiffies if total_jiffies else 0.0
        out.append({
            "pid": info["pid"],
            "ppid": info["ppid"],
            "name": info["name"],
            "user": uid_name(uid),
            "uid": uid,
            "state": info["state"],
            "nice": info["nice"],
            "threads": info["threads"],
            "cpu": cpu,
            "mem": info["rss_pages"] * PAGE_SIZE / 1024 / 1024,
            "started": boot + info["starttime"] / CLK_TCK,
            "cmdline": cmdline or "[%s]" % info["name"],
        })
    out.sort(key=lambda p: p["cpu"], reverse=True)
    return out


def process_detail(pid: int) -> dict:
    """A deep look at one process: status, limits, fds, cgroup."""
    detail = {"pid": pid}
    status = {}
    for line in read_text(f"/proc/{pid}/status").splitlines():
        key, _, value = line.partition(":")
        status[key.strip()] = value.strip()
    detail["status"] = status
    detail["cmdline"] = read_text(f"/proc/{pid}/cmdline").replace("\0", " ").strip()
    detail["exe"] = os.readlink(f"/proc/{pid}/exe") if os.path.exists(f"/proc/{pid}/exe") else "?"
    try:
        detail["cwd"] = os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        detail["cwd"] = "?"
    detail["root"] = read_text(f"/proc/{pid}/cgroup").strip()
    detail["fds"] = len(ls(f"/proc/{pid}/fd"))
    try:
        detail["affinity"] = sorted(os.sched_getaffinity(pid))
    except OSError:
        detail["affinity"] = []
    try:
        detail["nice"] = os.getpriority(os.PRIO_PROCESS, pid)
    except OSError:
        detail["nice"] = None
    detail["environ_count"] = len([
        x for x in read_text(f"/proc/{pid}/environ").split("\0") if x
    ])
    return detail


def signal_process(pid: int, sig: int) -> tuple[bool, str]:
    try:
        os.kill(pid, sig)
        return True, f"sent signal {sig} to {pid}"
    except ProcessLookupError:
        return False, f"no such process: {pid}"
    except PermissionError:
        return False, f"permission denied for pid {pid}"
    except OSError as exc:
        return False, str(exc)


def set_priority(pid: int, nice: int) -> tuple[bool, str]:
    nice = max(-20, min(19, int(nice)))
    try:
        os.setpriority(os.PRIO_PROCESS, pid, nice)
        return True, f"nice({pid}) = {nice}"
    except PermissionError:
        return False, "permission denied (lowering nice below 0 needs root)"
    except OSError as exc:
        return False, str(exc)


def set_affinity(pid: int, cpus: list[int]) -> tuple[bool, str]:
    try:
        os.sched_setaffinity(pid, set(cpus))
        return True, f"affinity({pid}) = {sorted(cpus)}"
    except PermissionError:
        return False, "permission denied"
    except OSError as exc:
        return False, str(exc)


# --------------------------------------------------------------------------
# filesystems, block devices
# --------------------------------------------------------------------------


def mounts() -> list[dict]:
    """Mount table with usage figures from statvfs(3)."""
    out = []
    seen = set()
    for line in read_text("/proc/self/mounts").splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        dev, mnt, fstype, opts = parts[0], parts[1], parts[2], parts[3]
        key = (dev, mnt)
        if key in seen:
            continue
        seen.add(key)
        size = used = free = 0
        try:
            st = os.statvfs(mnt)
            size = st.f_blocks * st.f_frsize
            free = st.f_bfree * st.f_frsize
            avail = st.f_bavail * st.f_frsize
            used = size - free
            free = avail
        except OSError:
            pass
        out.append({
            "device": dev.replace("\\040", " "),
            "mountpoint": mnt.replace("\\040", " "),
            "fstype": fstype,
            "options": opts,
            "size": size,
            "used": used,
            "free": free,
            "percent": (100.0 * used / size) if size else 0.0,
            "readonly": "ro" in opts.split(","),
        })
    return out


def block_devices() -> list[dict]:
    """Block devices from /sys/class/block."""
    out = []
    for name in ls("/sys/class/block"):
        base = f"/sys/class/block/{name}"
        sectors = read_int(f"{base}/size", 0)
        removable = read_int(f"{base}/removable", 0)
        rotational = read_int(f"{base}/queue/rotational", -1)
        out.append({
            "name": name,
            "size": sectors * 512,
            "model": read_text(f"{base}/device/model").strip(),
            "vendor": read_text(f"{base}/device/vendor").strip(),
            "removable": bool(removable),
            "rotational": rotational == 1,
            "readonly": read_int(f"{base}/ro", 0) == 1,
            "partitions": [p for p in ls(base) if p.startswith(name)],
        })
    return out


def diskstats() -> dict[str, dict]:
    out = {}
    for line in read_text("/proc/diskstats").splitlines():
        parts = line.split()
        if len(parts) < 14:
            continue
        name = parts[2]
        try:
            out[name] = {
                "reads": int(parts[3]),
                "reads_merged": int(parts[4]),
                "sectors_read": int(parts[5]),
                "read_ms": int(parts[6]),
                "writes": int(parts[7]),
                "sectors_written": int(parts[9]),
                "write_ms": int(parts[10]),
                "io_ms": int(parts[12]),
            }
        except (IndexError, ValueError):
            continue
    return out


def disk_io_delta(before: dict, after: dict, seconds: float) -> list[dict]:
    rows = []
    for name, now in after.items():
        if name not in before or seconds <= 0:
            continue
        old = before[name]
        rows.append({
            "device": name,
            "read_bps": (now["sectors_read"] - old["sectors_read"]) * 512 / seconds,
            "write_bps": (now["sectors_written"] - old["sectors_written"]) * 512 / seconds,
            "iops": ((now["reads"] - old["reads"]) + (now["writes"] - old["writes"])) / seconds,
        })
    rows.sort(key=lambda r: r["read_bps"] + r["write_bps"], reverse=True)
    return rows


# --------------------------------------------------------------------------
# networking: /proc/net
# --------------------------------------------------------------------------

_TCP_STATES = {
    "01": "ESTABLISHED", "02": "SYN_SENT", "03": "SYN_RECV", "04": "FIN_WAIT1",
    "05": "FIN_WAIT2", "06": "TIME_WAIT", "07": "CLOSE", "08": "CLOSE_WAIT",
    "09": "LAST_ACK", "0A": "LISTEN", "0B": "CLOSING", "0C": "NEW_SYN_RECV",
}


def _hex_addr(hexaddr: str, v6: bool) -> str:
    ip, _, port = hexaddr.partition(":")
    port = int(port, 16)
    if v6:
        packed = b"".join(
            struct.pack("<I", int(ip[i:i + 8], 16)) for i in range(0, 32, 8)
        )
        try:
            addr = socket.inet_ntop(socket.AF_INET6, packed)
        except OSError:
            addr = ip
    else:
        addr = socket.inet_ntoa(struct.pack("<I", int(ip, 16)))
    return f"[{addr}]:{port}" if v6 else f"{addr}:{port}"


def sockets() -> list[dict]:
    """TCP/UDP sockets decoded from /proc/net/{tcp,tcp6,udp,udp6}."""
    out = []
    for proto in ("tcp", "tcp6", "udp", "udp6"):
        v6 = proto.endswith("6")
        for line in read_text(f"/proc/net/{proto}").splitlines()[1:]:
            parts = line.split()
            if len(parts) < 10:
                continue
            uid = int(parts[7])
            out.append({
                "proto": proto.upper(),
                "local": _hex_addr(parts[1], v6),
                "remote": _hex_addr(parts[2], v6),
                "state": _TCP_STATES.get(parts[3], parts[3]),
                "uid": uid,
                "user": uid_name(uid),
                "inode": parts[9],
            })
    return out


def interfaces() -> list[dict]:
    """Per-interface counters and addresses from /sys/class/net."""
    stats = {}
    for line in read_text("/proc/net/dev").splitlines()[2:]:
        name, _, rest = line.partition(":")
        cols = rest.split()
        if len(cols) >= 16:
            stats[name.strip()] = {
                "rx_bytes": int(cols[0]),
                "rx_packets": int(cols[1]),
                "rx_errs": int(cols[2]),
                "rx_drop": int(cols[3]),
                "tx_bytes": int(cols[8]),
                "tx_packets": int(cols[9]),
                "tx_errs": int(cols[10]),
                "tx_drop": int(cols[11]),
            }
    out = []
    for name in ls("/sys/class/net"):
        base = f"/sys/class/net/{name}"
        mac = read_text(f"{base}/address").strip()
        operstate = read_text(f"{base}/operstate").strip()
        speed = read_int(f"{base}/speed", 0)
        mtu = read_int(f"{base}/mtu", 0)
        addrs = []
        rc, txt = run(["ip", "-o", "addr", "show", "dev", name], timeout=5)
        if rc == 0:
            for line in txt.splitlines():
                words = line.split()
                if "inet" in words:
                    i = words.index("inet")
                    addrs.append(words[i + 1])
                if "inet6" in words:
                    i = words.index("inet6")
                    addrs.append(words[i + 1] + " (v6)")
        row = {
            "name": name,
            "mac": mac,
            "state": operstate,
            "speed": speed,
            "mtu": mtu,
            "addresses": addrs,
            "wireless": os.path.exists(f"{base}/wireless"),
            "loopback": name == "lo",
        }
        row.update(stats.get(name, {}))
        out.append(row)
    return out


def routes() -> list[dict]:
    out = []
    for line in read_text("/proc/net/route").splitlines()[1:]:
        parts = line.split()
        if len(parts) < 8:
            continue
        def _ip(h: str) -> str:
            try:
                return socket.inet_ntoa(struct.pack("<I", int(h, 16)))
            except (ValueError, OSError):
                return h
        out.append({
            "iface": parts[0],
            "destination": _ip(parts[1]),
            "gateway": _ip(parts[2]),
            "flags": parts[3],
            "mask": _ip(parts[7]),
        })
    return out


def arp_table() -> list[dict]:
    out = []
    for line in read_text("/proc/net/arp").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 6:
            out.append({"ip": parts[0], "hw_type": parts[1], "flags": parts[2],
                        "mac": parts[3], "device": parts[5]})
    return out


def resolver_config() -> list[str]:
    lines = []
    for path in ("/etc/resolv.conf",):
        for line in read_text(path).splitlines():
            if line.strip() and not line.strip().startswith("#"):
                lines.append(line.strip())
    return lines


def hosts_file() -> list[str]:
    return [ln for ln in read_text("/etc/hosts").splitlines() if ln.strip()]


# --------------------------------------------------------------------------
# sensors, battery, hardware
# --------------------------------------------------------------------------


def temperatures() -> list[dict]:
    """hwmon + thermal zones, in degrees Celsius."""
    out = []
    for hw in ls("/sys/class/hwmon"):
        base = f"/sys/class/hwmon/{hw}"
        chip = read_text(f"{base}/name").strip() or hw
        for fname in ls(base):
            if fname.startswith("temp") and fname.endswith("_input"):
                milli = read_int(f"{base}/{fname}", 0)
                if milli == 0:
                    continue
                label_file = f"{base}/{fname[:-6]}_label"
                label = read_text(label_file).strip() or fname.split("_")[0]
                out.append({"chip": chip, "label": label, "celsius": milli / 1000.0})
    for zone in ls("/sys/class/thermal"):
        if not zone.startswith("thermal_zone"):
            continue
        base = f"/sys/class/thermal/{zone}"
        milli = read_int(f"{base}/temp", 0)
        if milli:
            out.append({
                "chip": read_text(f"{base}/type").strip() or zone,
                "label": zone,
                "celsius": milli / 1000.0,
            })
    return out


def fans() -> list[dict]:
    out = []
    for hw in ls("/sys/class/hwmon"):
        base = f"/sys/class/hwmon/{hw}"
        chip = read_text(f"{base}/name").strip() or hw
        for fname in ls(base):
            if fname.startswith("fan") and fname.endswith("_input"):
                out.append({"chip": chip, "label": fname[:-6],
                            "rpm": read_int(f"{base}/{fname}", 0)})
    return out


def battery() -> list[dict]:
    out = []
    for name in ls("/sys/class/power_supply"):
        base = f"/sys/class/power_supply/{name}"
        if read_text(f"{base}/type").strip() not in ("Battery", "UPS"):
            continue
        out.append({
            "name": name,
            "status": read_text(f"{base}/status").strip(),
            "capacity": read_int(f"{base}/capacity", -1),
            "energy_now": read_int(f"{base}/energy_now", 0),
            "energy_full": read_int(f"{base}/energy_full", 0),
            "power_now": read_int(f"{base}/power_now", 0),
            "voltage": read_int(f"{base}/voltage_now", 0),
        })
    return out


def lspci() -> list[str]:
    rc, txt = run(["lspci"], timeout=10)
    return txt.splitlines() if rc == 0 else []


def lsusb() -> list[dict]:
    out = []
    for dev in ls("/sys/bus/usb/devices"):
        base = f"/sys/bus/usb/devices/{dev}"
        vid = read_text(f"{base}/idVendor").strip()
        if not vid:
            continue
        out.append({
            "id": dev,
            "vendor_id": vid,
            "product_id": read_text(f"{base}/idProduct").strip(),
            "manufacturer": read_text(f"{base}/manufacturer").strip(),
            "product": read_text(f"{base}/product").strip() or "(unnamed device)",
            "speed": read_text(f"{base}/speed").strip(),
        })
    return out


def modules() -> list[dict]:
    out = []
    for line in read_text("/proc/modules").splitlines():
        parts = line.split()
        if len(parts) >= 6:
            out.append({
                "name": parts[0],
                "size": int(parts[1]),
                "refcount": parts[2],
                "used_by": parts[3] if parts[3] != "-" else "",
                "state": parts[4],
            })
    return out


def cpu_topology() -> dict:
    """One row per logical CPU with its online state and frequency."""
    rows = []
    for cpu in ls("/sys/devices/system/cpu"):
        if not (cpu.startswith("cpu") and cpu[3:].isdigit()):
            continue
        base = f"/sys/devices/system/cpu/{cpu}"
        rows.append({
            "cpu": cpu,
            "online": read_int(f"{base}/online", 1) == 1,
            "freq_khz": read_int(f"{base}/cpufreq/scaling_cur_freq", 0),
            "governor": read_text(f"{base}/cpufreq/scaling_governor").strip(),
        })
    return {"cpus": rows, "model": cpu_model(), "online": cpu_count()[0]}


# --------------------------------------------------------------------------
# kernel tunables: /proc/sys
# --------------------------------------------------------------------------

SYSCTL_ROOT = "/proc/sys"


def sysctl_tree() -> dict[str, list[str]]:
    """Nested listing of /proc/sys, one level of directory names."""
    tree = {}
    for top in ls(SYSCTL_ROOT):
        top_path = os.path.join(SYSCTL_ROOT, top)
        if os.path.isdir(top_path):
            tree[top] = ls(top_path)
    return tree


def sysctl_list(dotted: str) -> list[dict]:
    """All sysctls under e.g. 'net.ipv4' with their current values."""
    path = os.path.join(SYSCTL_ROOT, dotted.replace(".", "/"))
    rows = []
    if os.path.isfile(path):
        rows.append({"key": dotted, "value": read_text(path).strip(), "path": path})
        return rows
    for name in ls(path):
        full = os.path.join(path, name)
        if os.path.isfile(full):
            rows.append({"key": f"{dotted}.{name}",
                         "value": read_text(full).strip(), "path": full})
        elif os.path.isdir(full):
            for inner in ls(full):
                f2 = os.path.join(full, inner)
                if os.path.isfile(f2):
                    rows.append({"key": f"{dotted}.{name}.{inner}",
                                 "value": read_text(f2).strip(), "path": f2})
    return rows


def sysctl_get(key: str) -> str:
    return read_text(os.path.join(SYSCTL_ROOT, key.replace(".", "/"))).strip()


def sysctl_set(key: str, value: str) -> tuple[bool, str]:
    return write_text(os.path.join(SYSCTL_ROOT, key.replace(".", "/")), value + "\n")


def kernel_cmdline() -> list[str]:
    return [tok for tok in read_text("/proc/cmdline").strip().split() if tok]


def limits() -> list[dict]:
    """getrlimit(2) values for this process."""
    import resource

    names = ["NOFILE", "NPROC", "CORE", "STACK", "MEMLOCK", "NICE", "RTPRIO", "AS"]
    rows = []
    for name in names:
        ident = getattr(resource, "RLIMIT_" + name, None)
        if ident is None:
            continue
        try:
            soft, hard = resource.getrlimit(ident)
        except (OSError, ValueError):
            continue
        rows.append({"resource": name, "soft": soft, "hard": hard})
    return rows


# --------------------------------------------------------------------------
# systemd: services, units, journal, power
# --------------------------------------------------------------------------


def services() -> list[dict]:
    """Loaded service units via systemctl (falls back to an empty list)."""
    if not have("systemctl"):
        return []
    rc, txt = run(
        ["systemctl", "list-units", "--type=service", "--all", "--no-pager",
         "--no-legend", "--plain"],
        timeout=15,
    )
    if rc != 0:
        return []
    enabled_map = {}
    rc2, files_txt = run(
        ["systemctl", "list-unit-files", "--type=service", "--no-pager",
         "--no-legend", "--plain"],
        timeout=15,
    )
    if rc2 == 0:
        for line in files_txt.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                enabled_map[parts[0]] = parts[1]
    rows = []
    for line in txt.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4:
            continue
        unit = parts[0].lstrip("●• ")
        if not unit.endswith(".service"):
            continue
        desc = parts[4] if len(parts) > 4 else ""
        rows.append({
            "unit": unit,
            "load": parts[1],
            "active": parts[2],
            "sub": parts[3],
            "description": desc.strip(),
            "enabled": enabled_map.get(unit, "n/a"),
        })
    return rows


def service_action(unit: str, action: str) -> tuple[bool, str]:
    rc, txt = run(["systemctl", action, unit], timeout=45)
    return rc == 0, txt.strip() or f"systemctl {action} {unit}: exit {rc}"


def unit_status(unit: str) -> str:
    rc, txt = run(["systemctl", "status", unit, "--no-pager", "-l", "--full"], timeout=15)
    return txt


def journal(lines: int = 300, unit: str = "", since: str = "") -> list[str]:
    if not have("journalctl"):
        return ["journalctl not available on this system"]
    cmd = ["journalctl", "-n", str(lines), "--no-pager", "-o", "short-iso"]
    if unit:
        cmd += ["-u", unit]
    if since:
        cmd += ["--since", since]
    rc, txt = run(cmd, timeout=20)
    return txt.splitlines() if txt else [f"journalctl failed (exit {rc})"]


def dmesg_tail(lines: int = 200) -> list[str]:
    rc, txt = run(["dmesg", "--ctime"], timeout=10)
    if rc != 0:
        rc, txt = run(["dmesg"], timeout=10)
    if rc != 0:
        return [txt.strip() or "dmesg is restricted (kernel.dmesg_restrict)"]
    return txt.splitlines()[-lines:]


def failed_units() -> list[str]:
    rc, txt = run(["systemctl", "list-units", "--state=failed", "--no-pager",
                   "--no-legend", "--plain"], timeout=10)
    return [ln for ln in txt.splitlines() if ln.strip()] if rc == 0 else []


def power_action(action: str) -> tuple[bool, str]:
    """action: poweroff | reboot | suspend | hibernate | hybrid-sleep | soft-reboot"""
    if action not in {"poweroff", "reboot", "suspend", "hibernate",
                      "hybrid-sleep", "soft-reboot", "halt"}:
        return False, "unknown power action"
    rc, txt = run(["systemctl", action], timeout=30)
    return rc == 0, txt.strip() or f"systemctl {action} requested"


# --------------------------------------------------------------------------
# packages
# --------------------------------------------------------------------------


def package_summary() -> dict:
    info = {"manager": "unknown", "total": 0, "sample": []}
    if have("dpkg-query"):
        rc, txt = run(["dpkg-query", "-f", "${Package}\t${Version}\t${Status}\n", "-W"], timeout=30)
        if rc == 0:
            lines = [ln for ln in txt.splitlines() if ln.strip()]
            installed = [ln for ln in lines if "install ok installed" in ln]
            info.update(manager="dpkg", total=len(installed) or len(lines),
                        sample=[ln.split("\t")[0] for ln in (installed or lines)[:200]])
            return info
    if have("rpm"):
        rc, txt = run(["rpm", "-qa"], timeout=30)
        if rc == 0:
            names = [ln for ln in txt.splitlines() if ln.strip()]
            info.update(manager="rpm", total=len(names), sample=[n.split("-")[0] for n in names[:200]])
            return info
    if have("pacman"):
        rc, txt = run(["pacman", "-Q"], timeout=30)
        if rc == 0:
            names = [ln.split()[0] for ln in txt.splitlines() if ln.strip()]
            info.update(manager="pacman", total=len(names), sample=names[:200])
    return info
