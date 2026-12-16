<p align="center"><img src="assets/ems-logo.svg" alt="EMSebi" width="115"></p>

# EMS · MikroTik Route Manager

[English](README.md) | **فارسی**

پنل مستقل مدیریت مسیر کاربران VPN/PPP و HotSpot در RouterOS 7، مدیریت چند روتر، همگام‌سازی Address List مقصدها بر اساس ASN/CIDR و تولید فایل خودکار برای روترهای بدون دسترسی REST.

## Quick start / راه‌اندازی سریع

```bash
curl -fL https://raw.githubusercontent.com/emsebi/MikroTik-Route-Manager/main/install.sh -o ems-install.sh && sudo bash ems-install.sh
```

**User panel / پنل کاربر:** `http://SERVER_IP:8088/` — VPN/HotSpot session identification; no extra login. / شناسایی از روی اتصال VPN یا HotSpot، بدون ورود مجدد.

**Administration / مدیریت:** `http://SERVER_IP:8088/admin` — administrator authentication only. / فقط مدیر وارد حساب می‌شود. First installation requires one-time admin setup. / نصب اولیه نیازمند ساخت یک‌باره حساب مدیر است.

**English:** Select Install, choose the web port (8088 by default), open the Administration URL and create your admin password. The first login opens router settings. Enter the router IP, port and dedicated account (the default username is `ems-route-api`); select **Save & Generate Script**, copy it into WinBox Terminal once, then select **Test Connection**. If the account and service are already ready, skip the script. New connections offer HTTP REST (RouterOS 7.9+, port 80) as the simple option; use it only in an isolated management network or encrypted tunnel. HTTPS, CA, fingerprint, router mode and account source restrictions are in Advanced settings. Existing routers keep their configured protocol.

**فارسی:** Install را انتخاب کنید و پورت وب (پیش‌فرض 8088) را بدهید. آدرس Administration را باز و رمز مدیر را تعیین کنید. اولین ورود مستقیماً به تنظیمات روتر می‌رود. IP، پورت و حساب اختصاصی روتر را وارد کنید (نام کاربری پیشنهادی `ems-route-api`). «ذخیره و تولید اسکریپت» را بزنید، اسکریپت را یک‌بار در WinBox Terminal اجرا کنید و سپس Test Connection را بزنید؛ اگر سرویس و حساب آماده‌اند نیازی به اجرای اسکریپت نیست. روش ساده HTTP (RouterOS 7.9 به بالا، پورت 80) فقط برای شبکه مدیریتی ایزوله یا تونل رمزنگاری‌شده است. HTTPS، گواهی، Fingerprint، نوع روتر و محدودیت IP در تنظیمات پیشرفته هستند. ارتباط روترهای قبلی خودکار تغییر نمی‌کند.

## امکانات اصلی

| قابلیت | Full Route Manager | Destination Lists Only | File Exports |
|---|---|---|---|
| دسترسی REST | لازم | لازم | لازم نیست |
| کاربران آنلاین، پروفایل و دسترسی | دارد | ندارد | ندارد |
| اعمال مستقیم لیست مقصد | دارد | دارد | ندارد |
| فایل rsc | همان Destination Lists | همان Destination Lists | دارد |
| رنج کاربران | برای چند روتر Full لازم | لازم نیست | لازم نیست |

### مدیریت مسیر کاربران

کاربر بدون قطع اتصال PPP/VPN یا HotSpot و بدون رمز مجزا، از پنل وب پروفایل مجاز خود را انتخاب می‌کند. پنل بر اساس IP واقعی نشست، عضویت IP در Address Listهای روتر را تغییر می‌دهد.

- هر پروفایل می‌تواند چند Address List مبدأ داشته باشد؛ یک پروفایل فعال برای هر نشست.
- پروفایل پیش‌فرض عمومی و اختصاصی، محدودیت دسترسی کاربران و تغییر مسیر فقط برای نشست جاری؛ اتصال جدید همیشه از پیش‌فرض تعیین‌شده توسط مدیر استفاده می‌کند.
- انتخاب روتر از بالای پنل، پروفایل‌ها و کاربران مستقل برای هر روتر، نام روتر در عنوان پروفایل‌ها.
- ثبت، ویرایش و حذف روتر از پنل بدون پاک کردن تنظیمات MikroTik.

