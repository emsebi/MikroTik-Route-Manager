# EMSebi · MikroTik Route Manager

**Author:** Ebrahim Mamani · **Project:** EMSebi  
**GitHub:** https://github.com/emsebi/MikroTik-Route-Manager  
**نقشه کامل توسعه:** [ROADMAP-FA.md](docs/ROADMAP-FA.md)

**امضای پروژه:** EMS / EMSebi — Ebrahim Mamani. در نصب‌های تازه پیشوند `EMS` برای Address List پیش‌فرض و `ems-route-*` برای نام پیشنهادی API RouterOS استفاده می‌شود. نصب‌های قبلی با `RM-DEFAULT`، شناسه‌های کانتینر و رکوردهای `RouteMgr:` بدون تغییر باقی می‌مانند و با نسخه جدید سازگارند.

**وضعیت نسخه:** پنل سبک مدیریت کاربران و گروه‌ها + قالب فارسی HotSpot. موتور VLESS/VMess، شناسایی DHCP و گزارش مصرف در برنامه توسعه قرار دارند و هنوز اجرا نشده‌اند.



**وظیفه:** فقط افزودن/حذف IP نشست‌های فعال PPP/OpenVPN و HotSpot به/از Address Listهای انتخاب‌شده در RouterOS 7. هیچ Rule مربوط به Routing، Mangle، NAT یا PPP ساخته یا تغییر داده نمی‌شود.

- یک کانتینر، یک فرایند Python، SQLite داخلی؛ بدون Redis، دیتابیس جداگانه، Nginx یا پکیج Python خارجی.
- گروه‌های اولیه: `Default`، `VPN` و `Iran`. گزینه پیش‌فرض در نصب جدید: `EMS-DEFAULT`؛ در اولین اتصال کاربر، IP او در `EMS-DEFAULT` ثبت می‌شود. هیچ Ruleای به این نام ساخته نمی‌شود و می‌توان آن را از پنل/CLI تغییر داد.
- هر **گروه/پروفایل** شامل یک یا چند Address List است. کاربر فقط **یک پروفایل فعال** انتخاب می‌کند؛ تمام Address Listهای قبلی که توسط پنل مدیریت شده‌اند با لیست‌های پروفایل جدید جایگزین می‌شوند. برای هر پروفایل می‌توان آیکن تعریف کرد؛ کنترل دسترسی فقط بر اساس نام کاربری VPN یا HotSpot است.
- پیکربندی از رابط وب یا CLI داخل همان کانتینر. اتصال‌های کاربران بدون تغییر نام VPN برقرار می‌مانند.
- تنظیمات و انتخاب‌ها در `/data/route-manager.sqlite3` نگهداری می‌شود؛ کانتینر روی دستگاه دیگر **تنظیمات قبلی را به‌صورت خودکار با خود نمی‌برد**.

## استفاده روزانه کاربر — صفحه اصلی

کاربر پس از اتصال به VPN/PPP یا HotSpot، **فقط آدرس پایه پنل** را باز می‌کند (مثلاً `http://10.1.1.5:8088/`). **برای کاربر رمز عبور دوم یا فرم ورود نداریم.**

- نام کاربر و IP از نشست فعال RouterOS تشخیص داده می‌شود؛ مرورگر نمی‌تواند کاربر دیگری را انتخاب کند.
- «مسیرهای فعال شما» با رنگ سبز در ابتدای صفحه نمایش داده می‌شود.
- هر گروه یک کارت و آیکن مشخص دارد. کارت فعال با رنگ سبز مشخص است. انتخاب کارت دیگر **پروفایل قبلی را جایگزین** می‌کند؛ امکان فعال‌بودن هم‌زمان چند پروفایل از صفحه کاربر وجود ندارد. داخل یک پروفایل همچنان چند Address List قابل تعریف است.
- هر کاربر فقط پروفایل‌هایی را می‌بیند که مدیر برای نام کاربری او مجاز کرده است (علاوه بر پروفایل فعلی). رمز جداگانه‌ای برای انتخاب پروفایل لازم نیست.
- لینک کوچک «ورود مدیر» در گوشه بالای صفحه است و مسیر اصلی کاربر را اشغال نمی‌کند.
- اگر نشست فعالی برای IP مرورگر پیدا نشود، پیام ساده «ابتدا به VPN یا HotSpot وصل شوید» نمایش داده می‌شود.

