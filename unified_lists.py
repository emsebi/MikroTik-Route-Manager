"""Unified destination definitions. No network writes during migration or editing."""
import json
import html
import ipaddress
import os
from concurrent.futures import ThreadPoolExecutor
import re
import secrets
import threading
import time
import urllib.parse
from contextlib import contextmanager
import destination_lists as dst
import feed_exports as feeds

LOCK = threading.RLock()
BUSY = set()
TELEGRAM = (62041, 59930, 44907)
CACHE_TTL = 300
ASN_WORKERS = 4

def router_workers():
    try:
        return max(1,min(4,int(os.getenv('EMS_DESTINATION_WORKERS','3'))))
    except ValueError:
        return 3

def esc(x):
    return html.escape(str(x), quote=True)

def ensure(a):
    with a.admin_db() as cx:
        cx.executescript("""
        CREATE TABLE IF NOT EXISTS unified_destinations (
          id TEXT PRIMARY KEY, label TEXT NOT NULL, address TEXT NOT NULL,
          router TEXT NOT NULL, sources TEXT NOT NULL, filename TEXT NOT NULL,
          auto INTEGER NOT NULL DEFAULT 1, paused INTEGER NOT NULL DEFAULT 0,
          attempted INTEGER NOT NULL DEFAULT 0, last_success INTEGER NOT NULL DEFAULT 0,
          status TEXT NOT NULL DEFAULT 'Pending', result TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE IF NOT EXISTS unified_asn_cache (
          asn INTEGER PRIMARY KEY, prefixes TEXT NOT NULL, fetched INTEGER NOT NULL,
          provider TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS unified_legacy_feeds (name TEXT PRIMARY KEY);
        """)

def migrated(a):
    with a.admin_db() as cx:
        return bool(cx.execute("SELECT 1 FROM settings WHERE key='unified_destinations_v1'").fetchone())

def rows(a):
    ensure(a)
    with a.admin_db() as cx:
        return [dict(r) for r in cx.execute("SELECT * FROM unified_destinations ORDER BY label COLLATE NOCASE,id")]

def get(a, lid):
    row=next((r for r in rows(a) if r['id']==lid),None)
    if row is None:
        raise ValueError('Unknown destination list')
    return row

def managed_legacy(a,name):
    ensure(a)
    with a.admin_db() as cx:
        return bool(cx.execute('SELECT 1 FROM unified_legacy_feeds WHERE name=?',(name,)).fetchone())

def publication(a,name):
    # Return None for a legacy file, False for a migrated/disabled file, True for active unified publication.
    row=next((r for r in rows(a) if r['filename']==name),None)
    if row is not None:
        return not bool(row['paused'])
    return False if managed_legacy(a,name) else None

def catalog(a):
    values=dict(dst.CATALOG,**dst.ASN_LIBRARY)
    values['telegram']=('Telegram',TELEGRAM,'DST-TELEGRAM')
    for r in a.routers():
        with a.router_scope(r['id']):
            for k,v in a.destination_catalog().items():
                if k not in values:
                    values[k]=v
    return values

def legacy_sources(config,definitions):
    result=[]
    for key in config:
        label,nums,_=definitions[key]
        nums=nums or (TELEGRAM if key=='telegram' else ())
        if not nums:
            raise ValueError('Legacy list has no ASN: '+key)
        result.append([label,list(nums)])
    return result

def migrate(a):
    """Retain old definitions/files for rollback. Never contact RouterOS here."""
    with LOCK:
        ensure(a)
        if migrated(a):
            return
        direct=[]
        for r in a.routers():
            with a.router_scope(r['id']):
                cfg=a.destination_config()
                defs=a.destination_catalog()
                grouped={}
                for key,address in cfg.items():
                    grouped.setdefault(address,[]).append(key)
                for address,keys in grouped.items():
                    direct.append((secrets.token_hex(16),address,address,r['id'],
                                   json.dumps(legacy_sources(keys,defs)),'',
                                   int(a.setting('destination_auto','0')=='1'),0,
                                   'Migrated; previous router entries retained'))
        old_files=[]
        for r in a.feed_rows():
            cfg=json.loads(r['config'])
            addresses={v[2] for v in cfg.values()}
            # A historical multi-address export must keep its URL and all its lists.
            if len(addresses)!=1:
                continue
            address=next(iter(addresses))
            src=legacy_sources(cfg,cfg)
            old_files.append((secrets.token_hex(16),r['name'],address,'',
                              json.dumps(src),r['name'],1,0 if r['enabled'] else 1,
                              r['status'],r['last_success'],r['attempt'],r['name']))
        with a.admin_db() as cx:
            cx.executemany("INSERT INTO unified_destinations(id,label,address,router,sources,filename,auto,paused,status) VALUES(?,?,?,?,?,?,?,?,?)",direct)
            for record in old_files:
                cx.execute("INSERT INTO unified_destinations(id,label,address,router,sources,filename,auto,paused,status,last_success,attempted) VALUES(?,?,?,?,?,?,?,?,?,?,?)",record[:-1])
                cx.execute('INSERT INTO unified_legacy_feeds(name) VALUES(?)',(record[-1],))
            cx.execute("INSERT INTO settings(key,value) VALUES('unified_destinations_v1','1')")

