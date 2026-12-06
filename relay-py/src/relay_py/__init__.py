from __future__ import annotations


def main() -> None:
    import argparse

    import uvicorn

    from relay_py.config import RelaySettings

    settings = RelaySettings.from_env()
    parser = argparse.ArgumentParser(prog="relay-py", description="Worktree Relay Control Plane")
    parser.add_argument("--host", default=settings.bind_host)
    parser.add_argument("--port", type=int, default=settings.bind_port)
    args = parser.parse_args()

    uvicorn.run(
        "relay_py.main:app",
        host=args.host,
        port=args.port,
        log_level="info",
    )
