# tracker_server.py
# MCP server that saves course assignment trackers as JSON files in TRACKER_DIR (default <repo>/data/trackers).
# Run by Claude CLI over stdio. Requires: pip install mcp  (Python 3.10+; works with mcp 1.x and 2.x)

import json
import os
import re
from datetime import datetime

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as Server
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as Server
    from mcp.server.fastmcp.exceptions import ToolError

# Set TRACKER_DIR in the MCP config's "env" to choose where trackers are saved.
_DEFAULT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "trackers")
TRACKER_DIR = os.path.expanduser(os.environ.get("TRACKER_DIR", _DEFAULT_DIR))

mcp = Server("tracker-storage")


def _path_for(course: str) -> str:
    """Turn a course name into a safe file path inside TRACKER_DIR."""
    slug = re.sub(r"[^A-Za-z0-9 _.-]", "", course).strip().replace(" ", "_")
    slug = slug.lstrip(".")  # no hidden files, no ".."
    if not slug:
        raise ToolError(f"Invalid course name: {course!r}")
    return os.path.join(TRACKER_DIR, f"{slug}.json")


@mcp.tool()
def save_tracker(course: str, assignments: list[dict], notes: str = "") -> str:
    """Save (or overwrite) the assignment tracker for a course.

    Each assignment is an object with keys: assignment (title), due (date),
    points, and what_to_do (short description of the work).
    """
    os.makedirs(TRACKER_DIR, exist_ok=True)
    data = {
        "course": course,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "assignments": assignments,
        "notes": notes,
    }
    path = _path_for(course)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)  # atomic, so a crash never leaves a half-written file
    return f"Saved tracker for {course} with {len(assignments)} assignments."


@mcp.tool()
def read_tracker(course: str) -> str:
    """Read the saved assignment tracker for a course."""
    path = _path_for(course)
    if not os.path.exists(path):
        raise ToolError(f"No tracker found for {course}.")
    with open(path) as f:
        data = json.load(f)
    lines = [f"Tracker for {data['course']} (saved {data['saved_at']})"]
    if data.get("notes"):
        lines.append(f"Notes: {data['notes']}")
    lines.append(f"Assignments: {len(data['assignments'])}")
    for a in data["assignments"]:
        lines.append(
            f"  - {a.get('assignment', 'untitled')} | due {a.get('due', 'N/A')} | "
            f"{a.get('points', 'N/A')} pts | {a.get('what_to_do', 'N/A')}"
        )
    return "\n".join(lines)


@mcp.tool()
def list_trackers() -> str:
    """List all saved course trackers."""
    os.makedirs(TRACKER_DIR, exist_ok=True)
    files = sorted(f for f in os.listdir(TRACKER_DIR) if f.endswith(".json"))
    if not files:
        return "No trackers saved yet."
    result = ["Saved trackers:"]
    for name in files:
        try:
            with open(os.path.join(TRACKER_DIR, name)) as fh:
                data = json.load(fh)
            result.append(
                f"  {data['course']} — {len(data['assignments'])} assignments, saved {data['saved_at']}"
            )
        except (OSError, json.JSONDecodeError, KeyError):
            result.append(f"  {name} — unreadable, skipped")
    return "\n".join(result)


@mcp.tool()
def delete_tracker(course: str) -> str:
    """Delete the saved tracker for a course."""
    path = _path_for(course)
    if not os.path.exists(path):
        raise ToolError(f"No tracker found for {course}.")
    os.remove(path)
    return f"Deleted tracker for {course}."


if __name__ == "__main__":
    mcp.run()  # stdio transport