def validate_sources(labels,values):
    if len(labels)!=len(values) or not 1<=len(values)<=32:
        raise ValueError('Add at least one ASN row (maximum 32)')
    result=[]
    for label,value in zip(labels,values):
        if not label.strip() and not value.strip():
            continue
        nums=dst.parse_asns(value)
        label=label.strip() or ', '.join('AS'+str(n) for n in nums)
        if len(label)>70:
            raise ValueError('ASN label is too long')
        result.append([label,list(nums)])
    if not result or len({n for _,nums in result for n in nums})>64:
        raise ValueError('Enter 1–64 different ASN numbers')
    return result

def reserve(a,router,address):
    with a.router_scope(router), a.ROUTER_LOCK:
        if address in {x['list_name'] for x in a.all_options()}:
            raise ValueError('Destination list must be distinct from source profiles')
        reserved=set(json.loads(a.setting('destination_reserved','[]')))
        reserved.add(address)
        a.save_settings(destination_reserved=json.dumps(sorted(reserved)))

def save(a,lid,label,address,router,sources,filename,auto):
    label=label.strip()
    address=address.strip()
    if not label or len(label)>70 or not dst.LIST_RE.fullmatch(address):
        raise ValueError('Enter a list name and a valid MikroTik Address List')
    if router and router not in {r['id'] for r in a.routers()}:
        raise ValueError('Select a registered router or None')
    if filename:
        filename=feeds.name(filename.strip())
    # Validate canonical stored rows too (not just HTML input).
    sources=validate_sources([x[0] for x in sources],[','.join(map(str,x[1])) for x in sources])
    with LOCK:
        if lid in BUSY:
            raise ValueError('This list is updating; try again after it completes')
        current=get(a,lid) if lid else None
        if not lid:
            lid=secrets.token_hex(16)
        for row in rows(a):
            if row['id']==lid:
                continue
            if router and row['router']==router and row['address']==address:
                raise ValueError('This router already has a definition for this Address List')
            if filename and row['filename']==filename:
                raise ValueError('File name already in use')
        if filename and any(r['name']==filename for r in a.feed_rows()) and not managed_legacy(a,filename):
            raise ValueError('File name belongs to an existing legacy export')
        if router:
            reserve(a,router,address)
        with a.admin_db() as cx:
            cx.execute("""INSERT INTO unified_destinations(id,label,address,router,sources,filename,auto,status)
                       VALUES(?,?,?,?,?,?,?,'Pending') ON CONFLICT(id) DO UPDATE SET
                       label=excluded.label,address=excluded.address,router=excluded.router,
                       sources=excluded.sources,filename=excluded.filename,auto=excluded.auto,
                       status='Pending',attempted=0""",(lid,label,address,router,json.dumps(sources),filename,int(auto)))
        if current and any((current['address']!=address,current['router']!=router,
                            json.loads(current['sources'])!=sources,current['filename']!=filename)):
            # Counts describe a particular configuration, never a reassigned target.
            with a.admin_db() as cx:
                cx.execute("UPDATE unified_destinations SET result='{}',last_success=0 WHERE id=?",(lid,))
        if current and current['filename'] and current['filename']!=filename:
            a.feed_path(current['filename']).unlink(missing_ok=True)
        # Publishing a new/missing file needs an initial generation even with periodic updates off.
        if filename and not a.feed_path(filename).is_file() and not (current and current['paused']):
            with a.admin_db() as cx:
                cx.execute("UPDATE unified_destinations SET status='Queued' WHERE id=?",(lid,))
        return lid

