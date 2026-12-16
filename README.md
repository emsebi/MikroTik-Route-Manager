<p align="center"><img src="assets/ems-logo.svg" alt="EMSebi" width="115"></p>

# EMS · MikroTik Route Manager

**English · فارسی** — Both languages on this page / توضیحات هر دو زبان در همین صفحه · [راهنمای فارسی کامل](README_FA.md)

A standalone RouterOS 7 web panel for switching VPN/PPP and HotSpot user routes without reconnecting, managing multiple routers independently, and automatically maintaining destination Address Lists from ASN/CIDR sources.

پنل مستقل RouterOS 7 برای مدیریت مسیر VPN/PPP و HotSpot، چند روتر، لیست مقصدها و تولید فایل خودکار ASN/CIDR.

## Quick start / راه‌اندازی سریع

```bash
curl -fL https://raw.githubusercontent.com/emsebi/MikroTik-Route-Manager/main/install.sh -o ems-install.sh && sudo bash ems-install.sh
```

**User panel / پنل کاربر:** `http://SERVER_IP:8088/` — VPN/HotSpot session identification; no extra login. / شناسایی از روی اتصال VPN یا HotSpot، بدون ورود مجدد.

**Administration / مدیریت:** `http://SERVER_IP:8088/admin` — administrator authentication only. / فقط مدیر وارد حساب می‌شود. First installation requires one-time admin setup. / نصب اولیه نیازمند ساخت یک‌باره حساب مدیر است.

**English:** Select Install, choose the web port (8088 by default), open the Administration URL and create your admin password. The first login opens router settings. Enter the router IP, port and dedicated account (the default username is `ems-route-api`); select **Save & Generate Script**, copy it into WinBox Terminal once, then select **Test Connection**. If the account and service are already ready, skip the script. New connections offer HTTP REST (RouterOS 7.9+, port 80) as the simple option; use it only in an isolated management network or encrypted tunnel. HTTPS, CA, fingerprint, router mode and account source restrictions are in Advanced settings. Existing routers keep their configured protocol.

**فارسی:** Install را انتخاب کنید و پورت وب (پیش‌فرض 8088) را بدهید. آدرس Administration را باز و رمز مدیر را تعیین کنید. اولین ورود مستقیماً به تنظیمات روتر می‌رود. IP، پورت و حساب اختصاصی روتر را وارد کنید (نام کاربری پیشنهادی `ems-route-api`). «ذخیره و تولید اسکریپت» را بزنید، اسکریپت را یک‌بار در WinBox Terminal اجرا کنید و سپس Test Connection را بزنید؛ اگر سرویس و حساب آماده‌اند نیازی به اجرای اسکریپت نیست. روش ساده HTTP (RouterOS 7.9 به بالا، پورت 80) فقط برای شبکه مدیریتی ایزوله یا تونل رمزنگاری‌شده است. HTTPS، گواهی، Fingerprint، نوع روتر و محدودیت IP در تنظیمات پیشرفته هستند. ارتباط روترهای قبلی خودکار تغییر نمی‌کند.

## Three independent ways to use EMS / سه روش مستقل استفاده

| Feature | Full Route Manager | Destination Lists Only | File Exports |
|---|---|---|---|
| RouterOS REST account | Required | Required | Not required |
| Online users, per-user permissions, route profiles | Yes | — | — |
| Direct destination Address List updates | Yes | Yes | — |
| Downloadable .rsc feeds | Unified Destination Lists | Unified Destination Lists | Yes |
| Non-overlapping client CIDRs | Required for multiple Full routers | Not required | Not required |

### 1. User route switching / مدیریت مسیر کاربران

- Identify active PPP/OpenVPN and HotSpot sessions by the real client IP; no separate user login.
- One active profile per connection, multiple source Address Lists per profile.
- Profile icons, global and per-user defaults, allowed profiles and session-only overrides. New connections always use the administrator-configured personal or global default.
- Per-router profile and permission storage; two routers may have the same username or profile name without sharing data.
- View online users and switch their permitted route from the administrator panel.
- Existing MikroTik routing, Mangle, NAT and firewall rules decide the actual traffic path. Existing flows may need to reconnect after an egress IP change.

**Public IP:** The user panel displays its internal session IP and the public IPv4 observed from the browser. After a successful profile change it rechecks the IP and shows it in the success message. A Refresh IP button retries on demand. The browser probes ipify, icanhazip, ident.me and IP.SB over HTTPS, with short staggered fallbacks and bounded automatic retries. The first valid IPv4 in each round is displayed along with its source; after profile changes, the last successful source is preferred for subsequent checks. Providers can observe the caller's IP, but account credentials are not sent and the public IP is not saved by this app. If the lookup is blocked or unavailable, the panel reports the failure and continues operating. This is the egress for the lookup destination, not proof that all destinations follow the same route; connection reuse or destination-specific policies may keep the same IP.

