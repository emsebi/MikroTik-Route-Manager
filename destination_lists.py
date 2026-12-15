"""Router-scoped storage and destination reconciliation for RouterOS 7."""
import ipaddress
import contextvars
from concurrent.futures import ThreadPoolExecutor
import json
import re
import urllib.request
from collections import defaultdict

CATALOG = {
    'telegram': ('Telegram', (), 'DST-TELEGRAM'),
    'meta': ('WhatsApp / Meta', (32934,), 'DST-META'),
    'google': ('YouTube / Google', (15169,36040), 'DST-GOOGLE'),
    'tencent': ('WeChat / Tencent', (132203,45090), 'DST-TENCENT'),
}
# Representative public ASNs, not exhaustive service inventories.
# Verify holders and announcements in RIPEstat before enabling.
ASN_LIBRARY = {
    'cloudflare': ('Cloudflare', (13335,), 'DST-CLOUDFLARE'),
    'microsoft': ('Microsoft / Azure', (8075,), 'DST-MICROSOFT'),
    'aws': ('Amazon / AWS', (16509,14618), 'DST-AWS'),
    'github': ('GitHub', (36459,), 'DST-GITHUB'),
    'apple': ('Apple', (714,), 'DST-APPLE'),
    'netflix': ('Netflix', (2906,), 'DST-NETFLIX'),
    'x': ('X / Twitter', (13414,), 'DST-X'),
    'dropbox': ('Dropbox', (19679,), 'DST-DROPBOX'),
    'digitalocean': ('DigitalOcean', (14061,), 'DST-DIGITALOCEAN'),
    'akamai': ('Akamai', (20940,63949), 'DST-AKAMAI'),
    'fastly': ('Fastly', (54113,), 'DST-FASTLY'),
    'oracle': ('Oracle Cloud', (31898,), 'DST-ORACLE'),
    'hetzner': ('Hetzner', (24940,), 'DST-HETZNER'),
    'ovh': ('OVHcloud', (16276,), 'DST-OVH'),
    'vultr': ('Vultr', (20473,), 'DST-VULTR'),
    'alibaba': ('Alibaba Cloud', (45102,), 'DST-ALIBABA'),
}
MARKER = 'EMS-DST:v1'
LIST_RE = re.compile(r'^[a-zA-Z0-9_.:@+\-]{1,64}$')
MAX_BYTES = 4_000_000

def networks(raw):
    result = tuple(ipaddress.ip_network(x, strict=True) for x in re.split(r'[,\s]+',raw.strip()) if x)
    if not result or any(n.version != 4 or n.prefixlen == 0 for n in result):
        raise ValueError('Enter non-overlapping IPv4 client CIDRs')
    return result

def choose_router(rows, ip):
    rows=[r for r in rows if r.get('mode','full')=='full']
    if len(rows)==1 and not rows[0]['cidrs']:
        return rows[0]['id']
    try:
        address=ipaddress.ip_address(ip)
    except ValueError:
        raise PermissionError('Client IP unavailable')
    matches=[r['id'] for r in rows if r['cidrs'] and any(address in n for n in networks(r['cidrs']))]
    if len(matches)!=1:
        raise PermissionError('Client range is unknown or ambiguous')
    return matches[0]

def check_ranges(rows, rid, cidrs):
    new=networks(cidrs)
    if any(a.overlaps(b) for i,a in enumerate(new) for b in new[i+1:]):
        raise ValueError('Client ranges overlap')
    for row in rows:
        if row['id']==rid or row.get('mode','full')!='full':
            continue
        if not row['cidrs']:
            raise ValueError('Set the existing router client ranges before adding another router')
        if any(a.overlaps(b) for a in new for b in networks(row['cidrs'])):
            raise ValueError('Client ranges overlap another router')
    return ','.join(map(str,new))

def fetch_bytes(url):
    req=urllib.request.Request(url,headers={'User-Agent':'EMS-Route-Manager/1'})
    with urllib.request.urlopen(req,timeout=15) as response:
        raw=response.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:
        raise ValueError('Prefix response too large')
    return raw

