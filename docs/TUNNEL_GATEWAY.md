# Tunnel Gateway — executable L3 MVP

The route manager now includes `tunnelctl.py`, an **optional** WireGuard node
builder for two Linux hosts. This is a real deployable two-node VPN, not a web
mock-up. It does not install BackPack, Hashem Panel or proprietary Pro modules.

> Requirements: two Linux hosts with Docker Engine + Compose, WireGuard
> kernel support, `wg` on the provisioning machine (`wireguard-tools`),
> accessible UDP 51820 (or selected port). The currently pinned container
> image is `lscr.io/linuxserver/wireguard:1.0.20250521`; verify image support
> for your host architecture and kernel before deploying.

## Provision node A
```sh
sudo apt-get update && sudo apt-get install -y wireguard-tools
mkdir -p ~/mrm-node-a
python3 tunnelctl.py init --dir ~/mrm-node-a
```

## Provision node B
Run `init` on the **other** Linux server with a separate directory, for example
`~/mrm-node-b`. Exchange **only** the printed PUBLIC KEY (never private.key).

## Generate each node configuration
Node A with peer B's PUBLIC KEY:
```sh
python3 tunnelctl.py render --dir ~/mrm-node-a \
  --local-ip 10.222.0.1/30 --remote-ip 10.222.0.2 \
  --remote-key 'B_PUBLIC_KEY' --endpoint B_PUBLIC_IP \
  --allowed 10.222.0.2/32,192.168.20.0/24
cd ~/mrm-node-a && docker compose up -d
```
Node B with A's PUBLIC KEY:
```sh
python3 tunnelctl.py render --dir ~/mrm-node-b \
  --local-ip 10.222.0.2/30 --remote-ip 10.222.0.1 \
  --remote-key 'A_PUBLIC_KEY' --endpoint A_PUBLIC_IP \
  --allowed 10.222.0.1/32,192.168.10.0/24
cd ~/mrm-node-b && docker compose up -d
```

Run `docker exec mrm-tunnel1 wg show` on both sides to inspect latest
handshake and transfer bytes. Confirm peer IP connectivity on the wg0
interface from each Linux host. Private key and wg0.conf are mode 0600;
protect the directory and never commit it to Git.

## Connect MikroTik LAN
Host networking exposes WireGuard `wg0` in the Linux host network namespace.
To forward MikroTik user traffic:
1. Turn on `net.ipv4.ip_forward=1` on both **Linux hosts**, configure their
   forward firewalls and appropriate return routes. Do this only after
   reviewing existing host and firewall configuration.
2. The MikroTik must reach the Linux host LAN IP. Add a **selected** route
   towards the remote LAN via the **Linux host LAN IP**. An example
   is in `mikrotik-instructions.rsc`, generated with each bundle.
3. Ensure remote networks do not overlap, routes are reciprocal, and the
   WireGuard `AllowedIPs` include exactly the prefixes intended for the
   tunnel. Prevent unintended Internet default routing; the generated
   config sets `Table = off` specifically to avoid auto-route changes.
4. Manage RouterOS NAT, mangle, policy routing and filter rules explicitly.
   The Route Manager does **not** change them when provisioning a node.
5. Check the Linux host route for each remote subnet: with `Table = off`,
   add routes explicitly (e.g., `ip route add 192.168.20.0/24 dev wg0`)
   or use your existing routing daemon. Confirm reverse routes.

**RouterOS containers:** MikroTik's container runtime is not the same as
Docker Compose. This Linux host bundle is not directly installable on RouterOS.
For MikroTik RouterOS, prefer native WireGuard/GRE/EoIP interfaces or a
dedicated Linux gateway until RouterOS-container deployment is separately tested.

## Status and reachability
```sh
python3 tunnelctl.py probe example.com --port 51820
docker exec mrm-tunnel1 wg show
docker logs --tail 50 mrm-tunnel1
```
`probe` only does DNS and TCP testing. It cannot establish whether UDP
WireGuard can handshake or report tunnel throughput. The actual
`wg show` handshake and verified end-to-end traffic are the acceptance test.

## Limitations — work remaining
- No browser auto-pairing, remote agent, protocol benchmark, automatic
  Backhaul/BackPack selection, multi-endpoint failover or autopilot yet.
- No fully automated RouterOS configuration or L2 bridge; GRE, EoIP,
  OpenVPN overlays need MTU/security/loop tests before being offered.
- The CLI creates one tunnel bundle per node directory. Multiple nodes can
  be deployed with **different tunnel names, independent directories,
  unique addresses and UDP listen ports**.
- To edit a bundle, stop the container, back up the directory, then
  modify configuration deliberately. Rendering refuses to overwrite.
- When running Docker host-network containers, NET_ADMIN can affect the
  host network. Run only trusted images with reviewed configuration.

See [Issue #2](https://github.com/emsebi/MikroTik-Route-Manager/issues/2)
for follow-on implementation and acceptance criteria.