**فارسی:** کاربران با IP واقعی نشست شناسایی می‌شوند و بدون ورود مجدد می‌توانند پروفایل مجاز خود را تغییر دهند. مدیر می‌تواند پروفایل‌ها، پیش‌فرض‌ها و دسترسی‌ها را برای هر روتر مستقل تعریف کند و IP داخلی و اینترنتی کاربر نمایش داده می‌شود. قوانین Routing، NAT و Mangle باید از قبل روی روتر تنظیم شده باشند.

## Unified Destination Lists / مدیریت یکپارچه لیست مقصد

Create one definition per Address List: display name, RouterOS list name, optional target router (or None), multiple named ASN rows, optional **Publish RSC** with a unique file name, and auto-update every 24h. **Save & Update Now** queues a job; refresh status to see counts and result. The same validated IPv4 snapshot drives direct updates and file output. A five-minute shared ASN cache avoids repeated lookups. Telegram uses AS62041, AS59930 and AS44907 instead of requiring its website. RIPEstat failures are retried and an alternate RIPEstat host is attempted; a failed ASN does not delete old router prefixes, and the previous complete file remains available. Manual, disabled, dynamic and other-owned router entries are not removed. ASN coverage is not an exact application classifier.

برای هر Address List یک تعریف با نام، نام لیست در میکروتیک، روتر اختیاری، چند ردیف ASN، تیک انتشار و نام فایل بسازید. بدون روتر هم فایل تولید می‌شود. **Save & Update Now** در صف قرار می‌گیرد؛ وضعیت و تعداد Prefixها را با Refresh ببینید. تلگرام نیز از ASNهای ذکرشده دریافت می‌شود. در خطا، حذف رکوردهای قبلی متوقف می‌شود و آخرین فایل معتبر حفظ می‌شود. فایل با HTTP پیش‌فرض و اسکریپت دانلود/Import و Scheduler قابل کپی است؛ فقط در شبکه مدیریتی ایزوله یا تونل رمزنگاری‌شده استفاده کنید. برای HTTPS می‌توان PANEL_PUBLIC_URL را تنظیم کرد.

**Update performance / سرعت به‌روزرسانی:** Up to four independent ASN lookups and three concurrent REST additions/comment updates by default. Configure `EMS_DESTINATION_WORKERS=1` in the Compose environment (.env) for a low-powered router; maximum is four. Deletion remains sequential and starts only after successful verification of additions. An uncertain mutation is not automatically retried. Refresh status to see phase progress and ASN/Router/File timings. Actual speed depends on CPU, network latency, list size, and provider response times. A file-only RSC export avoids per-prefix REST traffic; import it only from a trusted source on the isolated management network or over HTTPS. Do not mix independent writers on the same Address List.

دریافت ASN تا چهار درخواست هم‌زمان و ارسال رکوردها به روتر به‌صورت پیش‌فرض سه درخواست موازی انجام می‌شود. برای روتر ضعیف مقدار `EMS_DESTINATION_WORKERS=1` را در فایل .env بگذارید. حذف پس از تأیید رکوردهای جدید و به‌صورت ترتیبی انجام می‌شود. زمان مرحله‌های ASN، روتر و فایل در پنل نمایش داده می‌شود. سرعت واقعی به سخت‌افزار، تأخیر شبکه و سرویس‌دهنده بستگی دارد.

**Prefix comments / توضیح رکوردها:** Each managed IP range shows its actual source ASN and service label (e.g. `EMS-DST:v1 | AS15169 Google` or `EMS-FEED:messengers | AS32934 Meta`). Shared prefixes list their matching sources without duplicate entries. Old managed comments are upgraded on the next complete sync or RSC import; manual, dynamic, disabled and other-owned entries are not relabelled. Comments are bounded to 240 UTF-8 bytes. RSC files expose service labels intentionally; use non-sensitive labels.

در Comment هر Prefix، شماره ASN واقعی و نام سرویس نمایش داده می‌شود. در Prefix مشترک، منابع مربوط در همان رکورد درج می‌شوند. Comment رکوردهای قدیمی تحت مدیریت در اولین آپدیت کامل یا Import بعدی اصلاح می‌شود و رکوردهای دستی تغییر نمی‌کنند. نام سرویس‌ها در فایل عمومی RSC قابل مشاهده‌اند؛ از نام‌های غیرحساس استفاده کنید.

Migration: existing router definitions are grouped by their address-list names; single-list export URLs are retained. Historical multi-list files remain in a separate compatibility section within the same tab, so their URLs and multi-list contents are not silently split. Pausing/deleting a definition unpublishes its file but leaves existing router entries intact. Do not have separate direct and file writers manage the same actual Address List on the same router. Back up the entire private data volume before upgrades.