def canonical(value):
    return str(ipaddress.ip_network(value,strict=False))

def parse_asns(raw):
    parts=re.split(r'[,\s]+',raw.strip())
    if not 1<=len(parts)<=16 or any(not re.fullmatch(r'(?:AS)?[0-9]{1,10}',p,re.I) for p in parts):
        raise ValueError('Enter 1–16 ASN numbers, e.g. AS15169, AS36040')
    nums=tuple(sorted({int(re.sub(r'^AS','',p,flags=re.I)) for p in parts}))
    if any(not 1<=n<=4294967294 for n in nums):
        raise ValueError('ASN out of range')
    return nums

def prefixes(service, fetch=fetch_bytes, catalog=None):
    catalog=CATALOG if catalog is None else catalog
    if service=='telegram':
        values=fetch('https://core.telegram.org/resources/cidr.txt').decode().split()
    else:
        values=[]
        for asn in catalog[service][1]:
            payload=json.loads(fetch('https://stat.ripe.net/data/announced-prefixes/data.json?resource=AS'+str(asn)))
            if payload.get('status')!='ok':
                raise ValueError('RIPEstat source unavailable')
            rows=payload['data']['prefixes']
            if not rows:
                raise ValueError('Empty ASN prefix feed')
            values.extend(x['prefix'] for x in rows)
    parsed=[ipaddress.ip_network(x,strict=True) for x in values]
    result={str(n) for n in parsed if n.version==4 and n.is_global and n.prefixlen>=8}
    if not result or any(n.version==4 and (not n.is_global or n.prefixlen<8) for n in parsed):
        raise ValueError('Empty or unexpected public IPv4 prefixes')
    return result

def desired_lists(config, loader=prefixes, catalog=None):
    catalog=CATALOG if catalog is None else catalog
    desired=defaultdict(set)
    for service,name in config.items():
        if service not in catalog or not LIST_RE.fullmatch(name):
            raise ValueError('Invalid destination list configuration')
        values=loader(service)
        if not values:
            raise ValueError('Empty prefix source; previous lists retained')
        desired[name].update(values)
    return dict(desired)

def owner_comment(value, marker):
    return isinstance(value,str) and (value==marker or value.startswith(marker+' | '))

def annotated_comment(marker, sources):
    """Deterministic bounded UTF-8 comment, preserving the ownership marker."""
    parts=[]
    for asn,label in sorted(set(sources),key=lambda p:(p[0],p[1].casefold(),p[1])):
        label=' '.join(''.join(c if c.isprintable() else ' ' for c in label).split())
        part='AS'+str(asn)+(' '+label if label else '')
        if part not in parts:
            parts.append(part)
    if not parts:
        return marker
    suffix=' | '+'; '.join(parts)
    raw=(marker+suffix).encode('utf-8')
    if len(raw)>240:
        return raw[:237].decode('utf-8',errors='ignore').rstrip()+'...'
    return raw.decode('utf-8')

def run_writes(request, jobs, workers=1, progress=None):
    """Bound in-flight writes, preserve router ContextVar, and stop after a failed batch.
    Never retry a mutation whose outcome is unknown.
    """
    workers=max(1,min(4,int(workers)))
    total=len(jobs)
    if progress:
        progress(0,total)
    if workers==1:
        for i,(method,path,payload) in enumerate(jobs,1):
            if payload is None:
                request(method,path)
            else:
                request(method,path,payload)
            if progress:
                progress(i,total)
        return
    def invoke(job):
        method,path,payload=job
        if payload is None:
            return request(method,path)
        return request(method,path,payload)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for offset in range(0,total,workers):
            batch=jobs[offset:offset+workers]
            futures=[pool.submit(contextvars.copy_context().run,invoke,job) for job in batch]
            # Resolve all submitted writes before proceeding to the next batch/phase.
            for future in futures:
                future.result()
            if progress:
                progress(offset+len(batch),total)

