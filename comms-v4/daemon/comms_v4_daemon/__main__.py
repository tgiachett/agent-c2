"""Entry point for the comms v4 daemon."""

from __future__ import annotations

import os

import uvicorn


def main() -> None:
    host = os.environ.get("QTC_DAEMON_HOST", "127.0.0.1")
    port = int(os.environ.get("QTC_DAEMON_PORT", "8765"))
    uvicorn.run(
        "comms_v4_daemon.app:app",
        host=host,
        port=port,
        reload=False,
    )


if __name__ == "__main__":
    main()
