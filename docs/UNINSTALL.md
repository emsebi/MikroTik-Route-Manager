# Complete uninstall and clean installation / حذف کامل و نصب تمیز

**Warning / هشدار:** A complete uninstall permanently deletes the panel's database, administrators, router credentials, user permissions, profiles, destination definitions and generated RSC files. Back up the private data volume first if you need any of them. Existing entries and API users on MikroTik are not removed. Docker, Portainer and other projects must remain untouched.

حذف کامل، دیتابیس، رمزها، روترها، کاربران، پروفایل‌ها، لیست مقصدها و فایل‌های خروجی را پاک می‌کند. در صورت نیاز ابتدا از Volume خصوصی بکاپ بگیرید. این فرایند تنظیمات و رکوردهای قبلی خود MikroTik را حذف نمی‌کند و نباید Docker یا سایر کانتینرها را حذف کند.

## 1. Verify the installation / بررسی محل نصب

The commands below assume the default installer directory and Compose project. Check the actual values before deleting anything. / دستورات زیر برای نصب پیش‌فرض هستند؛ ابتدا مقادیر واقعی را بررسی کنید.

```bash
docker inspect --format 'Directory={{index .Config.Labels "com.docker.compose.project.working_dir"}} Project={{index .Config.Labels "com.docker.compose.project"}} Service={{index .Config.Labels "com.docker.compose.service"}}' mikrotik-route-manager
docker inspect --format '{{range .Mounts}}{{println .Type .Name .Destination}}{{end}}' mikrotik-route-manager
```

Expected defaults: `/opt/ems-route-manager`, `ems-route-manager`, service `route-manager`, named volume `ems-route-manager_route_manager_data` mounted at `/data`. If the values differ, use the actual Route Manager checkout and project after confirming ownership. Do not run the default deletion commands against a different installation or shared volume.

مقادیر پیش‌فرض بالا هستند. اگر مسیر، نام پروژه یا Volume متفاوت بود، ابتدا مالکیت آن را بررسی کنید و فقط همان نصب مستقل را حذف کنید.

## 2. Delete the default installation / حذف نصب پیش‌فرض

Run as root or as an authorized Docker user. / با دسترسی root یا کاربر مجاز Docker اجرا کنید.

```bash
cd /opt/ems-route-manager && \
  docker compose -p ems-route-manager down --volumes
```

Only after the previous command succeeds, remove the application image and checkout:

فقط بعد از موفقیت دستور قبلی، ایمیج و پوشه نصب را پاک کنید:

```bash
docker image rm mikrotik-route-manager:0.2
cd /root
rm -rf -- /opt/ems-route-manager
rm -f -- /root/ems-install.sh
```

If image removal reports that the image is in use, do not force removal; inspect the consuming container first. If you have local modifications or backup files in the checkout, copy them elsewhere before deleting it. An installer downloaded to another directory can be removed separately.

اگر ایمیج در حال استفاده است، حذف اجباری انجام ندهید. فایل‌های شخصی یا بکاپ داخل پوشه نصب را قبل از حذف منتقل کنید.

## 3. Verify cleanup / بررسی حذف

```bash
docker ps -a --filter 'name=^/mikrotik-route-manager$'
docker volume ls --filter 'name=route-manager'
docker image ls --filter 'reference=mikrotik-route-manager:*'
```

The target container and its own data volume should be absent. Other Route Manager images or similarly named volumes may belong to a separate lab or backup; do not delete them indiscriminately. Never use `docker system prune --volumes` for this procedure.

کانتینر و Volume مربوط به همین نصب باید حذف شده باشند. از حذف گروهی Volumeها یا اجرای `docker system prune --volumes` خودداری کنید.

## 4. Clean install / نصب تمیز

```bash
curl -fL https://raw.githubusercontent.com/emsebi/MikroTik-Route-Manager/main/install.sh -o ems-install.sh && sudo bash ems-install.sh
```

Choose `1. Install`, enter the web port (default `8088`), and open the displayed login URL after the installer reports a successful health check. Create a new administrator password. Configure router connections and Destination Lists entirely in the web interface.

گزینه `1. Install` و پورت وب (پیش‌فرض `8088`) را انتخاب کنید. پس از تأیید سلامت پنل، آدرس نمایش‌داده‌شده را باز کنید و رمز مدیر جدید بسازید. تعریف روتر و Destination List از داخل پنل انجام می‌شود.

To retain existing data, use `2. Update` instead of uninstalling. / برای حفظ اطلاعات، به‌جای حذف کامل از گزینه `2. Update` استفاده کنید.

[Main README](../README.md) · [راهنمای فارسی](../README_FA.md) · [Installation](INSTALL.md)