مسیر واقعی بر اساس Routing، Mangle، NAT و Firewall از قبل تنظیم‌شده مدیر شبکه اعمال می‌شود. اتصال‌های اینترنتی موجود ممکن است بعد از تغییر IP خروجی نیاز به برقراری مجدد داشته باشند.

**نمایش IP اینترنتی:** IP داخلی نشست و IPv4 خروجی قابل مشاهده از مرورگر نمایش داده می‌شوند. پس از تغییر موفق پروفایل، IP مجدداً بررسی و در پیام موفقیت نمایش داده می‌شود. دکمه بررسی مجدد نیز وجود دارد. مرورگر از چهار مرجع HTTPS شامل ipify، icanhazip، ident.me و IP.SB با فاصله کوتاه و تلاش مجدد خودکار استفاده می‌کند. اولین IPv4 معتبر هر دور همراه نام مرجع نمایش داده می‌شود؛ پس از تغییر پروفایل، مرجع موفق قبلی در بررسی‌های بعدی اولویت دارد. مرجع بیرونی IP درخواست را مشاهده می‌کند، ولی رمز یا اطلاعات حساب ارسال نمی‌شود و برنامه IP عمومی را ذخیره نمی‌کند. اگر سرویس در دسترس نباشد، خطای دریافت IP نشان داده می‌شود و تغییر پروفایل مختل نمی‌شود. نتیجه برای مقصد سرویس تشخیص IP است و تضمین یکسان بودن مسیر تمام مقصدها نیست.

## Unified Destination Lists / مدیریت یکپارچه لیست مقصد

Create one definition per Address List: display name, RouterOS list name, optional target router (or None), multiple named ASN rows, optional **Publish RSC** with a unique file name, and auto-update every 24h. **Save & Update Now** queues a job; refresh status to see counts and result. The same validated IPv4 snapshot drives direct updates and file output. A five-minute shared ASN cache avoids repeated lookups. Telegram uses AS62041, AS59930 and AS44907 instead of requiring its website. RIPEstat failures are retried and an alternate RIPEstat host is attempted; a failed ASN does not delete old router prefixes, and the previous complete file remains available. Manual, disabled, dynamic and other-owned router entries are not removed. ASN coverage is not an exact application classifier.

برای هر Address List یک تعریف با نام، نام لیست در میکروتیک، روتر اختیاری، چند ردیف ASN، تیک انتشار و نام فایل بسازید. بدون روتر هم فایل تولید می‌شود. **Save & Update Now** در صف قرار می‌گیرد؛ وضعیت و تعداد Prefixها را با Refresh ببینید. تلگرام نیز از ASNهای ذکرشده دریافت می‌شود. در خطا، حذف رکوردهای قبلی متوقف می‌شود و آخرین فایل معتبر حفظ می‌شود. فایل با HTTP پیش‌فرض و اسکریپت دانلود/Import و Scheduler قابل کپی است؛ فقط در شبکه مدیریتی ایزوله یا تونل رمزنگاری‌شده استفاده کنید. برای HTTPS می‌توان PANEL_PUBLIC_URL را تنظیم کرد.

**Prefix comments / توضیح رکوردها:** Each managed IP range shows its actual source ASN and service label (e.g. `EMS-DST:v1 | AS15169 Google` or `EMS-FEED:messengers | AS32934 Meta`). Shared prefixes list their matching sources without duplicate entries. Old managed comments are upgraded on the next complete sync or RSC import; manual, dynamic, disabled and other-owned entries are not relabelled. Comments are bounded to 240 UTF-8 bytes. RSC files expose service labels intentionally; use non-sensitive labels.

در Comment هر Prefix، شماره ASN واقعی و نام سرویس نمایش داده می‌شود. در Prefix مشترک، منابع مربوط در همان رکورد درج می‌شوند. Comment رکوردهای قدیمی تحت مدیریت در اولین آپدیت کامل یا Import بعدی اصلاح می‌شود و رکوردهای دستی تغییر نمی‌کنند. نام سرویس‌ها در فایل عمومی RSC قابل مشاهده‌اند؛ از نام‌های غیرحساس استفاده کنید.

Migration: existing router definitions are grouped by their address-list names; single-list export URLs are retained. Historical multi-list files remain in a separate compatibility section within the same tab, so their URLs and multi-list contents are not silently split. Pausing/deleting a definition unpublishes its file but leaves existing router entries intact. Do not have separate direct and file writers manage the same actual Address List on the same router. Back up the entire private data volume before upgrades.

