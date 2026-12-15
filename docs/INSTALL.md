# راهنمای نصب دستی Docker و RouterOS

[صفحه اصلی](../README_FA.md) · [راهنمای File Exports](ROUTEROS-FEED.md)

این بخش مرجع نصب دستی است؛ مدیریت چندروتری را از وب انجام دهید. CLI قدیمی روی پایگاه اصلی عمل می‌کند. ابتدا روی روتر آزمایشی بررسی کنید.

## Quick start / راه‌اندازی سریع

```bash
curl -fL https://raw.githubusercontent.com/emsebi/MikroTik-Route-Manager/main/install.sh -o ems-install.sh && sudo bash ems-install.sh
```

**User panel / پنل کاربر:** `http://SERVER_IP:8088/` — VPN/HotSpot session identification; no extra login. / شناسایی از روی اتصال VPN یا HotSpot، بدون ورود مجدد.

**Administration / مدیریت:** `http://SERVER_IP:8088/admin` — administrator authentication only. / فقط مدیر وارد حساب می‌شود. First installation requires one-time admin setup. / نصب اولیه نیازمند ساخت یک‌باره حساب مدیر است.

**English:** Select Install, choose the web port (8088 by default), open the Administration URL and create your admin password. The first login opens router settings. Enter the router IP, port and dedicated account (the default username is `ems-route-api`); select **Save & Generate Script**, copy it into WinBox Terminal once, then select **Test Connection**. If the account and service are already ready, skip the script. New connections offer HTTP REST (RouterOS 7.9+, port 80) as the simple option; use it only in an isolated management network or encrypted tunnel. HTTPS, CA, fingerprint, router mode and account source restrictions are in Advanced settings. Existing routers keep their configured protocol.

**فارسی:** Install را انتخاب کنید و پورت وب (پیش‌فرض 8088) را بدهید. آدرس Administration را باز و رمز مدیر را تعیین کنید. اولین ورود مستقیماً به تنظیمات روتر می‌رود. IP، پورت و حساب اختصاصی روتر را وارد کنید (نام کاربری پیشنهادی `ems-route-api`). «ذخیره و تولید اسکریپت» را بزنید، اسکریپت را یک‌بار در WinBox Terminal اجرا کنید و سپس Test Connection را بزنید؛ اگر سرویس و حساب آماده‌اند نیازی به اجرای اسکریپت نیست. روش ساده HTTP (RouterOS 7.9 به بالا، پورت 80) فقط برای شبکه مدیریتی ایزوله یا تونل رمزنگاری‌شده است. HTTPS، گواهی، Fingerprint، نوع روتر و محدودیت IP در تنظیمات پیشرفته هستند. ارتباط روترهای قبلی خودکار تغییر نمی‌کند.

## Unified Destination Lists / مدیریت یکپارچه لیست مقصد

Create one definition per Address List: display name, RouterOS list name, optional target router (or None), multiple named ASN rows, optional **Publish RSC** with a unique file name, and auto-update every 24h. **Save & Update Now** queues a job; refresh status to see counts and result. The same validated IPv4 snapshot drives direct updates and file output. A five-minute shared ASN cache avoids repeated lookups. Telegram uses AS62041, AS59930 and AS44907 instead of requiring its website. RIPEstat failures are retried and an alternate RIPEstat host is attempted; a failed ASN does not delete old router prefixes, and the previous complete file remains available. Manual, disabled, dynamic and other-owned router entries are not removed. ASN coverage is not an exact application classifier.

برای هر Address List یک تعریف با نام، نام لیست در میکروتیک، روتر اختیاری، چند ردیف ASN، تیک انتشار و نام فایل بسازید. بدون روتر هم فایل تولید می‌شود. **Save & Update Now** در صف قرار می‌گیرد؛ وضعیت و تعداد Prefixها را با Refresh ببینید. تلگرام نیز از ASNهای ذکرشده دریافت می‌شود. در خطا، حذف رکوردهای قبلی متوقف می‌شود و آخرین فایل معتبر حفظ می‌شود. فایل با HTTP پیش‌فرض و اسکریپت دانلود/Import و Scheduler قابل کپی است؛ فقط در شبکه مدیریتی ایزوله یا تونل رمزنگاری‌شده استفاده کنید. برای HTTPS می‌توان PANEL_PUBLIC_URL را تنظیم کرد.

