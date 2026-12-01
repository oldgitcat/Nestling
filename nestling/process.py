"""Process and port helpers shared by the adapter and test doubles."""

from __future__ import annotations

import os
import socket
import subprocess


def terminate(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), 15)
    except (ProcessLookupError, PermissionError):
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), 9)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            # SIGKILL guarantees termination; reap it so a long-lived parent
            # does not retain a zombie and returncode becomes available.
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def free_port(low: int = 0, high: int = 0) -> int:
    """Return a bindable port. With low>0, search the given range."""
    if low == 0:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]
    for port in range(low, high):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free port in range")