مهاجرت خودکار: تعریف‌های قبلی روترها بر اساس نام Address List گروه‌بندی می‌شوند؛ فایل‌های تک‌لیستی نام قبلی را حفظ می‌کنند. فایل‌های چندلیستی قدیمی برای حفظ URL و محتوا در بخش سازگاری همان تب باقی می‌مانند. توقف و حذف تعریف، رکوردهای موجود روتر را حذف نمی‌کند. قبل از آپدیت از Volume کامل بکاپ خصوصی بگیرید.

Router onboarding: **Save & Generate Script** stores the form and returns the script on an explicitly authenticated request. A stored API password can be reused; it is not shown on normal settings pages. After running the script, select **Test Connection**. Identity, model, RouterOS version, uptime, CPU load and the last connection check appear in the router table. Health probes run every 60 seconds; reload to see the latest result.

تعریف روتر با یک دکمه ذخیره و اسکریپت تولید می‌شود؛ بعد از اجرای اسکریپت Test Connection را بزنید. نام واقعی Identity، مدل، نسخه، Uptime، CPU و وضعیت اتصال در جدول روترها نمایش داده می‌شوند. بررسی دوره‌ای در سرور هر ۶۰ ثانیه انجام می‌شود.

## نصب و نگهداری

```bash
curl -fL https://raw.githubusercontent.com/emsebi/MikroTik-Route-Manager/main/install.sh -o ems-install.sh && sudo bash ems-install.sh
```

منوی نصب، آپدیت، تغییر نام کاربری/رمز مدیر، نمایش تنظیمات و تغییر پورت. نصب اولیه فقط پورت وب (پیش‌فرض 8088) را می‌پرسد و روی تمام IPv4ها (`0.0.0.0`) منتشر می‌شود. قبل از شروع سرویس، پورت را به کاربران مورداعتماد محدود کنید. مشخصات روتر از داخل پنل ثبت می‌شود. Bind نصب قبلی حفظ می‌شود و در صورت نیاز با `PANEL_BIND` قابل تغییر است. پس از نصب به `http://SERVER_IP:8088/login` بروید و رمز admin را بسازید؛ رمز پیش‌فرض وجود ندارد. در صورت خطای Registry، نصب‌کننده منبع رسمی Docker در Amazon ECR را امتحان می‌کند. اطلاعات و Volume قبلی حفظ می‌شوند.

در Docker از `docker exec -it mikrotik-route-manager ems-list` و در شل کانتینر RouterOS از `ems-list` برای مدیریت رمز و نمایش تنظیمات استفاده کنید. [راهنمای نصب دستی و Docker/RouterOS](docs/INSTALL.md)

### حذف کامل و نصب تمیز

برای حذف کانتینر، Volume اختصاصی، ایمیج و فایل‌های نصب و سپس نصب مجدد از صفر، [راهنمای حذف کامل و نصب تمیز](docs/UNINSTALL.md) را اجرا کنید. **تمام داده‌های پنل حذف می‌شوند.** برای حفظ اطلاعات از Update استفاده کنید. رکوردهای قبلی روتر و سایر کانتینرها دست‌نخورده باقی می‌مانند.

## تنظیم روتر و امنیت

### Simple HTTP REST / اتصال ساده بدون گواهی

RouterOS 7.9+ supports HTTP REST via `www`. In the router form select HTTP (REST / www), set the existing or chosen HTTP port (default 80), enter a dedicated account, select Save & Generate Script, run it in WinBox Terminal, and test the connection. No CA or fingerprint is required. Leave the optional source field blank if access restrictions are managed separately; existing service restrictions and firewall rules are not modified. HTTP Basic authentication is not encrypted: use only an isolated management/test network or a trusted encrypted tunnel, never an exposed WAN. HTTPS remains available and existing routers retain their configured protocol; no automatic downgrade occurs.

در RouterOS 7.9 یا بالاتر، روش HTTP (REST / www) را در پنل انتخاب کنید، پورت سرویس (پیش‌فرض 80) و حساب اختصاصی را وارد کنید، ذخیره و تولید اسکریپت را بزنید، در WinBox اجرا کنید و اتصال را تست کنید. نیازی به CA یا Fingerprint نیست. در صورت مدیریت جداگانه محدودیت‌ها، فیلد IP مجاز را خالی بگذارید؛ فایروال و محدودیت موجود سرویس تغییر نمی‌کنند. HTTP رمزنگاری ندارد؛ فقط در شبکه مدیریتی ایزوله یا داخل تونل رمزنگاری‌شده استفاده شود، نه اینترنت عمومی. HTTPS همچنان قابل انتخاب است و ارتباط روترهای قبلی خودکار تغییر نمی‌کند.

