# EMSebi · MikroTik Route Manager

**English** | [فارسی — راهنمای کامل](README_FA.md)

A lightweight, standalone self-service web panel for RouterOS 7 PPP/OpenVPN and HotSpot users. Users choose one authorized route profile; each profile can contain multiple firewall Address Lists. Routing, mangle, NAT and VPN configuration remain under the network administrator's control.

## Features

- Simple user page: no second login for recognized active VPN/HotSpot sessions.
- One active profile per username, with multiple Address Lists per profile.
- Default profile, per-user allowed profiles, icons and administrator overrides.
- Automatic synchronization across active sessions of the same username.
- RouterOS HTTPS REST settings and configuration script generation.
- Persian/English interface; single Python container with SQLite.
- Only application-owned static Address List entries are managed.

## Installation

```bash
git clone https://github.com/emsebi/MikroTik-Route-Manager.git
cd MikroTik-Route-Manager
cp .env.example .env
nano .env
docker compose up -d --build
docker exec -it mikrotik-route-manager python /app/app.py setup
```

Set PANEL_BIND to the server's LAN/VPN IP and MIKROTIK_HOST to the router. Open `http://SERVER_IP:8088/` for users or `/login` for administrators. Setup lets you choose the administrator password and router connection settings.

## RouterOS requirements

Use a dedicated REST API account, HTTPS, source-IP restrictions and trusted certificates. Preserve the actual VPN/HotSpot source IP to identify sessions. Restrict panel access to authorized networks; use trusted HTTPS for admin access. The panel does not create routing rules.

## Docker / RouterOS container image

See the [Persian installation guide](README_FA.md#۶-ساخت-image-برای-میکروتیک-و-انتقال-از-dockerportainer) for architecture-specific image archives and RouterOS container deployment. Hardware compatibility and real Address List switching require validation on your router.

## Status

Lab deployment and REST connection have been tested; production use and real group switching require controlled integration tests.

## Support & Donate

- Iranian rial: [Reymit](https://reymit.ir/EMSebi)
- Contact: [Telegram @EMSebi](https://t.me/EMSebi)
