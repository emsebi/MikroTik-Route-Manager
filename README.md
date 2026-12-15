<p align="center"><img src="assets/ems-logo.svg" alt="EMSebi" width="115"></p>

# EMS · MikroTik Route Manager

**English · فارسی** — Both languages on this page / توضیحات هر دو زبان در همین صفحه · [راهنمای فارسی کامل](README_FA.md)

A standalone RouterOS 7 web panel for switching VPN/PPP and HotSpot user routes without reconnecting, managing multiple routers independently, and automatically maintaining destination Address Lists from ASN/CIDR sources.

پنل مستقل RouterOS 7 برای مدیریت مسیر VPN/PPP و HotSpot، چند روتر، لیست مقصدها و تولید فایل خودکار ASN/CIDR.

## Quick start / راه‌اندازی سریع

```bash
curl -fL https://raw.githubusercontent.com/emsebi/MikroTik-Route-Manager/main/install.sh -o ems-install.sh && sudo bash ems-install.sh
```

**English:** Select Install, choose the web port (8088 by default), open the displayed URL and create your admin password. The first login opens router settings. Enter the router IP, port and dedicated account (the default username is `ems-route-api`); generate the script, copy it into WinBox Terminal once, then select **Save & Check**. If the account and service are already ready, skip the script. New connections offer HTTP REST (RouterOS 7.9+, port 80) as the simple option; use it only in an isolated management network or encrypted tunnel. HTTPS, CA, fingerprint, router mode and account source restrictions are in Advanced settings. Existing routers keep their configured protocol.

**فارسی:** Install را انتخاب کنید و پورت وب (پیش‌فرض 8088) را بدهید. آدرس نمایش‌داده‌شده را باز و رمز مدیر را تعیین کنید. اولین ورود مستقیماً به تنظیمات روتر می‌رود. IP، پورت و حساب اختصاصی روتر را وارد کنید (نام کاربری پیشنهادی `ems-route-api`). اسکریپت را یک‌بار در WinBox Terminal اجرا کنید و «ذخیره و بررسی اتصال» را بزنید؛ اگر سرویس و حساب آماده‌اند نیازی به اجرای اسکریپت نیست. روش ساده HTTP (RouterOS 7.9 به بالا، پورت 80) فقط برای شبکه مدیریتی ایزوله یا تونل رمزنگاری‌شده است. HTTPS، گواهی، Fingerprint، نوع روتر و محدودیت IP در تنظیمات پیشرفته هستند. ارتباط روترهای قبلی خودکار تغییر نمی‌کند.

## Three independent ways to use EMS / سه روش مستقل استفاده

| Feature | Full Route Manager | Destination Lists Only | File Exports |
|---|---|---|---|
| RouterOS REST account | Required | Required | Not required |
| Online users, per-user permissions, route profiles | Yes | — | — |
| Direct destination Address List updates | Yes | Yes | — |
| Downloadable .rsc feeds | Independent export tab | Independent export tab | Yes |
| Non-overlapping client CIDRs | Required for multiple Full routers | Not required | Not required |

### 1. User route switching / مدیریت مسیر کاربران

- Identify active PPP/OpenVPN and HotSpot sessions by the real client IP; no separate user login.
- One active profile per connection, multiple source Address Lists per profile.
- Profile icons, global and per-user defaults, allowed profiles, remembered selection and admin overrides.
- Per-router profile and permission storage; two routers may have the same username or profile name without sharing data.
- View online users and switch their permitted route from the administrator panel.
- Existing MikroTik routing, Mangle, NAT and firewall rules decide the actual traffic path. Existing flows may need to reconnect after an egress IP change.

**Public IP:** The user panel displays its internal session IP and the public IPv4 observed from the browser. After a successful profile change it rechecks the IP and shows it in the success message. A Refresh IP button retries on demand. The browser probes ipify, icanhazip, ident.me and IP.SB over HTTPS, with short staggered fallbacks and bounded automatic retries. The first valid IPv4 in each round is displayed along with its source; after profile changes, the last successful source is preferred for subsequent checks. Providers can observe the caller's IP, but account credentials are not sent and the public IP is not saved by this app. If the lookup is blocked or unavailable, the panel reports the failure and continues operating. This is the egress for the lookup destination, not proof that all destinations follow the same route; connection reuse or destination-specific policies may keep the same IP.

**فارسی:** کاربران با IP واقعی نشست شناسایی می‌شوند و بدون ورود مجدد می‌توانند پروفایل مجاز خود را تغییر دهند. مدیر می‌تواند پروفایل‌ها، پیش‌فرض‌ها و دسترسی‌ها را برای هر روتر مستقل تعریف کند و IP داخلی و اینترنتی کاربر نمایش داده می‌شود. قوانین Routing، NAT و Mangle باید از قبل روی روتر تنظیم شده باشند.

