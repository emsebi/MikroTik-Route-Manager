# RouterOS 7 automatic destination feed — راهنمای دریافت خودکار

## 1. Prepare the export / ساخت فایل

In **File Exports**, choose a unique file name (e.g. DST-VPN), enable services, enter Address List names, enable publishing and click Generate Now. Copy the file URL. Use a valid HTTPS reverse proxy (the app itself listens on HTTP); restrict network access where possible. On the router, configure DNS, correct time and trusted CA certificates. Inspect the downloaded .rsc before first import.

در File Exports نام فایل و سرویس‌ها را تعیین کنید، انتشار را فعال کنید و Generate Now بزنید. لینک فایل را با HTTPS معتبر (مثلاً از طریق Reverse Proxy) در دسترس روتر قرار دهید. DNS، زمان صحیح و گواهی CA روی روتر ضروری است. قبل از اولین Import محتوای فایل را بررسی کنید.

## 2. Install the script / ثبت اسکریپت

[Copy-ready .rsc example](../examples/routeros-fetch-scheduler.rsc). Replace the example hostname and filename. Use a unique script/scheduler/local filename per feed.

```routeros
/system script add name=EMS-DST-VPN policy=ftp,read,write,test source={
    :local feedUrl "https://panel.example.com/exports/DST-VPN.rsc"
    :local localFile "EMS-DST-VPN.rsc"
    :do {
        :local result [/tool fetch url=$feedUrl check-certificate=yes http-max-redirect-count=0 dst-path=$localFile output=file as-value]
        :if (($result->"status") != "finished") do={ :error "Fetch incomplete" }
        /import file-name=$localFile
        :log info "EMS-DST-VPN: update completed"
    } on-error={
        :log error "EMS-DST-VPN: fetch or import failed; check the URL, certificate and script"
    }
}
```

## 3. First test / تست دستی

```routeros
/system script run EMS-DST-VPN
/log print where message~"EMS-DST-VPN"
/ip firewall address-list print where list="DST-VPN"
```

Only after verifying the output, enable the daily scheduler:

```routeros
/system scheduler add name=EMS-DST-VPN interval=1d start-time=03:15:00 on-event="/system script run EMS-DST-VPN" policy=ftp,read,write,test
```

This time is an example in router local time; choose a time after server generation. The router fetches the latest available snapshot, which may be the last valid snapshot if the source failed. If the HTTP fetch fails or does not finish, import is not attempted. The file is overwritten under the same name; do not enable several schedulers for the same file. Import errors can leave partial changes, so inspect the log and retry after correcting the issue. No automatic rollback is claimed.

در صورت موفق بودن تست دستی، Scheduler را اضافه کنید. ساعت 03:15 نمونه است و زمان محلی روتر محسوب می‌شود؛ بعد از زمان تولید فایل تنظیم کنید. در Fetch ناموفق Import اجرا نمی‌شود. فایل با همان نام جایگزین می‌شود. در خطای Import ممکن است بخشی از تغییرات انجام شده باشد؛ لاگ را بررسی کنید. اگر منبع به‌روزرسانی خطا بدهد، سرور آخرین خروجی معتبر را نگه می‌دارد.

## 4. Stop / توقف

```routeros
/system scheduler disable [find where name="EMS-DST-VPN"]
```

Stop Publishing in the web panel disables the URL and removes its file from the server. RouterOS entries already imported remain intact. Disable the router scheduler separately to avoid repeated 404 errors. Delete the local downloaded file separately if it is no longer needed.

The example uses a trusted HTTPS source and runs executable RouterOS commands. Do not disable certificate validation or import arbitrary URLs. Do not share ownership of a destination list with independent REST/file feeds. Example is based on official RouterOS documentation; actual import has not yet been validated on a physical RouterOS router or CHR in this project.

منابع رسمی: [Fetch](https://help.mikrotik.com/docs/spaces/ROS/pages/8978514/Fetch) · [Scripting](https://help.mikrotik.com/docs/spaces/ROS/pages/47579229/Scripting) · [Scheduler](https://help.mikrotik.com/docs/spaces/ROS/pages/40992881/Scheduler) · [Import](https://help.mikrotik.com/docs/spaces/ROS/pages/328155/Configuration%20Management).
