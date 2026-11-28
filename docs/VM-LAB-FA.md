# اجرای آزمایشی MikroTik Route Manager روی VM

این پروژه کاملاً مستقل از EMS_IPAM است. تنها از همان ماشین Docker برای تست استفاده می‌کند.

## آدرس آزمایشی

- میزبان Docker: `10.1.1.5`
- پورت: `8088`
- صفحه ورود مدیر: `http://10.1.1.5:8088/login`
- وضعیت سلامت: `http://10.1.1.5:8088/healthz`
- نام کانتینر: `mikrotik-route-manager`
- پوشه مستقل روی میزبان: `~/mikrotik-route-manager-lab`
- داده‌های پایدار: Volume جداگانه Docker به نام `mikrotik-route-manager_route_manager_data`

> آدرس فوق فقط بعد از موفقیت اجرای کانتینر از شبکه‌ای که به VM دسترسی دارد قابل بازشدن است. پنل تحت HTTP است؛ برای استفاده عملیاتی فقط از VPN/LAN محدود یا یک HTTPS Proxy معتبر استفاده کنید.

## اولین ورود

نام مدیر `admin` است. رمز اولیه به‌صورت تصادفی **فقط هنگام اولین اجرا** در لاگ کانتینر ایجاد می‌شود. برای پیدا کردن سریع آن در ترمینال Docker:

```bash
docker logs mikrotik-route-manager 2>&1 | grep -m1 'FIRST START ADMIN LOGIN'
```

اگر لاگ‌های اولین اجرای کانتینر باقی نمانده، بدون حذف اطلاعات پنل می‌توان رمز مدیر را **به‌صورت امن و تعاملی** تغییر داد:

```bash
docker exec -it mikrotik-route-manager python /app/app.py reset-admin --user admin --password-prompt
```

رمز جدید حداقل ۱۲ کاراکتر است و هنگام تایپ نشان داده نمی‌شود. هیچ رمز ورود یا رمز RouterOS را در Workflow عمومی GitHub چاپ نکنید.

بعد از ورود رمز را از بخش مدیریت تغییر دهید.

## اتصال به MikroTik

پنل بدون اتصال به RouterOS بالا می‌آید. سپس در صفحه مدیر، IP روتر، نام کاربری و رمز REST API را وارد کنید. تا زمانی که REST API تنظیم نشده، انتخاب مسیر واقعی و فهرست کاربران آنلاین فعال نیست.

منطق:
1. VPN/HotSpot کاربر را با IP مبدأ مرورگر شناسایی می‌کند.
2. فقط Address Listهای تعریف‌شده در همین پنل، و فقط رکوردهایی که پنل ایجاد کرده را مدیریت می‌کند.
3. `RM-DEFAULT` انتخاب پیش‌فرض است؛ برای مسیرهای دیگر از پنل گروه‌ها و گزینه‌ها را اضافه کنید.
4. هیچ Mangle، Route، NAT یا PPP Profile خودکاری ساخته نمی‌شود.

## عیب‌یابی سریع میزبان

```bash
docker ps --filter name=mikrotik-route-manager
docker logs --tail 60 mikrotik-route-manager
curl -fsS http://10.1.1.5:8088/healthz
```

برای تنظیم از ترمینال و انتقال ایمیج به RouterOS 7، [راهنمای اصلی فارسی](../README_FA.md) را ببینید.

## مرزبندی و به‌روزرسانی

سورس و مستندات فقط در مخزن `emsebi/MikroTik-Route-Manager` نگهداری می‌شوند. هنگام تست از Runner موجود روی میزبان مشترک استفاده شده، اما هیچ فایل، تنظیم یا Volume مربوط به EMS_IPAM نباید دست‌کاری شود.