### HTTPS REST / اتصال رمزنگاری‌شده

در تنظیمات هر روتر نام، IP/DNS، پورت www-ssl، یوزر و رمز REST و IP مجاز پنل را مشخص کنید. اسکریپت واحد را از همان فرم تولید و در WinBox Terminal اجرا کنید. در صورت نیاز CA و گواهی سرور ساخته و امضا می‌شوند. اثر انگشت SHA-256 چاپ‌شده (`EMS TLS fingerprint`) را از ترمینال معتبر در فیلد Fingerprint پنل وارد و ذخیره کنید. نیازی به انتقال فایل CA یا غیرفعال‌کردن TLS نیست. گواهی و محدودیت IP سرویس قبلی حفظ می‌شود؛ پورت انتخابی اعمال می‌شود. در صورت تغییر گواهی، اثر انگشت جدید را تأیید کنید. دسترسی Write روتر صرفاً محدود به Address List نیست. گواهی معتبر و محدودیت IP ضروری است. برای چند روتر Full، رنج کاربران غیرهمپوشان و IP واقعی مرورگر لازم است؛ Destination Only نیازی به رنج ندارد. حذف روتر فقط مدیریت را متوقف می‌کند. بکاپ JSON پروفایل‌ها و کاربران به تفکیک روتر است و شامل رمزها نیست؛ بکاپ کامل و خصوصی Volume را جدا نگه دارید.

## تصاویر آخرین نسخه پنل

<!-- CURRENT_UI_START -->
## تصاویر آخرین نسخه پنل

تصاویر از اجرای واقعی نرم‌افزار در مرورگر با داده‌های آزمایشی تهیه شده‌اند، نه روتر عملیاتی یا تصویر ساختگی.

![پنل فارسی کاربر](docs/screenshots/current/user-fa.png)
![پنل انگلیسی کاربر](docs/screenshots/current/user-en.png)
![IP اینترنتی بعد از تغییر پروفایل](docs/screenshots/current/user-profile-changed-fa.png)
![کاربران آنلاین و دکمه‌های مسیر فعال](docs/screenshots/current/admin-online-fa.png)
![مدیریت پروفایل‌ها](docs/screenshots/current/admin-profiles-fa.png)
![لیست مقصدها](docs/screenshots/current/admin-destinations-fa.png)
![خروجی فایل](docs/screenshots/current/admin-exports-fa.png)
![تنظیمات و تولید اسکریپت](docs/screenshots/current/admin-settings-fa.png)
![بکاپ و بازیابی](docs/screenshots/current/admin-backup.png)
![راه‌اندازی اولیه](docs/screenshots/current/setup.png)

[نمای موبایل](docs/screenshots/current/user-mobile.png)

<!-- CURRENT_UI_END -->
## وضعیت نسخه

نسخه قبلی مدیریت خروجی فایل روی VM اجرا و توسط کاربر بررسی شده و تست خودکار نرم‌افزار و HTTP موفق بوده است. راه‌اندازی جدید REST و گواهی، Import واقعی RouterOS و مسیریابی عملی بین چند روتر هنوز باید روی نسخه RouterOS مقصد اعتبارسنجی شود. برنامه هیچ Rule مربوط به Mangle، NAT، Routing یا Tunnel ایجاد نمی‌کند.

[مرجع پروژه](docs/PROJECT-SOURCE-OF-TRUTH-FA.md) · [معیارهای پذیرش](docs/ACCEPTANCE.md)

---

**ابراهیم مامانی (EMSebi)** · [GitHub](https://github.com/emsebi) · [Telegram](https://t.me/EMSebi) · [★ Star](https://github.com/emsebi/MikroTik-Route-Manager) · [حمایت مالی](https://reymit.ir/EMSebi)

<details><summary>حمایت با ارز دیجیتال</summary>

- BTC: `bc1qy5ktdduz7p23nds67u4tmpa3se4cetxsnurzr0`
- USDT (TRC20): `TTtgCYCdWR8PxdacyWgaRPX6cj4raD2BxH`

</details>
