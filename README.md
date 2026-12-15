<p align="center"><img src="assets/ems-logo.svg" alt="EMSebi" width="115"></p>

# EMS · MikroTik Route Manager

**English** | [فارسی](README_FA.md)

A standalone RouterOS 7 web panel for switching VPN/PPP and HotSpot user routes without reconnecting, managing multiple routers independently, and automatically maintaining destination Address Lists from ASN/CIDR sources.

## Three independent ways to use EMS

| Feature | Full Route Manager | Destination Lists Only | File Exports |
|---|---|---|---|
| RouterOS REST account | Required | Required | Not required |
| Online users, per-user permissions, route profiles | Yes | — | — |
| Direct destination Address List updates | Yes | Yes | — |
| Downloadable .rsc feeds | Independent export tab | Independent export tab | Yes |
| Non-overlapping client CIDRs | Required for multiple Full routers | Not required | Not required |

### 1. User route switching

- Identify active PPP/OpenVPN and HotSpot sessions by the real client IP; no separate user login.
- One active profile per connection, multiple source Address Lists per profile.
- Profile icons, global and per-user defaults, allowed profiles, remembered selection and admin overrides.
- Per-router profile and permission storage; two routers may have the same username or profile name without sharing data.
- View online users and switch their permitted route from the administrator panel.
- Existing MikroTik routing, Mangle, NAT and firewall rules decide the actual traffic path. Existing flows may need to reconnect after an egress IP change.

**Public IP:** The user panel displays its internal session IP and the public IPv4 observed from the browser. After a successful profile change it rechecks the IP and shows it in the success message. A Refresh IP button retries on demand. The browser probes ipify, icanhazip, ident.me and IP.SB over HTTPS, with short staggered fallbacks and bounded automatic retries. The first valid IPv4 in each round is displayed along with its source; after profile changes, the last successful source is preferred for subsequent checks. Providers can observe the caller's IP, but account credentials are not sent and the public IP is not saved by this app. If the lookup is blocked or unavailable, the panel reports the failure and continues operating. This is the egress for the lookup destination, not proof that all destinations follow the same route; connection reuse or destination-specific policies may keep the same IP.

### 2. Destination Address Lists (ASN/CIDR)

Select a router, enable desired services, enter an existing or new list name, then **Save & Sync Now**. Services can share a list such as DST-VPN or have separate lists. The panel supports Telegram official CIDRs, WhatsApp/Meta (AS32934), YouTube/Google (AS15169/AS36040), WeChat/Tencent (AS132203/AS45090) and custom named services with multiple ASNs.

Choose automatic updates every 6, 12, 24 or 48 hours, or Sync Now manually. Results show the last attempt and success, additions, removals, unchanged and desired prefix totals per list. The panel adds and verifies desired records before removing stale owned records in still-active lists. Manual/dynamic/disabled entries and inactive lists are not deleted. IPv4 only; an ASN covers other services of the same network too, so it is not an exact application classifier.

**ASN Library:** Search the built-in selection of 16 common networks by provider or ASN. Add an entry to the selected router's custom services, then enable it and save/sync. Custom definitions can be edited; to delete, uncheck the service and save first. Deleting the definition does not directly delete RouterOS records or change existing independent file snapshots. For other networks, look up the ASN in [RIPEstat](https://stat.ripe.net/) and add it manually. The library is curated, not an exhaustive live registry.

### 3. File Exports — no REST account required

Choose a unique filename, services and list names, and explicitly enable publishing. Generate Now refreshes the .rsc file; enabled feeds refresh automatically every 24 hours. Each card shows status, prefix count, file size and timestamps. The last valid file remains available when the upstream source fails. Stop Publishing removes the file from disk and disables downloads and refresh; Resume restores generation with the saved configuration. Delete removes the saved definition as well. A stopped/deleted export does **not** remove entries already imported into MikroTik.

Each router can independently download the feed using a trusted HTTPS endpoint. See the [copy-ready RouterOS script and scheduler](examples/routeros-fetch-scheduler.rsc) and [full guide](docs/ROUTEROS-FEED.md). Never import an executable file from an untrusted source. Keep each feed/list under a single owner; do not combine direct REST and independent file writers for the same list.

## Installation & maintenance

On Linux with Docker Engine and Compose v2:

```bash
curl -fL https://raw.githubusercontent.com/emsebi/MikroTik-Route-Manager/main/install.sh -o ems-install.sh && sudo bash ems-install.sh
```

Menu: Install, Update, Reset administrator, Show settings, Change web port. Choose only the web port (default 8088). The installer publishes on all IPv4 interfaces (`0.0.0.0`). Restrict the port to trusted clients before starting. Open `http://SERVER_IP:8088/login` to create the administrator password in the web interface (username admin). Configure routers from the web panel. Existing bind settings, volume and accounts are preserved. For a specific LAN address or loopback, set `PANEL_BIND` explicitly in `.env`. For container console management, run `ems-list` or `docker exec -it mikrotik-route-manager ems-list`. See [Persian full guide](README_FA.md) for additional deployment notes and [manual installation](docs/INSTALL.md).

## Router management and security

Register a dedicated HTTPS REST account on each Full or Destination-only router. The setup page generates a copyable RouterOS account/bootstrap script. Check the source restriction before applying it, as it affects access to www-ssl. Verify the TLS certificate; router write permission is not limited to Address Lists. Keep the actual client IP (no shared SNAT), and assign non-overlapping IPv4 client CIDRs to multiple Full routers. Router removal stops management and preserves stored configuration and MikroTik records. Backup/Audit supports per-router profile/user JSON export and restore; back up the whole private /data volume separately for router credentials and other settings.

## Current interface

<!-- CURRENT_UI_START -->
## Current interface — actual browser captures

Screenshots from the running application with isolated example data, not a live router or mock artwork.

![User panel — English](docs/screenshots/current/user-en.png)
![User panel — Persian](docs/screenshots/current/user-fa.png)
![Public IP after profile change](docs/screenshots/current/user-profile-changed-en.png)
![Online users — one-click active profile buttons](docs/screenshots/current/admin-online.png)
![Profile management](docs/screenshots/current/admin-profiles.png)
![Destination Lists](docs/screenshots/current/admin-destinations.png)
![File Exports](docs/screenshots/current/admin-exports.png)
![Router setup and script generator](docs/screenshots/current/admin-settings.png)
![Backup and restore](docs/screenshots/current/admin-backup.png)
![First setup](docs/screenshots/current/setup.png)

[Mobile view](docs/screenshots/current/user-mobile.png)

<!-- CURRENT_UI_END -->
## Release status

VM acceptance of the latest export-management build and automated application/HTTP/browser tests passed. Actual RouterOS import and end-to-end multi-router traffic routing still require validation on the intended RouterOS version. This is a lab-tested candidate, not a claim of production certification. The software does not create routing, NAT, Mangle or tunnel rules.

[Acceptance checklist](docs/ACCEPTANCE.md) · [Project reference](docs/PROJECT-SOURCE-OF-TRUTH-FA.md)

---

**Ebrahim Mamani / ابراهیم مامانی (EMSebi)** · [GitHub](https://github.com/emsebi) · [Telegram](https://t.me/EMSebi) · [★ Star](https://github.com/emsebi/MikroTik-Route-Manager) · [Donate](https://reymit.ir/EMSebi)

<details><summary>Crypto donations</summary>

- BTC: `bc1qy5ktdduz7p23nds67u4tmpa3se4cetxsnurzr0`
- USDT (TRC20): `TTtgCYCdWR8PxdacyWgaRPX6cj4raD2BxH`

</details>