Migration: existing router definitions are grouped by their address-list names; single-list export URLs are retained. Historical multi-list files remain in a separate compatibility section within the same tab, so their URLs and multi-list contents are not silently split. Pausing/deleting a definition unpublishes its file but leaves existing router entries intact. Do not have separate direct and file writers manage the same actual Address List on the same router. Back up the entire private data volume before upgrades.

مهاجرت خودکار: تعریف‌های قبلی روترها بر اساس نام Address List گروه‌بندی می‌شوند؛ فایل‌های تک‌لیستی نام قبلی را حفظ می‌کنند. فایل‌های چندلیستی قدیمی برای حفظ URL و محتوا در بخش سازگاری همان تب باقی می‌مانند. توقف و حذف تعریف، رکوردهای موجود روتر را حذف نمی‌کند. قبل از آپدیت از Volume کامل بکاپ خصوصی بگیرید.

Router onboarding: **Save & Generate Script** stores the form and returns the script on an explicitly authenticated request. A stored API password can be reused; it is not shown on normal settings pages. After running the script, select **Test Connection**. Identity, model, RouterOS version, uptime, CPU load and the last connection check appear in the router table. Health probes run every 60 seconds; reload to see the latest result.

تعریف روتر با یک دکمه ذخیره و اسکریپت تولید می‌شود؛ بعد از اجرای اسکریپت Test Connection را بزنید. نام واقعی Identity، مدل، نسخه، Uptime، CPU و وضعیت اتصال در جدول روترها نمایش داده می‌شوند. بررسی دوره‌ای در سرور هر ۶۰ ثانیه انجام می‌شود.

## ۱) اطلاعاتی که قبل از اجرا باید مشخص شود

| مقدار | نصب روی Docker/Portainer | نصب روی Container میکروتیک |
|---|---|---|
| IP روتر (REST API) | IP قابل دسترسی روتر از میزبان Docker | IP خود روتر روی سمت Gateway شبکه VETH |
| IP قابل مشاهده کانتینر از روتر | عموماً IP **میزبان Docker** (بسته به NAT و شبکه Docker) | IP **VETH** کانتینر |
| IP دسترسی کاربر به پنل | IP میزبان Docker + پورت 8088 | IP VETH کانتینر + پورت 8080، یا آدرس NAT/DNS تنظیم‌شده |
| IP کلاینت VPN/HotSpot | باید **بدون SNAT** تا پنل حفظ شود | باید **بدون SNAT** تا پنل حفظ شود |

رمز و نام کاربری **API روتر** نیز لازم است، اما نیاز نیست در فایل تنظیمات ابتدایی وارد شود؛ در اولین ورود مدیر داخل وب یا CLI ثبت می‌شود.

## ۲) راه‌اندازی روی Docker یا Portainer

```bash
cp .env.example .env
nano .env                # در صورت نیاز پورت یا Bind را تغییر دهید
docker compose up -d --build
```

در نصب تازه، رمز مدیر را مستقیماً در مرورگر ثبت کنید؛ نیازی به خواندن لاگ نیست. در اجرای بعدی رمز در دیتابیس حفظ می‌شود.

- پیش‌فرض `PANEL_BIND=0.0.0.0` است. پیش از شروع سرویس، دسترسی به پورت وب را در فایروال سازگار با Docker فقط برای کاربران مجاز محدود کنید. برای محدودسازی Bind می‌توانید IP اینترفیس میزبان یا `127.0.0.1` را در `.env` مشخص کنید. در نصب‌های موجود مقدار Bind تغییر خودکار نمی‌کند.
- پنل کاربر: `http://DOCKER_HOST_IP:8088/`
- مدیریت: `http://DOCKER_HOST_IP:8088/login`
- از **Admin > اتصال MikroTik**، آدرس/پورت، نام کاربری و رمز روتر را بدهید. برای اتصال جدید پیش‌فرض HTTP روی پورت `80` است؛ HTTPS اختیاری است.
- از بخش «پروفایل پیش‌فرض کاربران جدید» یک **گروه** را انتخاب کنید؛ همه Address Listهای آن برای کاربری که هنوز انتخاب ثبت نکرده فعال می‌شوند.