def change(a,lid,action):
    with LOCK:
        if lid in BUSY:
            raise ValueError('This list is updating; try again after it completes')
        row=get(a,lid)
        if action=='delete':
            with a.admin_db() as cx:
                cx.execute('DELETE FROM unified_destinations WHERE id=?',(lid,))
        elif action in ('pause','resume'):
            with a.admin_db() as cx:
                cx.execute('UPDATE unified_destinations SET paused=?,status=?,attempted=0 WHERE id=?',
                           (int(action=='pause'),'Paused' if action=='pause' else ('Queued' if row['filename'] else 'Pending'),lid))
        else:
            raise ValueError('Unknown action')
        if action in ('pause','delete') and row['filename']:
            a.feed_path(row['filename']).unlink(missing_ok=True)
        # Router entries are deliberately retained when stopped/deleted.

def cached(a,asn):
    with a.admin_db() as cx:
        row=cx.execute('SELECT * FROM unified_asn_cache WHERE asn=?',(asn,)).fetchone()
        return dict(row) if row else None

def checked(values):
    nets=[ipaddress.ip_network(x,strict=True) for x in values]
    if any(n.version==4 and (not n.is_global or n.prefixlen<8) for n in nets):
        raise ValueError('Unexpected public IPv4 prefixes')
    result={str(n) for n in nets if n.version==4}
    if not result or len(result)>feeds.MAX_PREFIXES:
        raise ValueError('Empty or oversized IPv4 prefix response')
    return result

def fetch_asn(asn,fetch=None):
    """Retry RIPEstat and its alternate API host; TLS verification stays enabled."""
    fetch=fetch or dst.fetch_bytes
    errors=[]
    for host in ('stat.ripe.net','stat.ripe.net','data.stat.ripe.net'):
        try:
            payload=json.loads(fetch('https://'+host+'/data/announced-prefixes/data.json?resource=AS'+str(asn)))
            if payload.get('status')!='ok':
                raise ValueError('RIPEstat unavailable')
            return checked([r['prefix'] for r in payload['data']['prefixes']]),host
        except Exception as exc:
            errors.append(host+': '+str(exc)[:180])
    raise RuntimeError('AS'+str(asn)+' · '+'; '.join(errors))

def collect(a,asns,progress=None):
    """Fetch independent ASNs concurrently; update SQLite on the caller thread."""
    wanted=set()
    errors=[]
    missing=[]
    detail=[]
    by_asn={}
    ordered=sorted(asns)
    old_by_asn={asn:cached(a,asn) for asn in ordered}
    if progress:
        progress('Fetching ASNs',0,len(ordered))
    with ThreadPoolExecutor(max_workers=ASN_WORKERS) as pool:
        pending={asn:pool.submit(fetch_asn,asn) for asn,old in old_by_asn.items()
                 if not old or time.time()-old['fetched']>=CACHE_TTL}
        for index,asn in enumerate(ordered,1):
            old=old_by_asn[asn]
            try:
                if asn not in pending:
                    ips=checked(json.loads(old['prefixes']))
                    provider=old['provider']
                else:
                    ips,provider=pending[asn].result()
                    with a.admin_db() as cx:
                        cx.execute("""INSERT INTO unified_asn_cache(asn,prefixes,fetched,provider)
                                   VALUES(?,?,?,?) ON CONFLICT(asn) DO UPDATE SET
                                   prefixes=excluded.prefixes,fetched=excluded.fetched,provider=excluded.provider""",
                                   (asn,json.dumps(sorted(ips)),int(time.time()),provider))
                detail.append({'asn':asn,'count':len(ips),'status':'OK','source':provider})
            except Exception as exc:
                errors.append(str(exc)[:400])
                if not old:
                    missing.append(asn)
                    detail.append({'asn':asn,'count':0,'status':'Failed'})
                    if progress:
                        progress('Fetching ASNs',index,len(ordered))
                    continue
                ips=checked(json.loads(old['prefixes']))
                detail.append({'asn':asn,'count':len(ips),'status':'Cached','source':old['provider']})
            wanted.update(ips)
            by_asn[asn]=ips
            if progress:
                progress('Fetching ASNs',index,len(ordered))
    return wanted,errors,missing,detail,by_asn

def queue(a,lid):
    with LOCK:
        row=get(a,lid)
        if lid in BUSY or row['status']=='Queued':
            return
        if row['paused']:
            raise ValueError('Resume this list first')
        if not row['router'] and not row['filename']:
            raise ValueError('Choose a router or enable file publication')
        with a.admin_db() as cx:
            cx.execute("UPDATE unified_destinations SET status='Queued' WHERE id=?",(lid,))

