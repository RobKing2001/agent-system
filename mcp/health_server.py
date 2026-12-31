# health_server.py
# MCP server for the sysadmin agent: collects health data, applies thresholds, keeps history.
# Run by Claude CLI over stdio. Requires: pip install mcp  (works with mcp 1.x and 2.x)
# It cannot change any machine. It only writes snapshots and reports to HEALTH_DIR.

import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as Server
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as Server
    from mcp.server.fastmcp.exceptions import ToolError

ROOT = Path(__file__).resolve().parent.parent
HEALTH_DIR = Path(os.path.expanduser(os.environ.get("HEALTH_DIR", str(ROOT / "data/health"))))
CONFIG = Path(os.path.expanduser(os.environ.get("HEALTH_CONFIG", str(ROOT / "config/health.json"))))
COLLECTOR = ROOT / "collectors/collect_linux.py"

mcp = Server("system-health")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _snapshots(before: date, days: int) -> list[dict]:
    """Snapshots from the `days` days before `before`, oldest first."""
    out = []
    for n in range(days, 0, -1):
        path = HEALTH_DIR / f"{before - timedelta(days=n)}.json"
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    return out


def _collect(host: dict) -> dict:
    if host.get("local"):
        cmd = [sys.executable, str(COLLECTOR)]
    else:
        target = host.get("ssh", "")
        if not target or target.startswith("-"):
            return {"reachable": False, "error": "no valid ssh target in config"}
        # The remote SSH key should be restricted to run only the collector.
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", target, "health-collect"]
    opts = json.dumps({"backup_paths": host.get("backup_paths", [])})
    try:
        r = subprocess.run(cmd, input=opts, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            return {"reachable": False, "error": f"collector exited with code {r.returncode}"}
        return {"reachable": True, "checks": json.loads(r.stdout)["checks"]}
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError) as e:
        return {"reachable": False, "error": type(e).__name__}


def _evaluate(host: dict, data: dict, limits: dict) -> list[dict]:
    name, found = host["name"], []

    def add(check, severity, message, item=""):
        found.append({"id": f"{name}/{check}" + (f":{item}" if item else ""),
                      "severity": severity, "message": message})

    def level(check, value, unit, label, item=""):
        for severity in ("critical", "warning"):
            if value >= limits[check][severity]:
                add(check, severity, f"{label} is {value}{unit} "
                    f"({severity} at {limits[check][severity]}{unit})", item)
                return

    if not data["reachable"]:
        add("reachable", "critical" if host.get("always_on", True) else "info",
            f"No data collected: {data['error']}")
        return found

    ok = {}
    for check, result in data["checks"].items():
        if result["status"] == "ok":
            ok[check] = result["value"]
        elif result["status"] in ("unknown", "not_configured"):
            add(check, result["status"], result["reason"])

    for mount, d in ok.get("disk", {}).items():
        level("disk", d["used_pct"], "%", f"Disk {mount}", mount)
    if "memory" in ok:
        level("memory", ok["memory"]["used_pct"], "%", "Memory use")
    if "load" in ok:
        level("load", ok["load"]["per_core_15m"], "", "15-minute load per core")
    if "temperature" in ok:
        level("temperature", ok["temperature"]["celsius"], " C", "CPU temperature")
    if "logins" in ok:
        level("logins", ok["logins"]["failed_24h"], "", "Failed SSH logins in 24h")
    for unit in ok.get("services", {}).get("failed", []):
        add("services", "critical", f"Service {unit} has failed", unit)
    if "updates" in ok:
        u = ok["updates"]
        if u["list_age_days"] > limits["updates"]["max_list_age_days"]:
            add("updates", "unknown", f"Package lists are {u['list_age_days']} days old, "
                "so the pending count can't be trusted")
        elif u["security"]:
            add("updates", "warning", f"{u['security']} security updates pending "
                f"({u['pending']} total)")
        elif u["pending"]:
            add("updates", "info", f"{u['pending']} updates pending, none marked security")
    if ok.get("reboot", {}).get("required"):
        add("reboot", "warning", "A reboot is needed to finish updates")
    power = ok.get("pi_power", {})
    if power.get("undervoltage_now") or power.get("throttled_now"):
        add("pi_power", "critical", "The Pi is undervolted or throttled right now")
    elif power.get("undervoltage_since_boot") or power.get("throttled_since_boot"):
        add("pi_power", "warning", "The Pi was undervolted or throttled since its last boot")
    for path, b in ok.get("backups", {}).items():
        if b["age_hours"] is None:
            add("backups", "critical", f"No backup readable at {path}", path)
        else:
            level("backups", b["age_hours"], "h", f"Newest backup in {path}", path)
    return found


