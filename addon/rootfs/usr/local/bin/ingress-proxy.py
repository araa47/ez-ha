#!/usr/bin/env python3
"""TCP proxy restricting ttyd access to Home Assistant Supervisor Ingress."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import signal
import sys

DEFAULT_ALLOWED_IPS: frozenset[str] = frozenset(
    {
        "172.30.32.2",
        "127.0.0.1",
        "::1",
        "::ffff:127.0.0.1",
        "::ffff:172.30.32.2",
    }
)

FORBIDDEN_RESPONSE = (
    b"HTTP/1.1 403 Forbidden\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n"
    b"Content-Length: 14\r\n"
    b"Connection: close\r\n"
    b"\r\n"
    b"403 Forbidden\n"
)

BAD_GATEWAY_RESPONSE = (
    b"HTTP/1.1 502 Bad Gateway\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n"
    b"Content-Length: 16\r\n"
    b"Connection: close\r\n"
    b"\r\n"
    b"502 Bad Gateway\n"
)


def normalize_ip(raw: str) -> str:
    """Normalize IPv4, IPv6, and IPv4-mapped IPv6 addresses."""
    host = raw.strip().split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return str(addr.ipv4_mapped)
    return str(addr)


def get_allowed_ips(env_override: str | None = None) -> set[str]:
    """Return normalized set of allowed peer IPs."""
    raw = (
        env_override
        if env_override is not None
        else os.environ.get("INGRESS_ALLOWED_IPS")
    )
    if raw is None:
        return {normalize_ip(ip) for ip in DEFAULT_ALLOWED_IPS}
    return {normalize_ip(item) for item in raw.split(",") if item.strip()}


def is_peer_allowed(peername: object, allowed_ips: set[str]) -> bool:
    """Return True only when socket peername belongs to an allowed IP."""
    if not isinstance(peername, tuple) or not peername:
        return False
    raw_ip = peername[0]
    if not isinstance(raw_ip, str) or not raw_ip:
        return False
    return normalize_ip(raw_ip) in allowed_ips


async def _close_writer(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()


async def _pipe(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    peer_writer: asyncio.StreamWriter,
) -> None:
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except OSError:
        peer_writer.close()


async def start_ingress_proxy(
    *,
    listen_host: str = "0.0.0.0",
    listen_port: int = 8099,
    upstream_host: str = "127.0.0.1",
    upstream_port: int = 18099,
    allowed_ips: set[str] | None = None,
) -> asyncio.Server:
    """Start the asyncio TCP proxy server enforcing peer IP allowlisting."""

    async def handle_client(
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        peername = client_writer.get_extra_info("peername")
        effective_allowed = (
            allowed_ips if allowed_ips is not None else get_allowed_ips()
        )
        if not is_peer_allowed(peername, effective_allowed):
            peer_ip = (
                peername[0] if isinstance(peername, tuple) and peername else "unknown"
            )
            print(
                f"[ingress-proxy] Rejected connection from {peer_ip}",
                file=sys.stderr,
                flush=True,
            )
            with contextlib.suppress(OSError):
                client_writer.write(FORBIDDEN_RESPONSE)
                await client_writer.drain()
                if client_writer.can_write_eof():
                    client_writer.write_eof()
            with contextlib.suppress(OSError, TimeoutError):
                await asyncio.wait_for(client_reader.read(4096), timeout=0.05)
            await _close_writer(client_writer)
            return

        try:
            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(upstream_host, upstream_port),
                timeout=5.0,
            )
        except (OSError, TimeoutError):
            with contextlib.suppress(OSError):
                client_writer.write(BAD_GATEWAY_RESPONSE)
                await client_writer.drain()
            await _close_writer(client_writer)
            return

        try:
            await asyncio.gather(
                _pipe(client_reader, up_writer, client_writer),
                _pipe(up_reader, client_writer, up_writer),
            )
        finally:
            await _close_writer(up_writer)
            await _close_writer(client_writer)

    return await asyncio.start_server(
        handle_client,
        host=listen_host,
        port=listen_port,
        reuse_address=True,
    )


async def _serve_forever() -> None:
    listen_host = os.environ.get("INGRESS_LISTEN_HOST", "0.0.0.0")
    listen_port = int(os.environ.get("INGRESS_LISTEN_PORT", "8099"))
    upstream_host = os.environ.get("INGRESS_UPSTREAM_HOST", "127.0.0.1")
    upstream_port = int(os.environ.get("INGRESS_UPSTREAM_PORT", "18099"))

    server = await start_ingress_proxy(
        listen_host=listen_host,
        listen_port=listen_port,
        upstream_host=upstream_host,
        upstream_port=upstream_port,
    )
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    print(
        f"[ingress-proxy] Listening on {listen_host}:{listen_port} -> "
        f"{upstream_host}:{upstream_port}",
        file=sys.stderr,
        flush=True,
    )
    async with server:
        await stop_event.wait()


def main() -> None:
    asyncio.run(_serve_forever())


if __name__ == "__main__":
    main()
