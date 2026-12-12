# EMS Route Manager - RouterOS 7
# Replace the URL with your own trusted HTTPS File Exports URL.
# Unique script/file/scheduler names are required for each feed.
# Paste once in the RouterOS terminal, then run manually to verify.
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
# Run manually first and inspect the log and Address List:
 /system script run EMS-DST-VPN
# Add this scheduler only after the manual test succeeds:
# /system scheduler add name=EMS-DST-VPN interval=1d start-time=03:15:00 on-event="/system script run EMS-DST-VPN" policy=ftp,read,write,test