برای دسترسی کاربران بیرون از LAN، فقط از مسیر VPN یا HTTPS با پروکسی مطمئن استفاده کنید. وب پیش‌فرض پنل HTTP است و برای ورود مدیر روی شبکه غیرقابل‌اعتماد مناسب نیست.

### حذف کامل و نصب مجدد / Clean reinstall

[راهنمای مرحله‌به‌مرحله حذف کامل و نصب تمیز](UNINSTALL.md) شامل بررسی مسیر و Volume واقعی، حذف فقط Route Manager، بررسی نتیجه و نصب دوباره است. حذف کامل تمام اطلاعات پنل را پاک می‌کند؛ برای حفظ اطلاعات از Update استفاده کنید.

## ۳) راه‌اندازی با یک اسکریپت / Single RouterOS bootstrap script

### Simple HTTP REST / اتصال ساده بدون گواهی

RouterOS 7.9+ supports HTTP REST via `www`. In the router form select HTTP (REST / www), set the existing or chosen HTTP port (default 80), enter a dedicated account, select Save & Generate Script, run it in WinBox Terminal, and test the connection. No CA or fingerprint is required. Leave the optional source field blank if access restrictions are managed separately; existing service restrictions and firewall rules are not modified. HTTP Basic authentication is not encrypted: use only an isolated management/test network or a trusted encrypted tunnel, never an exposed WAN. HTTPS remains available and existing routers retain their configured protocol; no automatic downgrade occurs.

در RouterOS 7.9 یا بالاتر، روش HTTP (REST / www) را در پنل انتخاب کنید، پورت سرویس (پیش‌فرض 80) و حساب اختصاصی را وارد کنید، ذخیره و تولید اسکریپت را بزنید، در WinBox اجرا کنید و اتصال را تست کنید. نیازی به CA یا Fingerprint نیست. در صورت مدیریت جداگانه محدودیت‌ها، فیلد IP مجاز را خالی بگذارید؛ فایروال و محدودیت موجود سرویس تغییر نمی‌کنند. HTTP رمزنگاری ندارد؛ فقط در شبکه مدیریتی ایزوله یا داخل تونل رمزنگاری‌شده استفاده شود، نه اینترنت عمومی. HTTPS همچنان قابل انتخاب است و ارتباط روترهای قبلی خودکار تغییر نمی‌کند.

### HTTPS REST / اتصال رمزنگاری‌شده

در پنل Admin > MikroTik connection، مشخصات اتصال و پورت فعلی HTTPS را وارد کنید، Generate Script را بزنید و کل اسکریپت را در WinBox Terminal اجرا کنید. مقدار `EMS TLS fingerprint` را از ترمینال معتبر در فیلد Fingerprint پنل قرار دهید و ذخیره کنید. اگر گواهی تغییر کند اتصال تا تأیید اثر انگشت جدید متوقف می‌شود. روش جایگزین: وارد کردن CA عمومی PEM در همان پنل. گواهی و محدودیت IP موجود سرویس حفظ می‌شود؛ پورت انتخابی اعمال می‌شود. حساب API به IP پنل محدود می‌شود ولی فایروال نیز ضروری است.

Enter the existing HTTPS port and dedicated account in the web form, generate one script, run it in trusted WinBox Terminal, then copy its SHA-256 fingerprint into the panel and save. Pinning verifies the certificate before sending credentials. Existing service certificates and source restrictions are preserved. For manual deployments only, the following commands remain available:

### روش دستی اختیاری / Optional manual setup

یک کاربر اختصاصی برای API با منبع دسترسی محدود بسازید؛ به جای مقادیر نمونه، IP واقعی فرستنده درخواست و رمز قوی را بگذارید:

```routeros
/user/group/add name=ems-route-group policy=read,write,api,rest-api
/user/add name=ems-route-api group=ems-route-group password="CHANGE_TO_LONG_PASSWORD" address=SOURCE_IP/32
/ip/service/set www-ssl disabled=no certificate=EXISTING_TLS_CERT
```

