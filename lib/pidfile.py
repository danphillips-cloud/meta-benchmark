"""Shared UI server pidfile. Stdlib only.

Both servers write muse-runs/server.pid after binding the port,
and the Go runner mirrors this file exactly. The record names
the pid, port and served version plus how the process started,
so a launcher can prove it still holds the same process before
it signals anything. A bare pid can't prove that, because pids
get reused once a killed server is gone.
"""
import json
import os
import subprocess
from pathlib import Path


def _ps(pid, field):
    # C locale and UTC keep the start time comparable when the
    # server and the launcher inherited different settings.
    try:
        out = subprocess.run(
            ["ps", "-p", str(pid), "-o", field + "="],
            capture_output=True, text=True,
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC"}).stdout
    except OSError:
        return ""
    return out.strip()


def process_identity(pid):
    """(started, command) for pid as the OS reports them now.

    Either part is empty when the OS won't say, and an empty
    part never verifies. Linux reads /proc. macOS uses ps.
    """
    proc = Path(f"/proc/{pid}")
    if (proc / "stat").is_file():
        try:
            stat = (proc / "stat").read_text(errors="replace")
            # The name in parentheses can hold spaces or brackets,
            # so count fields after the last one. Start time is
            # field 22 overall, which is index 19 from there.
            fields = stat.rsplit(")", 1)[1].split()
            started = fields[19]
            command = (proc / "cmdline").read_bytes() \
                .replace(b"\0", b" ").decode(errors="replace").strip()
            return started, command
        except (OSError, IndexError):
            return "", ""
    return _ps(pid, "lstart"), _ps(pid, "command")


def write(path, port, version):
    """Record this process as the server on port. Best effort.

    Callers bind the port first, so the record only ever names a
    process that really held it.
    """
    # A preview on another port shares this data dir. It must
    # not clobber a record whose process is still alive, or the
    # real server goes stale with no proof left.
    existing = read(path)
    if existing is not None and existing["port"] != port \
            and process_identity(existing["pid"]) == \
            (existing["started"], existing["command"]):
        return
    started, command = process_identity(os.getpid())
    record = {"pid": os.getpid(), "port": port, "version": version,
              "started": started, "command": command}
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(record) + "\n")
    except OSError:
        pass


def read(path):
    """The pidfile record, or None for anything else.

    A pid-only file from an older Go server reads as None here.
    It never carried enough to prove ownership.
    """
    try:
        record = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    for key in ("pid", "port", "version"):
        value = record.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            return None
    if record["pid"] <= 0:
        return None
    if not record.get("started") or not record.get("command"):
        return None
    return record


def verified(path, port, version, identity=None):
    """The pid to signal, or None when ownership isn't proven.

    The record must name this port and the version the port just
    answered with, and the pid must still be the very process
    that wrote it. Anything less leaves the process alone.
    """
    record = read(path)
    if record is None or record["port"] != port \
            or record["version"] != version:
        return None
    started, command = (identity or process_identity)(record["pid"])
    if (started, command) != (record["started"], record["command"]):
        return None
    return record["pid"]


def remove(path):
    """Clear the pidfile when it names this process."""
    record = read(path)
    if record is not None and record["pid"] == os.getpid():
        try:
            Path(path).unlink()
        except OSError:
            pass
