# EMS · MikroTik Route Manager
تغییر روت کاربر بدون نیاز به کانکت شدن مجدد کاربر با یوزر و پروفایل جدید . دسترسی کاربر جهت جابجایی بین مسیرهای انتخاب شده به راحتی
**English** | [فارسی — راهنمای کامل](README_FA.md)

## Project reference / مرجع اصلی پروژه

[**مرجع یکپارچه مشخصات، تصمیم‌ها و وضعیت توسعه (فارسی)**](docs/PROJECT-SOURCE-OF-TRUTH-FA.md) · [Multi-router implementation tracker](https://github.com/emsebi/MikroTik-Route-Manager/issues/6)

## Quick installation and maintenance

On Linux with Docker Engine, Compose v2 and Git installed:

```bash
curl -fL https://raw.githubusercontent.com/emsebi/MikroTik-Route-Manager/main/install.sh -o ems-install.sh && sudo bash ems-install.sh
```

Select **1 Install**, **2 Update**, **3 Reset administrator**, **4 Show settings**, or **5 Change web port**. The installer asks for a free host port (default 8088), the host LAN IP and optional router address. On a fresh database, the first browser visit to `/login` creates the admin password (username `admin`); no default password is shipped. Existing accounts and database volumes are preserved. On Debian/Ubuntu, supported prerequisite packages are installed automatically. Restrict access to the panel until first-run setup is complete.

### Ready-made Docker image / RouterOS

After importing the image for your architecture and mounting persistent `/data`, open the container shell and type:

```sh
ems-list
```

Select **1** to create or reset the administrator username and password, **2** to display the web address and settings, or **0** to exit. Password input is hidden; stored passwords are not displayed. Direct commands: `ems-list reset` and `ems-list show`. On Linux Docker use `docker exec -it mikrotik-route-manager ems-list`. The internal web port is 8080; the router administrator decides VETH, port forwarding, firewall and routing. No new final image archive is released until testing is approved.

## Three independent operating modes (RouterOS 7 only)

| Mode | Router credentials | What it does |
| --- | --- | --- |
| Full Route Manager | HTTPS REST account | Change active PPP/HotSpot user source Address Lists and manage allowed profiles; optionally sync destination lists. |
| Destination Lists Only | HTTPS REST account | Push ASN/CIDR destinations directly to a selected router, without user management. |
| File Exports | None | Generate named .rsc files from selected services, with no router registration, IP address or password. Each router fetches and imports its own file. |

Select existing Address Lists or enter new names. Multiple services may share DST-VPN or use separate lists. Built-ins: Telegram, WhatsApp/Meta, YouTube/Google and WeChat/Tencent. Custom services accept a name, one or more ASNs and a list name. ASN coverage is not an exact application filter; other company services can match. IPv4 only in the current candidate.

Enable public publishing explicitly in File Exports; files are generated every 24 hours and stored at /data/exports. The last valid file is retained when a source fails. For a router with no REST access, configure a trusted HTTPS endpoint and run:

```routeros
/tool fetch url="https://panel.example.com/exports/DST-VPN.rsc" check-certificate=yes dst-path=DST-VPN.rsc
/import file-name=DST-VPN.rsc
```

Use a RouterOS scheduler to repeat both operations only after a successful fetch. Inspect executable imports and use only a trusted server. Do not mix independent file feeds and REST ownership for the same destination list. Neither mode creates Mangle, NAT, tunnel or routing rules.

### Administration layout

Daily online users and permissions on the first tab; router-specific Profiles, Destination Lists, Router Setup, Backup/Audit, and independent File Exports. Distinct non-overlapping client CIDRs and the real client source IP are required for multi-router user routing. Destination-only routers do not need client CIDRs.

## Switch services without reconnecting

EMS Route Manager lets VPN and HotSpot users change their permitted service, internet egress route or network access from a simple web page — without disconnecting their VPN/HotSpot session or connecting with a different username. Select an authorized profile and the panel updates the current session's MikroTik Address List memberships. The administrator's existing routing and firewall policies determine the actual traffic path and access. Existing internet flows may need to reconnect if their egress IP or route changes.

## Real user interface

**English**

![English route selection](docs/screenshots/user-en.png)

**فارسی**

![Persian route selection](docs/screenshots/user-fa.png)

**Administration — User permissions**

![User permissions tab](docs/screenshots/admin-users.png)

**Initial settings — RouterOS script generator**

![Initial settings tab](docs/screenshots/admin-settings.png)

These user-supplied captures show an earlier UI brand label; the current interface uses EMS. Connection details and password-bearing script lines are redacted.



A lightweight, standalone self-service web panel for RouterOS 7 PPP/OpenVPN and HotSpot users. Users choose one authorized route profile; each profile can contain multiple firewall Address Lists. Routing, mangle, NAT and VPN configuration remain under the network administrator's control.

## Features

- Simple user page: no second login for recognized active VPN/HotSpot sessions.
- One active profile per connection, with multiple Address Lists per profile.
- Default profile, per-user allowed profiles, icons and administrator overrides.
- Independent active routes per connection IP; permissions remain username-based.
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
```

Set PANEL_BIND to the server's LAN/VPN IP and MIKROTIK_HOST to the router. Open `http://SERVER_IP:8088/` for users or `/login` for administrators. Fresh installs: open the base URL and create the administrator password directly in the browser. Username is admin; there is no default password or terminal setup. Existing passwords are preserved. Keep the panel reachable only by the administrator until this one-time setup is complete. Configure the router in the Initial Settings tab.

## RouterOS requirements

Use a dedicated REST API account, HTTPS, source-IP restrictions and trusted certificates. Preserve the actual VPN/HotSpot source IP to identify sessions. Restrict panel access to authorized networks; use trusted HTTPS for admin access. The panel does not create routing rules.

## Docker / RouterOS container image

See the [Persian installation guide](README_FA.md#۶-ساخت-image-برای-میکروتیک-و-انتقال-از-dockerportainer) for architecture-specific image archives and RouterOS container deployment. Hardware compatibility and real Address List switching require validation on your router.

## User experience

Connect to PPP/OpenVPN or HotSpot and open the base URL. The panel identifies the active session using the actual browser source IP; no additional user password is required. The current profile is highlighted, and choosing another authorized profile replaces the application-managed list membership. Unregistered users always follow the current global default. Simultaneous connections with the same username can use different profiles. The last choice is the starting profile for a new connection; existing sessions remain independent. If no permissions are registered, the user can only see the current/default profile.

## Administrator experience

- Create, edit and delete named profiles with icons and one or more Address Lists. Existing router list names can be suggested.
- Choose the global default for unregistered users; registered users keep their last selected profile. new installations use EMS-DEFAULT, while older installations preserve existing settings.
- Grant individual PPP or HotSpot usernames access to selected profiles. Set a personal default separately from self-service permissions. An explicit default change resets the saved selection; otherwise the last route persists.
- Change an online user's route directly from the admin panel for a selected connection IP, without granting additional self-service permissions.
- Configure and test the router HTTPS REST connection, and generate a RouterOS configuration script with a dedicated account and source restrictions.
- Change the administrator password and use the setup command again when needed.

## Profile backup and restore

The Backup tab exports and restores profile definitions, user permissions, personal defaults and last selections as JSON. Administrator passwords and router credentials are excluded. Restoring replaces profile data for the configured router after explicit confirmation; the next sync applies the restored routes. Keep the file private. This is not an encrypted full database backup.

## Data and security

The SQLite database resides at `/data/route-manager.sqlite3`. Back up the volume separately from the image. The router API credential is stored in the database, so keep the volume and backups private. RouterOS write permission is not restricted to Address Lists; restrict the dedicated API account and service by source IP and firewall. Never paste a generated service restriction before checking the source address. Use a trusted certificate or a configured CA bundle for TLS verification.

The app only removes its own static entries (EMSebi or legacy RouteMgr ownership comments); manual or dynamic entries remain untouched. Existing dynamic memberships can still match router policies. The panel does not change routing rules. User identification requires preserving the client IP: shared SNAT is not supported.

## CLI and image export

```bash
docker exec -it mikrotik-route-manager python /app/app.py setup
docker exec mikrotik-route-manager python /app/app.py check
docker exec mikrotik-route-manager python /app/app.py show
docker exec mikrotik-route-manager python /app/app.py sync
docker buildx build --platform linux/arm64 --tag mikrotik-route-manager:0.2-arm64 --load .
docker save --output mikrotik-route-manager-0.2-arm64.tar mikrotik-route-manager:0.2-arm64
```

Select linux/amd64 for x86-64/CHR. For RouterOS container deployment, enable the container package and mode, choose an isolated VETH network, mount persistent /data storage and allow only the required traffic. See the [full Persian guide](README_FA.md) for RouterOS commands and additional CLI examples. Export a Docker image using docker save, not docker export.

## Status

[Release acceptance checklist](docs/ACCEPTANCE.md) · [Multi-router and destination candidate PR #9](https://github.com/emsebi/MikroTik-Route-Manager/pull/9)

The new multi-router, ASN and file export functions are a development candidate. Real RouterOS import, routing acceptance and VM deployment must be verified before release. The screenshots below/above from older releases are not evidence of the new functions.

---

### سازنده و حمایت مالی | Author & Support

**Ebrahim Mamani / ابراهیم مامانی (EMSebi)** · [GitHub](https://github.com/emsebi) · [Telegram](https://t.me/EMSebi) · [★ Star](https://github.com/emsebi/MikroTik-Route-Manager) · [Donate / حمایت مالی](https://reymit.ir/EMSebi)

<details>
<summary>Crypto donations / حمایت با ارز دیجیتال</summary>

- BTC: `bc1qy5ktdduz7p23nds67u4tmpa3se4cetxsnurzr0`
- USDT (TRC20): `TTtgCYCdWR8PxdacyWgaRPX6cj4raD2BxH`

</details>