**پروفایل پیش‌فرض:** مدیر در پنل، یک گروه را پیش‌فرض می‌کند. این انتخاب به کاربرانی که هنوز انتخاب ذخیره‌شده ندارند اختصاص می‌یابد. نام کاربر و IP اتصال از نشست PPP/HotSpot از طریق REST API خوانده می‌شود و نیازی به RADIUS جداگانه نیست. **تنظیمات بر اساس نام کاربری** (مثل `ppp:EMSebi1`) ذخیره می‌شوند، نه IP: اگر همان یوزر هم‌زمان از دو IP متصل باشد، انتخاب جدید روی هر دو نشست او اعمال می‌شود.

## مدیریت آسان کاربران، آیکن‌ها و تنظیمات روتر

- انتخاب آیکن پروفایل با کلیک روی ایموجی‌های آماده یا Paste ایموجی در کادر.
- نمایش نام Address Listهای موجود RouterOS به‌صورت پیشنهاد هنگام ایجاد یا ویرایش گروه؛ نام جدید نیز قابل ورود است.
- پیشنهاد نام کاربران تعریف‌شده PPP و HotSpot از روتر.
- کنار هر **کاربر آنلاین** دکمه «دسترسی» برای انتقال نام او به فرم گروه‌های مجاز.
- بخش «ساخت اسکریپت یوزر API میکروتیک» برای تولید و کپی دستور `/user group add` و `/user add` با نقش مشاهده یا تغییر. رمز کاربر فقط در مرورگر وارد می‌شود، در دیتابیس پنل ثبت نمی‌شود.
- گزارش درخواست‌های HTTP به‌صورت پیش‌فرض غیرفعال است؛ `EMS_ACCESS_LOG=true` برای عیب‌یابی قابل فعال‌شدن است. Docker log به دو فایل حداکثر ۱ مگابایتی محدود است.

**احتیاط:** مجوز `write` در RouterOS فقط به Address List محدود نیست؛ برای حساب REST همیشه IP مبدأ مجاز مشخص کن.

## تنظیم پروفایل در پنل مدیریت

در «ساخت گروه جدید» نام گروه، آیکن اختیاری و یک یا چند **Address List** وارد کنید. با دکمه **+ افزودن Address List** سطر بعدی باز می‌شود. گروه‌ها رمز جداگانه ندارند.

گروه‌های موجود از بخش «ویرایش یا حذف» قابل تغییرند. حذف و تغییر نام لیست‌های مدیریت‌شده فقط رکوردهای دارای Comment مالکیت `EMSebi:` را هدف می‌گیرد (و رکوردهای قدیمی `RouteMgr:` را هم برای سازگاری تشخیص می‌دهد)، نه لیست‌های دستی یا Dynamic روی روتر.

## دسترسی کاربران: ساخت، ویرایش و حذف

در پنل مدیریت، بخش **دسترسی کاربران** کاملاً جدا از «گروه‌ها» قرار دارد:

1. **نام کاربر:** نام حساب MikroTik، مثلاً `EMSebi1`، بدون `ppp:` و بدون IP
2. **نوع اتصال:** `VPN / PPP` یا `HotSpot`
3. **دسترسی به انتخاب گروه‌ها:** تیک گروه‌های مجاز، مثلاً «VPN» و «Iran»
4. **ذخیره دسترسی کاربر**

در بخش **دسترسی‌های ثبت‌شده**، نام کاربر و گروه‌های مجاز دیده می‌شوند. ردیف کاربر را باز کنید تا گروه‌ها را ویرایش کنید یا دسترسی ثبت‌شده را حذف کنید. اگر برای کاربر هیچ دسترسی ثبت نشده، فقط پروفایل فعلی/پیش‌فرض را می‌بیند و اجازه تغییر مسیر ندارد. کاربر نیازی به ورود مجدد و رمز گروه ندارد.

