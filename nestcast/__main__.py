"""CLI entrypoint for NestCast."""

from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

import uvicorn

from .config import load_config
from .network import get_local_ip_for_peer, resolve_target_url
from .proxy import create_proxy_app
from .server import create_app
from .supervisor import CastSupervisor


def _cmd_discover(timeout: int, known_hosts: list[str] | None = None) -> int:
    print(f"Scanning local network for Cast devices ({timeout}s)...")
    devices = CastSupervisor.discover_devices(timeout=timeout, known_hosts=known_hosts)
    if not devices:
        print("No Chromecast or Nest Hub devices found.")
        return 0
    for dev in devices:
        print(
            f"- {dev['friendly_name']} | model={dev['model_name']} | "
            f"ip={dev['host']}:{dev['port']}"
        )
    return 0


def _cmd_cast_once(config_path: str | None, device: str | None, url: str | None) -> int:
    cfg = load_config(config_path)
    device_name = device or cfg.nest_hub.device_name
    known_hosts = cfg.nest_hub.known_hosts or None
    if url:
        return CastSupervisor.cast_url_once(
            device_name=device_name, url=url, known_hosts=known_hosts
        )

    devices = CastSupervisor.discover_devices(timeout=5, known_hosts=known_hosts)
    match = next((d for d in devices if d["friendly_name"] == device_name), None)
    if not match:
        print(f"Device '{device_name}' not found on LAN.", file=sys.stderr)
        return 1
    peer_ip = match["host"]
    local_ip = cfg.server.public_host or get_local_ip_for_peer(peer_ip)
    shell_url = f"http://{local_ip}:{cfg.server.port}/"
    print(f"Casting {shell_url} to '{device_name}' ({peer_ip})...")
    return CastSupervisor.cast_url_once(
        device_name=device_name, url=shell_url, known_hosts=known_hosts
    )


def _cmd_run(config_path: str | None, no_cast: bool) -> int:
    cfg = load_config(config_path)

    proxy_server: uvicorn.Server | None = None
    proxy_thread: threading.Thread | None = None
    if cfg.target.use_proxy:
        resolved_upstream = resolve_target_url(
            cfg.target.base_url,
            peer_ip=None,
            use_proxy=False,
        )
        proxy_app = create_proxy_app(resolved_upstream)
        proxy_config = uvicorn.Config(
            proxy_app,
            host=cfg.server.host,
            port=cfg.target.proxy_port,
            log_level="info",
        )
        proxy_server = uvicorn.Server(proxy_config)
        proxy_thread = threading.Thread(
            target=proxy_server.run,
            name="nestcast-proxy",
            daemon=True,
        )
        proxy_thread.start()

    app = create_app(cfg, enable_supervisor=not no_cast)
    try:
        uvicorn.run(
            app,
            host=cfg.server.host,
            port=cfg.server.port,
            log_level="info",
        )
    finally:
        if proxy_server is not None:
            proxy_server.should_exit = True
        if proxy_thread is not None and proxy_thread.is_alive():
            time.sleep(0.2)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nestcast",
        description="Persistent Nest Hub casting shell for desktop.local + Spotify controls.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Start the NestCast server and Cast supervisor")
    run_p.add_argument("--config", default=None, help="Path to config.yaml")
    run_p.add_argument(
        "--no-cast",
        action="store_true",
        help="Run the web server only without connecting to a Nest Hub",
    )

    disc_p = sub.add_parser("discover", help="Discover Chromecast / Nest Hub devices on LAN")
    disc_p.add_argument("--timeout", type=int, default=6, help="Discovery timeout in seconds")
    disc_p.add_argument(
        "--known-host",
        action="append",
        default=[],
        help="Optional unicast Cast device IP (useful inside WSL2/Docker)",
    )

    once_p = sub.add_parser("cast-once", help="Send a one-shot DashCast URL to a Nest Hub")
    once_p.add_argument("--config", default=None, help="Path to config.yaml")
    once_p.add_argument("--device", default=None, help="Friendly name of Cast device")
    once_p.add_argument("--url", default=None, help="Override URL to cast")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "discover":
        return _cmd_discover(args.timeout, args.known_host or None)
    if args.command == "cast-once":
        return _cmd_cast_once(args.config, args.device, args.url)
    if args.command == "run":
        return _cmd_run(args.config, args.no_cast)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
