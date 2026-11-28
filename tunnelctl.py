#!/usr/bin/env python3
"""Independent WireGuard L3 tunnel node builder for MikroTik Route Manager.

Generates a deployable Linux Docker Compose bundle; never changes host routes,
MikroTik firewall/mangle, or an existing RouterOS service automatically.
Requires wg(8) to generate X25519 keys (not custom cryptography).
"""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess

IMAGE = "lscr.io/linuxserver/wireguard:1.0.20250521"
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,30}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")


def address(value):
    try:
        net = ipaddress.ip_interface(value)
    except ValueError as exc:
        raise ValueError("Specify a valid IPv4 interface such as 10.222.0.1/30") from exc
    if net.version != 4 or net.network.prefixlen > 30:
        raise ValueError("A tunnel must use an IPv4 address and prefix <= /30")
    return net


def cidrs(values):
    entries = []
    for item in values.split(","):
        item = item.strip()
        if not item:
            continue
        net = ipaddress.ip_network(item, strict=False)
        if net.version != 4:
            raise ValueError("Only IPv4 is currently supported")
        entries.append(str(net))
    if not entries:
        raise ValueError("At least one allowed IPv4 network is required")
    return entries


def clean_host(value):
    if not HOST_RE.fullmatch(value) or ".." in value or value.endswith("."):
        raise ValueError("Invalid endpoint name or address")
    return value


def valid_pubkey(value):
    import base64
    try:
        raw = base64.b64decode(value, validate=True)
    except Exception as exc:
        raise ValueError("Invalid WireGuard public key") from exc
    if len(raw) != 32:
        raise ValueError("A WireGuard public key must decode to 32 bytes")
    return value


