"""Shut down Plex through its real server process inside the Nixpkgs launcher."""

import os
from pathlib import Path
import select
import signal
import sys


def stop(pid_file):
    try:
        pid = int(Path(pid_file).read_text())
        if pid <= 1:
            return
        with os.fdopen(os.pidfd_open(pid), "rb") as process:
            proc = Path("/proc") / str(pid)
            service_cgroup = Path("/proc/self/cgroup").read_bytes()
            if (proc / "cgroup").read_bytes() != service_cgroup:
                return
            if (proc / "exe").readlink().name != "Plex Media Server":
                return
            signal.pidfd_send_signal(process.fileno(), signal.SIGQUIT)
            exited = select.poll()
            exited.register(process.fileno(), select.POLLIN)
            exited.poll()
    except (FileNotFoundError, ProcessLookupError, ValueError):
        # The server may have already exited, or stopped before writing its PID file.
        pass


if __name__ == "__main__":
    stop(sys.argv[1])