@contextmanager
def job(a,lid):
    with LOCK:
        row=get(a,lid)
        if lid in BUSY:
            raise ValueError('This list is already updating')
        BUSY.add(lid)
    try:
        yield row
    finally:
        with LOCK:
            BUSY.discard(lid)

def recover(a):
    with a.admin_db() as cx:
        cx.execute("UPDATE unified_destinations SET status='Queued' WHERE status='Updating' AND paused=0")

def previous_report(row):
    """Keep independently verified snapshots when a later attempt fails."""
    prior=json.loads(row['result'])
    report=dict(prior.get('last_verified',{}))
    if 'router' not in report and prior.get('router'):
        report['router']={'at':row['attempted'],'stats':prior['router']}
    if 'generated' not in report and 'prefixes' in prior:
        report['generated']={'at':row['attempted'],'count':prior['prefixes']}
    if 'file' not in report and prior.get('file')=='Published':
        report['file']={'at':row['attempted'],'count':prior.get('prefixes')}
    return report

def update(a,lid):
    with job(a,lid) as row:
        if row['paused']:
            raise ValueError('Resume this list first')
        if not row['router'] and not row['filename']:
            raise ValueError('Choose a router or enable file publication')
        with a.admin_db() as cx:
            cx.execute("UPDATE unified_destinations SET attempted=?,status='Updating' WHERE id=?",(int(time.time()),lid))
        report=previous_report(row)
        result={'last_verified':report}
        started=time.monotonic()
        last_progress=[None,-1.0]
        def progress(stage,done,total):
            now=time.monotonic()
            if stage==last_progress[0] and done!=total and now-last_progress[1]<1:
                return
            last_progress[:]=[stage,now]
            snapshot=dict(result,progress={'stage':stage,'done':done,'total':total,
                                            'elapsed':round(now-started,1)})
            with a.admin_db() as cx:
                cx.execute("UPDATE unified_destinations SET result=? WHERE id=?",
                           (json.dumps(snapshot),lid))
        messages=[]
        all_ok=False
        try:
            sources=json.loads(row['sources'])
            nums={n for _,values in sources for n in values}
            ips,errors,missing,detail,by_asn=collect(a,nums,progress)
            fetch_elapsed=round(time.monotonic()-started,1)
            provenance={}
            for label,values in sources:
                for asn in values:
                    for ip in by_asn.get(asn,()):
                        provenance.setdefault((row['address'],ip),set()).add((asn,label))
            comments={key:dst.annotated_comment(dst.MARKER,values) for key,values in provenance.items()}
            service_counts=[{'label':label,'asns':values,
                             'count':len(set().union(*(by_asn.get(n,set()) for n in values))),
                             'complete':all(n in by_asn for n in values)}
                            for label,values in sources]
            result.update(prefixes=len(ips),sources=detail,fetch_seconds=fetch_elapsed,
                          services=service_counts,complete=not bool(errors or missing))
            if ips:
                report['generated']={'at':int(time.time()),'count':len(ips),'complete':not bool(errors or missing),
                                     'sources':detail,'services':service_counts}
            progress('Prefixes collected',len(ips),len(ips))
            messages.extend(errors)
            if missing:
                messages.append('No verified snapshot for '+', '.join('AS'+str(n) for n in missing)+'; previous entries retained')
            if not ips:
                raise RuntimeError('No validated prefixes available; previous list/file retained')
            # When a source is stale, do not delete any old router entries or
            # replace an existing file with potentially incomplete data.
            if row['filename']:
                file_started=time.monotonic()
                progress('Publishing file',0,0)
                try:
                    if errors or missing:
                        raise ValueError('Upstream incomplete; last published file retained')
                    feeds.publish(a.BASE/'exports',row['filename'],feeds.render(row['filename'],{row['address']:ips},provenance))
                    result['file']='Published'
                    report['file']={'at':int(time.time()),'count':len(ips)}
                    progress('File published',len(ips),len(ips))
                except Exception as exc:
                    messages.append('File: '+str(exc)[:350])
                finally:
                    result['file_seconds']=round(time.monotonic()-file_started,1)
            if row['router']:
                router_started=time.monotonic()
                try:
                    if row['router'] not in {r['id'] for r in a.routers()}:
                        raise ValueError('Router was archived')
                    with a.router_scope(row['router']), a.ROUTER_LOCK:
                        if row['address'] in {o['list_name'] for o in a.all_options()}:
                            raise ValueError('Destination/source profile collision')
                        stats=dst.sync({'snapshot':row['address']},a.router_request,
                                       lambda key:ips,{'snapshot':None},allow_remove=not errors,comments=comments,
                                       workers=router_workers(),progress=progress,detailed=True)
                    result['router']=stats
                    report['router']={'at':int(time.time()),'stats':stats,'complete':not bool(errors or missing)}
                    progress('Router verified',stats['verified_prefixes'],len(ips))
                except Exception as exc:
                    messages.append('Router: '+str(exc)[:350])
                finally:
                    result['router_seconds']=round(time.monotonic()-router_started,1)
            all_ok=not messages
        except Exception as exc:
            messages.append(str(exc)[:400])
        result['elapsed_seconds']=round(time.monotonic()-started,1)
        status='Success' if all_ok else 'Partial / failed: '+' | '.join(messages)
        with a.admin_db() as cx:
            cx.execute("""UPDATE unified_destinations SET status=?,result=?,
                       last_success=CASE WHEN ? THEN ? ELSE last_success END WHERE id=?""",
                       (status[:2500],json.dumps(result),int(all_ok),int(time.time()),lid))
        return result