def generate_keys(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    private = directory / "private.key"
    public = directory / "public.key"
    if private.exists() or public.exists():
        raise FileExistsError("Keys already exist; refusing to replace them")
    key = subprocess.check_output(["wg", "genkey"], timeout=10).decode().strip()
    pub = subprocess.check_output(["wg", "pubkey"], input=(key + "\n").encode(), timeout=10).decode().strip()
    valid_pubkey(pub)
    fd = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(key + "\n")
    except BaseException:
        private.unlink(missing_ok=True)
        raise
    public.write_text(pub + "\n")
    return pub


def render(local_ip, remote_ip, remote_pub, endpoint, port=51820,
           allowed=None, keepalive=25, name="tunnel1", private_key="PLACEHOLDER"):
    if not NAME_RE.fullmatch(name):
        raise ValueError("Tunnel name must match [a-z][a-z0-9_-]*")
    local = address(local_ip)
    remote = ipaddress.ip_address(remote_ip)
    if remote.version != 4 or remote not in local.network or remote == local.ip:
        raise ValueError("Remote tunnel IP must be different and inside the local subnet")
    valid_pubkey(remote_pub)
    clean_host(endpoint)
    if not 1 <= int(port) <= 65535 or not 0 <= int(keepalive) <= 120:
        raise ValueError("Invalid port or keepalive")
    remote_routes = cidrs(allowed or str(remote) + "/32")
    if str(remote) + "/32" not in remote_routes:
        remote_routes.insert(0, str(remote) + "/32")
    # Table=off: no automatic modification to the Linux host routing table.
    config = ("[Interface]\n"
              f"Address = {local}\n"
              f"ListenPort = {port}\n"
              f"PrivateKey = {private_key}\n"
              "Table = off\n\n"
              "[Peer]\n"
              f"PublicKey = {remote_pub}\n"
              f"AllowedIPs = {', '.join(remote_routes)}\n"
              f"Endpoint = {endpoint}:{port}\n"
              f"PersistentKeepalive = {keepalive}\n")
    # LinuxServer wireguard accepts config under /config/wg_confs.
    compose = (
        "services:\n"
        f"  {name}:\n"
        f"    image: {IMAGE}\n"
        f"    container_name: mrm-{name}\n"
        "    restart: unless-stopped\n"
        "    cap_add:\n      - NET_ADMIN\n"
        "    security_opt:\n      - no-new-privileges:true\n"
        "    environment:\n"
        "      - PUID=0\n      - PGID=0\n"
        "    volumes:\n      - ./config:/config\n"
        "    ports:\n"
        f"      - \"{port}:{port}/udp\"\n"
        "    sysctls:\n"
        "      - net.ipv4.conf.all.src_valid_mark=1\n"
    )
    # RouterOS uses a directly reachable Linux gateway, not the container's
    # ephemeral bridge IP. Use static route on MikroTik deliberately.
    router_help = (
        "# L3: RouterOS must reach this Docker host over its LAN.\n"
        "# Do not paste until you choose a real LAN IP for the Linux gateway.\n"
        "# Example only (replace LAN_IP and REMOTE_LAN_SUBNET):\n"
        "# /ip route add dst-address=REMOTE_LAN_SUBNET gateway=LAN_IP\n"
        "# Docker uses its bridge network. Add corresponding routes/forwarding\n"
        "# inside Linux/container explicitly before carrying LAN traffic.\n"
        "# Do NOT bridge L2 with this WireGuard L3 template.\n"
    )
    return {"wg_conf": config, "compose": compose, "routeros": router_help,
            "allowed_ips": remote_routes}


def write_bundle(directory, *, local_ip, remote_ip, remote_pub, endpoint,
                 port=51820, allowed=None, keepalive=25, name="tunnel1"):
    dest = Path(directory)
    secret = dest / "private.key"
    if not secret.is_file():
        raise FileNotFoundError("Run 'init' in this directory first to generate keys")
    key = secret.read_text().strip()
    result = render(local_ip, remote_ip, remote_pub, endpoint, port,
                    allowed, keepalive, name, key)
    confdir = dest / "config" / "wg_confs"
    confdir.mkdir(parents=True, exist_ok=True)
    output = confdir / "wg0.conf"
    if output.exists():
        raise FileExistsError("Config already exists; back it up before changing endpoints")
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(result["wg_conf"])
    (dest / "compose.yaml").write_text(result["compose"])
    (dest / "mikrotik-instructions.rsc").write_text(result["routeros"])
    (dest / "metadata.json").write_text(json.dumps({
        "name": name, "local_ip": local_ip, "remote_ip": remote_ip,
        "endpoint": endpoint, "port": port, "allowed_ips": result["allowed_ips"],
    }, indent=2) + "\n")
    return output


def probe(host, port=51820, timeout=3):
    """DNS and TCP reachability only. UDP/WireGuard requires an actual handshake."""
    clean_host(host)
    result = {"hostname": host, "dns": [], "tcp_connected": False,
              "notice": "TCP result does not indicate UDP/WireGuard reachability"}
    try:
        result["dns"] = sorted({x[4][0] for x in socket.getaddrinfo(host, port)})
        with socket.create_connection((host, port), timeout=timeout):
            result["tcp_connected"] = True
    except OSError as exc:
        result["error"] = str(exc)
    return result


def main():
    parser = argparse.ArgumentParser(description="MikroTik Route Manager WireGuard Docker node")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("init", help="Generate keys locally; never upload private keys")
    p.add_argument("--dir", required=True)
    p = sub.add_parser("render", help="Create deployable compose + wg0.conf")
    p.add_argument("--dir", required=True)
    p.add_argument("--local-ip", required=True, help="e.g. 10.222.0.1/30")
    p.add_argument("--remote-ip", required=True, help="e.g. 10.222.0.2")
    p.add_argument("--remote-key", required=True, help="Public key printed by peer init")
    p.add_argument("--endpoint", required=True)
    p.add_argument("--port", type=int, default=51820)
    p.add_argument("--allowed", help="Comma-separated remote prefixes; default remote IP /32")
    p.add_argument("--keepalive", type=int, default=25)
    p.add_argument("--name", default="tunnel1")
    p = sub.add_parser("probe", help="Preflight DNS and TCP only; NOT a UDP throughput test")
    p.add_argument("host")
    p.add_argument("--port", type=int, default=51820)
    args = parser.parse_args()
    try:
        if args.command == "init":
            print("PUBLIC KEY (share with other node):", generate_keys(args.dir))
        elif args.command == "render":
            print("Created:", write_bundle(
                args.dir, local_ip=args.local_ip, remote_ip=args.remote_ip,
                remote_pub=args.remote_key, endpoint=args.endpoint, port=args.port,
                allowed=args.allowed, keepalive=args.keepalive, name=args.name))
            print("Deploy from bundle directory: docker compose up -d")
        else:
            print(json.dumps(probe(args.host, args.port), ensure_ascii=False, indent=2))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