سرویس `www-ssl` از API کلاسیک `api-ssl:8729` **متفاوت** است؛ REST از `https://ROUTER_IP:443/rest` استفاده می‌کند. `www-ssl` نباید روی WAN برای عموم باز باشد. محدودیت IP در `user` به‌تنهایی جای Firewall مناسب را نمی‌گیرد. آدرس `SOURCE_IP` در Docker Bridge ممکن است IP میزبان Docker باشد و روی RouterOS Container معمولاً IP VETH است.

برای اعتبارسنجی TLS، نام/IP آدرس روتر باید با گواهی سازگار باشد و CA آن داخل کانتینر مورداعتماد باشد. اگر CA اختصاصی دارید، PEM عمومی را در فیلد CA همان روتر در پنل وارد کنید؛ یا از اثر انگشت تأییدشده استفاده کنید. گزینه خاموش‌کردن اعتبارسنجی صرفاً برای **لابراتوار محدود** است.

## ۴) انجام همان تنظیمات با یک فرمان از ترمینال

دستورات زیر را از میزبان Docker اجرا کنید. `--password-prompt` رمز API را با ورودی مخفی می‌گیرد و در History نمی‌نویسد.

```bash
# تنظیم آدرس روتر و مشخصات API
docker exec -it mikrotik-route-manager python /app/app.py configure --host 192.168.88.1 --user ems-route-api --password-prompt

# تست اتصال REST به روتر
docker exec mikrotik-route-manager python /app/app.py check

# مشاهده تنظیمات، بدون افشای رمز
docker exec mikrotik-route-manager python /app/app.py show

# یک گزینه VPN جدید
docker exec mikrotik-route-manager python /app/app.py add-option --group VPN --name VPN1 --list VPN1

# تبدیل VPN1 به پیش‌فرض برای کاربران جدید
docker exec mikrotik-route-manager python /app/app.py set-default --list VPN1

# اجازه انتخاب VPN1 برای EMS1
docker exec mikrotik-route-manager python /app/app.py permit --user ppp:EMS1 --can-change yes --lists VPN1

# اعمال چند Address List برای یک کاربر آنلاین (باید گزینه‌ها قبلاً تعریف شده باشند)
docker exec mikrotik-route-manager python /app/app.py select --user ppp:EMS1 --lists VPN1,IRAN1

# اعمال فوری تنظیمات کاربران آنلاین
docker exec mikrotik-route-manager python /app/app.py sync
```

تغییر رمز مدیر در صورت گم‌شدن رمز اولیه (از کنسول کانتینر):

```bash
docker exec -it mikrotik-route-manager python /app/app.py reset-admin --user admin --password-prompt
```

روی RouterOS که Docker CLI ندارد، پس از ورود به شِل کانتینر از `/container/shell`، همان دستورات را **بدون** `docker exec` بنویسید: `python /app/app.py show` و غیره.

## ۵) مکانیزم تغییر Address List

مثلاً کاربر `ppp:EMS1` با IP `10.8.0.10` وارد شده و یک پروفایل شامل `VPN1` و `IRAN2` را انتخاب می‌کند:

1. کانتینر `GET /rest/ppp/active` یا `GET /rest/ip/hotspot/active` را فراخوانی می‌کند تا کاربر و IP او را از روتر تشخیص دهد.
2. عضویت‌های موجود را از `GET /rest/ip/firewall/address-list` می‌خواند.
3. رکوردهای **ساخته‌شده توسط همین برنامه** در گزینه‌هایی که لغو شده‌اند را با `DELETE /rest/ip/firewall/address-list/*ID` حذف می‌کند.
4. برای گزینه‌هایی که هنوز IP را ندارند `PUT /rest/ip/firewall/address-list` با بدنه‌هایی شبیه زیر می‌فرستد:

```json
{"list":"VPN1","address":"10.8.0.10","comment":"EMSebi:ppp:EMS1"}
```

و برای فهرست دوم یک رکورد دیگر با `list=IRAN2` می‌سازد. هر پروفایل می‌تواند چند عضویت داشته باشد؛ یک پروفایل فعال برای هر نشست.