مجوزها با کلید `ppp:USERNAME` یا `hotspot:USERNAME` در SQLite ذخیره می‌شوند؛ IP اتصال ممکن است تغییر کند یا کاربر هم‌زمان دو IP داشته باشد. **هیچ RADIUS دیگری لازم نیست.** در نسخه جدید، قفل‌های رمز گروه قبلی غیرفعال می‌شوند، ولی رمز مدیر تغییر نمی‌کند.

## راه‌اندازی سریع؛ فقط یک دستور برای تنظیمات

بعد از بالا آمدن کانتینر، **هیچ نیازی به پیدا کردن رمز از لاگ نیست**. فقط یک‌بار دستور زیر را در ترمینال میزبان Docker بزنید:

```bash
docker exec -it mikrotik-route-manager python /app/app.py setup
```

در همان دستور، رمز دلخواه پنل را دو بار وارد می‌کنید، سپس IP میکروتیک، پورت HTTPS REST (پیش‌فرض 443)، نام کاربری و رمز API و تأیید گواهی TLS را تعیین می‌کنید. رمزها هنگام تایپ نمایش داده نمی‌شوند. اگر فعلاً روتر در دسترس نیست، برای اطلاعات RouterOS کلید Enter بزنید و فقط رمز پنل را تنظیم کنید. همین دستور را برای تغییر تنظیمات نیز می‌توان دوباره اجرا کرد.

سپس آدرس `http://IP-DOCKER-SERVER:8088/login` را باز کنید و با نام کاربری `admin` و رمزی که خودتان تعیین کرده‌اید وارد شوید. تغییر Address List تا قبل از تنظیم معتبر اتصال REST API فعال نیست.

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
nano .env                # فقط MIKROTIK_HOST و PANEL_BIND را متناسب با شبکه تغییر دهید
docker compose up -d --build
docker logs mikrotik-route-manager | grep 'FIRST START ADMIN LOGIN'
```

در اولین اجرا، رمز تصادفی مدیر `admin` **یک بار** در لاگ نشان داده می‌شود. آن را از Portainer > Containers > mikrotik-route-manager > Logs نیز می‌توان دید. پس از ورود حتماً رمز مدیر را تغییر دهید. در اجرای بعدی رمز جدید در دیتابیس حفظ می‌شود.

- `PANEL_BIND=127.0.0.1` برای تست لوکال است. برای دسترسی از VPN/LAN، IP مربوط به اینترفیس میزبان Docker را قرار دهید (مثلاً `PANEL_BIND=192.168.10.5`) و دسترسی به پورت `8088` را در Firewall فقط برای کاربران مجاز محدود کنید.
- پنل کاربر: `http://DOCKER_HOST_IP:8088/`
- مدیریت: `http://DOCKER_HOST_IP:8088/login`
- از **Admin > اتصال MikroTik**، آدرس/پورت، نام کاربری و رمز روتر را بدهید. پیش‌فرض پورت REST روی HTTPS برابر `443` است.
- از بخش «پروفایل پیش‌فرض کاربران جدید» یک **گروه** را انتخاب کنید؛ همه Address Listهای آن برای کاربری که هنوز انتخاب ثبت نکرده فعال می‌شوند.

برای دسترسی کاربران بیرون از LAN، فقط از مسیر VPN یا HTTPS با پروکسی مطمئن استفاده کنید. وب پیش‌فرض پنل HTTP است و برای ورود مدیر روی شبکه غیرقابل‌اعتماد مناسب نیست.

## ۳) دستورات سمت RouterOS 7

یک کاربر اختصاصی برای API با منبع دسترسی محدود بسازید؛ به جای مقادیر نمونه، IP واقعی فرستنده درخواست و رمز قوی را بگذارید:

```routeros
/user/group/add name=ems-route-group policy=read,write,api,rest-api
/user/add name=ems-route-api group=ems-route-group password="CHANGE_TO_LONG_PASSWORD" address=SOURCE_IP/32
/ip/service/set www-ssl disabled=no certificate=EXISTING_TLS_CERT
```