def due_for_update(a,row,now):
    if row['paused'] or not (row['router'] or row['filename']):
        return False
    if row['status']=='Queued':
        return True
    missing_file=bool(row['filename'] and not a.feed_path(row['filename']).is_file())
    # Repair missing active publications without waiting for the normal daily interval.
    # Retry a failed initial publication no more than once every five minutes.
    if missing_file and now-row['attempted']>=300:
        return True
    return bool(row['auto'] and now-row['last_success']>=86400 and now-row['attempted']>=300)

def loop(a):
    while True:
        try:
            now=time.time()
            for row in rows(a):
                if due_for_update(a,row,now):
                    try:
                        update(a,row['id'])
                    except Exception:
                        pass
        except Exception:
            pass
        time.sleep(5)

def download_script(base,filename):
    filename=feeds.name(filename)
    parsed=urllib.parse.urlsplit(base)
    if parsed.scheme not in ('http','https') or not parsed.hostname or not re.fullmatch(r'[A-Za-z0-9.:\[\]-]+',parsed.netloc) or parsed.path not in ('','/') or parsed.query or parsed.fragment:
        raise ValueError('Enter a valid server URL')
    url=base.rstrip('/')+'/exports/'+filename+'.rsc'
    local='ems-download-'+filename+'.rsc'
    check=' check-certificate=yes' if parsed.scheme=='https' else ''
    body='\n'.join([
        '{',
        '  :local result [/tool fetch url="'+url+'" dst-path="'+local+'" output=file as-value'+check+']',
        '  :if (($result->"status") != "finished") do={ :error "EMS download failed" }',
        '  /import file-name="'+local+'"',
        '  /file remove [find where name="'+local+'"]',
        '}'])
    job='EMS-Feed-'+filename
    scheduler='\n'.join([
        '{',
        '  :local job "'+job+'"',
        '  :local command '+ros_quote(body),
        '  :local old [/system scheduler find where name=$job]',
        '  :if ([:len $old] = 0) do={ /system scheduler add name=$job interval=1d start-time=03:00:00 on-event=$command policy=read,write,test,ftp } else={ /system scheduler set $old interval=1d start-time=03:00:00 on-event=$command policy=read,write,test,ftp disabled=no }',
        '}'])
    return body,scheduler

def ros_quote(value):
    return '"'+str(value).replace('\\','\\\\').replace('"','\\"').replace('$','\\$').replace('\r','').replace('\n','\\n')+'"'

