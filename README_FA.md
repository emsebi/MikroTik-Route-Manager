<p align="center"><img src="assets/ems-logo.svg" alt="EMSebi" width="115"></p>

# EMS · MikroTik Route Manager

[English](README.md) | **فارسی**

پنل مستقل مدیریت مسیر کاربران VPN/PPP و HotSpot در RouterOS 7، مدیریت چند روتر، همگام‌سازی Address List مقصدها بر اساس ASN/CIDR و تولید فایل خودکار برای روترهای بدون دسترسی REST.

## امکانات اصلی

| قابلیت | Full Route Manager | Destination Lists Only | File Exports |
|---|---|---|---|
| دسترسی REST | لازم | لازم | لازم نیست |
| کاربران آنلاین، پروفایل و دسترسی | دارد | ندارد | ندارد |
| اعمال مستقیم لیست مقصد | دارد | دارد | ندارد |
| فایل rsc | تب مستقل | تب مستقل | دارد |
| رنج کاربران | برای چند روتر Full لازم | لازم نیست | لازم نیست |

### مدیریت مسیر کاربران

کاربر بدون قطع اتصال PPP/VPN یا HotSpot و بدون رمز مجزا، از پنل وب پروفایل مجاز خود را انتخاب می‌کند. پنل بر اساس IP واقعی نشست، عضویت IP در Address Listهای روتر را تغییر می‌دهد.

- هر پروفایل می‌تواند چند Address List مبدأ داشته باشد؛ یک پروفایل فعال برای هر نشست.
- پروفایل پیش‌فرض عمومی و اختصاصی، محدودیت دسترسی کاربران، آخرین انتخاب و تغییر مستقیم مسیر کاربران آنلاین توسط مدیر.
- انتخاب روتر از بالای پنل، پروفایل‌ها و کاربران مستقل برای هر روتر، نام روتر در عنوان پروفایل‌ها.
- ثبت، ویرایش و حذف روتر از پنل بدون پاک کردن تنظیمات MikroTik.

مسیر واقعی بر اساس Routing، Mangle، NAT و Firewall از قبل تنظیم‌شده مدیر شبکه اعمال می‌شود. اتصال‌های اینترنتی موجود ممکن است بعد از تغییر IP خروجی نیاز به برقراری مجدد داشته باشند.

### به‌روزرسانی مستقیم Destination Lists

سرویس موردنظر را انتخاب و نام لیست موجود یا جدید را وارد کنید؛ سپس **Save & Sync Now** را بزنید. سرویس‌ها می‌توانند در یک لیست مشترک یا لیست‌های جداگانه قرار بگیرند.

| سرویس | منبع |
|---|---|
| Telegram | CIDR رسمی |
| WhatsApp / Meta | AS32934 |
| YouTube / Google | AS15169 و AS36040 |
| WeChat / Tencent | AS132203 و AS45090 |
| سرویس دلخواه | یک یا چند ASN قابل تعریف |

آپدیت خودکار ۶، ۱۲، ۲۴ یا ۴۸ ساعت یا Sync Now دستی؛ گزارش وضعیت، زمان تلاش و موفقیت، تعداد Prefixهای اضافه، حذف و بدون تغییر به تفکیک هر لیست. رکوردهای دستی، Dynamic و Disabled و لیست‌های غیرفعال دست‌نخورده باقی می‌مانند. لیست IPv4 است؛ ASN تمام سرویس‌های شبکه مربوطه را ممکن است شامل شود، نه فقط برنامه نام‌برده.

### تولید فایل مستقل (File Exports)

بدون ثبت IP یا رمز روتر، نام فایل و سرویس‌ها و نام Address List را تعیین کنید و انتشار را فعال کنید. فایل .rsc هر ۲۴ ساعت تولید می‌شود و Generate Now برای تولید فوری است. شمار Prefix، حجم، زمان و وضعیت در پنل نمایش داده می‌شود. در خطای منبع، آخرین فایل معتبر حفظ می‌شود.

- **توقف انتشار:** قطع لینک و آپدیت خودکار، حذف فایل از دیسک.
- **فعال‌سازی مجدد:** تولید مجدد با تنظیمات قبلی.
- **حذف:** حذف فایل و تعریف ذخیره‌شده.
- هیچ‌یک از توقف یا حذف فایل، رکوردهای از قبل Import شده در روتر را پاک نمی‌کند.

