# MikroTik Route Manager

A lightweight standalone web panel to let OpenVPN/PPP and HotSpot users change **their own MikroTik firewall address-list memberships**. Routing, mangle, NAT, and VPN configuration stay under the router administrator's control.

**[راهنمای کامل نصب و تنظیم به فارسی](README_FA.md)**

## Run with Docker

```bash
git clone https://github.com/emsebi/MikroTik-Route-Manager.git
cd MikroTik-Route-Manager
cp .env.example .env
# Set MIKROTIK_HOST to the router IP and PANEL_BIND to the server's LAN/VPN IP.
nano .env
docker compose up -d --build
docker logs mikrotik-route-manager
```

The panel is published on `http://<PANEL_BIND>:8088`. A random first-run administrator password is printed in the container logs. Log in at `/login` and configure the RouterOS HTTPS REST API connection.

## Features

- One container, Python standard library + SQLite; no external database.
- Multiple selectable lists at the same time, including VPN and local routes.
- Default membership `RM-DEFAULT` for new users.
- Per-user permissions, allowed options, and administrator overrides.
- User identity mapped to active PPP/HotSpot sessions by client IP.
- Safely manages only its own static address-list entries.
- Settings can be changed in the web admin panel or container CLI.

**Security:** Restrict the web panel to VPN/LAN clients. Restrict RouterOS `www-ssl` access to the container/host source IP and use certificate validation for production. Do not expose either the management panel or RouterOS REST API to the public Internet.

**Status:** Unit tests pass; RouterOS hardware integration and Docker image build must still be verified on the target environment.