مهاجرت خودکار: تعریف‌های قبلی روترها بر اساس نام Address List گروه‌بندی می‌شوند؛ فایل‌های تک‌لیستی نام قبلی را حفظ می‌کنند. فایل‌های چندلیستی قدیمی برای حفظ URL و محتوا در بخش سازگاری همان تب باقی می‌مانند. توقف و حذف تعریف، رکوردهای موجود روتر را حذف نمی‌کند. قبل از آپدیت از Volume کامل بکاپ خصوصی بگیرید.

Router onboarding: **Save & Generate Script** stores the form and returns the script on an explicitly authenticated request. A stored API password can be reused; it is not shown on normal settings pages. After running the script, select **Test Connection**. Identity, model, RouterOS version, uptime, CPU load and the last connection check appear in the router table. Health probes run every 60 seconds; reload to see the latest result.

تعریف روتر با یک دکمه ذخیره و اسکریپت تولید می‌شود؛ بعد از اجرای اسکریپت Test Connection را بزنید. نام واقعی Identity، مدل، نسخه، Uptime، CPU و وضعیت اتصال در جدول روترها نمایش داده می‌شوند. بررسی دوره‌ای در سرور هر ۶۰ ثانیه انجام می‌شود.

## Installation & maintenance / نصب و نگهداری

On Linux with Docker Engine and Compose v2:

```bash
curl -fL https://raw.githubusercontent.com/emsebi/MikroTik-Route-Manager/main/install.sh -o ems-install.sh && sudo bash ems-install.sh
```

Menu: Install, Update, Reset administrator, Show settings, Change web port. Choose only the web port (default 8088). The installer publishes on all IPv4 interfaces (`0.0.0.0`). Restrict the port to trusted clients before starting. Open `http://SERVER_IP:8088/login` to create the administrator password in the web interface (username admin). Configure routers from the web panel. Existing bind settings, volume and accounts are preserved. For a specific LAN address or loopback, set `PANEL_BIND` explicitly in `.env`. For container console management, run `ems-list` or `docker exec -it mikrotik-route-manager ems-list`. See [Persian full guide](README_FA.md) for additional deployment notes and [manual installation](docs/INSTALL.md).

**فارسی:** همین یک خط را روی سرور لینوکس اجرا کنید، Install و پورت وب را انتخاب کنید. از `http://SERVER_IP:8088/login` رمز مدیر را در مرورگر تعیین کنید. نصب روی تمام IPv4ها منتشر می‌شود؛ قبل از شروع دسترسی را محدود کنید. در صورت خطای Registry، نصب‌کننده Docker Official Images روی Amazon ECR را امتحان می‌کند. اطلاعات نصب قبلی حفظ می‌شوند.

### Complete uninstall / clean reinstall — حذف کامل و نصب تمیز

For a fresh start, follow the [complete uninstall and clean installation guide](docs/UNINSTALL.md). It documents how to remove the standalone container, its own data volume, image and checkout, then reinstall. **All panel data is permanently deleted; use Update instead if you need to preserve it.** Existing MikroTik entries remain unchanged.

[راهنمای حذف کامل و نصب تمیز](docs/UNINSTALL.md) — حذف فقط اطلاعات همین پروژه، بدون حذف Docker، Portainer یا سایر کانتینرها.

## Router management and security / راه‌اندازی MikroTik

### Simple HTTP REST / اتصال ساده بدون گواهی

RouterOS 7.9+ supports HTTP REST via `www`. In the router form select HTTP (REST / www), set the existing or chosen HTTP port (default 80), enter a dedicated account, select Save & Generate Script, run it in WinBox Terminal, and test the connection. No CA or fingerprint is required. Leave the optional source field blank if access restrictions are managed separately; existing service restrictions and firewall rules are not modified. HTTP Basic authentication is not encrypted: use only an isolated management/test network or a trusted encrypted tunnel, never an exposed WAN. HTTPS remains available and existing routers retain their configured protocol; no automatic downgrade occurs.

در RouterOS 7.9 یا بالاتر، روش HTTP (REST / www) را در پنل انتخاب کنید، پورت سرویس (پیش‌فرض 80) و حساب اختصاصی را وارد کنید، ذخیره و تولید اسکریپت را بزنید، در WinBox اجرا کنید و اتصال را تست کنید. نیازی به CA یا Fingerprint نیست. در صورت مدیریت جداگانه محدودیت‌ها، فیلد IP مجاز را خالی بگذارید؛ فایروال و محدودیت موجود سرویس تغییر نمی‌کنند. HTTP رمزنگاری ندارد؛ فقط در شبکه مدیریتی ایزوله یا داخل تونل رمزنگاری‌شده استفاده شود، نه اینترنت عمومی. HTTPS همچنان قابل انتخاب است و ارتباط روترهای قبلی خودکار تغییر نمی‌کند.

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