- تغییر با کلیک پنل سریع اعمال می‌شود. بازبینی دوره‌ای هر ۳۰ ثانیه اتصال جدید، IP تغییرکرده و انتخاب ذخیره‌شده را همگام می‌کند.
- حذف محدود به رکوردهای با مالکیت `EMSebi:<principal>` (همچنین نسخه قدیمی `RouteMgr:<principal>`) و غیر Dynamic است. رکوردهای دستی یا Dynamic ساخته‌شده توسط PPP Profile/HotSpot را حذف نمی‌کند.
- **اگر PPP Profile از قبل همان کاربر را به Address List دیگری می‌افزاید**، آن ورودی Dynamic همچنان باقی می‌ماند. برای مدیریت کامل انتخاب‌ها، عضویت‌های خودکار پروفایل را با سیاست فعلی خودتان هماهنگ کنید؛ وگرنه چند لیست ممکن است هم‌زمان Match شوند. پنل به Mangle دخالت نمی‌کند.
- `EMS-DEFAULT` پیش‌فرضِ نصب جدید، فقط یک Address List است: اگر در روتر برای آن Policy ننوشته باشید، به‌تنهایی مسیر اینترنت را تغییر نمی‌دهد.
- پنل کاربران را تنها وقتی شناسایی می‌کند که IP مبدأ مرورگر واقعاً IP PPP/HotSpot آنلاین باشد. IP را از فرم ارسالی کاربر نمی‌پذیرد؛ پشت SNAT مشترک قابل‌اعتماد نیست.

## ۶) ساخت Image برای میکروتیک و انتقال از Docker/Portainer

**مهم:** خروجی ZIP از فایل‌های کانتینر یا `docker export` برای این کار کافی نیست؛ RouterOS از Archive ایمیج سازگار مثل خروجی **`docker save` با پسوند `.tar`** استفاده می‌کند. ZIP این مخزن **فایل سورس** است، نه ایمیج آماده RouterOS.

در همان پوشه پروژه روی میزبان Docker، متناسب با معماری روتر:

```bash
# نمونه ARM64
docker buildx build --platform linux/arm64 --tag mikrotik-route-manager:0.2-arm64 --load .
docker save --output mikrotik-route-manager-0.2-arm64.tar mikrotik-route-manager:0.2-arm64
```

برای CHR/x86_64 از `linux/amd64` استفاده کنید. روی ARM قدیمی، پشتیبانی معماری ایمیج پایه را جدا بررسی کنید. یک فایل ARM64 روی دستگاه AMD64 اجرا نمی‌شود.

فایل `.tar` را با WinBox Files یا ابزار انتقال فایل به storage روتر بفرستید. نمونه **شماتیک** برای روتر با دیسک `disk1`، شبکه جداگانه VETH و subnet بدون تداخل:

```routeros
/interface/veth/add name=veth-route address=172.31.255.2/30 gateway=172.31.255.1
/interface/bridge/add name=bridge-route
/ip/address/add address=172.31.255.1/30 interface=bridge-route
/interface/bridge/port/add bridge=bridge-route interface=veth-route
/container/mounts/add list=ROUTE_DATA src=disk1/route/data dst=/data
/container/envs/add list=ROUTE_ENV key=MIKROTIK_HOST value=172.31.255.1
/container/add file=disk1/mikrotik-route-manager-0.2-arm64.tar interface=veth-route root-dir=disk1/route/root mountlists=ROUTE_DATA envlist=ROUTE_ENV name=route-manager logging=yes start-on-boot=yes
/container/start [find name=route-manager]
```

این فقط الگوی شبکه است؛ package `container`، فعال‌سازی container mode و storage باید از قبل فراهم باشند. دسترسی `read/write` مسیر mount برای UID `10001` برنامه لازم است. آدرس‌های واقعی و Gateway و فایروال را با توپولوژی خودت تطبیق بده؛ دسترسی کاربران به `172.31.255.2:8080` و دسترسی VETH به `172.31.255.1:443` باید برقرار باشد. **از NATی که IP مبدأ کاربر را هنگام مراجعه به پنل تغییر می‌دهد استفاده نکن.**

در استقرار روی میکروتیک هم رمز مدیر از طریق صفحه راه‌اندازی اولیه وب ثبت می‌شود. رمز API روتر را بعد از راه‌اندازی از وب یا داخل Shell کانتینر وارد کن.