def sync(config, request, loader=prefixes, catalog=None, allow_remove=True, comments=None, workers=1, progress=None, detailed=False):
    """Add and verify before removing stale owned static entries.
    Only configured lists are reconciled; disabling/renaming a list never deletes it.
    """
    desired=desired_lists(config,loader,catalog)
    if not desired:
        return {'added':0,'removed':0,'prefixes':0,'lists':{}}
    def read():
        rows=request('GET','ip/firewall/address-list')
        if not isinstance(rows,list):
            raise ValueError('Invalid RouterOS address list response')
        return rows
    def key(row):
        try:
            return row.get('list'),canonical(row.get('address',''))
        except ValueError:
            return row.get('list'),None
    def owned(row):
        return owner_comment(row.get('comment'),MARKER) and str(row.get('dynamic','false')).lower() not in ('true','yes','1') and str(row.get('disabled','false')).lower() not in ('true','yes','1')
    old=read()
    wanted={(name,ip) for name,ips in desired.items() for ip in ips}
    # Dynamic entries are not persistent; do not assume they cover a desired prefix.
    stable={key(row) for row in old if str(row.get('dynamic','false')).lower() not in ('true','yes','1') and str(row.get('disabled','false')).lower() not in ('true','yes','1')}
    comments=comments or {}
    added=removed=0
    stats={name:{'added':0,'removed':0,'prefixes':len(ips)} for name,ips in desired.items()}
    pending=sorted(wanted-stable)
    run_writes(request,[('PUT','ip/firewall/address-list',{'list':name,'address':ip,'comment':comments.get((name,ip),MARKER)}) for name,ip in pending],
               workers, (lambda n,t:progress('Adding',n,t)) if progress else None)
    for name,ip in pending:
        added+=1
        stats[name]['added']+=1
    if progress: progress('Verifying additions',0,0)
    verified=read()
    stable={key(row) for row in verified if str(row.get('dynamic','false')).lower() not in ('true','yes','1') and str(row.get('disabled','false')).lower() not in ('true','yes','1')}
    if not wanted.issubset(stable):
        raise RuntimeError('New prefixes not verified; previous entries retained')
    # Update annotations in place only for managed static records.
    # An incomplete snapshot must not overwrite previously complete annotations.
    patches=[]
    if allow_remove:
        for row in verified:
            note=comments.get(key(row))
            if note and owned(row) and row.get('.id') and row.get('comment')!=note:
                patches.append(('PATCH','ip/firewall/address-list/'+row['.id'],{'comment':note}))
    run_writes(request,patches,workers,(lambda n,t:progress('Updating comments',n,t)) if progress else None)
    stale=[row for row in verified if allow_remove and row.get('list') in desired and owned(row) and key(row) not in wanted and row.get('.id')]
    # Deletion remains sequential and starts only after all additions are verified.
    run_writes(request,[('DELETE','ip/firewall/address-list/'+row['.id'],None) for row in stale],
               1,(lambda n,t:progress('Removing stale',n,t)) if progress else None)
    for row in stale:
        removed+=1
        stats[row['list']]['removed']+=1
    if progress: progress('Final verification',0,0)
    final=read()
    final_stable={key(row) for row in final if str(row.get('dynamic','false')).lower() not in ('true','yes','1') and str(row.get('disabled','false')).lower() not in ('true','yes','1')}
    if not wanted.issubset(final_stable) or (allow_remove and any(row.get('list') in desired and owned(row) and key(row) not in wanted for row in final)):
        raise RuntimeError('Final Address List verification failed')
    if allow_remove and any(owned(row) and key(row) in comments and row.get('comment')!=comments[key(row)] for row in final):
        raise RuntimeError('Managed prefix comment verification failed')
    result={'added':added,'removed':removed,'prefixes':len(wanted),'lists':stats}
    if detailed:
        # Count the final read, not the number of attempted writes.
        result.update(updated=len(patches),unchanged=len(wanted)-added,
                      verified_prefixes=len(wanted & final_stable),
                      router_records=sum(1 for row in final if row.get('list') in desired),
                      managed_records=sum(1 for row in final if row.get('list') in desired and owned(row)))
    return result