### 2. Destination Address Lists (ASN/CIDR) / لیست مقصدها

Select a router, enable desired services, enter an existing or new list name, then **Save & Sync Now**. Services can share a list such as DST-VPN or have separate lists. The panel supports Telegram official CIDRs, WhatsApp/Meta (AS32934), YouTube/Google (AS15169/AS36040), WeChat/Tencent (AS132203/AS45090) and custom named services with multiple ASNs.

Choose automatic updates every 6, 12, 24 or 48 hours, or Sync Now manually. Results show the last attempt and success, additions, removals, unchanged and desired prefix totals per list. The panel adds and verifies desired records before removing stale owned records in still-active lists. Manual/dynamic/disabled entries and inactive lists are not deleted. IPv4 only; an ASN covers other services of the same network too, so it is not an exact application classifier.

**ASN Library:** Search the built-in selection of 16 common networks by provider or ASN. Add an entry to the selected router's custom services, then enable it and save/sync. Custom definitions can be edited; to delete, uncheck the service and save first. Deleting the definition does not directly delete RouterOS records or change existing independent file snapshots. For other networks, look up the ASN in [RIPEstat](https://stat.ripe.net/) and add it manually. The library is curated, not an exhaustive live registry.

**فارسی:** سرویس‌های آماده و ASN سفارشی را برای هر روتر انتخاب کنید؛ همگام‌سازی دستی یا خودکار و گزارش تعداد Prefixها در پنل موجود است. رکوردهای دستی و Dynamic حفظ می‌شوند.

### 3. File Exports — no REST account required / تولید فایل بدون REST

Choose a unique filename, services and list names, and explicitly enable publishing. Generate Now refreshes the .rsc file; enabled feeds refresh automatically every 24 hours. Each card shows status, prefix count, file size and timestamps. The last valid file remains available when the upstream source fails. Stop Publishing removes the file from disk and disables downloads and refresh; Resume restores generation with the saved configuration. Delete removes the saved definition as well. A stopped/deleted export does **not** remove entries already imported into MikroTik.

Each router can independently download the feed using a trusted HTTPS endpoint. See the [copy-ready RouterOS script and scheduler](examples/routeros-fetch-scheduler.rsc) and [full guide](docs/ROUTEROS-FEED.md). Never import an executable file from an untrusted source. Keep each feed/list under a single owner; do not combine direct REST and independent file writers for the same list.

**فارسی:** بدون نیاز به دسترسی روتر، فایل RSC با نام و لیست دلخواه تولید کنید. فایل هر ۲۴ ساعت به‌روز می‌شود؛ توقف انتشار فایل را حذف می‌کند اما رکوردهای قبلاً Import شده را پاک نمی‌کند.

## Installation & maintenance / نصب و نگهداری

On Linux with Docker Engine and Compose v2:

```bash
curl -fL https://raw.githubusercontent.com/emsebi/MikroTik-Route-Manager/main/install.sh -o ems-install.sh && sudo bash ems-install.sh
```

Menu: Install, Update, Reset administrator, Show settings, Change web port. Choose only the web port (default 8088). The installer publishes on all IPv4 interfaces (`0.0.0.0`). Restrict the port to trusted clients before starting. Open `http://SERVER_IP:8088/login` to create the administrator password in the web interface (username admin). Configure routers from the web panel. Existing bind settings, volume and accounts are preserved. For a specific LAN address or loopback, set `PANEL_BIND` explicitly in `.env`. For container console management, run `ems-list` or `docker exec -it mikrotik-route-manager ems-list`. See [Persian full guide](README_FA.md) for additional deployment notes and [manual installation](docs/INSTALL.md).

**فارسی:** همین یک خط را روی سرور لینوکس اجرا کنید، Install و پورت وب را انتخاب کنید. از `http://SERVER_IP:8088/login` رمز مدیر را در مرورگر تعیین کنید. نصب روی تمام IPv4ها منتشر می‌شود؛ قبل از شروع دسترسی را محدود کنید. در صورت خطای Registry، نصب‌کننده Docker Official Images روی Amazon ECR را امتحان می‌کند. اطلاعات نصب قبلی حفظ می‌شوند.

## Router management and security / راه‌اندازی MikroTik

### Simple HTTP REST / اتصال ساده بدون گواهی