def _disk_trends(today: dict, history: list[dict]) -> list[dict]:
    out = []
    for name, host in today["hosts"].items():
        for mount, now in (host.get("checks", {}).get("disk", {}).get("value") or {}).items():
            for old in history:  # oldest first
                then = (old["hosts"].get(name, {}).get("checks", {}).get("disk", {})
                        .get("value") or {}).get(mount)
                span = (date.fromisoformat(today["date"]) - date.fromisoformat(old["date"])).days
                if then is None or span < 3:
                    continue
                growth = now["used_pct"] - then["used_pct"]
                item = {"host": name, "mount": mount, "change_pct": round(growth, 1), "days": span}
                if growth >= 1:
                    item["estimated_days_to_full"] = round((100 - now["used_pct"]) * span / growth)
                out.append(item)
                break
    return out


@mcp.tool()
def run_health_check() -> str:
    """Check every configured host, save today's snapshot, and return JSON with the overall
    status, findings, what changed since the last snapshot, disk trends and raw values.
    Read-only on the hosts. Running it again replaces today's snapshot."""
    try:
        config = json.loads(CONFIG.read_text(encoding="utf-8"))
        hosts, limits = config["hosts"], config["thresholds"]
    except (OSError, ValueError, KeyError) as e:
        raise ToolError(f"Cannot read {CONFIG}: {e!r}")

    now = datetime.now()
    history = _snapshots(now.date(), 30)
    snap = {"date": str(now.date()), "taken_at": now.isoformat(timespec="seconds"),
            "hosts": {}, "findings": []}
    for host in hosts:
        data = _collect(host)
        try:
            found = _evaluate(host, data, limits)
        except (KeyError, TypeError, AttributeError) as e:
            data = {"reachable": False, "error": f"bad data or missing threshold: {e!r}"}
            found = _evaluate(host, data, limits)
        if not data["reachable"]:
            seen = [s["taken_at"] for s in history
                    if s["hosts"].get(host["name"], {}).get("reachable")]
            data["last_seen"] = seen[-1] if seen else None
        snap["hosts"][host["name"]] = data
        snap["findings"] += found

    severities = {f["severity"] for f in snap["findings"]}
    snap["overall"] = next((s for s in ("critical", "warning", "unknown") if s in severities),
                           "healthy")
    _write(HEALTH_DIR / f"{snap['date']}.json", json.dumps(snap, indent=2))

    previous = history[-1] if history else None
    changes = None
    if previous:
        before = {f["id"]: f for f in previous["findings"]}
        current = {f["id"]: f for f in snap["findings"]}
        # A finding is only resolved if its check actually ran today.
        blind = {f["id"].split(":")[0] for f in snap["findings"] if f["severity"] == "unknown"}
        down = {n for n, h in snap["hosts"].items() if not h["reachable"]}
        gone = [f for i, f in before.items() if i not in current]
        lost = [f for f in gone if f["id"].split(":")[0] in blind
                or f["id"].split("/")[0] in down]
        changes = {"compared_with": previous["date"],
                   "new": [i for i in current if i not in before],
                   "severity_changed": [{"id": i, "from": before[i]["severity"],
                                         "to": f["severity"]} for i, f in current.items()
                                        if i in before and before[i]["severity"] != f["severity"]],
                   "resolved": [f["id"] for f in gone if f not in lost],
                   "could_not_recheck": [f["id"] for f in lost]}
    return json.dumps({**snap, "changes": changes,
                       "disk_trends": _disk_trends(snap, history[-7:])}, indent=2)


@mcp.tool()
def get_health_history(days: int = 7) -> str:
    """Return the overall status and findings from earlier snapshots (1 to 30 days)."""
    if not 1 <= days <= 30:
        raise ToolError("days must be between 1 and 30")
    keep = ("date", "overall", "findings")
    snaps = _snapshots(date.today() + timedelta(days=1), days + 1)
    return json.dumps([{k: s[k] for k in keep} for s in snaps], indent=2)


@mcp.tool()
def save_health_report(markdown: str) -> str:
    """Save today's finished report as Markdown. Replaces an earlier report from today."""
    if not markdown.strip():
        raise ToolError("The report is empty")
    path = HEALTH_DIR / "reports" / f"{date.today()}.md"
    _write(path, markdown)
    return f"Saved {path}"


if __name__ == "__main__":
    mcp.run()  # stdio transport
