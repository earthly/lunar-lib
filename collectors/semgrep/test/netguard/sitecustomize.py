"""Test-only: log every outbound socket connect to $NETGUARD_LOG, so a case can
prove a run made no network calls. Loaded through PYTHONPATH by test/run.sh."""
import os
import socket

_log = os.environ.get("NETGUARD_LOG")
if _log:
    _connect = socket.socket.connect

    def _logged_connect(self, address):
        with open(_log, "a") as f:
            f.write(f"connect {address}\n")
        return _connect(self, address)

    socket.socket.connect = _logged_connect
