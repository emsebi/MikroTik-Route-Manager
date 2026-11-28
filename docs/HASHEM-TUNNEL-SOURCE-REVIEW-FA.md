# بررسی سورس Hashem برای EMSebi Tunnel Gateway

**مخزن مرجع:** https://github.com/pdnczone/hashem-panel  
**مستندات بررسی‌شده:** [README.fa.md](https://github.com/pdnczone/hashem-panel/blob/main/README.fa.md)، [ENGINES.md](https://github.com/pdnczone/hashem-panel/blob/main/docs/ENGINES.md)، [XRAY_TUNNEL.fa.md](https://github.com/pdnczone/hashem-panel/blob/main/docs/XRAY_TUNNEL.fa.md)، [LICENSE](https://github.com/pdnczone/hashem-panel/blob/main/LICENSE).

## تصمیم برای محصول

**Docker 1 — EMSebi Address Manager** فقط PPP/HotSpot، مجوزهای کاربران و Address Listهای RouterOS را مدیریت می‌کند.

**Docker 2 — EMSebi Tunnel Gateway** یک کانتینر/Compose مستقل با Image، پورت، Volume و تنظیمات مستقل خواهد بود. این کانتینر باید به‌تنهایی و بدون نصب Address Manager، RouterOS API یا اتصال به میکروتیک کار کند. اتصال روتر به Tunnel Gateway فقط برای هدایت ترافیک بر پایه PBR/VETH/TUN است.

## Hashem واقعاً چه دارد؟

| قابلیت بالادستی | نوع | ارتباط با نیاز ما |
|---|---|---|
| GRE + FRP | تونل/رله بین دو سرور؛ حمل TCP/UDP بسته به Transport | برای ارتباط نقطه به نقطه و گزینه پیشرفته آینده؛ نه جایگزین مستقیم VLESS client |
| Backhaul با / بدون GRE | حمل پورت‌ها بین دو سرور، با Transportهای TCP/WS/WSS/UDP | گزینه بعدی برای ساخت پل پایدار بین دو سرور؛ نیازمند پیکربندی هر دو طرف |
| Xray (VLESS) | سرویس Xray با حالت مستقیم/معکوس؛ فوروارد پورت از ایران به خارج | ایده‌های تست سلامت، rollback و برخورد نکردن پورت‌ها ارزشمندند؛ اما **همان چیزی نیست که یک لینک vless:// یا vmess:// را به gateway خروجی اینترنت تبدیل کند** |
| تست مسیر، health، watchdog، failover | مکانیزم پایش و تعمیر | الگوی معماری؛ تست باید از داخل تونل انجام شود، نه ping عادی Host |
| مدیریت چند نود | کنترل چند سرور | اولویت بعدی، نه بخشی از MVP سبک |

**مجوز:** این پروژه طبق LICENSE دارای **AGPL-3.0** است و مستنداتش بخش‌های Xray/Backhaul و تعدادی امکانات دیگر را Pro معرفی می‌کنند. بنابراین هیچ کد یا قابلیت Pro را بدون مجوز/رعایت شرایط کپی یا بسته‌بندی نمی‌کنیم. می‌توانیم روش‌های عمومی و نیازمندی‌ها را مطالعه کنیم و پیاده‌سازی مستقل مبتنی بر موتور متن‌باز مجاز داشته باشیم.

## موتور مناسب برای نیاز اصلی MikroTik

هدف ما **کلاینت خروجی VLESS/VMess** است، نه فروش لینک و نه پنل عمومی Hashem:

1. کاربر در Tunnel Gateway یک لینک `vless://` یا `vmess://` با نام `USA`/ `England` وارد می‌کند.
2. موتور مستقل Xray-core یا موتور آزاد سازگار، اتصال خروجی را راه می‌اندازد؛ UDP/TCP و شبکه ورودی مطابق قابلیت آن تنظیم می‌شوند.
3. برای هر لینک **تست از داخل همان outbound**، IP خروجی، latency، ترافیک بایت دریافتی/ارسالی و آخرین خطا ثبت می‌شود.
4. ورودی Transparent Gateway از طریق TUN/VETH، اینترفیس اختصاصی یا subnet قابل‌اعتماد به Tunnel ID نگاشت می‌شود.
5. RouterOS با Address List و Mangle/PBR، ترافیک را به Gateway مقصد می‌فرستد. Routing-mark داخلی RouterOS در Linux دیده نمی‌شود؛ برای تفکیک باید اینترفیس، subnet یا پورت/سوکت ورودی معلوم باشد.
6. Tunnel Gateway اگر قطع شد طبق تنظیم مدیر `fail-closed`، `failover` یا `fail-open` را اجرا می‌کند؛ تنظیم پیش‌فرض برای جلوگیری از نشت باید مشخص باشد.
7. حالت مستقل فقط تونل باید اجرا شود حتی اگر Address Manager و RouterOS در دسترس نباشند.

## مرز اجرایی و مراحل تحویل

- **این سند فقط نتیجه بررسی سورس است**؛ هنوز موتور Tunnel Gateway ساخته یا روی روتر تست نشده است.
- اولویت اول: یک کانتینر مجزا برای ثبت VLESS/VMess و خروج از یک Ingress مشخص با Health و Bytes واقعی.
- اولویت دوم: مدیریت چند خروجی و نگاشت ورودی‌ها، Failover و حفاظت DNS/Leak.
- اولویت سوم: GRE/FRP و Backhaul به‌صورت افزونه جدا برای اتصال بین سرورها، فقط پس از سنجش منابع، مجوزها و نیاز عملیاتی.
- RouterOS Container نیاز به CPU/معماری سازگار، VETH مناسب، RAM و Storage کافی دارد؛ «۱۲۸MB فضای داخلی» به‌تنهایی تضمین استقرار نیست. لزومی ندارد Tunnel Gateway روی خود روتر نصب شود؛ یک VM هم‌رنج نیز قابل استفاده است.
- امکانات پیشرفته Hashem که Pro هستند با ادعای قابلیت رایگان یا «کپی فقط تونل‌ها» استفاده نمی‌شوند.

**امضای پروژه:** EMSebi · Ebrahim Mamani  
**مخزن:** https://github.com/emsebi/MikroTik-Route-Manager
