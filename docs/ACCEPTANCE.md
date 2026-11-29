# EMS Route Manager — acceptance checklist

Source of truth for the first release. Preserve existing features on every change. No final TAR until the owner approves tests. No changes to Tunnel Manager or EMS_IPAM application.

## Required
- [x] Single lightweight Docker; separate data volume; FA/EN mobile user UI; EMS branding.
- [x] PPP/OpenVPN/HotSpot user identity and one profile per connection with multiple Address Lists; no extra user login.
- [x] Global default for unregistered usernames; remember last selection for new connections; simultaneous active sessions stay independent.
- [x] Personal default selection independent of allowed profile checkboxes; explicit change resets saved selection; unchanged default preserves last choice.
- [x] Admin can change an online user's profile independently per connection IP; no grant of self-service access; register previously unregistered user on successful override.
- [x] Admin tabs; user grants, profile editing, router list suggestions and copyable REST bootstrap.
- [x] Fresh web setup, ems-list console recovery, Linux install/update/reset and configurable port.
- [x] Bilingual README, supplied screenshots, Reymit and Telegram links.
- [x] Bitcoin donation address supplied by owner; Bech32 checksum validated.
- [ ] TON donation address not supplied/verified; do not substitute TRON/USDT.
- [ ] Real RouterOS integration acceptance: default, online override, reconnect, multiple sessions, permission changes, HotSpot widget, unmanaged entries.
- [ ] Validate ARM64/AMD64 RouterOS image installation and resource use; publish final image only after owner approval.

## Earlier ideas / additional scope (not implemented yet)
- [ ] LAN/DHCP device identification with anti-spoofing controls.
- [ ] Multiple routers, per-router policies.
- [x] Profile/permission backup and restore UI (JSON, excludes credentials; automated acceptance pending).
- [ ] Full encrypted database backup/restore.
- [ ] Per-route usage statistics.
Routing, NAT, mangle, forwarding and all tunnel engines are outside this project.

- [x] Online users: one row per username; separate per-IP profile buttons, active profile highlighted, one-click change. Do not replace approved buttons with dropdowns.