[نمونه آماده Fetch/Import و Scheduler](examples/routeros-fetch-scheduler.rsc) · [راهنمای کامل فارسی و انگلیسی دریافت خودکار](docs/ROUTEROS-FEED.md)

روی هر روتر فقط URL فایل خودتان را جایگزین کنید. ابتدا دستی تست کنید؛ Scheduler پس از Fetch موفق Import می‌کند. HTTPS معتبر الزامی است؛ فایل اجرایی را از سرور نامطمئن دریافت نکنید. برای یک Address List چند مالک مستقل (REST یا Feed) تعریف نکنید.

## نصب و نگهداری

```bash
curl -fL https://raw.githubusercontent.com/emsebi/MikroTik-Route-Manager/main/install.sh -o ems-install.sh && sudo bash ems-install.sh
```

منوی نصب، آپدیت، تغییر نام کاربری/رمز مدیر، نمایش تنظیمات و تغییر پورت. پورت پیش‌فرض میزبان 8088 است. پس از نصب به `http://SERVER_IP:8088/login` بروید و رمز admin را بسازید؛ رمز پیش‌فرض وجود ندارد. اطلاعات و Volume قبلی حفظ می‌شوند.

در Docker از `docker exec -it mikrotik-route-manager ems-list` و در شل کانتینر RouterOS از `ems-list` برای مدیریت رمز و نمایش تنظیمات استفاده کنید. [راهنمای نصب دستی و Docker/RouterOS](docs/INSTALL.md)

## تنظیم روتر و امنیت

در تنظیمات هر روتر نام، IP/DNS، پورت www-ssl، یوزر و رمز REST و IP مجاز پنل را مشخص کنید. اسکریپت ساخت حساب و گروه API را از همان فرم دریافت و قبل از اجرا بررسی کنید. دسترسی Write روتر صرفاً محدود به Address List نیست. گواهی معتبر و محدودیت IP ضروری است. برای چند روتر Full، رنج کاربران غیرهمپوشان و IP واقعی مرورگر لازم است؛ Destination Only نیازی به رنج ندارد. حذف روتر فقط مدیریت را متوقف می‌کند. بکاپ JSON پروفایل‌ها و کاربران به تفکیک روتر است و شامل رمزها نیست؛ بکاپ کامل و خصوصی Volume را جدا نگه دارید.

## تصاویر آخرین نسخه پنل

<!-- CURRENT_UI_START -->
## تصاویر آخرین نسخه پنل

تصاویر از اجرای واقعی نرم‌افزار در مرورگر با داده‌های آزمایشی تهیه شده‌اند، نه روتر عملیاتی یا تصویر ساختگی.

![پنل فارسی کاربر](docs/screenshots/current/user-fa.png)
![پنل انگلیسی کاربر](docs/screenshots/current/user-en.png)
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

نسخه مدیریت خروجی فایل روی VM اجرا و توسط کاربر بررسی شده و تست خودکار نرم‌افزار و HTTP موفق بوده است. Import واقعی RouterOS و مسیریابی عملی بین چند روتر هنوز باید روی نسخه RouterOS مقصد اعتبارسنجی شود. برنامه هیچ Rule مربوط به Mangle، NAT، Routing یا Tunnel ایجاد نمی‌کند.

[مرجع پروژه](docs/PROJECT-SOURCE-OF-TRUTH-FA.md) · [معیارهای پذیرش](docs/ACCEPTANCE.md)

---

**ابراهیم مامانی (EMSebi)** · [GitHub](https://github.com/emsebi) · [Telegram](https://t.me/EMSebi) · [★ Star](https://github.com/emsebi/MikroTik-Route-Manager) · [حمایت مالی](https://reymit.ir/EMSebi)

<details><summary>حمایت با ارز دیجیتال</summary>

- BTC: `bc1qy5ktdduz7p23nds67u4tmpa3se4cetxsnurzr0`
- USDT (TRC20): `TTtgCYCdWR8PxdacyWgaRPX6cj4raD2BxH`

</details>