def render(a,csrf,base,selected=''):
    entries=[r for r in rows(a) if not selected or not r['router'] or r['router']==selected]
    presets=catalog(a)
    router_rows=a.routers()
    router_names={r['id']:r['name'] for r in router_rows}
    def stamp(value):
        return time.strftime('%Y-%m-%d %H:%M UTC',time.gmtime(value)) if value else '—'
    def row_input(label='',nums=''):
        return '<div class="grid" data-unified-asn><label>Service / نام سرویس<input placeholder="e.g. Google" name="asn_label" maxlength="70" value="'+esc(label)+'"></label><label>ASN<input name="asn_value" value="'+esc(nums)+'" placeholder="AS15169, AS36040"></label><button type="button" class="secondary" data-unified-remove>Remove / حذف</button></div>'
    options='<option value="">Select a ready-made service / انتخاب سرویس آماده</option>'+''.join('<option value="'+esc(', '.join(map(str,v[1])))+'" data-name="'+esc(v[0])+'">'+esc(v[0])+' · '+esc(', '.join('AS'+str(n) for n in v[1]))+'</option>' for v in sorted(presets.values(),key=lambda x:x[0].lower()) if v[1])
    def form(row=None):
        data=row or {'id':'','label':'','address':'','router':selected,'sources':'[]','filename':'','auto':1}
        sources=json.loads(data['sources'])
        routers_html='<option value="">None / بدون روتر</option>'+''.join('<option value="'+esc(r['id'])+'" '+('selected' if r['id']==data['router'] else '')+'>'+esc(r['name'])+'</option>' for r in router_rows)
        if data['router'] and data['router'] not in router_names:
            routers_html+='<option value="'+esc(data['router'])+'" selected>Archived router / روتر حذف‌شده</option>'
        return ('<form method="post" action="/admin/lists/save" data-unified-form>'+csrf
                +'<input type="hidden" name="list_id" value="'+esc(data['id'])+'">'
                +'<div class="grid"><label>Name / نام لیست<input name="label" maxlength="70" required value="'+esc(data['label'])+'"></label>'
                +'<label>Address List<input name="address" maxlength="64" required value="'+esc(data['address'])+'"></label>'
                +'<label>Router / روتر<select name="target_router">'+routers_html+'</select></label></div>'
                +'<div data-unified-sources>'+(''.join(row_input(label,', '.join(map(str,nums))) for label,nums in sources) or row_input())+'</div>'
                +'<template data-unified-template>'+row_input()+'</template>'
                +'<div class="grid" style="margin:10px 0"><div><strong>1. Manual ASN / ثبت دستی ASN</strong><p class="muted">Enter a service name and one or more AS numbers. / نام سرویس و شماره ASN را دستی وارد کنید.</p><button type="button" class="secondary" data-unified-add>+ Add manual ASN / ثبت دستی</button></div>'
                +'<div><strong>2. ASN Library / لیست‌های آماده</strong><p class="muted">Choose a service to add its preset ASNs. You can edit them before saving. / سرویس آماده را انتخاب کنید؛ ASNها قبل از ذخیره قابل ویرایش هستند.</p><select aria-label="ASN Library" data-unified-preset>'+options+'</select><button type="button" class="secondary" data-unified-add-preset>+ Add selected service / افزودن سرویس</button><small class="muted">Representative networks, not exclusive app IPs. Shared infrastructure may include other services. / شبکه‌های نمونه؛ ممکن است سرویس‌های دیگر را نیز شامل شوند.</small></div></div>'
                +'<label><input type="checkbox" name="publish" value="1" data-unified-publish '+('checked' if data['filename'] else '')+'> Publish RSC / انتشار فایل</label>'
                +'<label data-unified-filename '+('' if data['filename'] else 'hidden')+'>File name / نام فایل (.rsc)<input name="filename" maxlength="64" '+('required ' if data['filename'] else '')+'value="'+esc(data['filename'])+'"></label>'
                +'<label><input type="checkbox" name="auto" value="1" '+('checked' if data['auto'] else '')+'> Auto update every 24h / بروزرسانی خودکار</label>'
                +'<div class="profile-actions"><button>Save / ذخیره</button><button name="update_now" value="1">Save &amp; Update Now</button></div></form>')
    def compact_counts(items):
        return '<div class="profile-actions" style="gap:8px;flex-wrap:wrap;margin:8px 0">'+''.join(
            '<span style="padding:5px 8px;border:1px solid #526384;border-radius:6px"><small>'+esc(label)+'</small> <strong dir="ltr">'+esc(value if value is not None else '—')+'</strong></span>'
            for label,value in items)+'</div>'
    known_counts=[previous_report(r).get('generated',{}).get('count') for r in entries]
    known_counts=[v for v in known_counts if isinstance(v,int)]
    out='<section class="card"><h2>Destination Lists</h2><p class="muted">One definition: router, RSC publication or both. / یک تعریف برای روتر، فایل یا هر دو. IPv4 ASN prefixes; not exact application coverage. Shared ASN cache: 5 min. Update Now queues a job; refresh to see its result.</p><p><a href="#destinations" data-unified-refresh>Refresh status / بروزرسانی وضعیت</a></p><details class="card"><summary>+ New Destination List / لیست جدید</summary>'+form()+'</details></section>'
    out+='<section class="card"><h3>List overview / خلاصه لیست‌ها</h3>'+compact_counts([
        ('Lists / لیست‌ها',len(entries)),
        ('Active / فعال',sum(not r['paused'] for r in entries)),
        ('Total prefixes across lists / مجموع Prefix لیست‌ها',sum(known_counts) if known_counts else None),
        ('Counted lists / لیست‌های شمارش‌شده',str(len(known_counts))+'/'+str(len(entries)))])
    out+='<small class="muted">Last collected counts per list; shared prefixes across lists may repeat. / آمار آخرین دریافت هر لیست؛ موارد مشترک بین لیست‌ها ممکن است تکرار شوند.</small></section>'
    for row in entries:
        result=json.loads(row['result'])
        report=previous_report(row)
        generated=report.get('generated',{})
        router_report=report.get('router',{})
        stats=router_report.get('stats',{})
        file_report=report.get('file',{})
        def metric(label,value):
            return '<div style="padding:8px 10px;border:1px solid #526384;border-radius:8px;min-width:0"><small class="muted">'+esc(label)+'</small><div style="font-size:20px;font-weight:700" dir="ltr">'+esc(value if value is not None else '—')+'</div></div>'
        def metric_grid(items):
            return '<div class="grid" style="margin:8px 0">'+''.join(metric(label,value) for label,value in items)+'</div>'
        out+='<section class="card"><h3>'+esc(row['label'])+' · <code>'+esc(row['address'])+'</code></h3>'
        out+='<p>'+esc(router_names.get(row['router'],'Archived' if row['router'] else 'None'))+' · '+esc(row['filename']+'.rsc' if row['filename'] else '—')+'</p>'
        out+='<p role="status">'+esc('Paused' if row['paused'] else row['status'])+'</p>'
        configured=json.loads(row['sources'])
        asn_detail={x['asn']:x for x in generated.get('sources',result.get('sources',[]))}
        service_detail={(x['label'],tuple(x['asns'])):x for x in generated.get('services',result.get('services',[]))}
        out+=compact_counts([('Unique IPv4 prefixes / مجموع یکتا',generated.get('count')),
                             ('ASN count / تعداد ASN',len({n for _,nums in configured for n in nums}))]+
                            ([('Router total records / کل رکورد روتر',stats.get('router_records'))] if row['router'] else [])+
                            ([('Published prefixes / Prefix فایل',file_report.get('count') if not row['paused'] and a.feed_path(row['filename']).is_file() else None)] if row['filename'] else []))
        if configured:
            service_rows=[]
            for label,nums in configured:
                snapshot=service_detail.get((label,tuple(nums)),{})
                single=asn_detail.get(nums[0],{}) if len(nums)==1 else {}
                count=snapshot.get('count',single.get('count') if single.get('status') in ('OK','Cached') else None)
                if snapshot and not snapshot.get('complete'):
                    count=None
                service_rows.append((label,nums,count))
            service_rows.sort(key=lambda x:(x[2] is None,-(x[2] or 0),x[0].casefold()))
            out+='<div style="overflow-x:auto"><table><thead><tr><th>Service / سرویس</th><th>Service prefixes / Prefix سرویس</th><th>ASN · Prefixes · Status</th></tr></thead><tbody>'
            for label,nums,count in service_rows:
                parts=[]
                for n in sorted(nums,key=lambda n:(-asn_detail.get(n,{}).get('count',0),n)):
                    d=asn_detail.get(n,{})
                    value=d.get('count') if d.get('status') in ('OK','Cached') else None
                    parts.append('AS'+str(n)+' · '+str(value if value is not None else '—')+' · '+d.get('status','Pending'))
                out+='<tr><td>'+esc(label)+'</td><td dir="ltr"><strong>'+esc(count if count is not None else '—')+'</strong></td><td dir="ltr">'+ '<br>'.join(esc(p) for p in parts)+'</td></tr>'
            out+='</tbody></table></div><small class="muted">Unique within each service; shared prefixes may overlap. — = unavailable; update to refresh. / تعداد یکتا در هر سرویس؛ موارد مشترک ممکن است تکرار شوند.</small>'
        out+='<details><summary>Sync details / جزئیات بروزرسانی</summary>'
        out+='<p class="muted">Last collection / آخرین دریافت: '+stamp(generated.get('at',0))+(' · Partial / ناقص' if generated.get('complete') is False else '')+'</p>'
        if row['router']:
            out+='<h4>Router result / نتیجه ارسال به روتر</h4>'
            out+=metric_grid([('Added / اضافه شده',stats.get('added')),('Updated comments / اصلاح کامنت',stats.get('updated')),('Removed / حذف شده',stats.get('removed')),('Existing desired / از قبل موجود',stats.get('unchanged')),('Verified desired / تأیید شده',stats.get('verified_prefixes')),('Router total records / کل رکوردهای لیست در روتر',stats.get('router_records'))])
            out+='<p class="muted">Last verified router result / آخرین نتیجه تأییدشده: '+stamp(router_report.get('at',0))+(' · Partial source / منبع ناقص' if router_report.get('complete') is False else '')+' · Router total includes manual, dynamic and disabled records. / تعداد کل شامل رکوردهای دستی، پویا و غیرفعال است.</p>'
            if row['status'] not in ('Success','Paused'):
                out+='<p class="muted">Previous verified counts are retained until the next verification. / شمارش تأییدشده قبلی تا بررسی موفق بعدی حفظ می‌شود.</p>'
        if row['filename']:
            exists=not row['paused'] and a.feed_path(row['filename']).is_file()
            out+='<h4>File output / خروجی فایل</h4>'
            out+=metric_grid([('Published prefixes / Prefix فایل منتشرشده',file_report.get('count') if exists else None)])
            out+='<p class="muted">'+('File available / فایل موجود · '+stamp(file_report.get('at',0)) if exists else 'No published file / فایل منتشرشده موجود نیست')+'</p>'
        out+='<p class="muted">Last complete success / آخرین موفقیت کامل: '+stamp(row['last_success'])+' · Last attempt / آخرین تلاش: '+stamp(row['attempted'])+'</p>'

        if 'elapsed_seconds' in result:
            out+='<p class="muted" dir="ltr">Time: '+str(result['elapsed_seconds'])+' s · ASN: '+str(result.get('fetch_seconds','—'))+' s · Router: '+str(result.get('router_seconds','—'))+' s · File: '+str(result.get('file_seconds','—'))+' s</p>'
        out+='</details>'
        if row['status']=='Updating' and result.get('progress'):
            p=result['progress']
            out+='<p class="muted" dir="ltr">'+esc(p['stage'])+' · '+str(p['done'])+'/'+str(p['total'])+' · '+str(p['elapsed'])+' s</p>'
        field=csrf+'<input type="hidden" name="list_id" value="'+esc(row['id'])+'">'
        out+='<div class="router-actions">'
        if not row['paused']:
            out+='<form method="post" action="/admin/lists/update" data-unified-update>'+field+'<button class="router-action">Update Now</button></form>'
        action='resume' if row['paused'] else 'pause'
        out+='<form method="post" action="/admin/lists/'+action+'">'+field+'<button class="router-action">'+action.title()+'</button></form>'
        out+='<form method="post" action="/admin/lists/delete" data-unified-delete>'+field+'<button class="router-action danger-btn">Delete / حذف</button></form></div>'
        out+='<details><summary>Edit / ویرایش</summary>'+form(row)+'</details>'
        if row['filename'] and not row['paused']:
            path='/exports/'+row['filename']+'.rsc'
            if a.feed_path(row['filename']).is_file():
                out+='<p dir="ltr"><a href="'+esc(path)+'">Download '+esc(row['filename'])+'.rsc</a></p>'
            else:
                out+='<p role="alert">File not ready / فایل هنوز تولید نشده است. Update Now starts generation; download and scheduler links appear only after publication.</p>'
                out+='</section>'
                continue
            try:
                script,sched=download_script(base,row['filename'])
                out+='<details><summary>Download &amp; Scheduler Script / اسکریپت روتر</summary><p dir="ltr">'+esc(base.rstrip('/')+path)+'</p><p class="muted">HTTP only over an isolated management network or encrypted tunnel. Review before import.</p>'
                for label,code in (('Copy Script',script),('Copy Scheduler',sched)):
                    out+='<div data-copy-block><textarea readonly rows="6" dir="ltr" style="width:100%;font-family:monospace">'+esc(code)+'</textarea><button type="button" class="secondary" data-unified-copy>'+label+'</button></div>'
                out+='</details>'
            except ValueError:
                out+='<p>Set a valid public panel URL before copying the script.</p>'
        out+='</section>'
    return out