سرویس `www-ssl` از API کلاسیک `api-ssl:8729` **متفاوت** است؛ REST از `https://ROUTER_IP:443/rest` استفاده می‌کند. `www-ssl` نباید روی WAN برای عموم باز باشد. محدودیت IP در `user` به‌تنهایی جای Firewall مناسب را نمی‌گیرد. آدرس `SOURCE_IP` در Docker Bridge ممکن است IP میزبان Docker باشد و روی RouterOS Container معمولاً IP VETH است.

برای اعتبارسنجی TLS، نام/IP آدرس روتر باید با گواهی سازگار باشد و CA آن داخل کانتینر مورداعتماد باشد. اگر CA اختصاصی دارید، فایل PEM را در مسیر `/data/router-ca.pem` قرار دهید و `MIKROTIK_CA_BUNDLE=/data/router-ca.pem` را از ابتدا در Compose تنظیم کنید. گزینه خاموش‌کردن اعتبارسنجی صرفاً برای **لابراتوار محدود** است.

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

مثلاً کاربر `ppp:EMS1` با IP `10.8.0.10` وارد شده و `VPN1` و `IRAN2` را انتخاب می‌کند:

1. کانتینر `GET /rest/ppp/active` یا `GET /rest/ip/hotspot/active` را فراخوانی می‌کند تا کاربر و IP او را از روتر تشخیص دهد.
2. عضویت‌های موجود را از `GET /rest/ip/firewall/address-list` می‌خواند.
3. رکوردهای **ساخته‌شده توسط همین برنامه** در گزینه‌هایی که لغو شده‌اند را با `DELETE /rest/ip/firewall/address-list/*ID` حذف می‌کند.
4. برای گزینه‌هایی که هنوز IP را ندارند `PUT /rest/ip/firewall/address-list` با بدنه‌هایی شبیه زیر می‌فرستد:

```json
{"list":"VPN1","address":"10.8.0.10","comment":"EMSebi:ppp:EMS1"}
```

و برای فهرست دوم یک رکورد دیگر با `list=IRAN2` می‌سازد. انتخاب چندگانه **جمع عضویت‌ها**ست، نه یک محدودیت انتخاب یکتا در هر گروه.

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

در استقرار روی میکروتیک هم اولین رمز مدیر در Log کانتینر (با `logging=yes`) نمایش داده می‌شود. رمز API روتر را بعد از راه‌اندازی از وب یا داخل Shell کانتینر وارد کن.

## ۷) داده‌ها، امنیت و وضعیت تست

- داده‌های واقعی فقط در `/data` هستند. از این Volume بکاپ بگیر؛ جابه‌جایی Image به میکروتیک دیگر، تنظیمات دستگاه قبلی را منتقل نمی‌کند. اگر **عمداً** نیاز به انتقال پیکربندی داشتی، باید Volume را جدا منتقل کنی و سپس IP/گواهی/API را برای روتر جدید اصلاح کنی.
- SQLite شامل رمز API روتر است؛ Volume و بکاپ آن را خصوصی نگه دار. رمز مدیر به صورت PBKDF2-HMAC-SHA256 نگهداری می‌شود. Session secret به صورت تصادفی در همان Volume ساخته می‌شود.
- در پنل مدیریت می‌توان گروه را با یک یا چند Address List ایجاد کرد؛ با دکمه «+ افزودن Address List» تعداد لیست‌ها را افزایش داد؛ و نام گروه و فهرست‌ها را ویرایش یا گروه را حذف کرد. هنگام حذف/جایگزینی لیست، پنل فقط رکوردهای دارای شناسه مالکیت خود را پاک می‌کند.
- اتصال REST به RouterOS واقعی روی VM آزمایش شده است. تغییر واقعی گروه‌ها و Address Listها روی روتر کاربر هنوز به‌صورت ایمن و با پروفایل آزمایشی تأیید نشده است. قبل از استفاده عملیاتی با Address List آزمایشی بررسی کنید.

## مراجع رسمی

- REST API: https://manual.mikrotik.com/docs/developer-guides/rest-api/
- Container: https://manual.mikrotik.com/docs/containers/
- Address Lists: https://manual.mikrotik.com/docs/ip-firewall/address-lists/