RouterOS 7.9+ supports HTTP REST via `www`. In the router form select HTTP (REST / www), set the existing or chosen HTTP port (default 80), enter a dedicated account, generate one script, run it in WinBox Terminal, and save. No CA or fingerprint is required. Leave the optional source field blank if access restrictions are managed separately; existing service restrictions and firewall rules are not modified. HTTP Basic authentication is not encrypted: use only an isolated management/test network or a trusted encrypted tunnel, never an exposed WAN. HTTPS remains available and existing routers retain their configured protocol; no automatic downgrade occurs.

در RouterOS 7.9 یا بالاتر، روش HTTP (REST / www) را در پنل انتخاب کنید، پورت سرویس (پیش‌فرض 80) و حساب اختصاصی را وارد کنید، یک اسکریپت تولید و در WinBox اجرا کنید و ذخیره بزنید. نیازی به CA یا Fingerprint نیست. در صورت مدیریت جداگانه محدودیت‌ها، فیلد IP مجاز را خالی بگذارید؛ فایروال و محدودیت موجود سرویس تغییر نمی‌کنند. HTTP رمزنگاری ندارد؛ فقط در شبکه مدیریتی ایزوله یا داخل تونل رمزنگاری‌شده استفاده شود، نه اینترنت عمومی. HTTPS همچنان قابل انتخاب است و ارتباط روترهای قبلی خودکار تغییر نمی‌کند.

### HTTPS REST / اتصال رمزنگاری‌شده

1. In Admin > MikroTik connection, enter the router IP/DNS, existing HTTPS port, a dedicated API username/password and the panel source IPv4/CIDR.
2. Generate the single RouterOS script and run it as a trusted administrator in WinBox Terminal. It creates/signs a CA and server certificate only when the HTTPS service lacks a certificate, creates the API account, and prints `EMS TLS fingerprint`. Existing service certificates and service source restrictions are preserved; the chosen port is applied.
3. Copy the SHA-256 fingerprint directly from the trusted terminal into the panel and save. No CA file transfer or disabled certificate verification is required. The panel checks the exact certificate before sending credentials. A changed certificate must be verified and pinned again. Public CA or pasted CA PEM is also supported.
4. Restrict HTTPS access to authorized networks and use a dedicated account. Router write permission is not limited to Address Lists.

**فارسی:** در بخش اتصال MikroTik، IP، پورت فعلی HTTPS، یوزر و رمز اختصاصی API و IP مجاز پنل را وارد کنید. فقط یک بار اسکریپت تولیدشده را در WinBox Terminal اجرا کنید؛ CA و گواهی سرور در صورت نیاز ساخته می‌شوند. مقدار `EMS TLS fingerprint` را مستقیماً از ترمینال به فیلد Fingerprint پنل منتقل و ذخیره کنید. نیازی به انتقال فایل گواهی یا خاموش‌کردن TLS نیست. گواهی موجود و محدودیت IP سرویس حفظ می‌شوند. پورت انتخاب‌شده اعمال می‌شود. در صورت تعویض گواهی، اثر انگشت جدید را از روتر تأیید کنید. فایروال و حساب اختصاصی ضروری هستند.

 Keep the actual client IP (no shared SNAT), and assign non-overlapping IPv4 client CIDRs to multiple Full routers. Router removal stops management and preserves stored configuration and MikroTik records. Backup/Audit supports per-router profile/user JSON export and restore; back up the whole private /data volume separately for router credentials and other settings.

## Current interface / تصاویر پنل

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
## Release status / وضعیت نسخه

Previous export-management build passed VM acceptance and automated application/HTTP/browser tests. The new REST bootstrap and certificate enrollment require real RouterOS validation. / نسخه قبلی مدیریت فایل روی VM تست شده؛ راه‌اندازی جدید REST و گواهی باید روی RouterOS واقعی اعتبارسنجی شود. Actual RouterOS import and end-to-end multi-router traffic routing still require validation on the intended RouterOS version. This is a lab-tested candidate, not a claim of production certification. The software does not create routing, NAT, Mangle or tunnel rules.

[Acceptance checklist](docs/ACCEPTANCE.md) · [Project reference](docs/PROJECT-SOURCE-OF-TRUTH-FA.md)

---

**Ebrahim Mamani / ابراهیم مامانی (EMSebi)** · [GitHub](https://github.com/emsebi) · [Telegram](https://t.me/EMSebi) · [★ Star](https://github.com/emsebi/MikroTik-Route-Manager) · [Donate](https://reymit.ir/EMSebi)

<details><summary>Crypto donations</summary>

- BTC: `bc1qy5ktdduz7p23nds67u4tmpa3se4cetxsnurzr0`
- USDT (TRC20): `TTtgCYCdWR8PxdacyWgaRPX6cj4raD2BxH`

</details>
