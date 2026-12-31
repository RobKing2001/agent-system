#!/usr/bin/env python3
"""Read-only health collector for Linux / Raspberry Pi. Standard library only.

Optional JSON on stdin: {"backup_paths": ["/mnt/backup"]}
Prints one JSON object. Each check is {"status": "ok", "value": ...} when it was
measured, or {"status": "unknown" | "not_configured" | "not_applicable", "reason": ...}.
Only counts and names are returned, never raw log text, because outsiders can
write to logs (for example through the username of a failed login).
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time


class Skip(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status


def run(*cmd, timeout=60):
    if not shutil.which(cmd[0]):
        raise Skip("unknown", f"{cmd[0]} is not installed")
    env = {**os.environ, "LC_ALL": "C"}
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                          timeout=timeout, env=env, stdin=subprocess.DEVNULL)


def disk(_):
    out, seen = {}, set()
    with open("/proc/mounts") as f:
        for line in f:
            dev, mount, fstype = line.split()[:3]
            if not dev.startswith("/dev/") or dev.startswith("/dev/loop") or dev in seen:
                continue
            if fstype in ("squashfs", "iso9660"):
                continue
            mount = mount.replace("\\040", " ")
            if not os.path.isdir(mount):
                continue
            seen.add(dev)
            s = os.statvfs(mount)
            used = s.f_blocks - s.f_bfree
            if used + s.f_bavail == 0:
                continue
            out[mount] = {"used_pct": round(100 * used / (used + s.f_bavail), 1),
                          "free_gb": round(s.f_bavail * s.f_frsize / 1e9, 1)}
    if not out:
        raise Skip("unknown", "no disk-backed filesystems found")
    return out


def memory(_):
    with open("/proc/meminfo") as f:
        m = {k: int(v.split()[0]) for k, v in (line.split(":", 1) for line in f)}
    return {"used_pct": round(100 * (1 - m["MemAvailable"] / m["MemTotal"]), 1)}


def load(_):
    return {"per_core_15m": round(os.getloadavg()[2] / (os.cpu_count() or 1), 2)}


def uptime(_):
    with open("/proc/uptime") as f:
        return {"days": round(float(f.read().split()[0]) / 86400, 1)}


def temperature(_):
    path = "/sys/class/thermal/thermal_zone0/temp"
    if not os.path.exists(path):
        raise Skip("not_applicable", "no temperature sensor")
    with open(path) as f:
        return {"celsius": round(int(f.read()) / 1000, 1)}


def pi_power(_):
    if not shutil.which("vcgencmd"):
        raise Skip("not_applicable", "not a Raspberry Pi")
    r = run("vcgencmd", "get_throttled")
    match = re.search(r"throttled=0x([0-9a-fA-F]+)", r.stdout)
    if not match:
        raise Skip("unknown", "vcgencmd failed (is the user in the video group?)")
    bits = int(match.group(1), 16)
    return {"undervoltage_now": bool(bits & 0x1), "throttled_now": bool(bits & 0x4),
            "undervoltage_since_boot": bool(bits & 0x10000),
            "throttled_since_boot": bool(bits & 0x40000)}


def services(_):
    r = run("systemctl", "list-units", "--failed", "--plain", "--no-legend", "--no-pager")
    if r.returncode != 0:
        raise Skip("unknown", "systemctl could not list units")
    return {"failed": [line.split()[0] for line in r.stdout.splitlines() if line.strip()]}


def updates(_):
    r = run("apt-get", "-s", "-o", "Debug::NoLocking=true", "dist-upgrade")
    if r.returncode != 0:
        raise Skip("unknown", "apt-get simulation failed")
    inst = [line for line in r.stdout.splitlines() if line.startswith("Inst ")]
    stamp = "/var/lib/apt/periodic/update-success-stamp"
    path = stamp if os.path.exists(stamp) else "/var/lib/apt/lists"
    return {"pending": len(inst),
            "security": sum("security" in line.lower() for line in inst),
            "list_age_days": round((time.time() - os.path.getmtime(path)) / 86400, 1)}


def reboot(_):
    if not os.path.isdir("/run"):
        raise Skip("unknown", "/run is missing")
    return {"required": os.path.exists("/run/reboot-required")}


def logins(_):
    # Without permission, or without a journal, the query below looks like "0 failures".
    # Seeing an entry from systemd itself (PID 1) proves the system journal is readable.
    probe = run("journalctl", "-q", "_PID=1", "-n", "1", "--no-pager", "-o", "cat")
    if probe.returncode != 0 or not probe.stdout.strip():
        raise Skip("unknown", "cannot read the system journal (add the user to the "
                              "systemd-journal group)")
    r = run("journalctl", "_COMM=sshd", "+", "_COMM=sshd-session",
            "--since", "-24h", "--no-pager", "-o", "cat")
    if r.returncode not in (0, 1):  # 1 can mean "no matching entries"
        raise Skip("unknown", "journalctl failed")
    lines = r.stdout.splitlines()
    # One attempt can log both messages, so take the larger count, not the sum.
    return {"failed_24h": max(sum(x.startswith("Failed ") for x in lines),
                              sum(x.startswith("Invalid user ") for x in lines))}


def backups(opts):
    paths = opts.get("backup_paths") or []
    if not paths:
        raise Skip("not_configured", "no backup_paths set for this host")
    out = {}
    for path in paths:
        try:
            if os.path.isdir(path):
                times = [e.stat(follow_symlinks=False).st_mtime for e in os.scandir(path)]
            else:
                times = [os.path.getmtime(path)]
            out[path] = {"age_hours": round((time.time() - max(times)) / 3600, 1)
                         if times else None}
        except OSError as e:
            out[path] = {"age_hours": None, "error": e.strerror}
    return out


CHECKS = {f.__name__: f for f in (disk, memory, load, uptime, temperature, pi_power,
                                  services, updates, reboot, logins, backups)}


def main():
    raw = "" if sys.stdin.isatty() else sys.stdin.read()
    opts = json.loads(raw) if raw.strip() else {}
    results = {}
    for name, check in CHECKS.items():
        try:
            results[name] = {"status": "ok", "value": check(opts)}
        except Skip as e:
            results[name] = {"status": e.status, "reason": str(e)}
        except Exception as e:  # one broken check must not hide the others
            results[name] = {"status": "unknown", "reason": type(e).__name__}
    print(json.dumps({"hostname": socket.gethostname(), "os": "linux", "checks": results}))


if __name__ == "__main__":
    main()
