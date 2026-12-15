#!/usr/bin/env python3
"""EMS Route Manager: small self-service multi-address-list panel.
Only Python standard library. RouterOS 7 HTTP/HTTPS REST API backend.
"""
import argparse
import contextvars
import concurrent.futures
import destination_lists as dst
import feed_exports as feeds
import unified_lists as unified
import base64
import getpass
import hashlib
import hmac
import html
import http.client
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager, nullcontext
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(os.getenv('DATA_DIR', '/data'))
DB_FILE = BASE / 'route-manager.sqlite3'
HOST = os.getenv('BIND', '0.0.0.0')
PORT = int(os.getenv('PORT', '8080'))
ROUTER_CA_BUNDLE = os.getenv('MIKROTIK_CA_BUNDLE', '')
COOKIE_SECURE = os.getenv('COOKIE_SECURE', 'false').lower() in ('1', 'true', 'yes')
TRUSTED_PROXY_IPS = {x.strip() for x in os.getenv('TRUSTED_PROXY_IPS', '').split(',') if x.strip()}
HOTSPOT_FRAME_ORIGINS = tuple(x.strip() for x in os.getenv('HOTSPOT_FRAME_ORIGINS','http://10.1.1.240').split(',') if re.fullmatch(r'https?://[a-zA-Z0-9.:-]+',x.strip()))
SESSION_TTL = 8 * 3600
DB_LOCK = threading.RLock()
ROUTER_ID = contextvars.ContextVar('router_id', default='main')
USER_READ_DEADLINE = contextvars.ContextVar('user_read_deadline', default=None)
REGISTRY_LOCK = threading.RLock()
ROUTER_LOCKS = {}
LOCK_MAP_GUARD = threading.Lock()
class ScopedLock:
    def lock_for_scope(self):
        with LOCK_MAP_GUARD:
            return ROUTER_LOCKS.setdefault(ROUTER_ID.get(),threading.RLock())
    def __enter__(self):
        lock=self.lock_for_scope()
        lock.acquire()
        return lock
    @contextmanager
    def bounded(self,timeout=1.0):
        lock=self.lock_for_scope()
        acquired=lock.acquire(timeout=timeout)
        try:
            yield acquired
        finally:
            if acquired:
                lock.release()
    def __exit__(self,*exc):
        ROUTER_LOCKS[ROUTER_ID.get()].release()
ROUTER_LOCK=ScopedLock()

class UnifiedApp:
    def __getattr__(self,key):
        return globals()[key]

UNIFIED_APP=UnifiedApp()

@contextmanager
def router_scope(rid):
    token=ROUTER_ID.set(rid)
    try:
        yield
    finally:
        ROUTER_ID.reset(token)

def router_db_path():
    rid=ROUTER_ID.get()
    if rid=='main':
        return DB_FILE
    if not re.fullmatch(r'[0-9a-f]{32}',rid):
        raise ValueError('Invalid router ID')
    return BASE / ('router-'+rid+'.sqlite3')

@contextmanager
def admin_db():
    with router_scope('main'), db() as cx:
        yield cx

def routers():
    with admin_db() as cx:
        return [dict(r) for r in cx.execute('SELECT * FROM router_registry WHERE archived=0 ORDER BY id!="main",name')]

def router_meta():
    return next(r for r in routers() if r['id']==ROUTER_ID.get())

def select_router(ip):
    return dst.choose_router(routers(),ip)

def save_router_meta(name,cidrs,updates,new=False,mode='full'):
    if mode not in ('full','destination'):
        raise ValueError('Invalid router mode')
    name=name.strip()
    if not name or len(name)>70:
        raise ValueError('Router name is required')
    with REGISTRY_LOCK:
        rows=routers()
        rid=secrets.token_hex(16) if new else ROUTER_ID.get()
        others=[r for r in rows if r['id']!=rid and r.get('mode','full')=='full']
        if mode=='destination':
            cidrs=''
        elif cidrs.strip() or others:
            cidrs=dst.check_ranges(rows,rid,cidrs)
        else:
            cidrs=''
        for row in rows:
            if row['id']==rid: continue
            if row['name'].casefold()==name.casefold():
                raise ValueError('Duplicate router name')
            with router_scope(row['id']):
                if get_router_config()==(updates['router_host'],int(updates['router_port'])):
                    raise ValueError('Router endpoint already registered')
        if new and not updates.get('router_pass'):
            raise ValueError('Password required for new router')
        with router_scope(rid), ROUTER_LOCK:
            if new:
                init_db()
            elif len(rows)>1 and get_router_config()[0]!=updates['router_host']:
                raise ValueError('Existing router endpoint cannot be reassigned in multi-router mode')
            save_settings(**updates)
            with admin_db() as cx:
                cx.execute('INSERT INTO router_registry(id,name,cidrs,mode) VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,cidrs=excluded.cidrs,mode=excluded.mode',(rid,name,cidrs,mode))
    return rid

def archive_router(rid):
    """Stop management, retain its private database and never modify the router."""
    with REGISTRY_LOCK, router_scope(rid), ROUTER_LOCK:
        rows=routers()
        if rid not in {r['id'] for r in rows}:
            raise ValueError('Router not found')
        if len(rows)<=1:
            raise ValueError('At least one registered router must remain')
        with admin_db() as cx:
            cx.execute('UPDATE router_registry SET archived=1 WHERE id=?',(rid,))
        return next(r['id'] for r in rows if r['id']!=rid)

def destination_catalog():
    catalog=dict(dst.CATALOG)
    catalog.update(json.loads(setting('custom_destinations','{}')))
    return catalog

def add_custom_destination(label,asn_text,list_name):
    label=label.strip()
    if not 1<=len(label)<=70 or not dst.LIST_RE.fullmatch(list_name):
        raise ValueError('Invalid service name or Address List')
    asns=dst.parse_asns(asn_text)
    with ROUTER_LOCK:
        if any(label.casefold()==v[0].casefold() for v in destination_catalog().values()):
            raise ValueError('Service name already exists')
        custom=json.loads(setting('custom_destinations','{}'))
        if len(custom)>=100: raise ValueError('Maximum 100 custom services per router')
        key='custom_'+secrets.token_hex(8)
        custom[key]=[label,asns,list_name]
        save_settings(custom_destinations=json.dumps(custom))
        return key

def update_custom_destination(key,label,asn_text,list_name,confirm=False):
    label=label.strip()
    if not 1<=len(label)<=70 or not dst.LIST_RE.fullmatch(list_name):
        raise ValueError('Invalid service name or Address List')
    asns=dst.parse_asns(asn_text)
    with ROUTER_LOCK:
        custom=json.loads(setting('custom_destinations','{}'))
        if key not in custom: raise ValueError('Unknown custom service')
        if any(k!=key and label.casefold()==v[0].casefold() for k,v in destination_catalog().items()):
            raise ValueError('Service name already exists')
        config=destination_config()
        # The edit form controls the default list, not an already enabled mapping.
        previous=custom[key]
        changed=tuple(previous[1])!=asns
        if key in config and changed and not confirm:
            raise ValueError('Confirm ASN change for the enabled service')
        custom[key]=[label,asns,list_name]
        updates={'custom_destinations':json.dumps(custom)}
        if key in config and changed:
            updates.update(destination_pending='1',destination_state='pending',destination_attempt='0')
        save_settings(**updates)

def delete_custom_destination(key):
    with ROUTER_LOCK:
        custom=json.loads(setting('custom_destinations','{}'))
        if key not in custom: raise ValueError('Unknown custom service')
        config=destination_config()
        if key in config:
            raise ValueError('Uncheck the service and save destinations before deleting it')
        del custom[key]
        save_settings(custom_destinations=json.dumps(custom))

def add_library_destination(key,list_name=''):
    if key not in dst.ASN_LIBRARY:
        raise ValueError('Choose an ASN library entry')
    label,asns,suggest=dst.ASN_LIBRARY[key]
    return add_custom_destination(label,','.join(map(str,asns)),list_name or suggest)

def destination_config():
    return json.loads(setting('destination_config','{}'))

def destination_reserved():
    return set(json.loads(setting('destination_reserved','[]'))) | set(destination_config().values())

def save_destinations(config,confirm=False):
    with ROUTER_LOCK:
        if any(k not in destination_catalog() or not dst.LIST_RE.fullmatch(v) for k,v in config.items()):
            raise ValueError('Invalid service or list name')
        if set(config.values()) & {o['list_name'] for o in all_options()}:
            raise ValueError('Destination lists must be distinct from source profiles')
        previous=destination_config()
        if any(config.get(k)!=v for k,v in previous.items()) and not confirm:
            raise ValueError('Confirm changed or disabled service mappings')
        reserved=destination_reserved() | set(config.values())
        save_settings(destination_config=json.dumps(config),destination_reserved=json.dumps(sorted(reserved)))
        if previous!=config:
            save_settings(destination_pending='1',destination_state='pending',destination_attempt='0')

def sync_destinations():
    with ROUTER_LOCK:
        config=destination_config()
        if set(config.values()) & {o['list_name'] for o in all_options()}:
            raise ValueError('Destination/source profile collision')
        save_settings(destination_attempt=str(int(time.time())),destination_state='running')
        try:
            catalog=destination_catalog()
            if any(k not in dst.CATALOG for k in config):
                result=dst.sync(config,router_request,lambda key:dst.prefixes(key,catalog=catalog),catalog)
            else:
                result=dst.sync(config,router_request)
        except Exception:
            save_settings(destination_state='failed',destination_error='Sync failed; changes may be partial. Review the connection and retry. Counts below refer only to the last verified success.')
            raise
        save_settings(destination_status=json.dumps(result),destination_last=str(int(time.time())),destination_pending='0',destination_state='success',destination_error='')
        return result

FEED_LOCK=threading.RLock()

def feed_rows():
    with admin_db() as cx:
        return [dict(r) for r in cx.execute('SELECT * FROM destination_feeds ORDER BY name')]

def feed_path(name):
    return BASE/'exports'/(feeds.name(name)+'.rsc')

def feed_disable(name, delete=False):
    """Stop publication before removing this feed's exact file; never contact RouterOS."""
    name=feeds.name(name)
    with FEED_LOCK:
        with admin_db() as cx:
            if not cx.execute('SELECT 1 FROM destination_feeds WHERE name=?',(name,)).fetchone():
                raise ValueError('Unknown feed')
            cx.execute("UPDATE destination_feeds SET enabled=0,status='Stopped; cleanup pending' WHERE name=?",(name,))
        try:
            feed_path(name).unlink(missing_ok=True)
        except OSError:
            with admin_db() as cx:
                cx.execute("UPDATE destination_feeds SET status='Stopped; file cleanup failed' WHERE name=?",(name,))
            raise
        with admin_db() as cx:
            if delete:
                cx.execute('DELETE FROM destination_feeds WHERE name=?',(name,))
            else:
                cx.execute("UPDATE destination_feeds SET status='Stopped; file removed',last_success=0,attempt=0 WHERE name=?",(name,))

def feed_enable(name):
    name=feeds.name(name)
    with FEED_LOCK, admin_db() as cx:
        row=cx.execute('SELECT enabled FROM destination_feeds WHERE name=?',(name,)).fetchone()
        if not row:
            raise ValueError('Unknown feed')
        if not row['enabled']:
            cx.execute("UPDATE destination_feeds SET enabled=1,status='Pending generation',last_success=0,attempt=0 WHERE name=?",(name,))

def cleanup_disabled_feeds():
    # Migrate disabled legacy exports without deleting unrelated files.
    with FEED_LOCK:
        for row in feed_rows():
            if unified.managed_legacy(UNIFIED_APP,row['name']): continue
            if not row['enabled']:
                try: feed_disable(row['name'])
                except (OSError,ValueError): pass

def feed_save(name, config, enabled):
    name=feeds.name(name)
    if not config or any(k not in destination_catalog() or not dst.LIST_RE.fullmatch(v) for k,v in config.items()):
        raise ValueError('Select at least one valid service and list name')
    catalog=destination_catalog()
    # Freeze the source definition so exports do not depend on router settings.
    snapshot={k:[catalog[k][0],catalog[k][1],v] for k,v in config.items()}
    with FEED_LOCK, admin_db() as cx:
        if cx.execute('SELECT COUNT(*) FROM destination_feeds').fetchone()[0]>=100 and not cx.execute('SELECT 1 FROM destination_feeds WHERE name=?',(name,)).fetchone():
            raise ValueError('Maximum 100 export feeds')
        existing=cx.execute('SELECT config,enabled FROM destination_feeds WHERE name=?',(name,)).fetchone()
        if existing:
            raise ValueError('File name already exists; use its existing actions or delete it first')
        cx.execute('INSERT INTO destination_feeds(name,config,enabled,status) VALUES(?,?,?,?)',
                   (name,json.dumps(snapshot),int(enabled),'Pending generation' if enabled else 'Stopped; file removed'))

def generate_feed(name):
    name=feeds.name(name)
    with FEED_LOCK:
        with admin_db() as cx:
            row=cx.execute('SELECT * FROM destination_feeds WHERE name=?',(name,)).fetchone()
            if not row: raise ValueError('Unknown feed')
            if not row['enabled']: raise ValueError('Resume publication before generating this file')
            config=json.loads(row['config'])
            cx.execute("UPDATE destination_feeds SET attempt=?,status='Generating' WHERE name=?",(int(time.time()),name))
        try:
            # Preserve historical multi-list filenames while annotating each prefix
            # with its actual ASN rather than the whole service's ASN list.
            desired={}
            provenance={}
            asn_results={}
            for key,(label,nums,address) in config.items():
                nums=nums or (unified.TELEGRAM if key=='telegram' else ())
                if not nums or not dst.LIST_RE.fullmatch(address):
                    raise ValueError('Invalid legacy export definition')
                for asn in nums:
                    if asn not in asn_results:
                        asn_results[asn]=dst.prefixes('asn',catalog={'asn':(label,(asn,),address)})
                    for ip in asn_results[asn]:
                        desired.setdefault(address,set()).add(ip)
                        provenance.setdefault((address,ip),set()).add((asn,label))
            data=feeds.render(name,desired,provenance)
            # Only public, validated destination prefixes are ever published.
            feeds.publish(BASE/'exports',name,data)
        except Exception:
            with admin_db() as cx:
                cx.execute('UPDATE destination_feeds SET status=? WHERE name=?',('Failed; last valid file retained' if feed_path(name).is_file() else 'Failed; no file available',name))
            raise
        with admin_db() as cx:
            cx.execute('UPDATE destination_feeds SET last_success=?,status=? WHERE name=?',
                       (int(time.time()),str(sum(map(len,desired.values())))+' prefixes',name))

def legacy_feed_due(row,now):
    if not row['enabled'] or now-row['attempt']<900:
        return False
    return not feed_path(row['name']).is_file() or now-row['last_success']>=86400

def feed_loop():
    while True:
        try:
            for row in feed_rows():
                if unified.managed_legacy(UNIFIED_APP,row['name']):
                    continue
                if legacy_feed_due(row,time.time()):
                    try: generate_feed(row['name'])
                    except Exception: pass
        except Exception: pass
        time.sleep(60)

PROFILE_ATTEMPTS = {}
PROFILE_ATTEMPTS_LOCK = threading.Lock()
VALID_LIST = re.compile(r'^[a-zA-Z0-9_.:@+\-]{1,64}$')


def escape(v):
    return html.escape(str(v), quote=True)


def bool_ros(value):
    return str(value).lower() in ('true', 'yes', '1')


def normalize_address(value):
    try:
        return str(ipaddress.ip_address(str(value).split('/')[0]))
    except ValueError:
        return ''


def password_hash(password, salt=None):
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 320_000)
    return salt.hex() + ':' + digest.hex()


def verify_password(password, record):
    try:
        salt_hex, digest_hex = record.split(':')
        candidate = password_hash(password, bytes.fromhex(salt_hex)).split(':')[1]
        return hmac.compare_digest(candidate, digest_hex)
    except Exception:
        return False


@contextmanager
def db():
    with DB_LOCK:
        cx = sqlite3.connect(router_db_path(), timeout=10)
        cx.row_factory = sqlite3.Row
        cx.execute('PRAGMA foreign_keys=ON')
        try:
            yield cx
            cx.commit()
        finally:
            cx.close()


def setting(key, default=''):
    with db() as cx:
        row = cx.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
    return row['value'] if row else default


def save_settings(**values):
    with db() as cx:
        for key, val in values.items():
            cx.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                       (key, str(val)))


def session_secret():
    """No shared hard-coded secret or manual SESSION_SECRET needed."""
    override = os.getenv('SESSION_SECRET', '')
    if override:
        if len(override) < 32 or 'REPLACE' in override.upper():
            raise RuntimeError('SESSION_SECRET override must be at least 32 random characters')
        return override.encode()
    path = BASE / '.session-secret'
    if not path.exists():
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, 'w') as f:
                f.write(secrets.token_hex(32))
    return path.read_text().strip().encode()


def init_db():
    BASE.mkdir(parents=True, exist_ok=True)
    with db() as cx:
        cx.executescript('''
        CREATE TABLE IF NOT EXISTS router_registry (id TEXT PRIMARY KEY, name TEXT NOT NULL, cidrs TEXT NOT NULL);
        INSERT OR IGNORE INTO router_registry(id,name,cidrs) VALUES ('main','Router-01','');
        CREATE TABLE IF NOT EXISTS destination_feeds (name TEXT PRIMARY KEY, config TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0, last_success INTEGER NOT NULL DEFAULT 0, attempt INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'Not generated');
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS admins (username TEXT PRIMARY KEY, password_hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
        CREATE TABLE IF NOT EXISTS options (
          id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
          name TEXT NOT NULL, list_name TEXT NOT NULL UNIQUE, is_default INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS policies (
          principal TEXT PRIMARY KEY, can_change INTEGER NOT NULL DEFAULT 0,
          allowed TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS user_defaults (
          principal TEXT PRIMARY KEY REFERENCES policies(principal) ON DELETE CASCADE,
          group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS session_selections (
          principal TEXT NOT NULL, ip TEXT NOT NULL, session_id TEXT NOT NULL DEFAULT '',
          selected TEXT NOT NULL, PRIMARY KEY(principal,ip,session_id));
        CREATE TABLE IF NOT EXISTS selections (
          principal TEXT PRIMARY KEY, selected TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS audit (
          id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, actor TEXT NOT NULL,
          target TEXT NOT NULL, action TEXT NOT NULL, details TEXT NOT NULL);
        ''')
        if 'mode' not in {r['name'] for r in cx.execute('PRAGMA table_info(router_registry)')}:
            cx.execute("ALTER TABLE router_registry ADD COLUMN mode TEXT NOT NULL DEFAULT 'full'")
        if 'archived' not in {r['name'] for r in cx.execute('PRAGMA table_info(router_registry)')}:
            cx.execute("ALTER TABLE router_registry ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
        # Forward-compatible schema migration: preserve all existing groups and user choices.
        group_columns = {r['name'] for r in cx.execute('PRAGMA table_info(groups)')}
        if 'icon' not in group_columns:
            cx.execute("ALTER TABLE groups ADD COLUMN icon TEXT NOT NULL DEFAULT '🌐'")
        if 'password_hash' not in group_columns:
            cx.execute("ALTER TABLE groups ADD COLUMN password_hash TEXT NOT NULL DEFAULT ''")
        # Profile access is now controlled by per-username group permissions; no group passwords.
        cx.execute("UPDATE groups SET password_hash='' WHERE password_hash!=''")
        # Router endpoint may be supplied initially, everything else is configurable in the panel.
        initial = {
            'router_host': os.getenv('MIKROTIK_HOST','192.168.88.1'),
            'router_port': os.getenv('MIKROTIK_PORT','443'),
            'router_user': os.getenv('MIKROTIK_USERNAME',''),
            'router_pass': os.getenv('MIKROTIK_PASSWORD',''),
            'router_verify_tls': os.getenv('MIKROTIK_VERIFY_TLS','true').lower(),
        }
        for k, v in initial.items():
            cx.execute('INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)', (k, v))
        if ROUTER_ID.get()=='main' and not cx.execute('SELECT 1 FROM admins').fetchone():
            admin_name = os.getenv('ADMIN_USER','admin')
            admin_password = os.getenv('ADMIN_PASSWORD','')
            if admin_password:
                if 'REPLACE' in admin_password.upper():
                    raise RuntimeError('ADMIN_PASSWORD override must not use the placeholder value')
                cx.execute('INSERT INTO admins VALUES (?,?)', (admin_name,password_hash(admin_password)))
            else:
                print('First run: open the web panel to create the administrator password.',flush=True)
        # New installations start with a real selectable default address list.
        if not cx.execute('SELECT 1 FROM groups').fetchone():
            cx.execute("INSERT INTO groups(name) VALUES('Default')")
            cx.execute("INSERT INTO groups(name) VALUES('VPN')")
            cx.execute("INSERT INTO groups(name) VALUES('Iran')")
            default_group = cx.execute("SELECT id FROM groups WHERE name='Default'").fetchone()['id']
            cx.execute('INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,1)',
                       (default_group,'Default','EMS-DEFAULT'))
        # Migration from v0.1: retain configured defaults; seed one if none exists.
        if not cx.execute('SELECT 1 FROM options WHERE is_default=1').fetchone():
            row = cx.execute("SELECT id FROM groups WHERE name='Default'").fetchone()
            if row:
                group_id = row['id']
            else:
                group_id = cx.execute("INSERT INTO groups(name) VALUES('Default')").lastrowid
            existing = cx.execute("SELECT id FROM options WHERE list_name IN ('EMS-DEFAULT','RM-DEFAULT') ORDER BY CASE WHEN list_name='EMS-DEFAULT' THEN 0 ELSE 1 END LIMIT 1").fetchone()
            if existing:
                cx.execute('UPDATE options SET is_default=1 WHERE id=?',(existing['id'],))
            else:
                cx.execute('INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,1)',
                           (group_id,'Default','EMS-DEFAULT'))


def default_panel_source():
    # Never infer from the browser client's IP or the container bridge address.
    value = os.getenv('PANEL_API_SOURCE', '').strip()
    if value:
        try:
            net = ipaddress.IPv4Network(value, strict=False)
            if net.prefixlen and not net.is_loopback and not net.is_unspecified:
                return str(net)
        except ValueError:
            pass
    try:
        ip = ipaddress.IPv4Address(os.getenv('PANEL_BIND', ''))
        if not ip.is_loopback and not ip.is_unspecified and not ip.is_multicast:
            return str(ip) + '/32'
    except ValueError:
        pass
    return ''


def setup_pending():
    with admin_db() as cx:
        return not bool(cx.execute('SELECT 1 FROM admins LIMIT 1').fetchone())


def create_first_admin(password, confirm):
    if not 12 <= len(password) <= 256 or password != confirm or password == 'EMSebi-Setup-2026':
        raise ValueError('Choose a password of at least 12 characters and confirm it.')
    # The transaction and process lock prevent a second visitor replacing the first admin.
    digest = password_hash(password)
    with admin_db() as cx:
        cx.execute('BEGIN IMMEDIATE')
        if cx.execute('SELECT 1 FROM admins LIMIT 1').fetchone():
            return False
        cx.execute('INSERT INTO admins(username,password_hash) VALUES(?,?)',('admin',digest))
    return True


def router_bootstrap(config):
    """Generate only on an explicit authenticated request; never embed in ordinary settings HTML."""
    host=config['router_host']
    port=int(config['router_port'])
    user=config['router_user']
    password=config.get('router_pass','')
    group=config.get('router_api_group','ems-route-group')
    source=config.get('router_allow_source','')
    role=config.get('router_api_policy','write')
    scheme=config.get('router_scheme','https')
    name_re=r'[A-Za-z0-9][A-Za-z0-9_.-]{0,39}'
    if not (re.fullmatch(name_re,user) and re.fullmatch(name_re,group)):
        raise ValueError('Enter a valid dedicated RouterOS user and group')
    if user.casefold()=='admin' or group.casefold() in ('read','write','full'):
        raise ValueError('Use a dedicated API account and group; do not modify built-in accounts/groups')
    if not password or any(ord(c)<32 or ord(c)==127 for c in password):
        raise ValueError('Enter a valid API password')
    if not 1<=port<=65535 or scheme not in ('http','https') or role not in ('read','write'):
        raise ValueError('Invalid port, protocol or permission')
    if source:
        net=ipaddress.ip_network(source,strict=False)
        if net.version!=4 or net.prefixlen==0:
            raise ValueError('Invalid source network')
        source=str(net)
    q=unified.ros_quote
    policy='read,write,api,rest-api' if role=='write' else 'read,api,rest-api'
    service='www' if scheme=='http' else 'www-ssl'
    source_arg=' address='+source if source else ''
    lines=['# EMS Route Manager - run in WinBox Terminal as administrator',
           '# Review the chosen port and dedicated account. Existing firewall restrictions are unchanged.',
           '{',':local emsService [/ip service find where name='+q(service)+']',
           ':if ([:len $emsService] != 1) do={ :error "REST web service not found" }']
    if scheme=='https':
        try:
            ipaddress.ip_address(host)
            alt='IP:'+host
        except ValueError:
            alt='DNS:'+host
        lines += [
            ':local emsCert [/ip service get $emsService certificate]',
            ':if ([:tostr $emsCert] = "" || [:tostr $emsCert] = "none") do={',
            '  :if ([:len [/certificate find where name="EMS-REST-CA"]] = 0) do={',
            '    /certificate add name="EMS-REST-CA" common-name="EMS-REST-CA" key-size=2048 days-valid=3650 key-usage=key-cert-sign,crl-sign',
            '  }',
            '  :local emsCA [/certificate find where name="EMS-REST-CA"]',
            '  :if ([:len [/certificate get $emsCA fingerprint]] = 0) do={ /certificate sign EMS-REST-CA }',
            '  :if ([:len [/certificate get $emsCA fingerprint]] = 0) do={ :error "CA signing failed" }',
            '  /certificate set $emsCA trusted=yes',
            '  :if ([:len [/certificate find where name="EMS-REST-TLS"]] = 0) do={',
            '    /certificate add name="EMS-REST-TLS" common-name='+q(host)+' subject-alt-name='+q(alt)+' key-size=2048 days-valid=365 key-usage=digital-signature,key-encipherment,tls-server',
            '  }',
            '  :local emsTLS [/certificate find where name="EMS-REST-TLS"]',
            '  :if ([:len [/certificate get $emsTLS fingerprint]] = 0) do={',
            '    /certificate set $emsTLS common-name='+q(host)+' subject-alt-name='+q(alt)+' key-usage=digital-signature,key-encipherment,tls-server',
            '    /certificate sign EMS-REST-TLS ca=EMS-REST-CA',
            '  }',
            '  :if ([:len [/certificate get $emsTLS fingerprint]] = 0) do={ :error "TLS signing failed" }',
            '  /ip service set $emsService certificate=EMS-REST-TLS',
            '}',
            ':local emsAssigned [/ip service get $emsService certificate]',
            ':local emsAssignedID [/certificate find where name=$emsAssigned]',
            ':if ([:len $emsAssignedID] != 1) do={ :error "Assigned certificate not found" }',
            ':put ("EMS TLS fingerprint: " . [/certificate get $emsAssignedID fingerprint])']
    lines += [
        ':if ([:len [/user group find where name='+q(group)+']] = 0) do={',
        '  /user group add name='+q(group)+' policy='+policy,
        '} else={',
        '  /user group set [find where name='+q(group)+'] policy='+policy,
        '}',
        ':if ([:len [/user find where name='+q(user)+']] = 0) do={',
        '  /user add name='+q(user)+' group='+q(group)+' password='+q(password)+source_arg,
        '} else={',
        '  /user set [find where name='+q(user)+'] group='+q(group)+' password='+q(password)+source_arg,
        '}',
        '/ip service set $emsService port='+str(port)+' disabled=no',
        ':put "EMS REST API ready"', '}']
    return '\n'.join(lines)


def router_health():
    try:
        return json.loads(setting('router_health','{}'))
    except (ValueError,TypeError):
        return {}


def probe_router():
    previous=router_health()
    data={'status':'Pending','checked':int(time.time()),'identity':previous.get('identity','')}
    if setting('router_user') and setting('router_pass'):
        try:
            identity=router_request('GET','system/identity',timeout=3)
            if isinstance(identity,list):
                identity=identity[0] if identity else {}
            if not isinstance(identity,dict) or not identity.get('name'):
                raise ValueError('Invalid identity response')
            data.update(status='Connected',identity=str(identity['name'])[:200])
            try:
                resource=router_request('GET','system/resource',timeout=3)
                if isinstance(resource,list):
                    resource=resource[0] if resource else {}
                if isinstance(resource,dict):
                    for key in ('board-name','version','uptime','cpu-load'):
                        data[key]=str(resource.get(key,''))[:100]
            except Exception:
                pass
        except Exception as exc:
            message=str(exc)
            # Do not keep arbitrary router response bodies or credentials.
            if 'HTTP 401' in message or 'HTTP 403' in message:
                message='Authentication or permission denied (401/403)'
            elif 'TLS' in message:
                message='TLS handshake or certificate error'
            else:
                message='Router did not return a valid identity; check IP, port and connectivity'
            data.update(status='Disconnected',error=message)
    save_settings(router_health=json.dumps(data))
    return data


def health_worker(rid):
    with router_scope(rid), ROUTER_LOCK:
        if rid in {r['id'] for r in routers()}:
            probe_router()


def health_loop():
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        while True:
            try:
                list(pool.map(health_worker,[r['id'] for r in routers()]))
            except Exception:
                pass
            time.sleep(60)


def get_router_config():
    with db() as cx:
        vals = dict((r['key'], r['value']) for r in cx.execute('SELECT * FROM settings'))
    host = vals.get('router_host', '')
    if not host or '/' in host or '://' in host or '@' in host or any(c.isspace() for c in host):
        raise ValueError('Invalid router host')
    port = int(vals.get('router_port', '443'))
    if not 1 <= port <= 65535:
        raise ValueError('Invalid RouterOS port')
    return host, port


def router_ssl_context(ca_pem=''):
    context = ssl.create_default_context(cafile=ROUTER_CA_BUNDLE or None)
    if ca_pem:
        context.load_verify_locations(cadata=ca_pem)
    return context


def validate_router_ca(ca_pem):
    ca_pem = ca_pem.strip()
    if not ca_pem or len(ca_pem) > 16000 or not re.fullmatch(
            r'(?:-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----\s*)+', ca_pem):
        raise ValueError('Paste public CA certificate PEM only (no private key, maximum 16 KB)')
    try:
        router_ssl_context(ca_pem)
    except (ssl.SSLError, ValueError, OSError) as exc:
        raise ValueError('Invalid CA certificate PEM or CA bundle') from exc
    return ca_pem


def normalize_router_pin(value):
    pin = value.strip().replace(':','').lower()
    if not re.fullmatch(r'[0-9a-f]{64}', pin):
        raise ValueError('Enter the SHA-256 certificate fingerprint printed by the router (64 hex digits)')
    return pin


class PinnedRouterConnection(http.client.HTTPSConnection):
    def __init__(self, host, *args, fingerprint, **kwargs):
        self.fingerprint = normalize_router_pin(fingerprint)
        kwargs['context'] = ssl._create_unverified_context()
        super().__init__(host, *args, **kwargs)

    def connect(self):
        super().connect()
        actual = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
        if not hmac.compare_digest(actual, self.fingerprint):
            self.close()
            raise ssl.SSLCertVerificationError('Router certificate fingerprint mismatch; verify the new fingerprint directly on RouterOS')


class PinnedRouterHandler(urllib.request.HTTPSHandler):
    def __init__(self, fingerprint):
        super().__init__()
        self.fingerprint = fingerprint

    def https_open(self, req):
        def connection(host, **kwargs):
            return PinnedRouterConnection(host, fingerprint=self.fingerprint, **kwargs)
        return self.do_open(connection, req)


class RouterNoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def router_request(method, path, payload=None, timeout=8):
    deadline=USER_READ_DEADLINE.get()
    if deadline is not None:
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise TimeoutError('User page router lookup deadline exceeded')
        timeout=min(timeout,remaining)
    router_user = setting('router_user')
    router_pass = setting('router_pass')
    if not router_user or not router_pass:
        raise RuntimeError('Set the RouterOS API username and password in Admin > MikroTik connection')
    host, port = get_router_config()
    # No forwarding of arbitrary external URLs: paths are fixed in code, host admin-only.
    scheme = setting('router_scheme','https')
    if scheme not in ('http','https'):
        raise ValueError('Invalid RouterOS REST protocol')
    authority = f'[{host}]' if ':' in host and not host.startswith('[') else host
    url = f'{scheme}://{authority}:{port}/rest/{path}'
    content = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, method=method, data=content)
    req.add_header('Authorization', 'Basic ' + base64.b64encode(f'{router_user}:{router_pass}'.encode()).decode())
    req.add_header('Accept', 'application/json')
    if payload is not None:
        req.add_header('Content-Type', 'application/json')
    pin = setting('router_tls_pin','')
    if scheme == 'http':
        handler = urllib.request.HTTPHandler()
    elif pin:
        handler = PinnedRouterHandler(pin)
    elif setting('router_verify_tls','true').lower() in ('1','true','yes'):
        handler = urllib.request.HTTPSHandler(context=router_ssl_context(setting('router_ca_pem','')))
    else:
        handler = urllib.request.HTTPSHandler(context=ssl._create_unverified_context())
    # Avoid environment-derived HTTPS proxies: source IP should stay the container's.
    opener = urllib.request.build_opener(handler, urllib.request.ProxyHandler({}), RouterNoRedirect())
    try:
        with opener.open(req, timeout=timeout) as res:
            raw = res.read(2_000_000)
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read(200).decode(errors='replace')
        raise RuntimeError(f'RouterOS HTTP {exc.code}: {detail}') from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        reason = getattr(exc, 'reason', exc)
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise RuntimeError('TLS certificate verification failed: '+str(reason)+
                               '. Check the trusted fingerprint, router IP/DNS (SAN), time or public CA in Settings.') from exc
        if isinstance(reason, ssl.SSLError):
            raise RuntimeError('TLS handshake failed: '+str(reason)+
                               '. Check www-ssl, HTTPS port and signed server certificate with private key.') from exc
        raise RuntimeError(f'RouterOS connection failed: {exc}') from exc


def active_sessions():
    """Read active identities directly from router. Never trust usernames from browser."""
    if router_meta()['mode']!='full': return []
    ppp = router_request('GET', 'ppp/active')
    hotspot = router_request('GET', 'ip/hotspot/active')
    sessions = []
    for item in ppp or []:
        ip = normalize_address(item.get('address', ''))
        name = item.get('name', '')
        if ip and name:
            sessions.append({'principal':'ppp:'+name, 'ip':ip, 'name':name, 'kind':'OpenVPN / PPP', 'session_id':str(item.get('.id',''))})
    for item in hotspot or []:
        ip = normalize_address(item.get('address', ''))
        name = item.get('user') or item.get('name')
        if ip and name:
            sessions.append({'principal':'hotspot:'+name, 'ip':ip, 'name':name, 'kind':'HotSpot', 'session_id':str(item.get('.id',''))})
    meta=router_meta()
    if meta['cidrs']:
        nets=dst.networks(meta['cidrs'])
        sessions=[s for s in sessions if any(ipaddress.ip_address(s['ip']) in n for n in nets)]
    return sessions


def all_options():
    with db() as cx:
        return [dict(r) for r in cx.execute('''SELECT o.*,g.name group_name FROM options o JOIN groups g ON g.id=o.group_id ORDER BY g.id,o.id''')]



def all_groups():
    with db() as cx:
        groups = [dict(r) for r in cx.execute("SELECT id,name,icon,CASE WHEN password_hash!='' THEN 1 ELSE 0 END AS requires_password FROM groups ORDER BY id")]
        options = [dict(r) for r in cx.execute(
            'SELECT id,group_id,name,list_name,is_default FROM options ORDER BY group_id,id')]
    by_group = {}
    for option in options:
        by_group.setdefault(option['group_id'], []).append(option)
    for group in groups:
        group['options'] = by_group.get(group['id'], [])
        group['is_default'] = any(o['is_default'] for o in group['options'])
    return groups


def _remove_owned_address_list_records(removed_list_names):
    """Delete ONLY this application's records for address-lists being retired.
    Invoked before deleting rows in DB so removal cannot orphan live RouterOS entries.
    Caller holds ROUTER_LOCK.
    """
    names = set(removed_list_names)
    if not names:
        return 0
    entries = router_request('GET', 'ip/firewall/address-list') or []
    deleted = 0
    for entry in entries:
        if (entry.get('list') in names
                and str(entry.get('comment','')).startswith(('EMSebi:', 'RouteMgr:'))
                and not bool_ros(entry.get('dynamic','false'))):
            router_request('DELETE', 'ip/firewall/address-list/' + entry['.id'])
            deleted += 1
    return deleted


def save_group(name, list_names, group_id=None, require_password=None, new_password='', icon=None):
    """Create/edit one selectable route profile containing one or more lists."""
    name = name.strip()
    lists = [x.strip() for x in list_names if x.strip()]
    if not name or len(name) > 70:
        raise ValueError('Group name must contain 1-70 characters')
    if not lists or len(lists) > 30:
        raise ValueError('Enter 1-30 address lists')
    if len(set(lists)) != len(lists) or any(not VALID_LIST.fullmatch(x) for x in lists):
        raise ValueError('Duplicate or invalid address list name')
    with ROUTER_LOCK:
        if set(lists) & destination_reserved():
            raise ValueError('Destination list cannot be used as a source profile')
        with db() as cx:
            if group_id is not None:
                row = cx.execute('SELECT id,password_hash,icon FROM groups WHERE id=?',(group_id,)).fetchone()
                if not row:
                    raise ValueError('Group does not exist')
            else:
                row = None
            if require_password is None:
                require_password = bool(row['password_hash']) if row else False
            if icon is None:
                icon = row['icon'] if row else '🌐'
            icon = (icon or '🌐').strip()
            if not 1 <= len(icon) <= 16 or '<' in icon or '>' in icon:
                raise ValueError('Profile icon must be a short icon or emoji')
            if len(new_password) > 256:
                raise ValueError('Group password is too long')
            if require_password:
                if new_password:
                    profile_hash = password_hash(new_password)
                elif row and row['password_hash']:
                    profile_hash = row['password_hash']
                else:
                    raise ValueError('Set a password when enabling password protection')
            else:
                profile_hash = ''
            collision = cx.execute('SELECT id FROM groups WHERE name=? AND id!=?',
                                   (name, group_id or -1)).fetchone()
            if collision:
                raise ValueError('Group name already exists')
            conflicts = cx.execute('SELECT list_name FROM options WHERE group_id!=?',
                                   (group_id or -1,)).fetchall()
            if set(lists).intersection({r['list_name'] for r in conflicts}):
                raise ValueError('An address list belongs to another group')
            old_rows = ([dict(r) for r in cx.execute(
                'SELECT id,list_name,is_default FROM options WHERE group_id=?',(group_id,))]
                if group_id is not None else [])
            old_by_name = {r['list_name']:r for r in old_rows}
            removed_rows = [r for r in old_rows if r['list_name'] not in lists]
            old_ids = {r['id'] for r in old_rows}
            was_default = any(r['is_default'] for r in old_rows)
            has_any_default = bool(cx.execute(
                'SELECT 1 FROM options WHERE is_default=1').fetchone())
            # Cleanup must happen before DB mutations: failed API leaves configuration intact.
            _remove_owned_address_list_records([r['list_name'] for r in removed_rows])
            if group_id is None:
                group_id = cx.execute(
                    'INSERT INTO groups(name,icon,password_hash) VALUES(?,?,?)',
                    (name,icon,profile_hash)).lastrowid
            else:
                cx.execute('UPDATE groups SET name=?,icon=?,password_hash=? WHERE id=?',
                           (name,icon,profile_hash,group_id))
            if removed_rows:
                cx.executemany('DELETE FROM options WHERE id=?',
                               [(r['id'],) for r in removed_rows])
            added_ids = set()
            for list_name in lists:
                if list_name not in old_by_name:
                    oid = cx.execute(
                        'INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,?)',
                        (group_id,list_name,list_name,int(was_default or not has_any_default))
                    ).lastrowid
                    added_ids.add(oid)
            removed_ids = {r['id'] for r in removed_rows}
            if added_ids or removed_ids:
                for table,field in (('selections','selected'),('policies','allowed'),('session_selections','selected')):
                    rows = cx.execute(f'SELECT rowid AS row_key,{field} FROM {table}').fetchall()
                    for row in rows:
                        current = set(json.loads(row[field]))
                        belonged_to_group = bool(old_ids) and old_ids.issubset(current)
                        changed = current - removed_ids
                        if belonged_to_group:
                            changed.update(added_ids)
                        if changed != current:
                            cx.execute(f'UPDATE {table} SET {field}=? WHERE rowid=?',
                                       (json.dumps(sorted(changed)),row['row_key']))
        return group_id


def set_default_group(group_id):
    with db() as cx:
        if not cx.execute('SELECT 1 FROM options WHERE group_id=?',(group_id,)).fetchone():
            raise ValueError('Default group must contain an address list')
        cx.execute('UPDATE options SET is_default=0')
        cx.execute('UPDATE options SET is_default=1 WHERE group_id=?',(group_id,))


def delete_group(group_id):
    with ROUTER_LOCK:
        with db() as cx:
            old = [dict(r) for r in cx.execute(
                'SELECT id,list_name,is_default FROM options WHERE group_id=?',(group_id,))]
            if not cx.execute('SELECT 1 FROM groups WHERE id=?',(group_id,)).fetchone():
                raise ValueError('Group does not exist')
            fallback = cx.execute(
                'SELECT group_id FROM options WHERE group_id!=? ORDER BY id LIMIT 1',(group_id,)
            ).fetchone()
            if not fallback:
                raise ValueError('Cannot remove the last usable group')
            _remove_owned_address_list_records([r['list_name'] for r in old])
            removed_ids = {r['id'] for r in old}
            cx.execute('DELETE FROM groups WHERE id=?',(group_id,))
            for table,field in (('selections','selected'),('policies','allowed'),('session_selections','selected')):
                for row in cx.execute(f'SELECT rowid AS row_key,{field} FROM {table}').fetchall():
                    current = set(json.loads(row[field]))
                    new = current - removed_ids
                    if current != new:
                        cx.execute(f'UPDATE {table} SET {field}=? WHERE rowid=?',
                                   (json.dumps(sorted(new)),row['row_key']))
            if any(r['is_default'] for r in old):
                cx.execute('UPDATE options SET is_default=1 WHERE group_id=?',
                           (fallback['group_id'],))


def get_policy(principal):
    with db() as cx:
        row = cx.execute('SELECT * FROM policies WHERE principal=?', (principal,)).fetchone()
    return {'can_change':bool(row['can_change']),'allowed':json.loads(row['allowed'])} if row else {'can_change':False,'allowed':[]}


def user_principal(username, service='ppp'):
    """Map a typed MikroTik username to the existing PPP/HotSpot policy key."""
    if service not in ('ppp','hotspot'):
        raise ValueError('Unsupported connection type')
    username = username.strip()
    if not re.fullmatch(r'[^\s:]{1,100}', username):
        raise ValueError('Username must be 1-100 characters without spaces')
    return service + ':' + username


def save_user_groups(principal, group_ids, default_group_id=None):
    if not re.fullmatch(r'(ppp|hotspot):[^\s:]{1,100}', principal):
        raise ValueError('Invalid MikroTik user identity')
    groups = [g for g in all_groups() if g['options']]
    group_by_id = {g['id']:g for g in groups}
    ids = set(group_ids)
    if not ids.issubset(group_by_id):
        raise ValueError('Unknown or empty group')
    if default_group_id not in (None,0) and default_group_id not in group_by_id:
        raise ValueError('Unknown default profile')
    allowed_options = sorted({o['id'] for g in groups if g['id'] in ids for o in g['options']})
    with ROUTER_LOCK, db() as cx:
        cx.execute('INSERT INTO policies(principal,can_change,allowed) VALUES(?,?,?) '
                   'ON CONFLICT(principal) DO UPDATE SET can_change=excluded.can_change,allowed=excluded.allowed',
                   (principal,int(bool(ids)),json.dumps(allowed_options)))
        old_default = cx.execute('SELECT group_id FROM user_defaults WHERE principal=?',(principal,)).fetchone()
        old_id = old_default['group_id'] if old_default else 0
        if default_group_id is not None:
            if default_group_id:
                cx.execute('INSERT INTO user_defaults VALUES(?,?) ON CONFLICT(principal) DO UPDATE SET group_id=excluded.group_id',(principal,default_group_id))
            else:
                cx.execute('DELETE FROM user_defaults WHERE principal=?',(principal,))
            if old_id != default_group_id:
                cx.execute('DELETE FROM selections WHERE principal=?',(principal,))
                cx.execute('DELETE FROM session_selections WHERE principal=?',(principal,))
    return allowed_options


def delete_user_groups(principal):
    if not re.fullmatch(r'(ppp|hotspot):[^\s:]{1,100}', principal):
        raise ValueError('Invalid MikroTik user identity')
    with ROUTER_LOCK, db() as cx:
        cx.execute('DELETE FROM policies WHERE principal=?',(principal,))
        cx.execute('DELETE FROM selections WHERE principal=?',(principal,))
        cx.execute('DELETE FROM session_selections WHERE principal=?',(principal,))


def selection_for(principal):
    """Unregistered usernames always follow global default; registered users retain last choice."""
    with db() as cx:
        defaults = [r['id'] for r in cx.execute('SELECT id FROM options WHERE is_default=1')]
        registered = cx.execute('SELECT 1 FROM policies WHERE principal=?',(principal,)).fetchone()
        if not registered:
            return defaults
        row = cx.execute('SELECT selected FROM selections WHERE principal=?', (principal,)).fetchone()
        if row:
            return json.loads(row['selected'])
        personal = [r['id'] for r in cx.execute('SELECT o.id FROM options o JOIN user_defaults d ON d.group_id=o.group_id WHERE d.principal=? ORDER BY o.id',(principal,))]
        return personal or defaults


def session_key(sess):
    return (sess['principal'],sess['ip'],str(sess.get('session_id','')))

def session_selection(sess):
    with db() as cx:
        row=cx.execute('SELECT selected FROM session_selections WHERE principal=? AND ip=? AND session_id=?',session_key(sess)).fetchone()
        if row:
            return json.loads(row['selected'])
    return selection_for(sess['principal'])

def set_session_profile(actor, principal, group_id, sessions, ip, privileged=False):
    """Only the selected active IP is changed. Siblings retain their effective profile."""
    with ROUTER_LOCK:
        own=[x for x in sessions if x['principal']==principal and x['ip']==ip]
        if len(own)!=1 or len({x['principal'] for x in sessions if x['ip']==ip})!=1:
            raise ValueError('No unique active connection for this address')
        sess=own[0]
        if privileged:
            group=next((g for g in all_groups() if g['id']==group_id and g['options']),None)
            if not group: raise ValueError('Profile not found')
            target=sorted(o['id'] for o in group['options'])
        else:
            target=authorize_profile(principal,group_id)
        old=session_selection(sess)
        siblings=[(session_key(x),session_selection(x)) for x in sessions if x['principal']==principal and x['ip']!=ip]
        try:
            result=reconcile_session(sess,target)
        except Exception:
            try: reconcile_session(sess,old)
            except Exception: pass
            raise
        with db() as cx:
            if privileged:
                cx.execute('INSERT OR IGNORE INTO policies(principal,can_change,allowed) VALUES(?,0,?)',(principal,'[]'))
            for key,choice in siblings:
                cx.execute('INSERT OR IGNORE INTO session_selections VALUES(?,?,?,?)',(*key,json.dumps(choice)))
            cx.execute('INSERT INTO session_selections VALUES(?,?,?,?) ON CONFLICT(principal,ip,session_id) DO UPDATE SET selected=excluded.selected',(*session_key(sess),json.dumps(target)))
            cx.execute('INSERT INTO selections VALUES(?,?) ON CONFLICT(principal) DO UPDATE SET selected=excluded.selected',(principal,json.dumps(target)))
        audit(actor,principal,'set_session_profile',{'ip':ip,'before':old,'after':target,'sync':result})
        return [result]

BACKUP_TABLES = {
    'groups': ('id','name','icon'),
    'options': ('id','group_id','name','list_name','is_default'),
    'policies': ('principal','can_change','allowed'),
    'user_defaults': ('principal','group_id'),
    'selections': ('principal','selected'),
}

def export_profile_backup():
    """Portable profile/permission snapshot; no administrator or router credentials."""
    with ROUTER_LOCK, db() as cx:
        cx.execute('BEGIN')
        result = {'format':'ems-route-profiles-v1',
                  'router':dict(cx.execute("SELECT key,value FROM settings WHERE key IN ('router_host','router_port')").fetchall())}
        if ROUTER_ID.get()!='main':
            result['router']['router_id']=ROUTER_ID.get()
        for table, fields in BACKUP_TABLES.items():
            result[table] = [dict(r) for r in cx.execute('SELECT '+','.join(fields)+' FROM '+table)]
    return result

def restore_profile_backup(raw):
    """Validate completely before replacing profile data in a single transaction."""
    if len(raw.encode('utf-8')) > 512_000:
        raise ValueError('Backup exceeds 512 KB')
    data = json.loads(raw)
    if not isinstance(data,dict) or set(data) != set(BACKUP_TABLES)|{'format','router'} or data['format']!='ems-route-profiles-v1':
        raise ValueError('Invalid profile backup format')
    host, port = get_router_config()
    expected_router={'router_host':host,'router_port':str(port)}
    if ROUTER_ID.get()!='main': expected_router['router_id']=ROUTER_ID.get()
    if data['router'] != expected_router:
        raise ValueError('Backup belongs to a different router endpoint')
    for table, fields in BACKUP_TABLES.items():
        rows=data[table]
        if not isinstance(rows,list) or len(rows)>10000 or any(not isinstance(r,dict) or set(r)!=set(fields) for r in rows):
            raise ValueError('Invalid backup table: '+table)
    def valid_id(v):
        return type(v) is int and 1 <= v <= 2147483647
    def text(v,limit):
        return isinstance(v,str) and 1 <= len(v) <= limit
    def unique(rows,key):
        vals=[r[key] for r in rows]
        if len(set(vals))!=len(vals):
            raise ValueError('Duplicate backup key: '+key)
    def identity(v):
        return isinstance(v,str) and re.fullmatch(r'(ppp|hotspot):[^\s:]{1,100}',v)
    groups=data['groups']
    if not groups or any(not valid_id(r['id']) or not text(r['name'],70) or not text(r['icon'],16) or any(c in r['icon'] for c in '<>') for r in groups):
        raise ValueError('Invalid group in backup')
    unique(groups,'id'); unique(groups,'name')
    gids={r['id'] for r in groups}
    opts=data['options']
    if not opts or any(not valid_id(r['id']) or not valid_id(r['group_id']) or r['group_id'] not in gids or not text(r['name'],100) or not isinstance(r['list_name'],str) or not VALID_LIST.fullmatch(r['list_name']) or type(r['is_default']) is not int or r['is_default'] not in (0,1) for r in opts):
        raise ValueError('Invalid address list in backup')
    unique(opts,'id'); unique(opts,'list_name')
    if {r['list_name'] for r in opts} & destination_reserved():
        raise ValueError('Backup conflicts with destination lists')
    if not any(r['is_default'] for r in opts):
        raise ValueError('A global default is required')
    oids={r['id'] for r in opts}
    usable={r['group_id'] for r in opts}
    for table,field in (('policies','allowed'),('selections','selected')):
        for r in data[table]:
            if not identity(r['principal']) or not isinstance(r[field],str):
                raise ValueError('Invalid user record')
            ids=json.loads(r[field])
            if not isinstance(ids,list) or any(not valid_id(v) or v not in oids for v in ids) or len(set(ids))!=len(ids):
                raise ValueError('Invalid option references')
            if table=='policies' and (type(r['can_change']) is not int or r['can_change'] not in (0,1)):
                raise ValueError('Invalid permission')
        unique(data[table],'principal')
    principals={r['principal'] for r in data['policies']}
    for r in data['user_defaults']:
        if not identity(r['principal']) or r['principal'] not in principals or not valid_id(r['group_id']) or r['group_id'] not in usable:
            raise ValueError('Invalid personal default')
    unique(data['user_defaults'],'principal')
    with ROUTER_LOCK, db() as cx:
        cx.execute('BEGIN IMMEDIATE')
        for table in reversed(BACKUP_TABLES):
            cx.execute('DELETE FROM '+table)
        for table,fields in BACKUP_TABLES.items():
            cx.executemany('INSERT INTO '+table+' ('+','.join(fields)+') VALUES ('+','.join('?' for _ in fields)+')',
                           [tuple(r[k] for k in fields) for r in data[table]])
    return {k:len(data[k]) for k in BACKUP_TABLES}

def audit(actor, target, action, details):
    with db() as cx:
        cx.execute('INSERT INTO audit(ts,actor,target,action,details) VALUES(?,?,?,?,?)',
                   (int(time.time()), actor, target, action, json.dumps(details,ensure_ascii=False)))
        # Cap audit history to avoid unbounded SQLite growth on flash-constrained devices.
        cx.execute('DELETE FROM audit WHERE id <= (SELECT COALESCE(MAX(id),0) - 3000 FROM audit)')


def authorize_profile(principal, group_id, password='', ip=''):
    """Only explicitly granted username + group IDs may switch route profiles."""
    group = next((g for g in all_groups() if g['id'] == group_id), None)
    if not group or not group['options']:
        raise ValueError('Profile not found')
    policy = get_policy(principal)
    target = {o['id'] for o in group['options']}
    if not policy['can_change'] or not target.issubset(set(policy['allowed'])):
        raise PermissionError('This profile is unavailable to your account')
    return sorted(target)


def select_profile(actor, principal, group_id, password, sessions, ip):
    """Switch exactly one profile: old app-owned list entries are removed."""
    return set_session_profile(actor,principal,group_id,sessions,ip)


def reconcile_session(sess, selected):
    if router_meta()['mode']!='full': raise PermissionError('Destination-only router')
    """Only add/remove records with the exact app ownership comment.
    Do not delete PPP-created dynamic or manually owned address-list entries.
    """
    ip = sess['ip']
    principal = sess['principal']
    opts = all_options()
    chosen = {o['list_name'] for o in opts if o['id'] in selected}
    managed_names = {o['list_name'] for o in opts}
    marker = 'EMSebi:' + principal
    # Legacy RouteMgr comments remain recognized until their records naturally expire;
    # do not rewrite or duplicate existing RouterOS membership on upgrade.
    own_markers = {marker, 'RouteMgr:' + principal}
    with ROUTER_LOCK:
        entries = router_request('GET', 'ip/firewall/address-list') or []
        matching = [e for e in entries if normalize_address(e.get('address','')) == ip
                    and (e.get('list') in managed_names or e.get('comment') in own_markers)]
        removed, added, conflicts = [], [], []
        for entry in matching:
            if (entry.get('comment') in own_markers and entry['list'] not in chosen
                    and not bool_ros(entry.get('dynamic','false'))):
                router_request('DELETE', 'ip/firewall/address-list/'+entry['.id'])
                removed.append(entry['list'])
        for name in chosen:
            present = [e for e in matching if e['list'] == name
                       and not (e.get('comment') in own_markers and name in removed)]
            if not present:
                router_request('PUT', 'ip/firewall/address-list',
                               {'list':name,'address':ip,'comment':marker})
                added.append(name)
            elif any(e.get('comment') not in own_markers for e in present):
                conflicts.append(name)
        # Overlapping entries from PPP or manual config will not be silently deleted.
        for entry in matching:
            if entry['list'] not in chosen and entry.get('comment') not in own_markers:
                conflicts.append(entry['list'])
    return {'added':added,'removed':removed,'unmanaged_overlap':sorted(set(conflicts))}


def apply_for_principal(principal, sessions):
    with ROUTER_LOCK:
        target = [s for s in sessions if s['principal'] == principal]
        return [reconcile_session(s, session_selection(s)) for s in target]


def reconcile_all():
    """Periodically bootstrap defaults, reapply saved choices, and purge stale
    records after disconnect/IP reassignment. Only app-owned records are purged.
    """
    if router_meta()['mode']!='full': return 0
    opts = all_options()
    if not opts:
        return 0
    sessions = active_sessions()
    current = {(s['principal'],s['ip']) for s in sessions}
    active_keys={session_key(s) for s in sessions}
    managed_names = {o['list_name'] for o in opts}
    with ROUTER_LOCK:
        with db() as cx:
            for row in cx.execute('SELECT principal,ip,session_id FROM session_selections').fetchall():
                key=tuple(row)
                if key not in active_keys:
                    cx.execute('DELETE FROM session_selections WHERE principal=? AND ip=? AND session_id=?',key)
        records = router_request('GET', 'ip/firewall/address-list') or []
        for e in records:
            comment = e.get('comment','')
            ip = normalize_address(e.get('address',''))
            owner = next((prefix for prefix in ('EMSebi:', 'RouteMgr:')
                          if comment.startswith(prefix)), None)
            if (owner is not None
                    and (comment[len(owner):], ip) not in current
                    and not bool_ros(e.get('dynamic','false'))):
                router_request('DELETE','ip/firewall/address-list/'+e['.id'])
    # Ambiguous live addresses must not be assigned by background reconciliation.
    counts = {}
    for sess in sessions: counts[sess['ip']]=counts.get(sess['ip'],0)+1
    unique=[sess for sess in sessions if counts[sess['ip']]==1]
    for principal in sorted({s['principal'] for s in unique}):
        apply_for_principal(principal,unique)
    return len(unique)


def legacy_poll_loop():
    # Avoid flooding logs with identical errors while the router is not configured.
    previous_status = None
    while True:
        try:
            if not setting('router_user') or not setting('router_pass'):
                status = 'waiting-for-credentials'
                if status != previous_status:
                    print('RouterOS sync paused: configure credentials under Admin > MikroTik connection.', flush=True)
            else:
                reconcile_all()
                status = None
                if previous_status is not None:
                    print('RouterOS sync ready.', flush=True)
        except Exception as exc:
            status = str(exc)
            if status != previous_status:
                print('Background sync warning:', status, flush=True)
        previous_status = status
        time.sleep(30)


def set_selection(actor, principal, chosen_ids, sessions, privileged=False, register=False):
    with ROUTER_LOCK:
        return _set_selection(actor, principal, chosen_ids, sessions, privileged, register)


def _set_selection(actor, principal, chosen_ids, sessions, privileged=False, register=False):
    valid = {o['id'] for o in all_options()}
    if not set(chosen_ids).issubset(valid):
        raise ValueError('Unknown selection')
    # Load current membership first: fixed/uneditable entries must survive user changes.
    old = selection_for(principal)
    if not privileged:
        policy = get_policy(principal)
        edited_ids = set(chosen_ids) ^ set(old)
        if not policy['can_change'] or not edited_ids.issubset(set(policy['allowed'])):
            raise PermissionError('Selection not permitted')
    # Apply to router first, persist choice only after successful change.
    # Reconcile based on desired selection before updating DB.
    online = [s for s in sessions if s['principal'] == principal]
    if not online:
        raise ValueError('User is offline')
    try:
        results = [reconcile_session(s, chosen_ids) for s in online]
    except Exception:
        # Best-effort rollback if partial write occurred; don't persist bad state.
        for s in online:
            try: reconcile_session(s, old)
            except Exception: pass
        raise
    with db() as cx:
        if register:
            cx.execute('INSERT OR IGNORE INTO policies(principal,can_change,allowed) VALUES(?,0,?)',(principal,'[]'))
        cx.execute('INSERT INTO selections(principal,selected) VALUES(?,?) ON CONFLICT(principal) DO UPDATE SET selected=excluded.selected', (principal, json.dumps(sorted(chosen_ids))))
        cx.execute('DELETE FROM session_selections WHERE principal=?',(principal,))
    audit(actor, principal, 'set_selection', {'before':old,'after':chosen_ids,'sync':results})
    return results


EMS_THEME_CSS = "\n.lang-switch {\n  direction:ltr; display:inline-flex;gap:2px;padding:3px;\n  border:1px solid rgba(160,179,228,.23);border-radius:999px;\n  background:rgba(61,74,111,.22);vertical-align:middle;\n}\n.lang-switch button, button[data-set-lang] {\n  min-width:38px;border:0!important;background:transparent!important;\n  box-shadow:none!important;color:#aab8d5!important;\n  border-radius:999px!important;padding:4px 10px!important;\n  font:700 11px/1.5 Tahoma,Arial,sans-serif!important;cursor:pointer;\n}\n.lang-switch button[aria-pressed=\"true\"] {\n  color:#fff!important;\n  background:linear-gradient(120deg,#307ee2,#7958e3)!important;\n  box-shadow:0 2px 9px rgba(86,108,225,.28)!important;\n}\n.nav-actions {display:flex;align-items:center;gap:9px;flex-wrap:wrap;}\nhtml[lang=\"en\"] body {font-family:Arial,\"Segoe UI\",sans-serif;}\nhtml[lang=\"en\"] .identity {direction:ltr;}\nhtml[lang=\"en\"] .online-user .meta {direction:ltr;}\nhtml[lang=\"en\"] .route-choice,html[lang=\"en\"] .profile-tile {text-align:left;}\nhtml[lang=\"en\"] .profile-form {direction:ltr;}\nhtml[lang=\"en\"] .route-choice .list-name {text-align:left;}\nhtml[lang=\"en\"] .user-meta {direction:ltr;}\n@media(max-width:450px) {\n  .nav-actions {gap:5px;}\n  .lang-switch button {min-width:33px;padding:4px 7px!important;}\n}\n" + "\n/* EMS original dark-glass theme: independent of external CDNs or font assets. */\n:root {\n  color-scheme: dark;\n  --ems-bg: #080b13;\n  --ems-surface: rgba(21, 26, 42, .88);\n  --ems-surface-alt: rgba(28, 34, 53, .95);\n  --ems-text: #eef2ff;\n  --ems-muted: #a4aec5;\n  --ems-stroke: rgba(175, 194, 245, .16);\n  --ems-blue: #60a5fa;\n  --ems-purple: #a78bfa;\n  --ems-green: #42d9a2;\n  color: var(--ems-text);\n  background: var(--ems-bg);\n}\nhtml { min-height: 100%; }\nbody {\n  color: var(--ems-text);\n  background:\n    radial-gradient(ellipse 62% 43% at 5% -12%,rgba(86,92,228,.24),transparent 90%),\n    radial-gradient(ellipse 55% 48% at 95% -14%,rgba(39,127,240,.17),transparent 90%),\n    linear-gradient(150deg,#080b13 0%,#101322 51%,#090d17 100%);\n  background-attachment: fixed;\n}\nbody::before {\n  content: \"\"; position: fixed; inset: 0; pointer-events: none; opacity: .17;\n  background-image: linear-gradient(rgba(188,201,255,.16) 1px,transparent 1px),\n                    linear-gradient(90deg,rgba(188,201,255,.16) 1px,transparent 1px);\n  background-size: 54px 54px;\n  mask-image: linear-gradient(to bottom,rgba(0,0,0,.7),transparent 80%);\n}\nmain, .shell { position: relative; z-index: 1; }\n.topbar {\n  background: rgba(17,23,38,.56); border: 1px solid rgba(148,169,215,.12);\n  border-radius: 18px; padding: 11px 14px; backdrop-filter: blur(12px);\n}\n.logo {\n  background: linear-gradient(135deg,#277aff,#8156e6);\n  box-shadow: 0 6px 28px rgba(70,114,250,.24);\n  color: #fff; font-weight: 800; letter-spacing: -.6px;\n}\n.brand, .brand-name { color: #f5f7ff; }\n.topbar .brand {\n  font-weight: 800; background: linear-gradient(95deg,#d9e9ff,#b7b1ff);\n  background-clip: text; -webkit-background-clip: text; color: transparent;\n}\nh1, h2, h3, strong { color: #eef2ff; }\nh1 { letter-spacing: -.5px; }\n.eyebrow { color: #92baff; }\n.muted, .user-meta, .user-meta code, .selector-head p,\n.footer-note, .online-user .meta, .online-user .permitted,\n.empty-state, .profile-empty { color: var(--ems-muted); }\n.user-meta strong { color: #f8faff; }\na { color: #91bcff; }\na:hover { color: #c0b6ff; }\n.admin-link {\n  background: rgba(48,58,86,.34); color: #c4d1ed;\n  border: 1px solid var(--ems-stroke); border-radius: 12px;\n}\n.admin-link:hover { background: rgba(71,86,132,.42); border-color: #7aa7ff; color: #fff; }\n.card, details.card, .profile-empty {\n  position: relative;\n  background: linear-gradient(160deg,rgba(34,39,61,.91),rgba(17,21,35,.95));\n  border: 1px solid var(--ems-stroke);\n  border-radius: 20px;\n  box-shadow: 0 15px 42px rgba(0,0,0,.18), inset 0 1px 0 rgba(255,255,255,.035);\n}\n.hero, .user-summary {\n  background:\n    radial-gradient(ellipse at 0% 0%,rgba(80,106,205,.13),transparent 60%),\n    linear-gradient(145deg,rgba(34,41,69,.93),rgba(17,21,37,.94));\n  border-color: rgba(132,163,241,.21);\n}\n.pill, .route-state {\n  background: rgba(95,117,172,.15); color: #c8d6f0;\n  border: 1px solid rgba(171,193,245,.12);\n}\n.live {\n  background: rgba(39,192,133,.13); color: #85f0c3; border-color: rgba(75,220,155,.24);\n}\n.notice { background: rgba(56,111,203,.17); color: #bad5ff; border: 1px solid rgba(92,159,251,.25); }\n.success-notice { background: rgba(39,154,112,.17); color: #8cebc0; border: 1px solid rgba(70,221,164,.25); }\n.warning-notice { background: rgba(164,108,28,.18); color: #ffdea0; border: 1px solid rgba(241,173,62,.29); }\n.user-meta strong { color: #fff; }\n.active-summary, .active-item {\n  background: rgba(37,160,112,.14); border: 1px solid rgba(62,225,153,.30);\n  color: #a7f6cc; box-shadow: inset 0 1px 0 rgba(159,255,213,.05);\n}\n.active-summary strong { color: #d2ffe7; }\n.profile-tile, .route-choice {\n  color: var(--ems-text); background: linear-gradient(155deg,rgba(40,49,80,.69),rgba(23,29,49,.87));\n  border: 1px solid rgba(137,162,222,.20);\n  border-radius: 18px;\n  box-shadow: 0 7px 25px rgba(0,0,0,.16), inset 0 1px 0 rgba(255,255,255,.045);\n  transition: background .2s,border-color .2s,box-shadow .2s,transform .2s;\n}\nbutton.profile-tile:hover, .route-choice:hover:not(:disabled) {\n  color: #fff; background: linear-gradient(155deg,rgba(50,67,111,.88),rgba(35,39,78,.95));\n  border-color: rgba(127,167,255,.72); box-shadow: 0 8px 26px rgba(56,104,225,.18);\n  transform: translateY(-2px);\n}\n.profile-tile .tile-icon {\n  background: linear-gradient(145deg,rgba(83,130,248,.21),rgba(146,106,242,.14));\n  border: 1px solid rgba(144,168,246,.15);\n}\n.profile-tile .tile-name { color: #edf2ff; }\n.profile-tile.is-active, .route-choice.selected {\n  background: linear-gradient(155deg,rgba(33,113,92,.36),rgba(23,69,69,.34));\n  border: 2px solid rgba(72,225,157,.72);\n  box-shadow: 0 0 0 1px rgba(70,208,147,.08),0 8px 26px rgba(31,178,118,.11);\n}\n.profile-tile.is-active .tile-icon, .tile-check, .selected .route-state {\n  background: rgba(61,218,149,.20); color: #bcffe1;\n}\n.profile-empty { border-style: dashed; }\n.profile-locked { background: var(--ems-surface); border-color: var(--ems-stroke); }\ninput[type=text],input[type=password],input[type=number],select,textarea {\n  color: #edf3ff; background: rgba(9,14,27,.77);\n  border: 1px solid rgba(140,163,214,.27);\n  border-radius: 11px; font: inherit;\n}\ninput::placeholder,textarea::placeholder { color: #76859f; }\ninput:focus,select:focus,textarea:focus {\n  outline: 2px solid rgba(111,159,250,.45); outline-offset: 0;\n  border-color: #7ba9ff;\n}\nselect option { background: #1b2338; color: #edf3ff; }\nlabel { color: #d6dff1; }\ninput[type=checkbox] { accent-color: #7d94f8; }\nbutton:not(.route-choice):not(.profile-tile) {\n  background: linear-gradient(110deg,#367bd8,#7157db);\n  color: #fff; border: 1px solid rgba(161,181,255,.19);\n  box-shadow: 0 4px 16px rgba(45,80,190,.14);\n}\nbutton:not(.route-choice):not(.profile-tile):hover {\n  filter: brightness(1.13); box-shadow: 0 7px 20px rgba(83,113,242,.22);\n}\nbutton.secondary, .profile-actions button.secondary,\n.profile-list-row button,.icon-presets button {\n  background: rgba(87,106,159,.19) !important;\n  color: #dae5ff !important; border: 1px solid rgba(140,164,227,.2) !important;\n  box-shadow: none;\n}\n.icon-presets button:hover { border-color: #8babff !important; background: rgba(105,116,202,.3) !important; }\n.permission-option {\n  background: rgba(70,84,125,.19); border-color: rgba(158,174,227,.18); color: #e0e8f8;\n}\n.permission-option:has(input:checked) {\n  background: rgba(79,102,189,.27); border-color: rgba(124,164,255,.56);\n}\n.permission-record,.online-user,td,th { border-color: rgba(150,172,221,.13); }\n.online-user .chosen { color: #7ee0b8; }\ndetails.card > summary { color: #ecf1ff; }\ndetails.card[open] { border-color: rgba(130,160,243,.34); }\n.profile-actions .danger-btn { background: rgba(177,61,91,.20) !important; color: #ffc2d1 !important; }\n.route-choice .list-name { color: #a0adca; }\n@media (max-width: 640px) {\n  .topbar { padding: 9px 10px; border-radius: 14px; }\n  .card { border-radius: 16px; }\n  .profile-tile { border-radius: 14px; }\n}\n@media (prefers-reduced-motion: reduce) {\n  *, *::before, *::after { transition-duration: 0.01ms !important; animation-duration: 0.01ms !important; }\n}\n"

EMS_LOGIN_THEME_CSS = "\n.login-language {display:flex;width:max-content;margin:0 auto 12px;gap:2px;padding:3px;\n background:rgba(73,89,139,.25);border:1px solid rgba(164,185,244,.22);\n border-radius:999px;direction:ltr;}\n.login-language button {width:auto!important;height:auto!important;margin:0!important;\n min-width:42px;padding:5px 11px!important;border:0!important;border-radius:999px!important;\n background:transparent!important;box-shadow:none!important;color:#adb9d0!important;\n font:700 11px/1.5 Tahoma,Arial,sans-serif!important;}\n.login-language button[aria-pressed=\"true\"] {\n background:linear-gradient(115deg,#317de4,#845dea)!important;color:#fff!important;\n}\n" + "\n:root { color-scheme: dark; color: #f1f5ff; background: #080b13; }\nbody {\n  color: #edf2ff;\n  background:\n    radial-gradient(ellipse at 8% 0%,rgba(76,87,222,.28),transparent 44%),\n    radial-gradient(ellipse at 90% 100%,rgba(67,126,235,.15),transparent 52%),\n    linear-gradient(155deg,#080b13,#121526 65%,#080b13);\n}\n.logo { background: linear-gradient(135deg,#3c85ec,#845ee7);box-shadow:0 9px 28px rgba(78,111,235,.25); }\n.brand-name { color:#f0f4ff; }\n.card {\n  background: linear-gradient(150deg,rgba(33,40,64,.97),rgba(16,20,35,.98));\n  border:1px solid rgba(157,178,235,.19);\n  box-shadow:0 24px 75px rgba(0,0,0,.30),inset 0 1px 0 rgba(255,255,255,.045);\n}\n.eyebrow { color:#94b8ff; }\nh1 { color:#f4f6ff; }\n.intro,.caption,.footer { color:#aab6d0; }\nlabel { color:#dbe4fa; }\ninput { background:rgba(7,13,27,.85); color:#f4f7ff;border-color:rgba(148,175,231,.28); }\ninput:focus { border-color:#87a9ff;box-shadow:0 0 0 3px rgba(91,135,237,.19); }\ninput::placeholder { color:#8593af; }\nbutton { background:linear-gradient(112deg,#337ee4,#7d59e4);box-shadow:0 9px 27px rgba(67,96,224,.19); }\nbutton:hover { background:linear-gradient(112deg,#4b93f7,#916df4); }\n.error { background:rgba(162,49,72,.18);color:#ffc0cb;border-color:rgba(223,96,122,.3); }\n.footer { border-color:rgba(150,172,220,.15); }\na { color:#a2c4ff; }\na:hover { color:#d5c5ff; }\n"

# Independent HTTPS IPv4 sources. The caller's browser, not this server, probes them.
PUBLIC_IP_SOURCES = ('https://api.ipify.org','https://ipv4.icanhazip.com','https://4.ident.me','https://api-ipv4.ip.sb')
PUBLIC_IP_JS = r"""'use strict';
(() => {
  const panel=document.querySelector('[data-public-ip-panel]');
  if(!panel)return;
  const values=[...document.querySelectorAll('[data-public-ip-value]')];
  const status=panel.querySelector('[data-ip-status]');
  const refresh=panel.querySelector('[data-ip-refresh]');
  const sources=[
    {name:'ipify',url:'https://api.ipify.org/?format=json',json:true},
    {name:'icanhazip',url:'https://ipv4.icanhazip.com/'},
    {name:'ident.me',url:'https://4.ident.me/'},
    {name:'IP.SB',url:'https://api-ipv4.ip.sb/ip'}
  ];
  let generation=0, controllers=new Set(), last='', phase='checking', stamp='', provider='';
  const en=()=>document.documentElement.lang==='en';
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  function paint(){
    const label=(fa,eng)=>en()?eng:fa;
    for(const node of values)node.textContent=last||'—';
    for(const node of document.querySelectorAll('[data-ip-internal-label]'))node.textContent=label('IP داخلی','Internal IP');
    for(const node of document.querySelectorAll('[data-ip-label]'))node.textContent=label('IP اینترنتی (IPv4)','Public IPv4');
    for(const node of document.querySelectorAll('[data-ip-after-label]'))node.textContent=label('IP اینترنتی پس از تغییر','Public IPv4 after change');
    refresh.textContent=label('بررسی مجدد','Refresh IP');
    const verified=label('آخرین بررسی موفق: ','Last successful check: ')+stamp+' · '+provider;
    status.textContent=phase==='checking'?(last?verified+' · '+label('در حال بررسی دوباره…','Rechecking…'):label('در حال بررسی IP خروجی…','Checking egress IP…')):
      phase==='failed'?label('دریافت IP ممکن نیست؛ دوباره تلاش کنید.','IP lookup unavailable; retry.'):
      phase==='stale'?verified+' · '+label('بررسی مجدد ناموفق بود','Latest recheck failed'):verified;
    panel.dataset.ipSource=provider;
  }
  function validIPv4(ip){
    if(typeof ip!=='string'||!/^(0|[1-9]\d{0,2})(\.(0|[1-9]\d{0,2})){3}$/.test(ip))return false;
    const [a,b,c,d]=ip.split('.').map(Number);
    return [a,b,c,d].every(x=>x<=255)&&a>0&&a<224&&a!==10&&a!==127&&!(a===169&&b===254)&&
      !(a===172&&b>=16&&b<=31)&&!(a===192&&b===168)&&!(a===100&&b>=64&&b<=127)&&!(a===198&&(b===18||b===19));
  }
  function cancel(){
    for(const controller of controllers)controller.abort();
    controllers.clear();
  }
  async function probe(source,controller){
    const timeout=setTimeout(()=>controller.abort(),4500);
    try{
      const response=await fetch(source.url+(source.url.includes('?')?'&':'?')+'_='+Date.now(),{
        mode:'cors',credentials:'omit',cache:'no-store',referrerPolicy:'no-referrer',redirect:'error',signal:controller.signal});
      if(!response.ok)throw Error('lookup failed');
      const raw=await response.text();
      if(raw.length>1024)throw Error('unexpected response');
      const ip=source.json?JSON.parse(raw).ip:raw.trim();
      if(!validIPv4(ip))throw Error('invalid IPv4');
      return {ip,source:source.name};
    }finally{clearTimeout(timeout);}
  }
  async function round(token,preferred){
    // Prefer the last successful source for a consistent destination, but
    // launch alternatives after a short stagger instead of serial timeouts.
    const ordered=[...sources].sort((a,b)=>Number(b.name===preferred)-Number(a.name===preferred));
    const local=new Set();
    let settled=false;
    try{
      return await Promise.any(ordered.map(async (source,index)=>{
        if(index)await sleep(index*350);
        if(settled||token!==generation)throw Error('cancelled');
        const controller=new AbortController();
        local.add(controller);controllers.add(controller);
        try{return await probe(source,controller);}
        finally{local.delete(controller);controllers.delete(controller);}
      }));
    }finally{
      settled=true;
      for(const controller of local)controller.abort();
    }
  }
  async function check(afterChange=false){
    const token=++generation;
    cancel();
    const preferred=provider;
    last='';stamp='';provider='';phase='checking';paint();
    let latestOK=false;
    const delays=afterChange?[400,1800,3500]:[0,1200,2500];
    for(const delay of delays){
      if(delay)await sleep(delay);
      if(token!==generation)return;
      try{
        const result=await round(token,provider||preferred);
        if(token!==generation)return;
        last=result.ip;provider=result.source;stamp=new Date().toLocaleTimeString();latestOK=true;
        paint();
        if(!afterChange)break;
      }catch(e){if(token!==generation)return;latestOK=false;}
    }
    if(token!==generation)return;
    phase=last?(latestOK?'ready':'stale'):'failed';paint();
  }
  refresh.addEventListener('click',()=>check(false));
  new MutationObserver(paint).observe(document.documentElement,{attributes:true,attributeFilter:['lang']});
  check(panel.dataset.publicIpPanel==='updated');
})();
"""

def render(body, title='انتخاب مسیر', message=''):
    """Shared shell: user route selection is the home page; admin sign-in is secondary."""
    notice = f'<div class="notice" role="status">{escape(message)}</div>' if message else ''
    is_admin = title == 'مدیریت'
    nav = '<a class="admin-link" href="/">بازگشت به انتخاب مسیر</a> · <a class="admin-link" href="/logout">خروج</a>' if is_admin else '<a class="admin-link" href="/login" aria-label="ورود مدیر">⚙ ورود مدیر</a>'
    script_tag = '<script src="/assets/admin.js" defer></script>' if is_admin else ''
    return f'''<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="color-scheme" content="dark light">
    <title>{escape(title)} | EMS Route Manager</title>
    <style>
    :root{{font-family:Tahoma,"Segoe UI",Arial,sans-serif;color:#17243d;background:#f3f6fb}}
    *{{box-sizing:border-box}}
    body{{margin:0;min-height:100vh;background:radial-gradient(ellipse at 8% 0%,#e7efff 0,transparent 35%),#f3f6fb;line-height:1.75}}
    main{{max-width:{'1050' if is_admin else '760'}px;margin:0 auto;padding:24px 17px 40px}}
    .topbar{{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:26px;flex-wrap:wrap}}
    .identity{{display:flex;align-items:center;gap:11px;direction:ltr}}
    .logo{{display:grid;place-items:center;width:38px;height:38px;background:#245bd2;color:white;border-radius:12px;font-weight:800;font-family:Arial,sans-serif;font-size:14px}}
    .ems-original-logo{{display:block;object-fit:contain;background:#fff;border-radius:8px;padding:3px;flex-shrink:0}}
    .brand{{font-size:14px;font-weight:750;color:#203652;letter-spacing:-.2px;direction:ltr}}
    .admin-link{{font-size:12px;text-decoration:none;color:#71819b;padding:7px 10px;border:1px solid #dfe7f3;border-radius:9px;background:#fff}}
    .admin-link:hover{{color:#245bd2;border-color:#a8c3f5}}
    h1{{font-size:25px;line-height:1.5;margin:0 0 6px}}
    h2{{font-size:16px;line-height:1.5;margin:0 0 12px}}
    h3{{font-size:14px;margin:12px 0 8px}}
    .card{{background:white;border:1px solid #e3eaf4;border-radius:18px;padding:21px;margin:14px 0;box-shadow:0 8px 30px #1d366a08}}
    .hero{{padding:24px 26px;background:linear-gradient(120deg,#fff,#f9fbff);border-color:#dce6f5}}
    .eyebrow{{color:#426caa;font-weight:700;font-size:12px;margin:0 0 7px}}
    .muted{{color:#718098;font-size:13px}}
    .notice{{padding:12px 15px;background:#e8f4fe;color:#245280;border-radius:11px;margin:14px 0;font-size:13px}}
    .success-notice{{padding:12px 15px;background:#e7f7ef;border:1px solid #d1eddf;color:#14613c;border-radius:11px;margin:14px 0;font-size:13px}}
    .warning-notice{{padding:12px 15px;background:#fff7eb;border:1px solid #f0e0c6;color:#815d24;border-radius:11px;margin:14px 0;font-size:13px}}
    .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:13px}}
    .row{{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap}}
    .pill{{display:inline-flex;align-items:center;gap:5px;border-radius:99px;padding:5px 12px;background:#eff3fa;color:#607089;font-size:12px}}
    .live{{background:#e7f7ee;color:#187446}}
    .route-group{{margin:24px 0 4px}}
    .profile-icon{{font-size:22px;vertical-align:middle;margin-left:5px}}
    .profile-locked{{border:1px solid #e3e8f2;border-radius:14px;padding:7px;background:#fff}}
    .profile-locked>.route-choice{{border:0;border-radius:8px;padding:8px;min-height:56px}}
    .profile-unlock{{margin:0 8px 8px}}
    .profile-unlock summary{{cursor:pointer;display:inline-block;padding:6px 12px;border-radius:9px;background:#fff0d9;color:#845400;font-size:12px;font-weight:700}}
    .profile-unlock form{{padding-top:13px}}.profile-unlock label{{font-size:12px;font-weight:700}}
    .profile-unlock input{{margin:5px 0 12px;max-width:100%}}
    .profile-unlock button{{font-size:12px}}
    .route-group h2{{margin:0 2px 10px;font-size:15px}}
    .route-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}}
    .route-form{{margin:0}}
    .route-choice{{display:flex;align-items:center;gap:10px;justify-content:space-between;width:100%;min-height:80px;padding:15px;text-align:right;background:#fff;border:1px solid #dfe7f2;color:#263850;border-radius:14px;cursor:pointer;font:inherit;transition:border-color .15s,background .15s}}
    .route-choice:hover:not(:disabled){{border-color:#7aa8e8;background:#f6faff}}
    .route-choice:focus-visible{{outline:3px solid #acc7ff;outline-offset:2px}}
    .route-choice.selected{{border:2px solid #2d9c69;background:#f2fcf6;padding:14px}}
    .route-choice:disabled{{cursor:default;opacity:.72}}
    .route-choice .name{{font-weight:700;font-size:14px;display:block}}
    .route-choice .list-name{{color:#8795aa;font-size:11px;display:block;direction:ltr;text-align:right}}
    .route-state{{font-size:11px;font-weight:700;white-space:nowrap;background:#f0f4fa;color:#667b98;padding:4px 9px;border-radius:20px}}
    .selected .route-state{{color:#16834e;background:#d8f4e3}}
    .active-path{{display:flex;flex-wrap:wrap;gap:8px;margin-top:13px}}
    .active-item{{padding:7px 12px;border-radius:10px;background:#e5f7ed;color:#196a41;font-size:12px;font-weight:700}}
    .empty-state{{padding:10px 0 6px;color:#79879b;font-size:14px}}
    /* Compact user selector: name/icon first, no RouterOS metadata clutter. */
    .user-summary{{display:flex;justify-content:space-between;align-items:center;gap:14px;padding:16px 20px;border-radius:17px}}
    .user-summary h1{{font-size:19px;line-height:1.4;margin:0 0 5px}}
    .user-summary .eyebrow{{margin:0 0 3px;font-size:11px}}
    .user-meta{{display:flex;flex-wrap:wrap;gap:5px 12px;align-items:center;color:#718098;font-size:12px}}
    .ip-refresh{{width:auto!important;min-height:0!important;padding:3px 9px!important;font-size:11px!important;margin:0!important}}
    [data-public-ip-panel]{{margin-top:7px}}
    [data-ip-status]{{flex-basis:100%}}
    .user-meta strong{{color:#17243d;font-size:13px}}
    .user-meta code{{color:#6b7994;font-family:ui-monospace,Consolas,monospace;font-size:12px}}
    .active-summary{{background:#e8f7ef;border:1px solid #c8ebd7;color:#1c7a4b;border-radius:11px;padding:8px 12px;display:flex;align-items:center;gap:8px;font-size:12px;white-space:nowrap}}
    .active-summary strong{{font-size:13px;max-width:150px;overflow:hidden;text-overflow:ellipsis}}
    .selector-head{{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:20px 2px 11px}}
    .selector-head h2{{font-size:16px;margin:0;line-height:1.5}}
    .selector-head p{{font-size:12px;color:#8a97a9;margin:0}}
    .profile-grid{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}}
    .profile-form{{margin:0;min-width:0}}
    .profile-tile{{position:relative;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;width:100%;height:107px;min-width:0;padding:12px 9px;border:1px solid #dfe7f1;border-radius:15px;background:#fff;color:#263850;text-align:center;font:inherit;box-shadow:0 4px 14px #29426509;transition:background .16s,border-color .16s,transform .16s,box-shadow .16s}}
    button.profile-tile{{cursor:pointer}}
    button.profile-tile:hover{{border-color:#8eb1ef;background:#f5f8ff;transform:translateY(-1px);box-shadow:0 6px 18px #245bd218}}
    button.profile-tile:focus-visible{{outline:3px solid #83b2ff;outline-offset:2px}}
    .profile-tile .tile-icon{{display:grid;place-items:center;width:39px;height:39px;border-radius:12px;background:#f0f5ff;font-size:23px;line-height:1;flex-shrink:0}}
    .profile-tile .tile-name{{font-size:13px;font-weight:700;line-height:1.45;overflow-wrap:anywhere;max-height:39px;overflow:hidden}}
    .profile-tile.is-active{{border:2px solid #39a26e;background:#f0fcf5;box-shadow:0 3px 14px #20955e12;padding:11px 8px}}
    .profile-tile.is-active .tile-icon{{background:#d8f4e3}}
    .tile-check{{position:absolute;top:6px;left:7px;background:#d8f4e3;color:#16834e;border-radius:20px;padding:1px 7px;font-size:10px;font-weight:700}}
    .profile-empty{{text-align:center;border:1px dashed #dce5f2;border-radius:13px;padding:22px;color:#8190a5;font-size:13px;background:#fff}}
    .footer-note{{font-size:11px;text-align:center;color:#9ba6b7;margin-top:27px}}
    @media(max-width:640px){{
      main{{padding:13px 12px 27px}}
      .topbar{{margin-bottom:16px;gap:8px}}
      .brand{{font-size:12px}}.logo{{width:32px;height:32px;border-radius:10px}}
      .admin-link{{font-size:11px;padding:6px 9px}}
      .user-summary{{padding:14px;align-items:flex-start;flex-direction:column;gap:10px}}
      .user-summary h1{{font-size:18px}}
      .active-summary{{max-width:100%;font-size:11px;padding:6px 10px}}
      .selector-head{{margin-top:17px}}
      .selector-head h2{{font-size:15px}}
      .selector-head p{{font-size:11px}}
      .profile-grid{{grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}}
      .profile-tile{{height:96px;border-radius:13px;padding:10px 7px;gap:7px}}
      .profile-tile .tile-icon{{width:35px;height:35px;font-size:21px;border-radius:11px}}
      .profile-tile .tile-name{{font-size:12px}}
    }}
    @media(max-width:410px){{.profile-grid{{grid-template-columns:repeat(2,minmax(0,1fr))}}.selector-head p{{display:none}}}}

    .online-list{{padding:0 20px}}.online-user{{display:flex;gap:12px;align-items:center;justify-content:space-between;border-bottom:1px solid #edf1f7;padding:12px 0;flex-wrap:wrap}}.online-user:last-child{{border-bottom:0}}.online-user strong{{font-size:13px}}.online-user .meta{{font-size:12px;color:#8290a5;direction:ltr}}.online-user .chosen{{font-size:12px;color:#317557}}.online-user .permitted{{font-size:11px;color:#8d99a9}}
    .icon-presets{{display:flex;gap:7px;flex-wrap:wrap;margin:4px 0 12px}}.icon-presets button{{display:grid;place-items:center;min-width:36px;height:34px;padding:4px!important;border-radius:9px!important;background:#edf3ff!important;color:#243e5f!important;font-size:21px!important;line-height:1!important}}
    .permission-checks{{display:flex;gap:10px;flex-wrap:wrap;margin:11px 0 17px}}.permission-option{{display:inline-flex;align-items:center;padding:9px 13px;background:#f5f8fe;border:1px solid #dfebfc;border-radius:10px;cursor:pointer;font-weight:700;font-size:13px}}.permission-record{{border-top:1px solid #e4eaf4;padding:13px 0}}.permission-record summary{{cursor:pointer;display:flex;gap:8px;align-items:center;flex-wrap:wrap}}.permission-record form{{margin:12px 0 0}}
    .profile-editor{{margin:8px 0 0}}.profile-lists{{display:grid;gap:9px;margin:11px 0}}.profile-list-row{{display:flex;align-items:center;gap:9px}}.profile-list-row input{{flex:1;min-width:0}}.profile-list-row button{{background:#edf2fc!important;color:#6a7c97!important;padding:8px 12px!important}}.subtle-form{{display:inline-block;margin:8px 0}}details.card>summary{{cursor:pointer;font-weight:700;font-size:15px}}details.card[open]>summary{{margin-bottom:13px}}.profile-label{{font-size:13px;font-weight:700}}.profile-actions{{display:flex;gap:9px;align-items:center;flex-wrap:wrap;margin-top:12px}}.profile-actions button.secondary{{background:#edf2fc;color:#2554a6}}.profile-actions .danger-btn{{background:#fff1f1!important;color:#b13333!important}}
    label{{display:block;padding:6px 0}}
    input[type=text],input[type=password],input[type=number],select{{box-sizing:border-box;padding:10px;border:1px solid #bcc7d4;border-radius:8px;width:100%;font-size:14px}}
    input[type=checkbox]{{margin:0 0 0 7px;width:17px;height:17px;vertical-align:middle}}
    button:not(.route-choice):not(.profile-tile){{border:0;border-radius:9px;padding:11px 19px;background:#2457ca;color:#fff;cursor:pointer;font-weight:bold}}
    button.secondary{{background:#e9effb;color:#1e3c7c}}
    table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{text-align:right;padding:9px;border-bottom:1px solid #edf0f4}}
    a{{color:#2457ca;text-decoration:none}}form.inline{{display:inline}}.danger{{color:#9f1239}}code{{direction:ltr;unicode-bidi:embed}}
    @media(max-width:540px){{main{{padding:17px 12px 30px}}.topbar{{margin-bottom:18px}}.hero{{padding:22px 18px}}h1{{font-size:22px}}.card{{padding:17px}}.route-grid{{grid-template-columns:1fr 1fr;gap:8px}}.route-choice{{min-height:82px;padding:11px;align-items:flex-start;flex-direction:column}}.route-choice.selected{{padding:10px}}.route-group{{margin-top:20px}}}}
    @media(max-width:360px){{.route-grid{{grid-template-columns:1fr}}}}
    {EMS_THEME_CSS}
    </style></head><body><main>
    <header class="topbar"><div class="identity"><img class="ems-original-logo" src="/assets/ems-logo.svg" alt="EMSebi" width="72" height="35"><span class="brand">EMS Route Manager</span></div><nav class="nav-actions"><div class="lang-switch" role="group" aria-label="Language"><button type="button" data-set-lang="fa" aria-pressed="true">FA</button><button type="button" data-set-lang="en" aria-pressed="false">EN</button></div>{nav}</nav></header>
    {notice}{body}<p class="footer-note">انتخاب مسیر · بدون نیاز به نام کاربری یا رمز جداگانه برای کاربران VPN</p><p class="footer-note"><small>EMSebi · Ebrahim Mamani · <a href="https://github.com/emsebi/MikroTik-Route-Manager" target="_blank" rel="noopener noreferrer">★ GitHub</a> · <a href="https://t.me/EMSebi" target="_blank" rel="noopener noreferrer">Telegram</a> · <a href="https://reymit.ir/EMSebi" target="_blank" rel="noopener noreferrer">Donate / حمایت</a></small></p>
    {script_tag}<script src="/assets/i18n.js" defer></script></main></body></html>'''

I18N_JS = "'use strict';\n/* EMS bilingual UI: never translate user-entered group names, IPs or credentials. */\n(() => {\n  const english={\"انصراف و بازگشت\":\"Cancel and return\",\"افزودن روتر جدید\":\"Add New Router\",\"تا زمان ذخیره، روتر فعلی و تنظیمات آن تغییر نمی‌کنند.\":\"The current router and its settings remain unchanged until you save.\",\"پروفایل‌ها\":\"Profiles\",\"پروفایل‌های روتر\":\"Router Profiles\",\"پروفایل‌ها و دسترسی کاربران فقط برای همین روتر ذخیره می‌شوند.\":\"Profiles and user permissions are saved only for this router.\",\"حذف روتر فقط مدیریت آن را متوقف می‌کند؛ اطلاعات قبلی و تنظیمات MikroTik حفظ می‌شوند. حداقل یک روتر باید باقی بماند.\":\"Removing a router stops management only; existing data and MikroTik settings are retained. At least one router must remain.\",\"برای جابه‌جایی IP کاربران یا ارسال مستقیم لیست مقصد، دسترسی REST روتر لازم است. برای تولید فایل ASN/CIDR و Fetch/Import هیچ IP، نام کاربری یا رمز روتر لازم نیست.\":\"Router REST credentials are needed to switch user IP lists or push destination lists directly. ASN/CIDR file exports and router-side Fetch/Import require no router IP or credentials.\",\"انتخاب روتر\":\"Select Router\",\"+ افزودن روتر جدید\":\"+ Add Router\",\"نام روتر\":\"Router Name\",\"حالت روتر\":\"Router Mode\",\"رنج کاربران IPv4 (CIDR) — در حالت Destination Only لازم نیست\":\"Client IPv4 CIDRs — not required in Destination Only\",\"تنظیمات روتر\":\"Router Setup\",\"افزودن روتر\":\"Add Router\",\"بکاپ و رویدادها\":\"Backup & Audit\",\"رویدادها\":\"Audit\",\"IPv4 · Telegram official CIDR / RIPEstat ASN. پوشش کامل برنامه‌ها تضمین نمی‌شود. نام مشترک یا مستقل وارد کنید.\":\"IPv4 · Official Telegram CIDR / RIPEstat ASN. Full app coverage is not guaranteed. Enter a shared or separate list name.\",\"بروزرسانی خودکار\":\"Automatic Updates\",\"ساعت\":\"Hours\",\"تغییر یا غیرفعال‌سازی سرویس و حذف Prefixهای قدیمی در لیست‌های همچنان فعال را تأیید می‌کنم.\":\"Confirm changes, disabled services and removal of stale prefixes from still-active lists.\",\"ذخیره مقصدها\":\"Save Destinations\",\"+ افزودن سرویس ASN دلخواه\":\"+ Add Custom ASN Service\",\"نام سرویس\":\"Service Name\",\"افزودن سرویس\":\"Add Service\",\"سرویس جدید ابتدا غیرفعال است؛ سپس آن را تیک بزنید و ذخیره کنید.\":\"New services start disabled; check the box and save to enable.\",\"بدون دسترسی REST یا ثبت روتر. فایل عمومی فقط شامل Prefix و نام Address List است. از HTTPS معتبر استفاده کنید.\":\"No REST access or router registration needed. Public files contain only prefixes and Address List names. Use trusted HTTPS.\",\"نام فایل\":\"File Name\",\"انتشار عمومی فایل و بروزرسانی خودکار هر ۲۴ ساعت\":\"Publish file publicly and refresh every 24 hours\",\"ذخیره فایل\":\"Save File\",\"توقف انتشار\":\"Stop Publishing\",\"پورت وب از منوی نصب روی میزبان تغییر می‌کند؛ تغییر NAT یا Port Forward بر عهده مدیر است.\":\"Change the published web port using the host installer menu; NAT and port forwarding remain the administrator's responsibility.\",\"ساخت رمز مدیر\":\"Create Admin Password\",\"راه‌اندازی اولیه\":\"First-time Setup\",\"فقط یک بار، رمز ورود مدیر را تعیین کنید.\":\"Set the administrator password once.\",\"رمزها باید یکسان و حداقل ۱۲ کاراکتر باشند.\":\"Passwords must match and contain at least 12 characters.\",\"تکرار رمز\":\"Confirm Password\",\"ثبت و ورود\":\"Save and Sign In\",\"پروفایل پیش‌فرض اختصاصی\":\"Personal Default Profile\",\"پیش‌فرض عمومی\":\"Global Default\",\"تغییر مسیر کاربر\":\"Change User Route\",\"اعمال مسیر\":\"Apply Route\",\"بکاپ\":\"Backup\",\"بکاپ پروفایل‌ها و کاربران\":\"Profile and user backup\",\"دانلود بکاپ\":\"Download backup\",\"بازیابی پروفایل‌ها\":\"Restore profiles\",\"فایل بکاپ JSON\":\"JSON backup file\",\"محتوای بکاپ\":\"Backup contents\",\"بازیابی بکاپ\":\"Restore backup\",\"انتخاب مسیر\":\"Choose Route\",\"مدیریت\":\"Administration\",\"ورود مدیریت\":\"Admin Login\",\"ورود مدیر\":\"Admin Login\",\"بازگشت به انتخاب مسیر\":\"Back to Route Selection\",\"خروج\":\"Log out\",\"ورود به حساب\":\"Sign In\",\"پنل مدیریت\":\"Admin Panel\",\"برای مدیریت گزینه‌های Address List و دسترسی کاربران وارد شوید.\":\"Sign in to manage address lists and user permissions.\",\"نام کاربری\":\"Username\",\"رمز عبور\":\"Password\",\"ورود به پنل مدیریت\":\"Sign In\",\"نام کاربری یا رمز عبور صحیح نیست.\":\"Incorrect username or password.\",\"رمز مدیریت\":\"Admin password\",\"فقط مدیریت Address List\":\"Address List Manager\",\"پنل انتخاب مسیر کاربران\":\"User Route Selection\",\"مسیر اینترنت\":\"Internet Route\",\"انتخاب مسیر اینترنت\":\"Choose Internet Route\",\"مدیریت مسیر کاربران\":\"User Route Management\",\"دسترسی انتخاب پروفایل بر اساس نام کاربری VPN/HotSpot تعریف می‌شود؛ برای گروه‌ها رمز جداگانه لازم نیست.\":\"Profile permissions are based on VPN/HotSpot usernames. No separate profile password is needed.\",\"ساخت گروه جدید\":\"Create Group\",\"نام گروه\":\"Group Name\",\"آیکن گروه\":\"Group Icon\",\"ایموجی را انتخاب یا داخل کادر Paste کنید\":\"Select an emoji or paste one\",\"نمونه آیکن‌ها\":\"Icon Presets\",\"انتخاب از روتر یا درج نام جدید\":\"Choose a router list or enter a new name\",\"+ افزودن Address List\":\"+ Add Address List\",\"ایجاد گروه\":\"Create Group\",\"پروفایل پیش‌فرض عمومی\":\"Global Default Profile\",\"ذخیره پیش‌فرض\":\"Save Default\",\"کاربران تعریف‌نشده از پیش‌فرض عمومی و کاربران تعریف‌شده از آخرین انتخاب خود استفاده می‌کنند.\":\"Unregistered users follow the global default; registered users keep their last choice.\",\"دسترسی کاربران\":\"User Permissions\",\"نام کاربر\":\"Username\",\"نوع اتصال\":\"Connection Type\",\"نام کاربری VPN یا HotSpot\":\"VPN or HotSpot username\",\"دسترسی به انتخاب گروه‌ها\":\"Allowed Profiles\",\"نام کاربر میکروتیک را بنویسید و گروه‌های قابل انتخاب را مشخص کنید. هیچ رمز جداگانه‌ای لازم نیست.\":\"Enter a MikroTik username and select its allowed profiles. No separate password is required.\",\"گروهی انتخاب نشود، کاربر اجازه تغییر مسیر ندارد.\":\"With no selected groups, the user cannot switch routes.\",\"ذخیره دسترسی کاربر\":\"Save Permissions\",\"دسترسی‌های ثبت‌شده\":\"Saved Permissions\",\"هنوز دسترسی اختصاصی برای هیچ کاربری ثبت نشده است.\":\"No user permissions have been configured.\",\"بدون دسترسی\":\"No Access\",\"ویرایش گروه‌های مجاز\":\"Edit Allowed Groups\",\"ذخیره تغییرات\":\"Save Changes\",\"حذف دسترسی کاربر\":\"Remove Permissions\",\"گروه‌های موجود · ویرایش یا حذف\":\"Existing Groups · Edit or Delete\",\"پیش‌فرض\":\"Default\",\"Address Listهای این گروه\":\"Address Lists in This Group\",\"ایموجی را اینجا Paste کنید\":\"Paste an emoji here\",\"حذف گروه\":\"Delete Group\",\"تنظیمات اتصال MikroTik\":\"MikroTik Connection Settings\",\"اتصال از طریق REST API است.\":\"Connected through REST API.\",\"IP یا DNS روتر\":\"Router IP or DNS\",\"پورت HTTPS REST\":\"HTTPS REST Port\",\"نام کاربری API روتر\":\"Router API Username\",\"رمز API روتر (خالی = بدون تغییر)\":\"Router API Password (blank = unchanged)\",\"بررسی گواهی HTTPS\":\"Verify HTTPS Certificate\",\"ذخیره اتصال\":\"Save Connection\",\"ساخت اسکریپت یوزر API میکروتیک\":\"Generate MikroTik API User Script\",\"گروه با دسترسی حداقلی و یک کاربر REST API می‌سازد. دستور را کپی کرده و روی ترمینال روتر اجرا کنید. رمز فقط در مرورگر پردازش می‌شود.\":\"Generates a least-privileged REST API group and user. Copy the script into the router terminal. The password stays in your browser.\",\"نام گروه در روتر\":\"Router Group Name\",\"نام کاربر در روتر\":\"Router Username\",\"رمز کاربر\":\"User Password\",\"نوع دسترسی\":\"Access Level\",\"فقط مشاهده\":\"Read Only\",\"مدیریت Address List (دسترسی Write در RouterOS)\":\"Manage Address Lists (RouterOS Write permission)\",\"فقط از IP پنل\":\"Panel IP Only\",\"ایجاد اسکریپت کانفیگ\":\"Generate Configuration Script\",\"خروجی قابل کپی\":\"Copyable Output\",\"کپی اسکریپت\":\"Copy Script\",\"با انتخاب «ایجاد اسکریپت»، دستورات RouterOS اینجا ساخته می‌شوند.\":\"Click Generate Configuration Script to create RouterOS commands.\",\"نکته: سطح write فقط برای Address List نیست و در RouterOS می‌تواند تنظیمات دیگری را نیز تغییر دهد؛ این حساب را صرفاً به IP پنل محدود کنید.\":\"Note: RouterOS Write permission is not limited to Address Lists. Restrict this account to the panel IP.\",\"کاربران آنلاین\":\"Online Users\",\"هر نام کاربری یک ردیف\":\"One row per username\",\"دسترسی\":\"Permissions\",\"تعریف نشده\":\"Not assigned\",\"گروه‌های مجاز\":\"Allowed Groups\",\"بدون پروفایل\":\"No Profile\",\"مسیر فعلی\":\"Current Route\",\"اتصال\":\"Connection\",\"تغییر رمز ورود مدیر فعلی\":\"Change Admin Password\",\"رمز فعلی\":\"Current Password\",\"رمز جدید\":\"New Password\",\"تغییر رمز\":\"Change Password\",\"رویدادهای اخیر\":\"Recent Events\",\"زمان\":\"Time\",\"مدیر/کاربر\":\"Admin/User\",\"هدف\":\"Target\",\"عملیات\":\"Action\",\"انتخاب مسیر · بدون نیاز به نام کاربری یا رمز جداگانه برای کاربران VPN\":\"Choose routes without an extra VPN user login\",\"برای مشاهده مسیرهای خود، ابتدا اتصال VPN یا HotSpot را برقرار کنید.\":\"Connect to VPN or HotSpot to see your routes.\",\"اتصال فعالی برای این دستگاه پیدا نشد.\":\"No active connection was found for this device.\",\"IP فعلی\":\"Current IP\",\"ارتباط با روتر برقرار نیست. لطفاً بعداً دوباره تلاش کنید. مدیر می‌تواند اتصال MikroTik را از بخش مدیریت بررسی کند.\":\"Router connection unavailable. Please try again later or ask your administrator to check MikroTik settings.\",\"امکان بررسی یا اعمال مسیر روی روتر وجود ندارد. مسیر فعال فعلاً قابل تأیید نیست.\":\"Cannot check or apply this route on the router. The active route could not be confirmed.\",\"کاربر:\":\"User:\",\"پروفایل فعلی\":\"Current Profile\",\"پروفایل تغییر کرد.\":\"Profile changed.\",\"✓ پروفایل تغییر کرد.\":\"✓ Profile changed.\",\"پروفایل‌های شما\":\"Your Profiles\",\"برای تغییر، یک گزینه را لمس کنید\":\"Tap a profile to switch\",\"پروفایل مجازی برای انتخاب ثبت نشده است.\":\"No selectable profile is configured.\",\"تداخل با تنظیمات دیگری در روتر وجود دارد. لطفاً به مدیر اطلاع دهید.\":\"Another router configuration conflicts with this profile. Please contact the administrator.\",\"خطا در اتصال\":\"Connection Error\",\"تغییر انجام نشد\":\"Change Failed\",\"بازگشت\":\"Back\",\"این روش انتخاب دیگر فعال نیست.\":\"This selection method is no longer available.\",\"هیچ گزینه قابل انتخابی برای این کاربر وجود ندارد.\":\"This user has no selectable profiles.\",\"✓ مسیر اینترنت تغییر کرد\":\"✓ Internet route changed\",\"رمز پروفایل صحیح نیست؛ مسیر قبلی حفظ شد.\":\"Wrong profile password. The previous route is unchanged.\",\"تلاش‌های ناموفق زیاد بوده است. پنج دقیقه بعد دوباره امتحان کنید.\":\"Too many failed attempts. Please try again in five minutes.\",\"نام گروه، نام کاربر، رمز یا IP مجاز نامعتبر است.\":\"Invalid group, username, password, or allowed IP.\",\"اسکریپت آماده شد؛ فقط روی روتر اجرا کنید.\":\"Script generated. Run it only on the intended router.\",\"اسکریپت کپی شد.\":\"Script copied.\",\"متن انتخاب شد؛ Ctrl+C را بزنید.\":\"Text selected; press Ctrl+C to copy.\",\"این پروفایل و لیست‌های آن حذف شوند؟\":\"Delete this profile and its lists?\",\"دسترسی ثبت‌شده این کاربر حذف شود؟\":\"Remove saved permissions for this user?\",\"حذف این لیست\":\"Remove this list\",\"مجاز\":\"Allowed\",\"محدود\":\"Restricted\",\"✅ اتصال به روتر برقرار است\":\"✅ Router connected\",\"❌ اتصال به روتر برقرار نیست\":\"❌ Router unavailable\",\"مدیریت مسیر\":\"Route Management\",\"فقط مشاهده اطلاعات\":\"View Only\",\"ذخیره\":\"Save\",\"فعال\":\"Active\",\"✓ فعال\":\"✓ Active\",\"فعال:\":\"Active:\",\"مسیر\":\"Route\",\"ایجاد\":\"Create\",\"ویرایش\":\"Edit\",\"حذف\":\"Delete\",\"اتصال MikroTik و ساخت کانفیگ REST API\":\"MikroTik REST Connection & Bootstrap\",\"یک‌بار اطلاعات روتر را وارد کنید؛ همین اطلاعات برای ذخیره اتصال و تولید اسکریپت استفاده می‌شود.\":\"Enter router settings once. The same values are used to save the connection and generate the script.\",\"پورت HTTPS / www-ssl\":\"HTTPS / www-ssl Port\",\"نام گروه REST API\":\"REST API Group Name\",\"میزان دسترسی\":\"Access Level\",\"خواندن و تغییر Address List\":\"Read and Modify Address Lists\",\"IP مجاز پنل (CIDR)\":\"Allowed Panel IP (CIDR)\",\"تولید اسکریپت کانفیگ روتر\":\"Generate Router Script\",\"اسکریپت RouterOS قابل کپی\":\"Copyable RouterOS Script\",\"از همین مشخصات، ساخت کاربر و گروه و فعال‌سازی www-ssl با پورت انتخابی تولید می‌شود.\":\"The script creates the API user and group and enables www-ssl on the selected port.\",\"اگر سرویس گواهی ندارد، CA و گواهی Server ساخته می‌شوند. پس از اجرا اثر انگشت SHA-256 نمایش‌داده‌شده در ترمینال را در فیلد Fingerprint وارد کنید؛ نیازی به انتقال فایل CA نیست. محدودیت IP سرویس WebFig دست‌نخورده می‌ماند؛ IP مجاز روی حساب API اعمال می‌شود. پورت انتخابی را با سرویس موجود تطبیق دهید و دسترسی را در فایروال محدود کنید. برای تولید اسکریپت رمز API را مجدداً وارد کنید.\":\"The script creates a TLS certificate only when www-ssl has none. It also restricts www-ssl by IP; incorrect values may block WebFig access. Re-enter your password to generate a script; saved passwords never return to the browser.\",\"اسکریپت با همین IP، پورت، کاربر و رمز ساخته شد؛ ابتدا تنظیمات را بررسی کنید.\":\"Script generated with the same IP, port, username and password. Review it before applying.\",\"IP/DNS روتر، پورت، نام گروه، کاربر، رمز یا IP مجاز پنل معتبر نیست.\":\"Router IP/DNS, port, group, user, password or allowed panel IP is invalid.\",\"مثلاً 10.1.1.5/32\":\"For example, 10.1.1.5/32\"};\n  const originalText=new WeakMap(),originalAttrs=new WeakMap();\n  const key='emsebi.language',attrs=['placeholder','aria-label','title'];\n  const skip=new Set(['SCRIPT','STYLE','NOSCRIPT','TEXTAREA','CODE','PRE']);\n  let language='fa';\n  function translate(str){\n    const s=str.trim();\n    if(english[s])return english[s];\n    let match=s.match(/^کاربران آنلاین \\((\\d+)\\)$/);\n    if(match)return 'Online Users ('+match[1]+')';\n    match=s.match(/^(.+?) · (\\d+) Address List$/);\n    if(match)return match[1]+' · '+match[2]+' Address Lists';\n    match=s.match(/^گروه‌های مجاز:\\s*(.*)$/);\n    if(match)return 'Allowed Groups: '+translate(match[1]);\n    match=s.match(/^مسیر فعلی:\\s*(.*)$/);\n    if(match)return 'Current Route: '+translate(match[1]);\n    match=s.match(/^کاربر:\\s*(.*)$/);\n    if(match)return 'User: '+match[1];\n    match=s.match(/^(\\d+) اتصال · (.*)$/);\n    if(match)return match[1]+' connections · '+match[2];\n    match=s.match(/^✅ اتصال به روتر برقرار است؛ (\\d+) نشست آنلاین$/);\n    if(match)return '✅ Router connected; '+match[1]+' active sessions';\n    return s;\n  }\n  function translateNode(node){\n    if(!node.parentElement || skip.has(node.parentElement.tagName) ||\n        node.parentElement.closest('[data-i18n-ignore]'))return;\n    if(!originalText.has(node))originalText.set(node,node.nodeValue);\n    const source=originalText.get(node),trimmed=source.trim();\n    if(!trimmed)return;\n    const next=language==='en'?translate(trimmed):trimmed;\n    const offset=source.indexOf(trimmed);\n    const result=source.slice(0,offset)+next+source.slice(offset+trimmed.length);\n    if(node.nodeValue!==result)node.nodeValue=result;\n  }\n  function translateAttrs(el){\n    let original=originalAttrs.get(el);\n    if(!original){original={};originalAttrs.set(el,original);}\n    for(const attr of attrs){\n      if(!el.hasAttribute(attr))continue;\n      if(!(attr in original))original[attr]=el.getAttribute(attr);\n      const next=language==='en'?translate(original[attr]):original[attr];\n      if(el.getAttribute(attr)!==next)el.setAttribute(attr,next);\n    }\n  }\n  function scan(){\n    if(!document.body)return;\n    const elements=[document.body,...document.body.querySelectorAll('*')];\n    for(const el of elements)translateAttrs(el);\n    const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);\n    let node;while((node=walker.nextNode()))translateNode(node);\n  }\n  function setLanguage(next){\n    language=next==='en'?'en':'fa';\n    document.documentElement.lang=language;\n    document.documentElement.dir=language==='en'?'ltr':'rtl';\n    try{localStorage.setItem(key,language);}catch(e){}\n    scan();\n    document.querySelectorAll('[data-set-lang]').forEach(btn=>{\n      btn.setAttribute('aria-pressed',String(btn.getAttribute('data-set-lang')===language));\n    });\n    if(window.parent!==window){\n      window.parent.postMessage({type:'mrm-hotspot-widget',\n        visible:!!document.querySelector('.profile'),\n        height:document.documentElement.scrollHeight},'*');\n    }\n  }\n  function start(){\n    let saved='fa';try{saved=localStorage.getItem(key)||'fa';}catch(e){}\n    const query=new URLSearchParams(location.search).get('lang');\n    if(query==='en'||query==='fa')saved=query;\n    setLanguage(saved);\n    document.addEventListener('click',event=>{\n      const button=event.target.closest('[data-set-lang]');\n      if(button)setLanguage(button.getAttribute('data-set-lang'));\n    });\n  }\n  if(document.readyState==='loading')\n    document.addEventListener('DOMContentLoaded',start,{once:true});\n  else start();\n})();\n"
ADMIN_JS = r"""
document.addEventListener('change',function(event){const field=event.target.closest('[data-backup-file]');if(!field||!field.files.length)return;const file=field.files[0];const target=document.getElementById('backup-json');if(!target)return;if(file.size>512000){target.value='';alert('Backup exceeds 512 KB');return;}const reader=new FileReader();reader.onload=()=>{target.value=String(reader.result);};reader.readAsText(file);});
function showAdminTab(name){if(!document.querySelectorAll)return;const panels=[...document.querySelectorAll('[data-admin-panel]')];if(name==='exports'&&!panels.some(p=>p.dataset.adminPanel==='exports'))name='destinations';if(!panels.some(p=>p.dataset.adminPanel===name))name=panels[0]?.dataset.adminPanel||'online';for(const p of panels)p.hidden=p.dataset.adminPanel!==name;for(const b of document.querySelectorAll('[data-admin-tab]'))b.setAttribute('aria-selected',String(b.dataset.adminTab===name));try{if(name!=='add-router')sessionStorage.setItem('ems-admin-tab',name)}catch(e){}}
let initialAdminTab='online';try{initialAdminTab=['#destinations','#exports','#settings','#profiles','#online','#backup'].includes(location.hash)?location.hash.slice(1):sessionStorage.getItem('ems-admin-tab')||'online'}catch(e){}showAdminTab(initialAdminTab);
window.addEventListener?.('hashchange',()=>{const name=location.hash.slice(1);if(['destinations','exports','settings','profiles','online','backup'].includes(name))showAdminTab(name);});
document.addEventListener('submit',event=>{
  const form=event.target;
  if(form.matches('[data-asn-delete]')){
    const name=form.dataset.asnDelete,en=document.documentElement.lang==='en';
    if(!window.confirm(en?'Remove the saved service '+name+'? RouterOS records and existing file feeds are unchanged.':'تعریف سرویس '+name+' حذف شود؟ رکوردهای روتر و فایل‌های خروجی قبلی تغییر نمی‌کنند.')){event.preventDefault();return;}
    form.elements.confirm_delete.value='1';return;
  }
  if(form.matches('[data-feed-delete]')){
    const name=form.dataset.feedDelete;
    const en=document.documentElement.lang==='en';
    if(!window.confirm(en?'Delete '+name+'.rsc and its saved configuration? RouterOS records are unchanged.':'فایل '+name+'.rsc و تنظیمات ذخیره‌شده آن حذف شوند؟ رکوردهای میکروتیک تغییر نمی‌کنند.')){event.preventDefault();return;}
    form.elements.confirm_delete.value='1';return;
  }
  if(form.matches('[data-feed-generate]')){
    const button=form.querySelector('button[type="submit"]');
    if(button){button.disabled=true;button.textContent=document.documentElement.lang==='en'?'Generating…':'در حال تولید…';}
    return;
  }
  if(!form.matches('[data-router-delete]'))return;
  const en=document.documentElement.lang==='en';
  const name=form.dataset.routerDelete;
  const message=en?'Remove '+name+' from the panel? Management stops, but local data and MikroTik settings are retained.':'روتر '+name+' از پنل حذف شود؟ مدیریت متوقف می‌شود؛ اطلاعات قبلی و تنظیمات میکروتیک حفظ می‌شوند.';
  if(!window.confirm(message)){event.preventDefault();return;}
  form.elements.confirm_delete.value='1';
});
function updateMappingConfirmation(){
  const f=document.querySelector('form[action="/admin/destinations/save"]');if(!f)return;
  const box=f.querySelector('[data-mapping-confirm]'),check=f.querySelector('[name="confirm_mapping"]');
  if(!box||!check)return;
  const changed=[...f.querySelectorAll('[data-saved-list]')].some(e=>e.dataset.savedList&&(!e.checked||f.elements['list_'+e.name.slice(7)].value.trim()!==e.dataset.savedList));
  box.hidden=!changed;check.required=!!changed;if(!changed)check.checked=false;
}
document.addEventListener('input',event=>{
  if(!event.target.matches('[data-asn-search]'))return;
  const query=event.target.value.trim().toLowerCase();
  const select=event.target.form.elements.library_key;
  for(const opt of select.options){if(opt.value)opt.hidden=!opt.textContent.toLowerCase().includes(query);}
  if(select.selectedOptions[0]?.hidden)select.value='';
});
document.addEventListener('change',event=>{
  if(!event.target.matches('[name="library_key"]'))return;
  const opt=event.target.selectedOptions[0];
  event.target.form.elements.address_list.value=opt?.dataset.list||'';
});
document.addEventListener('input',updateMappingConfirmation);
document.addEventListener('change',updateMappingConfirmation);
document.addEventListener('DOMContentLoaded',updateMappingConfirmation);
document.addEventListener('click', function(event) {
  if(unifiedClick(event))return;
  const jump=event.target.closest('[data-router-section]');
  if(jump){
    const target=new URL(jump.href,location.href);
    const current=new URL(location.href);
    if(target.pathname===current.pathname && target.searchParams.get('router')===document.querySelector('[data-current-router]')?.dataset.currentRouter && !current.searchParams.has('new') && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey){
      event.preventDefault();showAdminTab(jump.dataset.routerSection);history.replaceState(null,'',target.pathname+target.search+target.hash);
      document.querySelector('.admin-tabs')?.scrollIntoView({block:'start'});return;
    }
  }
  const tab = event.target.closest('[data-admin-tab]');
  if(tab){if(tab.tagName==='A')return;showAdminTab(tab.dataset.adminTab);history.replaceState(null,'',location.pathname+location.search+'#'+tab.dataset.adminTab);return;}
  const emoji = event.target.closest('[data-icon]');
  if (emoji) {
    const form = emoji.closest('form');
    const field = form && form.querySelector('input[name="icon"]');
    if (field) { field.value=emoji.dataset.icon; field.focus(); }
    return;
  }
  const grant = event.target.closest('[data-grant-user]');
  if (grant) {
    showAdminTab('online');
    const form = document.getElementById('grant-user-form');
    const saved=[...document.querySelectorAll('form[action="/admin/user/save"]')].find(f=>{const p=f.querySelector('[name="principal"]');return p && p.value===grant.dataset.grantService+':'+grant.dataset.grantUser;});
    if(saved){saved.closest('details').open=true;saved.scrollIntoView({behavior:'smooth',block:'center'});return;}
    if (form) {
      const username = form.querySelector('input[name="username"]');
      const service = form.querySelector('select[name="service"]');
      if (username) username.value = grant.dataset.grantUser || '';
      if (service) service.value = grant.dataset.grantService || 'ppp';
      form.scrollIntoView({behavior:'smooth',block:'center'});
      if (username) username.focus();
    }
    return;
  }
  if(event.target.id==='router-simple-switch'){
    const select=document.getElementById('router-scheme');
    const form=document.getElementById('router-connection-form');
    if(select && form){
      select.value='http';
      select.dispatchEvent(new Event('change',{bubbles:true}));
      form.querySelector('[name="port"]').value='80';
    }
    return;
  }
  const makeScript = event.target.closest('[data-generate-router-script]');
  if (makeScript) {
    const form=document.getElementById('router-connection-form');
    const output=document.getElementById('router-script-output');
    const status=document.getElementById('router-script-status');
    if(!form || !output || !status)return;
    const report=(fa,en)=>{status.textContent=document.documentElement && document.documentElement.lang==='en'?en:fa;};
    const get=name=>form.querySelector('[name="'+name+'"]');
    const val=name=>get(name).value.trim();
    const host=val('host'),port=Number(val('port')),username=val('username');
    const password=get('password').value;
    const group=val('api_group'),sourceInput=val('api_source'),role=val('api_role');
    const scheme=(get('scheme')?.value || 'https');
    const plain=scheme==='http';
    const source=/^\d{1,3}(\.\d{1,3}){3}$/.test(sourceInput)?sourceInput+'/32':sourceInput;
    const nameRE=/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,39}$/;
    const hostRE=/^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$/;
    const ip4parts=source.split('/');
    const nums=ip4parts[0].split('.');
    const validIP=nums.length===4 && nums.every(n=>
      /^[0-9]{1,3}$/.test(n) && Number(n)<=255);
    const validCIDR=!sourceInput || (ip4parts.length===2 && validIP &&
      /^[0-9]{1,2}$/.test(ip4parts[1]) &&
      Number(ip4parts[1])>=1 && Number(ip4parts[1])<=32);
    const hostParts=host.split('.');
    const hostIsIP=hostParts.length===4 &&
      hostParts.every(n=>/^[0-9]{1,3}$/.test(n)&&Number(n)<=255);
    const validHost=hostRE.test(host)&&!host.includes('..');
    if(!validHost || !Number.isInteger(port) || port<1 || port>65535 ||
       !nameRE.test(group)||!nameRE.test(username)|| !password ||
       /[\r\n]/.test(password) || !validCIDR ||
       !['read','write'].includes(role)) {
      output.value='';
      const field=!validHost?'host':!Number.isInteger(port)||port<1||port>65535?'port':!nameRE.test(group)?'api_group':!nameRE.test(username)?'username':!password||/[\r\n]/.test(password)?'password':!validCIDR?'api_source':'api_role';
      const messages={host:['IP یا DNS روتر معتبر نیست.','Enter a valid router IP or DNS name.'],port:['پورت REST باید بین ۱ تا ۶۵۵۳۵ باشد.','Enter a valid REST port (1–65535).'],api_group:['نام گروه API معتبر نیست.','Enter a valid API group name.'],username:['نام کاربر API معتبر نیست.','Enter a valid API username.'],password:['برای تولید اسکریپت، رمز API را مجدداً در همین فرم وارد کنید.','Re-enter the API password to generate the script.'],api_source:['IP مجاز پنل را با CIDR وارد کنید؛ مثلاً 192.168.1.10/32.','Enter the allowed panel IP in CIDR format, e.g. 192.168.1.10/32.'],api_role:['نوع دسترسی API را انتخاب کنید.','Select the API access level.']};
      report(...messages[field]);
      const invalid=get(field);if(invalid && invalid.focus)invalid.focus();
      return;
    }
    // RouterOS console quotes must escape slash, double quote, and expansion ($).
    const slash=String.fromCharCode(92);
    const quote=value=>'"'+value.split(slash).join(slash+slash)
      .split('"').join(slash+'"').split('$').join(slash+'$')+'"';
    const policy=role==='write'?'read,write,api,rest-api':'read,api,rest-api';
    const sourceArg=sourceInput?' address='+source:'';
    const signName='EMS-REST-TLS', caName='EMS-REST-CA';
    const altName=(hostIsIP?'IP:':'DNS:')+host;
    const script=[
      plain?'# EMS RouterOS 7.9+ HTTP REST bootstrap (trusted management network only)':'# EMS RouterOS 7 HTTPS REST bootstrap',
      '# Run as administrator via WinBox Terminal (review selected port and API user).',
      '# Existing WebFig source restrictions and assigned certificates are preserved.',
      '{',
      ':local emsService [/ip service find where name='+quote(plain?'www':'www-ssl')+']',
      ':if ([:len $emsService] != 1) do={ :error "REST web service not found" }',
      ...(!plain?[
      ':local emsCert [/ip service get $emsService certificate]',
      ':if ([:tostr $emsCert] = "" || [:tostr $emsCert] = "none") do={',
      '  :if ([:len [/certificate find where name='+quote(caName)+']] = 0) do={',
      '    /certificate add name='+quote(caName)+' common-name='+quote(caName)+' key-size=2048 days-valid=3650 key-usage=key-cert-sign,crl-sign',
      '  }',
      '  :local emsCA [/certificate find where name='+quote(caName)+']',
      '  :if ([:len [/certificate get $emsCA fingerprint]] = 0) do={ /certificate sign '+quote(caName)+' }',
      '  :if ([:len [/certificate get $emsCA fingerprint]] = 0) do={ :error "EMS CA signing failed" }',
      '  /certificate set $emsCA trusted=yes',
      '  :if ([:len [/certificate find where name='+quote(signName)+']] = 0) do={',
      '    /certificate add name='+quote(signName)+' common-name='+quote(host)+
          ' subject-alt-name='+quote(altName)+' key-size=2048 days-valid=365 key-usage=digital-signature,key-encipherment,tls-server',
      '  }',
      '  :local emsTLS [/certificate find where name='+quote(signName)+']',
      '  :if ([:len [/certificate get $emsTLS fingerprint]] = 0) do={',
      '    /certificate set $emsTLS common-name='+quote(host)+' subject-alt-name='+quote(altName)+' key-usage=digital-signature,key-encipherment,tls-server',
      '    /certificate sign '+quote(signName)+' ca='+quote(caName),
      '  }',
      '  :if ([:len [/certificate get $emsTLS fingerprint]] = 0) do={ :error "EMS server certificate signing failed" }',
      '  /ip service set $emsService certificate='+quote(signName),
      '}',
      ':local emsAssigned [/ip service get $emsService certificate]',
      ':local emsAssignedID [/certificate find where name=$emsAssigned]',
      ':if ([:len $emsAssignedID] != 1) do={ :error "Assigned certificate not found" }',
      ':local emsFingerprint [/certificate get $emsAssignedID fingerprint]',
      ':if ([:len $emsFingerprint] != 64) do={ :error "Expected SHA-256 certificate fingerprint" }',
      ]:[]),
      ':if ([:len [/user group find where name='+quote(group)+']] = 0) do={',
      '  /user group add name='+quote(group)+' policy='+policy,
      '} else={',
      '  /user group set [find where name='+quote(group)+'] policy='+policy,
      '}',
      ':if ([:len [/user find where name='+quote(username)+']] = 0) do={',
      '  /user add name='+quote(username)+' group='+quote(group)+
          ' password='+quote(password)+sourceArg,
      '} else={',
      '  /user set [find where name='+quote(username)+'] group='+quote(group)+
          ' password='+quote(password)+sourceArg,
      '}',
      '/ip service set $emsService port='+String(port)+' disabled=no',
      ':put "EMS REST API ready; keep firewall access restricted"',
      ...(!plain?[':put ("EMS TLS fingerprint: " . $emsFingerprint)']:[]),
      '}'
    ];
    output.value=script.join(String.fromCharCode(10));
    const scriptBox=document.getElementById('router-script-box');
    if(scriptBox)scriptBox.hidden=false;
    output.style.height='auto';
    output.style.height=Math.min(1000,Math.max(420,output.scrollHeight+8))+'px';
    report('اسکریپت با همین IP، پورت، کاربر و رمز ساخته شد؛ ابتدا تنظیمات را بررسی کنید.','Script generated. Review the settings before applying.');
    return;
  }
  const copyScript=event.target.closest('[data-copy-router-script]');
  if(copyScript){
    const output=document.getElementById('router-script-output');
    const status=document.getElementById('router-script-status');
    if(!output || !output.value)return;
    output.select();
    if(navigator.clipboard && navigator.clipboard.writeText){
      navigator.clipboard.writeText(output.value).then(()=>{
        if(status)status.textContent='اسکریپت کپی شد.';
      }).catch(()=>{
        if(status)status.textContent='متن انتخاب شد؛ Ctrl+C را بزنید.';
      });
    } else {
      const copied = document.execCommand && document.execCommand('copy');
      if(status)status.textContent = copied ? 'اسکریپت کپی شد.' : 'متن انتخاب شد؛ Ctrl+C را بزنید.';
    }
    return;
  }
  const add = event.target.closest('[data-add-list]');
  if (add) {
    const form = add.closest('form');
    const container = form && form.querySelector('.profile-lists');
    if (!container || container.querySelectorAll('.profile-list-row').length >= 30) return;
    const row = document.createElement('div');
    row.className = 'profile-list-row';
    row.innerHTML = '<input name="list_name" list="router-lists" aria-label="Address List" placeholder="Address List" required>'
      + '<button type="button" class="secondary" data-remove-list aria-label="حذف این لیست">×</button>';
    container.appendChild(row);
    row.querySelector('input').focus();
    return;
  }
  const remove = event.target.closest('[data-remove-list]');
  if (remove) {
    const row = remove.closest('.profile-list-row');
    const container = row && row.closest('.profile-lists');
    if (!row || !container) return;
    if (container.querySelectorAll('.profile-list-row').length > 1) row.remove();
    else row.querySelector('input').value = '';
    return;
  }
  const del = event.target.closest('[data-delete-group]');
  if (del && !window.confirm('این پروفایل و لیست‌های آن حذف شوند؟')) {
    event.preventDefault();
  }
  const delUser = event.target.closest('[data-delete-user]');
  if (delUser && !window.confirm('دسترسی ثبت‌شده این کاربر حذف شود؟')) {
    event.preventDefault();
  }
});

document.addEventListener('change', function(event){
  const select=event.target;
  if(select.id!=='router-scheme')return;
  const form=document.getElementById('router-connection-form');
  const tls=document.getElementById('router-tls-options');
  const warning=document.getElementById('router-http-warning');
  const plain=select.value==='http';
  if(tls)tls.hidden=plain;
  if(warning)warning.hidden=!plain;
  const summary=document.getElementById('router-protocol-summary');
  if(summary)summary.textContent=plain?'HTTP (REST / www)':'HTTPS (REST / www-ssl)';
  const switchButton=document.getElementById('router-simple-switch');
  if(switchButton)switchButton.hidden=plain;
  const port=form && form.querySelector('[name="port"]');
  if(port && (port.value==='443'||port.value==='80'))port.value=plain?'80':'443';
  const output=document.getElementById('router-script-output');
  if(output)output.value='';
  const scriptBox=document.getElementById('router-script-box');
  if(scriptBox)scriptBox.hidden=true;
});


function unifiedClick(event){
  const refresh=event.target.closest('[data-unified-refresh]');
  if(refresh){event.preventDefault();location.hash='destinations';location.reload();return true;}
  const btn=event.target.closest('[data-unified-add],[data-unified-add-preset],[data-unified-remove],[data-unified-copy]');
  if(!btn)return false;
  if(btn.hasAttribute('data-unified-copy')){
    const field=btn.closest('[data-copy-block]').querySelector('textarea');
    field.select();
    if(navigator.clipboard && navigator.clipboard.writeText)navigator.clipboard.writeText(field.value).catch(()=>document.execCommand('copy'));
    else document.execCommand('copy');
    return true;
  }
  const form=btn.closest('[data-unified-form]');
  const container=form.querySelector('[data-unified-sources]');
  if(btn.hasAttribute('data-unified-remove')){
    const row=btn.closest('[data-unified-asn]');
    if(container.children.length>1)row.remove();
    else for(const field of row.querySelectorAll('input'))field.value='';
    return true;
  }
  if(container.children.length>=32)return true;
  const preset=form.querySelector('[data-unified-preset]');
  if(btn.hasAttribute('data-unified-add-preset')&&!preset.value)return true;
  const node=form.querySelector('[data-unified-template]').content.cloneNode(true);
  if(btn.hasAttribute('data-unified-add-preset')){
    node.querySelector('[name="asn_label"]').value=preset.selectedOptions[0].dataset.name;
    node.querySelector('[name="asn_value"]').value=preset.value;
    const empty=container.querySelector('[data-unified-asn]');
    if(container.children.length===1 && empty && [...empty.querySelectorAll('input')].every(x=>!x.value))empty.remove();
  }
  container.append(node);
  return true;
}
document.addEventListener('change',event=>{
  if(!event.target.matches('[data-unified-publish]'))return;
  const form=event.target.closest('[data-unified-form]');
  form.querySelector('[data-unified-filename]').hidden=!event.target.checked;
  form.querySelector('[name="filename"]').required=event.target.checked;
});
document.addEventListener('submit',event=>{
  const form=event.target;
  if(form.matches('[data-unified-delete]')&&!window.confirm('Delete definition and unpublish its file? Existing router entries remain. / حذف تعریف و فایل؛ رکوردهای روتر باقی می‌مانند.'))event.preventDefault();
  if(form.matches('[data-unified-update]')){
    const btn=form.querySelector('button');
    if(btn){btn.disabled=true;btn.textContent='Updating… / در حال بروزرسانی';}
  }
});
"""

def checkboxes(opts, selected, allowed=None):
    allowed_set = set(allowed) if allowed is not None else None
    grouped = {}
    for o in opts:
        if allowed_set is None or o['id'] in allowed_set:
            grouped.setdefault(o['group_name'], []).append(o)
    if not grouped:
        return '<p class="muted">هیچ گزینه قابل انتخابی برای این کاربر وجود ندارد.</p>'
    blocks = []
    for name, items in grouped.items():
        lines = ''.join(f'<label><input type="checkbox" name="option" value="{o["id"]}" {"checked" if o["id"] in selected else ""}> {escape(o["name"])} <span class="muted">({escape(o["list_name"])})</span></label>' for o in items)
        blocks.append(f'<section class="card"><h2>{escape(name)}</h2>{lines}</section>')
    return '<div class="grid">' + ''.join(blocks) + '</div>'


class Handler(BaseHTTPRequestHandler):
    server_version = 'EMSRouteManager/0.2'
    def log_message(self, format, *args):
        # Opt-in access logs; do not persist every browser refresh on small routers.
        if os.getenv('EMS_ACCESS_LOG',os.getenv('MRM_ACCESS_LOG','false')).lower() in ('1','true','yes'):
            print('%s %s' % (self.address_string(), format % args), flush=True)

    def send_html(self, body, status=200, cookies=None, public_ip=False):
        data = body.encode()
        self.send_response(status)
        self.send_header('Content-Type','text/html; charset=utf-8')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        csp="default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        if public_ip:
            csp+="; connect-src "+" ".join(PUBLIC_IP_SOURCES)
        self.send_header('Content-Security-Policy',csp)
        if cookies:
            self.send_header('Set-Cookie',cookies)
        self.end_headers()
        self.wfile.write(data)

    def send_hotspot_widget(self, body, visible=False, status=200):
        # Frameable ONLY in trusted HotSpot origin(s); ordinary pages remain DENY.
        notification = ('<script>window.parent.postMessage({type:"mrm-hotspot-widget",'
                        'visible:' + ('true' if visible else 'false')
                        + ',height:document.documentElement.scrollHeight},"*");</script>')
        page = ('''<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><style>
*{box-sizing:border-box}body{margin:0;background:transparent;color:#203958;font:14px/1.8 Tahoma,Arial,sans-serif}
.heading{font-size:15px;font-weight:700;margin:0 0 13px}
.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
.profile{display:flex;align-items:center;gap:10px;min-height:76px;padding:12px;width:100%;border:1px solid #e1e7ef;border-radius:18px;background:#fff;color:#203958;font:inherit;text-align:right;cursor:pointer;box-shadow:0 5px 20px #20395806}
.profile:hover{border-color:#9aafc9}.profile.active{border:2px solid #38a36e;background:#ecf9f2;padding:11px;cursor:default}
.icon{display:grid;place-items:center;flex:0 0 36px;height:36px;border-radius:13px;background:#eaf0f7;font-size:20px}
.name{font-weight:700;font-size:13px;overflow-wrap:anywhere}.check{font-size:11px;color:#188052;margin-right:auto}
form{margin:0}.ok{font-size:12px;color:#1b8250;margin:0 0 11px}
@media(max-width:760px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.profile{min-height:70px;padding:10px;gap:8px}.profile.active{padding:9px}.icon{flex-basis:36px;height:36px}.name{font-size:12px}}
@media(max-width:360px){.grid{grid-template-columns:1fr}}
</style></head><body>''' + body + notification + '<script src="/assets/i18n.js" defer></script></body></html>')
        data = page.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type','text/html; charset=utf-8')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        frames = ' '.join(HOTSPOT_FRAME_ORIGINS) if HOTSPOT_FRAME_ORIGINS else "'none'"
        self.send_header('Content-Security-Policy',
                         "default-src 'none'; style-src 'unsafe-inline'; "
                         "script-src 'self' 'unsafe-inline'; form-action 'self'; "
                         "base-uri 'none'; frame-ancestors " + frames)
        self.end_headers()
        self.wfile.write(data)

    def hotspot_widget(self):
        ip = self.client_ip()
        try:
            sessions = active_sessions()
            own = [s for s in sessions if s['ip'] == ip
                   and s['principal'].startswith('hotspot:')]
            if len(own) != 1:
                return self.send_hotspot_widget('',False)
            principal = own[0]['principal']
            policy = get_policy(principal)
            if not policy['can_change']:
                return self.send_hotspot_widget('',False)
            allowed = set(policy['allowed'])
            groups = [g for g in all_groups() if g['options']
                      and {o['id'] for o in g['options']}.issubset(allowed)]
            if not groups:
                return self.send_hotspot_widget('',False)
            selected = set(session_selection(own[0]))
            cards = []
            for g in groups:
                is_active = {o['id'] for o in g['options']} == selected
                mark = '<span class="check">✓ فعال</span>' if is_active else ''
                core = ('<span class="icon" aria-hidden="true">' + escape(g['icon'])
                        + '</span><span class="name">' + escape(g['name']) + '</span>' + mark)
                if is_active:
                    cards.append('<div class="profile active" aria-current="true">' + core + '</div>')
                else:
                    cards.append('<form action="/hotspot/select" method="post">'
                                 + self.csrf_field()
                                 + '<input type="hidden" name="group_id" value="' + str(g['id']) + '">'
                                 + '<button class="profile" type="submit">' + core + '</button></form>')
            updated = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('updated')
            success = '<div class="ok" role="status">✓ مسیر اینترنت تغییر کرد</div>' if updated == ['1'] else ''
            body = ('<h2 class="heading">انتخاب مسیر اینترنت</h2>' + success
                    + '<div class="grid">' + ''.join(cards) + '</div>')
            return self.send_hotspot_widget(body,True)
        except Exception:
            # If REST is unavailable, do not break the MikroTik HotSpot status page.
            return self.send_hotspot_widget('',False)

    def redirect(self, location, cookies=None):
        self.send_response(303)
        if location=='/admin' and ROUTER_ID.get()!='main':
            location+='?router='+ROUTER_ID.get()
        self.send_header('Location',location)
        if cookies:
            self.send_header('Set-Cookie',cookies)
        self.send_header('Content-Length','0')
        self.end_headers()

    def admin_name(self):
        cookie = SimpleCookie()
        try: cookie.load(self.headers.get('Cookie',''))
        except Exception: return None
        raw = cookie.get('rm_admin')
        if not raw: return None
        try:
            data, sig = raw.value.rsplit('.', 1)
            name, stamp = json.loads(base64.urlsafe_b64decode(data+'='*(-len(data)%4)))
            if time.time()-int(stamp)>SESSION_TTL: return None
            with admin_db() as cx:
                record = cx.execute('SELECT password_hash FROM admins WHERE username=?',(name,)).fetchone()
            if not record: return None
            expected = hmac.new(self.server.cookie_key,(data+':'+record['password_hash']).encode(),hashlib.sha256).hexdigest()
            return name if hmac.compare_digest(sig,expected) else None
        except Exception:
            return None

    def make_cookie(self, name):
        data = base64.urlsafe_b64encode(json.dumps([name,int(time.time())]).encode()).decode().rstrip('=')
        with admin_db() as cx:
            record = cx.execute('SELECT password_hash FROM admins WHERE username=?',(name,)).fetchone()
        if not record: raise ValueError('Administrator not found')
        sig = hmac.new(self.server.cookie_key,(data+':'+record['password_hash']).encode(),hashlib.sha256).hexdigest()
        flags = '; Secure' if COOKIE_SECURE else ''
        return f'rm_admin={data}.{sig}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_TTL}{flags}'

    def client_ip(self):
        """Use X-Real-IP only from an explicitly trusted, correctly configured proxy.
        The proxy MUST overwrite—not forward—client-provided X-Real-IP.
        """
        peer = self.client_address[0]
        if peer in TRUSTED_PROXY_IPS:
            claimed = self.headers.get('X-Real-IP','')
            if claimed and normalize_address(claimed) == claimed:
                return claimed
            return '' # fail closed when a trusted proxy omits original IP
        return peer

    def csrf_token(self):
        """Reusable per-session CSRF token for admin and source-IP-bound user forms."""
        admin = self.admin_name()
        identity = 'admin:'+admin if admin else 'user:'+self.client_ip()
        if len(routers())>1: identity+=':'+ROUTER_ID.get()
        return hmac.new(self.server.csrf_key, identity.encode(), hashlib.sha256).hexdigest()

    def csrf_field(self):
        return f'<input type="hidden" name="csrf" value="{self.csrf_token()}"><input type="hidden" name="router_id" value="{ROUTER_ID.get()}">'

    def first_setup_page(self, error=False):
        notice = '<p role="alert">رمزها باید یکسان و حداقل ۱۲ کاراکتر باشند.</p>' if error else ''
        body = '<section class="card" style="max-width:420px;margin:28px auto"><h1>ساخت رمز مدیر</h1><p class="muted">فقط یک بار، رمز ورود مدیر را تعیین کنید.</p><p>Username: <strong>admin</strong></p>'+notice+'<form method="post" action="/setup">'+self.csrf_field()+'<label>رمز جدید<input type="password" name="password" autocomplete="new-password" minlength="12" maxlength="256" required autofocus></label><label>تکرار رمز<input type="password" name="confirm" autocomplete="new-password" minlength="12" maxlength="256" required></label><button type="submit">ثبت و ورود</button></form></section>'
        return self.send_html(render(body,'راه‌اندازی اولیه'),400 if error else 200)

    def needs_password_change(self):
        name = self.admin_name()
        if not name:
            return False
        with admin_db() as cx:
            row = cx.execute('SELECT password_hash FROM admins WHERE username=?',(name,)).fetchone()
        return bool(row and verify_password('EMSebi-Setup-2026',row['password_hash']))

    def password_setup_page(self):
        body = '<section class="card"><h2>First login / تغییر رمز اولیه</h2><p>Set a new password before using administration.</p><form method="post" action="/admin/change-password">'+self.csrf_field()+'<label>Current / رمز فعلی<input type="password" name="current" required></label><label>New / رمز جدید<input type="password" name="new" minlength="12" required></label><label>Confirm / تکرار رمز<input type="password" name="confirm" minlength="12" required></label><button>Save / ذخیره</button></form></section>'
        return self.send_html(render(body,'مدیریت'))

    def request_scope(self, path, form=None):
        rows=routers()
        if (path.startswith('/admin/feeds/') or path.startswith('/admin/lists/')) and not self.admin_name():
            return 'main'
        if path.startswith('/admin'):
            if not self.admin_name():
                return 'main'
            if form is None:
                rid=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('router',[rows[0]['id']])[0]
            else:
                rid=form.get('router_id',[rows[0]['id'] if len(rows)==1 else ''])[0]
            if rid not in {r['id'] for r in rows}:
                raise PermissionError('Choose a valid router')
            if form is not None and next(r for r in rows if r['id']==rid)['mode']=='destination' and not path.startswith(('/admin/feeds/','/admin/lists/')) and path not in ('/admin/router','/admin/router/test','/admin/router/delete','/admin/change-password','/admin/new-admin','/admin/destinations/save','/admin/destinations/sync','/admin/destinations/custom','/admin/destinations/custom/edit','/admin/destinations/custom/delete','/admin/destinations/library'):
                raise PermissionError('Destination-only router')
            return rid
        if path in ('/','/hotspot/widget','/hotspot/select','/select-profile') and not setup_pending():
            rid=select_router(self.client_ip())
            if form is not None and len(rows)>1 and form.get('router_id',[''])[0]!=rid:
                raise PermissionError('Router selection expired; reload the page')
            return rid
        return 'main'

    def user_status_page(self,message,code=200):
        body=('<section class="card hero"><h1>انتخاب مسیر</h1>'
              '<div class="warning-notice" role="status">'+escape(message)+'</div>'
              '<p>IP فعلی: <code dir="ltr">'+escape(self.client_ip() or '—')+'</code></p>'
              '<p><a class="pill" href="/">بررسی مجدد / Retry</a></p></section>')
        return self.send_html(render(body),code)
    def do_GET(self):
        path=urllib.parse.urlsplit(self.path).path
        try:
            with router_scope(self.request_scope(path)):
                if path in ('/','/hotspot/widget'):
                    # Bulk ASN synchronization can hold the per-router lock for
                    # minutes. Never leave a browser waiting for that lock.
                    if path=='/' and setup_pending():
                        return self.scoped_GET()
                    with ROUTER_LOCK.bounded() as acquired:
                        if not acquired:
                            if path=='/hotspot/widget':
                                return self.send_hotspot_widget('',False)
                            return self.user_status_page('روتر در حال بروزرسانی است؛ دوباره تلاش کنید. / Router update in progress; retry shortly.')
                        if self.request_scope(path)!=ROUTER_ID.get():
                            raise PermissionError('Router selection changed')
                        deadline=USER_READ_DEADLINE.set(time.monotonic()+8)
                        try:
                            return self.scoped_GET()
                        finally:
                            USER_READ_DEADLINE.reset(deadline)
                return self.scoped_GET()
        except (PermissionError, ValueError):
            if path=='/':
                return self.user_status_page('اتصال فعالی برای این دستگاه پیدا نشد. ابتدا VPN یا HotSpot را متصل کنید. / No matching connection or client range.')
            if path=='/hotspot/widget':
                return self.send_hotspot_widget('',False)
            return self.send_html(render('<p>IP یا روتر معتبر شناسایی نشد.</p>'),403)

    def scoped_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        try:
            match=re.fullmatch(r'/exports/([A-Za-z0-9][A-Za-z0-9_-]{0,63})\.rsc',path)
            if match:
                name=match.group(1)
                allowed=unified.publication(UNIFIED_APP,name)
                if allowed is None:
                    allowed=any(r['name']==name and r['enabled'] for r in feed_rows())
                target=BASE/'exports'/(name+'.rsc')
                if not allowed or not target.is_file():
                    return self.send_html('Feed not available',404)
                try: data=target.read_bytes()
                except FileNotFoundError: return self.send_html('Feed not available',404)
                self.send_response(200)
                self.send_header('Content-Type','text/plain; charset=us-ascii')
                self.send_header('Content-Disposition','attachment; filename="'+name+'.rsc"')
                self.send_header('Content-Length',str(len(data)))
                self.send_header('Cache-Control','no-store')
                self.send_header('X-Content-Type-Options','nosniff')
                self.end_headers()
                self.wfile.write(data)
                return
            if path == '/assets/ems-logo.svg':
                data=(Path(__file__).resolve().parent/'assets'/'ems-logo.svg').read_bytes()
                self.send_response(200)
                self.send_header('Content-Type','image/svg+xml')
                self.send_header('Content-Length',str(len(data)))
                self.send_header('Cache-Control','public, max-age=3600')
                self.send_header('Content-Security-Policy',"default-src 'none'; img-src data:; sandbox")
                self.send_header('X-Content-Type-Options','nosniff')
                self.end_headers()
                self.wfile.write(data)
                return
            if path == '/assets/public-ip.js':
                data=PUBLIC_IP_JS.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type','application/javascript; charset=utf-8')
                self.send_header('Content-Length',str(len(data)))
                self.send_header('Cache-Control','no-store')
                self.send_header('X-Content-Type-Options','nosniff')
                self.end_headers()
                self.wfile.write(data)
                return
            if path == '/assets/i18n.js':
                data = I18N_JS.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type','application/javascript; charset=utf-8')
                self.send_header('Content-Length',str(len(data)))
                self.send_header('Cache-Control','no-store')
                self.send_header('X-Content-Type-Options','nosniff')
                self.end_headers()
                self.wfile.write(data)
                return
            if path == '/assets/admin.js':
                data = ADMIN_JS.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type','application/javascript; charset=utf-8')
                self.send_header('Content-Length',str(len(data)))
                self.send_header('Cache-Control','no-store')
                self.send_header('X-Content-Type-Options','nosniff')
                self.end_headers()
                self.wfile.write(data)
                return
            if path == '/hotspot/widget':
                return self.hotspot_widget()
            if path == '/healthz':
                return self.send_html('OK')
            if path in ('/','/login','/setup') or path.startswith('/admin'):
                if setup_pending():
                    return self.first_setup_page()
            if path == '/setup':
                return self.redirect('/login')
            if path == '/login':
                return self.login_page()
            if path == '/logout':
                return self.redirect('/', 'rm_admin=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0')
            if path.startswith('/admin'):
                if not self.admin_name(): return self.redirect('/login')
                if self.needs_password_change(): return self.password_setup_page()
                return self.admin_page()
            if path == '/':
                return self.user_page()
            self.send_html(render('<p>404</p>'),404)
        except Exception as exc:
            self.send_html(render('<section class="card"><h2>خطا در اتصال</h2><p>'+escape(exc)+'</p></section>'),503)

    def read_form(self):
        length = int(self.headers.get('Content-Length','0'))
        maximum = 1_600_000 if urllib.parse.urlsplit(self.path).path=='/admin/backup/restore' and self.admin_name() else 20_000
        if urllib.parse.urlsplit(self.path).path == '/admin/router' and self.admin_name():
            maximum = 100_000
        if length <= 0 or length > maximum:
            raise ValueError('Invalid form length')
        body = self.rfile.read(length).decode('utf-8')
        return urllib.parse.parse_qs(body, keep_blank_values=True)

    def do_POST(self):
        path=urllib.parse.urlsplit(self.path).path
        try:
            values=self.read_form()
            lifecycle=REGISTRY_LOCK if path in ('/admin/router','/admin/router/delete') else nullcontext()
            with lifecycle, router_scope(self.request_scope(path,values)):
                if path in ('/select-profile','/hotspot/select'):
                    with ROUTER_LOCK.bounded() as acquired:
                        if not acquired:
                            if path=='/hotspot/select':
                                return self.send_hotspot_widget('',False)
                            return self.user_status_page('تغییر پروفایل انجام نشد؛ روتر در حال بروزرسانی است. / Profile not changed; router busy. Retry shortly.',503)
                        if self.request_scope(path,values)!=ROUTER_ID.get():
                            raise PermissionError('Router selection changed')
                        return self.scoped_POST(values)
                # Login/setup/logout and list definitions do not need the router
                # write lock. In particular login must work during ASN updates.
                lock=nullcontext() if path.startswith('/admin/lists/') or path in ('/login','/setup') else ROUTER_LOCK
                with lock:
                    if self.request_scope(path,values)!=ROUTER_ID.get():
                        raise PermissionError('Router selection changed')
                    return self.scoped_POST(values)
        except (PermissionError, ValueError) as exc:
            return self.send_html(render('<p>درخواست یا روتر معتبر نیست.</p><p>'+escape(exc)+'</p><a href="/admin">بازگشت</a>'),400)

    def scoped_POST(self,values):
        path = urllib.parse.urlsplit(self.path).path
        try:
            value = lambda key, default='': values.get(key,[default])[0]
            if path == '/setup':
                if not setup_pending():
                    return self.redirect('/login')
                if not hmac.compare_digest(value('csrf'), self.csrf_token()):
                    return self.send_html(render('<p>CSRF token invalid</p>'),403)
                try:
                    created = create_first_admin(value('password'),value('confirm'))
                except ValueError:
                    return self.first_setup_page(error=True)
                if not created:
                    return self.redirect('/login')
                return self.redirect('/admin#settings',self.make_cookie('admin'))
            if path == '/login':
                if setup_pending():
                    return self.redirect('/setup')
                username, password = value('username'), value('password')
                with admin_db() as cx:
                    r = cx.execute('SELECT password_hash FROM admins WHERE username=?',(username,)).fetchone()
                if r and verify_password(password, r['password_hash']):
                    return self.redirect('/admin#settings' if not setting('router_user') else '/admin', self.make_cookie(username))
                return self.login_page(error=True)
            if not hmac.compare_digest(value('csrf'), self.csrf_token()):
                return self.send_html(render('<p>CSRF token invalid</p>'),403)
            if path == '/hotspot/select':
                sessions = active_sessions()
                ip = self.client_ip()
                own = [s for s in sessions if s['ip'] == ip
                       and s['principal'].startswith('hotspot:')]
                if len(own) != 1:
                    raise PermissionError('No unique active HotSpot identity')
                principal = own[0]['principal']
                select_profile('hotspot:'+principal,principal,int(value('group_id')),
                               '',sessions,ip)
                return self.redirect('/hotspot/widget?updated=1')
            if path == '/select-profile':
                sessions = active_sessions()
                ip = self.client_ip()
                own = [s for s in sessions if s['ip'] == ip]
                if len(own) != 1:
                    raise PermissionError('VPN or HotSpot user could not be identified')
                principal = own[0]['principal']
                try:
                    select_profile('user:'+principal,principal,int(value('group_id')),
                                   value('profile_password'),sessions,ip)
                except PermissionError as exc:
                    if str(exc) == 'Incorrect profile password':
                        return self.redirect('/?error=bad-password')
                    if str(exc).startswith('Too many attempts'):
                        return self.redirect('/?error=rate-limit')
                    raise
                return self.redirect('/?updated=1')
            if path in ('/toggle-group','/toggle','/select'):
                # Legacy group/multi-list endpoint must not bypass a profile password.
                return self.send_html(render('<p>این روش انتخاب دیگر فعال نیست.</p>'),403)
            if not self.admin_name():
                return self.redirect('/setup' if setup_pending() else '/login')
            actor = self.admin_name()
            if self.needs_password_change() and path != '/admin/change-password':
                return self.password_setup_page()
            if path.startswith('/admin/lists/'):
                action=path.rsplit('/',1)[1]
                lid=value('list_id')
                if action=='save':
                    sources=unified.validate_sources(values.get('asn_label',[]),values.get('asn_value',[]))
                    if value('publish')=='1' and not value('filename').strip():
                        raise ValueError('Enter the publication file name')
                    lid=unified.save(UNIFIED_APP,lid,value('label'),value('address'),value('target_router'),sources,
                                     value('filename') if value('publish')=='1' else '',value('auto')=='1')
                    if value('update_now')=='1':
                        unified.queue(UNIFIED_APP,lid)
                elif action=='update':
                    unified.queue(UNIFIED_APP,lid)
                elif action in ('pause','resume','delete'):
                    unified.change(UNIFIED_APP,lid,action)
                else:
                    raise ValueError('Unknown destination action')
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#destinations')
            if unified.migrated(UNIFIED_APP):
                if path.startswith('/admin/destinations/'):
                    raise ValueError('Use the unified Destination Lists editor')
                if path=='/admin/feeds/save' or (path.startswith('/admin/feeds/') and unified.managed_legacy(UNIFIED_APP,value('feed_name'))):
                    raise ValueError('Use the unified Destination Lists editor')
            if path == '/admin/backup/download':
                payload = json.dumps(export_profile_backup(),ensure_ascii=False,indent=2).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type','application/json; charset=utf-8')
                self.send_header('Content-Disposition','attachment; filename="ems-route-profiles.json"')
                self.send_header('Cache-Control','no-store')
                self.send_header('X-Content-Type-Options','nosniff')
                self.send_header('Content-Length',str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            elif path == '/admin/backup/restore':
                if value('confirm_restore')!='yes':
                    raise ValueError('Confirm replacing the current profiles and user permissions')
                counts=restore_profile_backup(value('backup_json'))
                audit(actor,'profiles','restore_backup',counts)
            elif path == '/admin/group/save':
                group_id = int(value('group_id')) if value('group_id') else None
                group_id = save_group(value('name'), values.get('list_name', []), group_id,
                                      require_password=False, icon=value('icon','🌐'))
                audit(actor, str(group_id), 'save_group', {'group_name':value('name')})
            elif path == '/admin/user/save':
                principal = value('principal').strip()
                if not principal:
                    principal = user_principal(value('username'), value('service','ppp'))
                group_ids = sorted({int(v) for v in values.get('group_id',[])})
                personal = int(value('default_group_id') or '0') if 'default_group_id' in values else None
                allowed = save_user_groups(principal, group_ids, personal)
                audit(actor,principal,'save_user_groups',{'group_ids':group_ids,'allowed_options':allowed,'default_group_id':personal})
            elif path == '/admin/user/route':
                principal = value('principal').strip()
                if not re.fullmatch(r'(ppp|hotspot):[^\s:]{1,100}',principal):
                    raise ValueError('Invalid user identity')
                group_id = int(value('group_id'))
                group = next((g for g in all_groups() if g['id']==group_id and g['options']),None)
                if not group:
                    raise ValueError('Profile not found')
                set_session_profile(actor,principal,group_id,active_sessions(),value('ip'),privileged=True)
            elif path == '/admin/user/delete':
                principal = value('principal').strip()
                delete_user_groups(principal)
                audit(actor,principal,'delete_user_groups',{})
            elif path == '/admin/group/default':
                group_id = int(value('group_id'))
                set_default_group(group_id)
                audit(actor, str(group_id), 'set_default_group', {})
            elif path == '/admin/group/delete':
                group_id = int(value('group_id'))
                delete_group(group_id)
                audit(actor, str(group_id), 'delete_group', {})
            elif path == '/admin/router':
                host = value('host').strip()
                port = int(value('port'))
                if not (host and len(host)<254 and re.fullmatch(r'[a-zA-Z0-9.:-]+',host) and 1<=port<=65535):
                    raise ValueError('Invalid router host/port')
                updates = {'router_host':host,'router_port':str(port),
                           'router_user':value('username').strip(),
                           'router_verify_tls':'true' if value('verify_tls')=='1' else 'false'}
                scheme = value('scheme', setting('router_scheme','https') if value('new_router')!='1' else 'https')
                if scheme not in ('http','https'):
                    raise ValueError('Invalid RouterOS REST protocol')
                updates['router_scheme'] = scheme
                if scheme == 'https':
                    if value('clear_pin') == '1':
                        updates['router_tls_pin'] = ''
                    elif value('tls_pin').strip():
                        updates['router_tls_pin'] = normalize_router_pin(value('tls_pin'))
                    if value('clear_ca') == '1':
                        updates['router_ca_pem'] = ''
                    elif value('ca_pem').strip():
                        updates['router_ca_pem'] = validate_router_ca(value('ca_pem'))
                if not updates['router_user']:
                    raise ValueError('RouterOS API username is required')
                if value('password'):
                    updates['router_pass'] = value('password')
                group = value('api_group','ems-route-group').strip()
                if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,39}', group):
                    raise ValueError('Invalid RouterOS API group name')
                policy = value('api_role','write')
                if policy not in ('read','write'):
                    raise ValueError('Invalid RouterOS API access level')
                source = value('api_source').strip()
                if source and '/' not in source:
                    source += '/32'
                if source:
                    try:
                        network = ipaddress.ip_network(source, strict=False)
                    except ValueError as exc:
                        raise ValueError('Invalid panel source CIDR') from exc
                    if network.version != 4 or network.prefixlen == 0:
                        raise ValueError('Panel source must be an IPv4 CIDR')
                updates.update({'router_api_group':group,'router_api_policy':policy,
                                'router_allow_source':source})
                if value('generate_script')=='1':
                    proposed=dict(updates)
                    if not proposed.get('router_pass') and value('new_router')!='1':
                        proposed['router_pass']=setting('router_pass')
                    router_bootstrap(proposed)
                meta=router_meta()
                rid=save_router_meta(value('router_name',meta['name']),value('cidrs',meta['cidrs']),updates,value('new_router')=='1',value('router_mode',meta['mode']))
                with router_scope(rid):
                    audit(actor,'router','configuration',{'host':host,'port':port,'username':updates['router_user']})
                    save_settings(router_health=json.dumps({'status':'Pending'}))
                    if value('generate_script')=='1':
                        script=router_bootstrap({k:setting(k) for k in ('router_host','router_port','router_user','router_pass','router_api_group','router_allow_source','router_api_policy','router_scheme')})
                        return self.router_script_page(rid,script)
                    if value('check_connection')=='1':
                        probe_router()
                return self.redirect('/admin?router='+rid+'#settings')
            elif path == '/admin/router/test':
                probe_router()
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#settings')
            elif path == '/admin/router/delete':
                if value('confirm_delete')!='1':
                    raise ValueError('Confirm removal of this router from management')
                rid=ROUTER_ID.get()
                next_router=archive_router(rid)
                return self.redirect('/admin?router='+next_router+'#settings')
            elif path == '/admin/feeds/save':
                config={key:value('feed_list_'+key).strip() for key in destination_catalog() if value('feed_enable_'+key)=='1'}
                feed_save(value('feed_name').strip(),config,value('publish')=='1')
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#exports')
            elif path == '/admin/feeds/generate':
                try:
                    generate_feed(value('feed_name'))
                except Exception:
                    # Stored status reports upstream failure; keep the manager on the export panel.
                    return self.redirect('/admin?router='+ROUTER_ID.get()+'&feed_error=1#exports')
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#exports')
            elif path == '/admin/feeds/disable':
                feed_disable(value('feed_name'))
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#exports')
            elif path == '/admin/feeds/enable':
                feed_enable(value('feed_name'))
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#exports')
            elif path == '/admin/feeds/delete':
                if value('confirm_delete')!='1': raise ValueError('Confirm file deletion')
                feed_disable(value('feed_name'),delete=True)
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#exports')
            elif path == '/admin/destinations/library':
                add_library_destination(value('library_key'),value('address_list').strip())
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#destinations')
            elif path == '/admin/destinations/custom/edit':
                update_custom_destination(value('service_key'),value('service_name'),value('asns'),value('address_list').strip(),value('confirm_asn')=='1')
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#destinations')
            elif path == '/admin/destinations/custom/delete':
                if value('confirm_delete')!='1': raise ValueError('Confirm custom service removal')
                delete_custom_destination(value('service_key'))
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#destinations')
            elif path == '/admin/destinations/custom':
                add_custom_destination(value('service_name'),value('asns'),value('address_list').strip())
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#destinations')
            elif path == '/admin/destinations/save':
                config={key:value('list_'+key).strip() for key in destination_catalog() if value('enable_'+key)=='1'}
                interval=int(value('interval','24'))
                if interval not in (6,12,24,48): raise ValueError('Invalid sync interval')
                save_destinations(config,value('confirm_mapping')=='1')
                save_settings(destination_interval=str(interval),destination_auto='1' if value('auto')=='1' else '0')
                if value('sync_now')=='1':
                    sync_destinations()
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#destinations')
            elif path == '/admin/destinations/sync':
                sync_destinations()
                return self.redirect('/admin?router='+ROUTER_ID.get()+'#destinations')
            elif path == '/admin/default':
                list_name = value('default_list')
                with db() as cx:
                    option = cx.execute('SELECT id FROM options WHERE list_name=?',(list_name,)).fetchone()
                    if not option:
                        raise ValueError('Choose an existing address-list option')
                    cx.execute('UPDATE options SET is_default=0')
                    cx.execute('UPDATE options SET is_default=1 WHERE id=?',(option['id'],))
                audit(actor,'defaults','change',{'list':list_name})
            elif path == '/admin/change-password':
                current, new = value('current'),value('new')
                if not new:
                    raise ValueError('New password cannot be empty')
                if self.needs_password_change() and (len(new)<12 or new=='EMSebi-Setup-2026' or new!=value('confirm')):
                    raise ValueError('Choose a new password of at least 12 characters and confirm it')
                with admin_db() as cx:
                    row = cx.execute('SELECT password_hash FROM admins WHERE username=?',(actor,)).fetchone()
                    if not row or not verify_password(current,row['password_hash']):
                        raise PermissionError('Current password is incorrect')
                    cx.execute('UPDATE admins SET password_hash=? WHERE username=?',(password_hash(new),actor))
                audit(actor,actor,'password_changed',{})
                self.server.cookie_key = secrets.token_bytes(32)
                return self.redirect('/login','rm_admin=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0')
            elif path == '/admin/group':
                name = value('name').strip()
                if not name or len(name)>70: raise ValueError('Invalid group name')
                with db() as cx: cx.execute('INSERT INTO groups(name) VALUES(?)',(name,))
                audit(actor,name,'add_group',{})
            elif path == '/admin/option':
                name, lst = value('name').strip(), value('list').strip()
                if lst in destination_reserved(): raise ValueError('Destination list reserved')
                if not name or len(name)>70 or not VALID_LIST.fullmatch(lst):
                    raise ValueError('Invalid route option or address-list name')
                with db() as cx:
                    cx.execute('INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,?)',
                              (int(value('group')),name,lst,1 if value('default')=='1' else 0))
                audit(actor,lst,'add_option',{'default':value('default')=='1'})
            elif path == '/admin/permission':
                principal = value('principal').strip()
                if not re.fullmatch(r'(ppp|hotspot):[^\s]{1,100}',principal): raise ValueError('Bad user identity')
                ids = sorted(set(int(v) for v in values.get('allowed',[])))
                if not set(ids).issubset({o['id'] for o in all_options()}): raise ValueError('Unknown option ID')
                can_change = 1 if value('can_change')=='1' else 0
                with db() as cx:
                    cx.execute('INSERT INTO policies(principal,can_change,allowed) VALUES(?,?,?) ON CONFLICT(principal) DO UPDATE SET can_change=excluded.can_change,allowed=excluded.allowed',
                              (principal,can_change,json.dumps(ids)))
                audit(actor,principal,'set_policy',{'can_change':bool(can_change),'allowed':ids})
            elif path == '/admin/selection':
                principal = value('principal')
                sessions = active_sessions()
                ids = sorted(set(int(v) for v in values.get('option',[])))
                set_selection(actor,principal,ids,sessions,privileged=True)
            elif path == '/admin/sync':
                sessions = active_sessions()
                for principal in sorted({s['principal'] for s in sessions}):
                    apply_for_principal(principal,sessions)
                audit(actor,'online','sync_all',{'count':len(sessions)})
            elif path == '/admin/new-admin':
                name, pw = value('username').strip(), value('password')
                if not re.fullmatch(r'[a-zA-Z0-9._-]{3,50}',name) or not pw:
                    raise ValueError('Invalid admin name or empty password')
                with admin_db() as cx: cx.execute('INSERT INTO admins VALUES (?,?)',(name,password_hash(pw)))
                audit(actor,name,'new_admin',{})
            else:
                return self.send_html(render('Not found'),404)
            self.redirect('/admin')
        except Exception as exc:
            back='/admin?router='+ROUTER_ID.get()
            if path=='/admin/router' and values.get('new_router',['0'])[0]=='1':
                back+='&new=1#settings'
            elif path.startswith(('/admin/destinations/','/admin/lists/')):
                back+='#destinations'
            elif path.startswith('/admin/feeds/'):
                back+='#destinations' if unified.migrated(UNIFIED_APP) else '#exports'
            elif path.startswith('/admin/router'):
                back+='#settings'
            self.send_html(render('<section class="card"><h2>تغییر انجام نشد</h2><p>'+escape(exc)+'</p><p><a href="'+escape(back)+'">بازگشت</a></p></section>'),400)

    def router_script_page(self,rid,script):
        field=self.csrf_field()
        body=('<section class="card"><h2>Saved &amp; script generated / ذخیره شد و اسکریپت آماده است</h2>'
              '<p>Copy and run in WinBox Terminal, then test the connection. / کپی و اجرا کنید، سپس اتصال را تست کنید.</p>'
              '<p role="status">Pending / در انتظار بررسی اتصال</p>'
              '<textarea id="router-script-output" readonly rows="24" dir="ltr" style="width:100%;min-height:420px;font-family:monospace">'+escape(script)+'</textarea>'
              '<button type="button" class="secondary" data-copy-router-script>Copy Script / کپی اسکریپت</button>'
              '<p id="router-script-status" role="status"></p>'
              '<form method="post" action="/admin/router/test">'+field+'<button>Test Connection / بررسی اتصال</button></form>'
              '<p><a href="/admin?router='+escape(rid)+'#settings">Back to settings / بازگشت</a></p></section>')
        return self.send_html(render(body,'مدیریت'))

    def login_page(self, error=False):
        # Standalone, mobile-first login with no external resources.
        notice = '<div class="error" role="alert">نام کاربری یا رمز عبور صحیح نیست.</div>' if error else ''
        page = '''<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light">
<title>ورود مدیریت | EMS Route Manager</title>
<style>
:root{font-family:Tahoma,"Segoe UI",Arial,sans-serif;color:#17243d;background:#f3f6fb}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;padding:24px 16px;background:radial-gradient(ellipse at 18% 9%,#e4eeff 0,transparent 46%),#f3f6fb}
.shell{width:100%;max-width:420px}
.brand{display:flex;align-items:center;gap:12px;justify-content:center;margin-bottom:26px;direction:ltr}
.logo{width:44px;height:44px;display:grid;place-items:center;background:linear-gradient(135deg,#2764dd,#133c94);border-radius:14px;color:white;font:bold 18px "Segoe UI",Arial,sans-serif;box-shadow:0 8px 22px #174ba327}
.ems-original-logo{display:block;object-fit:contain;background:#fff;border-radius:8px;padding:3px;flex-shrink:0}
.brand-name{color:#17243d;font:bold 17px "Segoe UI",Arial,sans-serif;letter-spacing:-.3px}
.card{background:#fff;border:1px solid #e5ebf4;border-radius:22px;padding:36px;box-shadow:0 18px 48px rgba(19,48,96,.075)}
.eyebrow{font-size:12px;color:#3365b9;font-weight:700;margin:0 0 7px}
h1{font-size:24px;margin:0 0 9px;line-height:1.5;letter-spacing:-.4px}
.intro{color:#6c7b94;font-size:13px;margin:0 0 29px;line-height:1.9}
label{display:block;color:#34455f;font-size:13px;font-weight:700;margin:0 0 8px}
.field{margin-bottom:19px}
input{width:100%;height:47px;border:1px solid #dbe3ee;border-radius:11px;padding:0 14px;font:14px Tahoma,Arial,sans-serif;background:#fdfefe;color:#17243d;outline:none;transition:border-color .15s,box-shadow .15s}
input:focus{border-color:#3674e8;box-shadow:0 0 0 3px #dceaff}
input::placeholder{color:#9daac0}
input[type=password]{direction:ltr;text-align:left}
button{width:100%;height:49px;border:0;border-radius:11px;color:white;background:#245bd2;font:700 14px Tahoma,Arial,sans-serif;cursor:pointer;box-shadow:0 5px 14px #245bd22d;margin-top:5px}
button:hover{background:#194cbf}
button:focus-visible{outline:3px solid #a9c7ff;outline-offset:3px}
.error{border:1px solid #f2c4c4;background:#fff5f5;color:#a32933;border-radius:10px;padding:11px 13px;font-size:13px;margin-bottom:20px}
.footer{border-top:1px solid #edf1f7;margin-top:28px;padding-top:18px;display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:12px;color:#8591a4}
a{color:#245bd2;text-decoration:none;font-weight:700}
a:hover{text-decoration:underline}
.caption{font-size:12px;color:#98a5b7;text-align:center;margin-top:20px}
@media(max-width:460px){body{padding:16px 12px}.card{padding:27px 22px;border-radius:18px}h1{font-size:22px}.brand{margin-bottom:19px}}
</style>
</head>
<body>
<main class="shell">
<div class="lang-switch login-language" role="group" aria-label="Language"><button type="button" data-set-lang="fa" aria-pressed="true">FA</button><button type="button" data-set-lang="en" aria-pressed="false">EN</button></div><div class="brand"><img class="ems-original-logo" src="/assets/ems-logo.svg" alt="EMSebi" width="72" height="35"><span class="brand-name">EMS Route Manager</span></div>
<section class="card" aria-labelledby="login-title">
<p class="eyebrow">پنل مدیریت</p>
<h1 id="login-title">ورود به حساب</h1>
<p class="intro">برای مدیریت گزینه‌های Address List و دسترسی کاربران وارد شوید.</p>
<!--LOGIN_ERROR-->
<form action="/login" method="post">
<div class="field"><label for="username">نام کاربری</label><input id="username" name="username" type="text" autocomplete="username" placeholder="admin" required autofocus></div>
<div class="field"><label for="password">رمز عبور</label><input id="password" name="password" type="password" autocomplete="current-password" placeholder="رمز مدیریت" required></div>
<button type="submit">ورود به پنل مدیریت</button>
</form>
<div class="footer"><span>فقط مدیریت Address List</span><a href="/">پنل انتخاب مسیر کاربران</a></div>
</section>
<p class="caption"><small>EMSebi · Ebrahim Mamani · <a href="https://github.com/emsebi/MikroTik-Route-Manager" target="_blank" rel="noopener noreferrer">★ GitHub</a> · <a href="https://t.me/EMSebi" target="_blank" rel="noopener noreferrer">Telegram</a> · <a href="https://reymit.ir/EMSebi" target="_blank" rel="noopener noreferrer">Donate / حمایت</a></small></p>
</main>
<script src="/assets/i18n.js" defer></script>
</body></html>'''
        self.send_html(page.replace('<!--LOGIN_ERROR-->', notice).replace('</style>', EMS_LOGIN_THEME_CSS + '</style>', 1))

    def user_page(self):
        ip = self.client_ip()
        try:
            sessions = active_sessions()
        except Exception:
            message = ('ارتباط با روتر برقرار نیست. لطفاً بعداً دوباره تلاش کنید. '
                       'مدیر می‌تواند اتصال MikroTik را از بخش مدیریت بررسی کند.')
            body = '<section class="card hero"><p class="eyebrow">انتخاب مسیر اینترنت</p><h1>انتخاب مسیر</h1>' \
                   '<div class="warning-notice" role="status">' + message + '</div></section>'
            return self.send_html(render(body))
        own = [s for s in sessions if s['ip'] == ip]
        if len(own) != 1:
            body = ('<section class="card hero"><p class="eyebrow">انتخاب مسیر اینترنت</p>'
                    '<h1>انتخاب مسیر</h1><p class="muted">برای مشاهده مسیرهای خود، ابتدا اتصال VPN یا HotSpot را برقرار کنید.</p>'
                    '<div class="warning-notice">اتصال فعالی برای این دستگاه پیدا نشد.</div>'
                    '<p class="muted">IP فعلی: <code>' + escape(ip) + '</code></p></section>')
            return self.send_html(render(body))
        principal = own[0]['principal']
        selected = session_selection(own[0])
        policy = get_policy(principal)
        options = all_options()
        try:
            with ROUTER_LOCK:
                selected = session_selection(own[0])
                synced = [reconcile_session(own[0],selected)]
        except Exception:
            body = ('<section class="card hero"><h1>انتخاب مسیر</h1>'
                    '<p class="muted">کاربر: ' + escape(own[0]['name']) + '</p>'
                    '<div class="warning-notice" role="status">امکان بررسی یا اعمال مسیر روی روتر وجود ندارد. '
                    'مسیر فعال فعلاً قابل تأیید نیست.</div></section>')
            return self.send_html(render(body))
        selected_set = set(selected)
        allowed_set = set(policy['allowed']) if policy['can_change'] else set()
        # Only reveal the current profile and groups explicitly granted to this username.
        groups = [g for g in all_groups() if g['options'] and (
            {o['id'] for o in g['options']} == selected_set or
            {o['id'] for o in g['options']}.issubset(allowed_set))]
        active_groups = [
            g for g in groups if {o['id'] for o in g['options']} == selected_set
        ]
        active = active_groups[0] if active_groups else None
        active_html = (escape(active['icon']) + ' <strong>' + escape(active['name']) + '</strong>'
                       if active else 'پروفایل نامشخص')
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        changed = query.get('updated') == ['1']
        hero = (
            '<section class="card user-summary" aria-label="وضعیت اتصال شما">'
            '<div><p class="eyebrow">مسیر اینترنت</p><h1>انتخاب مسیر</h1>'
            '<div class="user-meta"><span>کاربر: <strong>' + escape(own[0]['name']) + '</strong></span>'
            '<span>' + escape(own[0]['kind']) + '</span>'
            '<span><span data-ip-internal-label data-i18n-ignore>IP داخلی</span> <code dir="ltr">' + escape(ip) + '</code></span></div>'
            '<div class="user-meta" data-public-ip-panel="'+('updated' if changed else 'initial')+'">'
            '<span><span data-ip-label data-i18n-ignore>IP اینترنتی (IPv4)</span>: <code dir="ltr" data-public-ip-value data-i18n-ignore>—</code></span>'
            '<button type="button" class="secondary ip-refresh" data-ip-refresh data-i18n-ignore>بررسی مجدد</button>'
            '<small data-ip-status data-i18n-ignore role="status">در حال بررسی IP خروجی…</small></div></div>'
            '<div class="active-summary"><span>✓ فعال:</span>' + active_html + '</div></section>')
        message = ('<div class="success-notice" role="status"><span>✓ پروفایل تغییر کرد.</span> · '
                   '<span data-ip-after-label data-i18n-ignore>IP اینترنتی پس از تغییر</span>: '
                   '<code dir="ltr" data-public-ip-value data-i18n-ignore>—</code></div>'
                   if changed else '')
        sections = []
        for group in groups:
            ids = {o['id'] for o in group['options']}
            is_active = ids == selected_set
            policy_allowed = bool(policy['can_change'] and ids.issubset(allowed_set))
            icon = '<span class="tile-icon" aria-hidden="true">' + escape(group['icon']) + '</span>'
            title = '<span class="tile-name">' + escape(group['name']) + '</span>'
            if is_active:
                tile = ('<div class="profile-tile is-active" aria-current="true">'
                        '<span class="tile-check">✓ فعال</span>' + icon + title + '</div>')
            elif policy_allowed:
                tile = ('<form class="profile-form" action="/select-profile" method="post">'
                        + self.csrf_field()
                        + f'<input type="hidden" name="group_id" value="{group["id"]}">'
                        + '<button type="submit" class="profile-tile" aria-label="انتخاب پروفایل '
                        + escape(group['name']) + '">' + icon + title + '</button></form>')
            else:
                tile = ('<div class="profile-tile" aria-disabled="true">'
                        + icon + title + '</div>')
            sections.append(tile)
        if sections:
            profile_html = ('<section aria-label="پروفایل‌ها">'
                            '<div class="selector-head"><h2>پروفایل‌های شما</h2>'
                            '<p>برای تغییر، یک گزینه را لمس کنید</p></div>'
                            '<div class="profile-grid">' + ''.join(sections) + '</div></section>')
        else:
            profile_html = '<div class="profile-empty">پروفایل مجازی برای انتخاب ثبت نشده است.</div>'
        warnings = sorted({x for result in synced for x in result['unmanaged_overlap']})
        warning_html = '<div class="warning-notice">تداخل با تنظیمات دیگری در روتر وجود دارد. لطفاً به مدیر اطلاع دهید.</div>' if warnings else ''
        self.send_html(render(hero + message + profile_html + warning_html + '<script src="/assets/public-ip.js" defer></script>'),public_ip=True)


    def admin_page(self):
        meta=router_meta()
        adding=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('new')==['1']
        router_error = ''
        try:
            sessions = active_sessions()
            if meta['mode']=='destination': router_request('GET','ip/firewall/address-list',timeout=2)
        except Exception as exc:
            sessions = []
            router_error = str(exc)
        options = all_options()
        # Read-only suggestions from RouterOS. Admin may still enter a custom value.
        known_lists = []
        known_users = {'ppp':set(), 'hotspot':set()}
        if not router_error:
            try:
                known_lists = sorted({str(x['list']) for x in (
                    router_request('GET','ip/firewall/address-list',timeout=1) or []) if x.get('list')})[:400]
            except Exception:
                pass
            for mode, endpoint in ((('ppp','ppp/secret'),('hotspot','ip/hotspot/user')) if meta['mode']=='full' else ()):
                try:
                    known_users[mode] = {str(x['name']) for x in (
                        router_request('GET',endpoint,timeout=1) or []) if x.get('name')}
                except Exception:
                    pass
        with db() as cx:
            groups = [dict(r) for r in cx.execute('SELECT * FROM groups ORDER BY id')]
            policies = [dict(r) for r in cx.execute('SELECT p.*,d.group_id AS default_group_id FROM policies p LEFT JOIN user_defaults d ON d.principal=p.principal ORDER BY p.principal')]
            auditrows = [dict(r) for r in cx.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 12')]
        host,port = get_router_config()
        router_user = setting('router_user')
        fresh_router = adding or not router_user
        scheme = 'http' if fresh_router else setting('router_scheme','https')
        tls_checked = setting('router_verify_tls','true').lower() in ('true','1','yes')
        ca_configured = bool(setting('router_ca_pem','')) and not adding
        pin_configured = setting('router_tls_pin','') if not adding else ''
        csrf = self.csrf_field()
        testmsg = ('❌ اتصال به روتر برقرار نیست: '+router_error) if router_error else f'✅ اتصال به روتر برقرار است؛ {len(sessions)} نشست آنلاین'
        groups = all_groups()
        body = f'<section class="card hero"><h1>مدیریت مسیر کاربران</h1><p class="muted">دسترسی انتخاب پروفایل بر اساس نام کاربری VPN/HotSpot تعریف می‌شود؛ برای گروه‌ها رمز جداگانه لازم نیست.</p></section>'
        selector='<section class="card" data-current-router="'+escape(meta['id'])+'"><h2>انتخاب روتر</h2><div class="profile-actions">'+''.join('<a class="pill" '+('aria-current="true" ' if r['id']==meta['id'] else '')+'href="/admin?router='+r['id']+'"><span data-i18n-ignore>'+escape(r['name'])+'</span>'+(' ✓' if r['id']==meta['id'] else '')+'</a>' for r in routers())+'<a class="pill" href="/admin?router='+meta['id']+'&amp;new=1#settings">+ افزودن روتر جدید</a></div><p class="muted">'+escape(meta['name'])+' · '+escape('Destination only' if meta['mode']=='destination' else meta['cidrs'] or 'Single router')+' · '+escape(testmsg)+'</p></section>'
        management='<section class="card"><h2>Registered Routers / روترهای ثبت‌شده</h2><table><tr><th>Router / Identity</th><th>Endpoint</th><th>Connection</th><th>Mode / CIDR</th><th>Actions</th></tr>'
        registered=routers()
        for entry in registered:
            with router_scope(entry['id']):
                endpoint,api_port=get_router_config()
                health=router_health()
                field=self.csrf_field()
            link='/admin?router='+entry['id']
            mode_label='Destination Only' if entry['mode']=='destination' else 'Full'
            checked=health.get('checked',0)
            last_check=time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(checked)) if checked else '—'
            identity=health.get('identity','')
            info=' · '.join(v for v in (health.get('board-name',''),health.get('version',''),('Uptime '+health['uptime']) if health.get('uptime') else '',('CPU '+health['cpu-load']+'%') if health.get('cpu-load') else '') if v)
            state=health.get('status','Pending')
            state_class='ok' if state=='Connected' else 'error' if state=='Disconnected' else 'muted'
            management+='<tr><td>'+escape(entry['name'])+(' ✓' if entry['id']==meta['id'] else '')+'<div class="muted" dir="auto">'+escape(identity)+'</div><small>'+escape(info)+'</small></td><td dir="ltr">'+escape(endpoint)+':'+str(api_port)+'</td><td><strong class="'+state_class+'">'+escape(state)+'</strong><div class="muted">'+escape(last_check)+'</div><small>'+escape(health.get('error',''))+'</small></td><td>'+escape(mode_label+' · '+(entry['cidrs'] or '—'))+'</td><td><div class="router-actions"><a class="router-action" data-router-section="settings" href="'+link+'#settings">ویرایش</a>'
            if entry['mode']=='full':
                management+='<a class="router-action" data-router-section="profiles" href="'+link+'#profiles">پروفایل‌ها</a>'
            management+='<a class="router-action" data-router-section="destinations" href="'+link+'#destinations">Destination Lists</a><form method="post" action="/admin/router/test">'+field+'<button class="router-action">Test Connection</button></form>'
            if len(registered)>1:
                management+='<form method="post" action="/admin/router/delete" data-router-delete="'+escape(entry['name'])+'">'+field+'<input type="hidden" name="confirm_delete" value="0"><button type="submit" class="router-action danger-btn">حذف</button></form>'
            management+='</div></td></tr>'
        management+='</table><p class="muted">حذف روتر فقط مدیریت آن را متوقف می‌کند؛ اطلاعات قبلی و تنظیمات MikroTik حفظ می‌شوند. حداقل یک روتر باید باقی بماند.</p></section>'
        if adding and any(r['mode']=='full' and not r['cidrs'] for r in registered):
            management+='<section class="card"><p role="alert">برای افزودن روتر Full دوم، ابتدا رنج کاربران روتر Full موجود را در ویرایش آن ذخیره کنید. Destination Only به رنج نیاز ندارد.</p><p class="muted">Before adding another Full router, save the existing Full router client CIDRs. Destination Only does not need client ranges.</p></section>'
        hero = body+selector+'<section class="card"><p class="muted">برای جابه‌جایی IP کاربران یا ارسال مستقیم لیست مقصد، دسترسی REST روتر لازم است. برای تولید فایل ASN/CIDR و Fetch/Import هیچ IP، نام کاربری یا رمز روتر لازم نیست.</p></section>'
        body = f'''<section class="card"><h2>ساخت گروه جدید</h2>
        <form class="profile-editor" method="post" action="/admin/group/save">{csrf}
        <label class="profile-label">نام گروه<input name="name" placeholder="مثلاً VPN یا Germany" maxlength="70" required></label>
        <label class="profile-label">آیکن گروه <span class="muted">ایموجی را انتخاب یا داخل کادر Paste کنید</span>
        <input name="icon" value="🌐" maxlength="16" placeholder="🇺🇸 🌍 🔀"></label>
        <div class="icon-presets" aria-label="نمونه آیکن‌ها">
          <button type="button" data-icon="🇺🇸">🇺🇸</button><button type="button" data-icon="🇬🇧">🇬🇧</button>
          <button type="button" data-icon="🇮🇷">🇮🇷</button><button type="button" data-icon="🇩🇪">🇩🇪</button>
          <button type="button" data-icon="🌐">🌐</button><button type="button" data-icon="🔀">🔀</button>
          <button type="button" data-icon="🛡️">🛡️</button><button type="button" data-icon="⚡">⚡</button>
        </div>
        <label class="profile-label">Address List</label>
        <div class="profile-lists">
          <div class="profile-list-row"><input name="list_name" list="router-lists" placeholder="انتخاب از روتر یا درج نام جدید" required><button class="secondary" type="button" data-remove-list>×</button></div>
        </div>
        <div class="profile-actions"><button type="button" class="secondary" data-add-list>+ افزودن Address List</button><button type="submit">ایجاد گروه</button></div>
        </form><datalist id="router-lists">'''
        body += ''.join('<option value="' + escape(name) + '">' for name in known_lists)
        body += '</datalist></section>'
        active_groups = [g for g in groups if g['options']]
        def default_menu(selected=0):
            return '<label>پروفایل پیش‌فرض اختصاصی<select name="default_group_id"><option value="0">پیش‌فرض عمومی</option>'+''.join(f'<option value="{g["id"]}" {"selected" if g["id"]==selected else ""}>{escape(g["name"])}</option>' for g in active_groups)+'</select></label>'
        if active_groups:
            body += f'<section class="card"><h2>پروفایل پیش‌فرض عمومی</h2><form method="post" action="/admin/group/default">{csrf}<div class="grid"><select name="group_id">'
            body += ''.join(
                f'<option value="{g["id"]}" {"selected" if g["is_default"] else ""}>{escape(g["name"])}</option>'
                for g in active_groups)
            body += '</select><button>ذخیره پیش‌فرض</button></div></form><p class="muted">کاربران تعریف‌نشده از پیش‌فرض عمومی و کاربران تعریف‌شده از آخرین انتخاب خود استفاده می‌کنند.</p></section>'
        # Permissions are intentionally based on the RouterOS username, NEVER on IP.
        profiles = body
        body = f'<section class="card"><h2>دسترسی کاربران</h2><p class="muted">نام کاربر میکروتیک را بنویسید و گروه‌های قابل انتخاب را مشخص کنید. هیچ رمز جداگانه‌ای لازم نیست.</p>'
        body += f'<form id="grant-user-form" method="post" action="/admin/user/save">{csrf}<div class="grid">'
        body += '<label>نام کاربر<input type="text" name="username" list="router-users" placeholder="نام کاربری VPN یا HotSpot" maxlength="100" autocomplete="off" required></label>'
        router_users = sorted(known_users['ppp'] | known_users['hotspot'])[:400]
        body += '<datalist id="router-users">'
        body += ''.join('<option value="' + escape(name) + '">' for name in router_users)
        body += '</datalist>'
        body += '<label>نوع اتصال<select name="service"><option value="ppp">VPN / PPP</option><option value="hotspot">HotSpot</option></select></label></div>'
        body += '<h3>دسترسی به انتخاب گروه‌ها</h3><div class="permission-checks">'
        for group in active_groups:
            body += (f'<label class="permission-option"><input type="checkbox" name="group_id" value="{group["id"]}">'
                     + escape(group['icon']) + ' ' + escape(group['name']) + '</label>')
        body += '</div>'+default_menu()+'<p class="muted">گروهی انتخاب نشود، کاربر اجازه تغییر مسیر ندارد.</p><button type="submit">ذخیره دسترسی کاربر</button></form></section>'
        body += '<section class="card"><h2>دسترسی‌های ثبت‌شده</h2>'
        if not policies:
            body += '<p class="muted">هنوز دسترسی اختصاصی برای هیچ کاربری ثبت نشده است.</p>'
        for policy in policies:
            principal = policy['principal']
            service, user = principal.split(':',1) if ':' in principal else ('ppp',principal)
            allowed_ids = set(json.loads(policy['allowed'])) if policy['can_change'] else set()
            permitted_groups = [
                g for g in active_groups if {o['id'] for o in g['options']}.issubset(allowed_ids)]
            names = '، '.join(g['name'] for g in permitted_groups) or 'بدون دسترسی'
            body += (f'<details class="permission-record"><summary><strong>{escape(user)}</strong> '
                     + f'<span class="muted">({escape(service)})</span> '
                     + f'<span class="pill">{escape(names)}</span></summary>'
                     + f'<form action="/admin/user/save" method="post">{csrf}'
                     + f'<input type="hidden" name="principal" value="{escape(principal)}">'
                     + '<h3>ویرایش گروه‌های مجاز</h3><div class="permission-checks">')
            for group in active_groups:
                enabled = {o['id'] for o in group['options']}.issubset(allowed_ids)
                body += (f'<label class="permission-option"><input type="checkbox" name="group_id" '
                         + f'value="{group["id"]}" {"checked" if enabled else ""}>'
                         + escape(group['icon']) + ' ' + escape(group['name']) + '</label>')
            body += ('</div>'+default_menu(policy['default_group_id'] or 0)+'<button type="submit">ذخیره تغییرات</button></form>'
                     + f'<form class="subtle-form" method="post" action="/admin/user/delete">{csrf}'
                     + f'<input type="hidden" name="principal" value="{escape(principal)}">'
                     + '<button type="submit" class="danger-btn" data-delete-user>حذف دسترسی کاربر</button></form></details>')
        body += '</section>'
        users = body
        body = '<h2 style="margin:24px 3px 10px">گروه‌های موجود · ویرایش یا حذف</h2>'
        for group in groups:
            default_note = '<span class="pill live">پیش‌فرض</span>' if group['is_default'] else ''
            body += (f'<details class="card"><summary>{escape(group["name"])} · '
                     f'{len(group["options"])} Address List {default_note}</summary>'
                     + f'<form method="post" action="/admin/group/save" class="profile-editor">{csrf}'
                     + f'<input type="hidden" name="group_id" value="{group["id"]}">'
                     + f'<label class="profile-label">نام گروه<input name="name" required maxlength="70" value="{escape(group["name"])}"></label>'
                     + f'<label class="profile-label">آیکن گروه<input name="icon" maxlength="16" value="{escape(group["icon"])}" placeholder="ایموجی را اینجا Paste کنید"></label>'
                     + '<div class="icon-presets"><button type="button" data-icon="🇺🇸">🇺🇸</button><button type="button" data-icon="🇬🇧">🇬🇧</button><button type="button" data-icon="🇮🇷">🇮🇷</button><button type="button" data-icon="🇩🇪">🇩🇪</button><button type="button" data-icon="🌐">🌐</button><button type="button" data-icon="🔀">🔀</button></div>'
                     + '<label class="profile-label">Address Listهای این گروه</label><div class="profile-lists">')
            for option in group['options']:
                body += (f'<div class="profile-list-row"><input name="list_name" '
                         f'value="{escape(option["list_name"])}" list="router-lists" required>'
                         '<button type="button" class="secondary" data-remove-list>×</button></div>')
            if not group['options']:
                body += ('<div class="profile-list-row"><input name="list_name" placeholder="Address List" required>'
                         '<button type="button" class="secondary" data-remove-list>×</button></div>')
            body += ('</div><div class="profile-actions"><button type="button" class="secondary" data-add-list>'
                     '+ افزودن Address List</button><button type="submit">ذخیره تغییرات</button>'
                     '</div></form>')
            body += (f'<form class="subtle-form" method="post" action="/admin/group/delete">{csrf}'
                     f'<input type="hidden" name="group_id" value="{group["id"]}">'
                     '<button type="submit" class="danger-btn" data-delete-group>حذف گروه</button></form></details>')
        # A single source of truth for RouterOS connection and copyable bootstrap.
        # Never render the stored router password back into HTML.
        script_group = 'ems-route-group' if fresh_router else setting('router_api_group','ems-route-group')
        script_source = '' if fresh_router else setting('router_allow_source','')
        script_policy = 'write' if fresh_router else setting('router_api_policy','write')
        role_read = 'selected' if script_policy == 'read' else ''
        role_write = 'selected' if script_policy != 'read' else ''
        profiles += body
        profiles='<section class="card"><h2 id="profiles-router-title"><span>پروفایل‌های روتر</span> · <span data-i18n-ignore>'+escape(meta['name'])+'</span></h2><p class="muted">پروفایل‌ها و دسترسی کاربران فقط برای همین روتر ذخیره می‌شوند.</p></section>'+profiles
        if fresh_router:
            host,port,router_user=('' if adding else host),'80','ems-route-api'
            tls_checked=True
        multi_full = any(r['id'] != meta['id'] and r['mode']=='full' for r in registered) or (adding and any(r['mode']=='full' for r in registered))
        router_name_default = f'Router-{len(registered)+1:02d}' if adding else meta['name']
        body = f'''<details class="card" id="router-connection" open>
          <summary>اتصال MikroTik و ساخت کانفیگ REST API</summary>
          <p class="muted" role="status">{escape('ابتدا مشخصات روتر را تکمیل کنید. / Enter router details first.' if fresh_router else testmsg)}</p>
          <p><strong>۱. مشخصات روتر / Router details</strong></p>
          <form id="router-connection-form" method="post" action="/admin/router" autocomplete="off">{csrf}
            <input type="hidden" name="new_router" value="{1 if adding else 0}">
            <div class="grid">
              <label>نام روتر<input name="router_name" value="{escape(router_name_default)}" required></label>
              <label>IP یا DNS روتر<input type="text" name="host" value="{escape(host)}" required></label>
              <label>پورت REST<input type="number" name="port" value="{port}" min="1" max="65535" required></label>
              <label>نام کاربری API روتر<input type="text" name="username" value="{escape(router_user)}" required></label>
              <label>رمز API روتر (خالی = بدون تغییر)<input type="password" name="password" autocomplete="new-password" {'required' if fresh_router else ''}></label>
            </div>
            <p class="muted" id="router-protocol-summary">{'HTTP (REST / www)' if scheme=='http' else 'HTTPS (REST / www-ssl)'}</p>
            <button type="button" class="secondary" id="router-simple-switch" {'hidden' if scheme=='http' else ''}>اتصال ساده HTTP / Use simple HTTP</button>
            <p id="router-http-warning" class="muted" {'hidden' if scheme!='http' else ''}>HTTP رمزنگاری ندارد؛ فقط شبکه مدیریتی ایزوله یا تونل رمزنگاری‌شده. / HTTP: isolated management network or encrypted tunnel only.</p>
            <details id="router-advanced-options" {'open' if multi_full else ''}><summary>تنظیمات پیشرفته / Advanced settings</summary>
            <div class="grid">
              <label>روش اتصال / Connection<select name="scheme" id="router-scheme"><option value="http" {'selected' if scheme=='http' else ''}>HTTP (REST / www)</option><option value="https" {'selected' if scheme=='https' else ''}>HTTPS (REST / www-ssl)</option></select></label>
              <label>حالت روتر<select name="router_mode"><option value="full" {'selected' if adding or meta['mode']=='full' else ''}>Full Route Manager</option><option value="destination" {'selected' if not adding and meta['mode']=='destination' else ''}>Destination Lists Only</option></select></label>
              <label>رنج کاربران IPv4 (CIDR) — در حالت Destination Only لازم نیست<input name="cidrs" value="{escape('' if adding else meta['cidrs'])}" placeholder="10.10.1.0/24, 10.20.1.0/24"></label>
              <label>نام گروه REST API<input type="text" name="api_group" value="{escape(script_group)}" maxlength="40" required></label>
              <label>میزان دسترسی<select name="api_role"><option value="read" {role_read}>فقط مشاهده</option><option value="write" {role_write}>خواندن و تغییر Address List</option></select></label>
              <label>IP مجاز پنل (CIDR، اختیاری)<input type="text" name="api_source" value="{escape(script_source)}" placeholder="مثلاً 10.1.1.5/32" inputmode="text"></label>
            </div>
            <details id="router-tls-options" {'hidden' if scheme=='http' else ''}><summary>Advanced HTTPS settings / تنظیمات پیشرفته HTTPS</summary>
            <label><input type="checkbox" name="verify_tls" value="1" {'checked' if tls_checked else ''}> بررسی گواهی HTTPS</label>
            <label>Router SHA-256 fingerprint / اثر انگشت گواهی روتر<input name="tls_pin" dir="ltr" maxlength="95" value="{escape(pin_configured)}" placeholder="Copy EMS TLS fingerprint from WinBox Terminal"></label>
            <p class="muted">Verify the fingerprint directly in WinBox Terminal before saving. Pinning takes priority over CA verification; changed certificates fail closed. / اثر انگشت را مستقیماً از ترمینال روتر تأیید کنید. با تغییر گواهی اتصال متوقف می‌شود.</p>
            <label><input type="checkbox" name="clear_pin" value="1"> Remove saved fingerprint / حذف اثر انگشت</label>
            <label>CA certificate (PEM) / گواهی عمومی CA<textarea name="ca_pem" rows="5" dir="ltr" maxlength="16000" style="width:100%;box-sizing:border-box;font-family:monospace" placeholder="-----BEGIN CERTIFICATE-----"></textarea></label>
            <p class="muted">{'CA saved / گواهی ذخیره شده است؛ خالی = حفظ گواهی' if ca_configured else 'Optional if using fingerprint or public CA / در صورت استفاده از اثر انگشت یا CA عمومی اختیاری است.'}</p>
            <label><input type="checkbox" name="clear_ca" value="1"> Remove saved CA / حذف CA ذخیره‌شده</label>
            <p class="muted">HTTPS verification is recommended. Disable only for temporary isolated troubleshooting / بررسی TLS را فقط برای تست موقت در شبکه ایزوله خاموش کنید.</p>
            </details>
            </details>
            <hr>
            <p><strong>۲. راه‌اندازی روتر / Configure router</strong></p>
            <p class="muted">ذخیره و تولید را یک بار انجام دهید؛ رمز ذخیره‌شده برای تولید اسکریپت استفاده می‌شود. سپس اسکریپت را در WinBox اجرا کنید و Test Connection بزنید.</p>
            <button type="submit" name="generate_script" value="1" class="secondary" data-save-generate>Save &amp; Generate Script / ذخیره و تولید اسکریپت</button>
            <div id="router-script-box" hidden>
              <label>اسکریپت RouterOS قابل کپی<textarea id="router-script-output" rows="24" dir="ltr" style="display:block;width:100%;box-sizing:border-box;min-height:420px;resize:vertical;text-align:left;direction:ltr;font-family:monospace" readonly
                placeholder="Generate one script for the selected REST protocol / تولید اسکریپت روش انتخابی"></textarea></label>
              <button type="button" class="secondary" data-copy-router-script>کپی اسکریپت</button>
            </div>
            <span id="router-script-status" class="muted" role="status" aria-live="polite" style="display:block;margin-top:10px;white-space:normal"></span>
            <p class="muted">HTTP: RouterOS 7.9+؛ تنظیمات فایروال و محدودیت موجود سرویس دست‌نخورده می‌ماند. / Existing firewall and service restrictions are preserved.</p>
            <hr>
            <p><strong>۳. ذخیره و بررسی اتصال / Save and check connection</strong></p>
            <button type="submit" name="check_connection" value="1">ذخیره و بررسی اتصال / Save &amp; Check</button>
          </form>
        </details>'''
        settings_panel = management+body+'<section class="card"><p class="muted">پورت وب از منوی نصب روی میزبان تغییر می‌کند؛ تغییر NAT یا Port Forward بر عهده مدیر است.</p><code>docker exec -it mikrotik-route-manager ems-list</code></section>'
        body = f'<section class="card"><div class="row"><h2>کاربران آنلاین ({len({s["principal"] for s in sessions})})</h2><span class="muted">هر نام کاربری یک ردیف</span></div><div class="online-list">'
        user_sessions = {}
        for sess in sessions:
            user_sessions.setdefault(sess['principal'],[]).append(sess)
        for principal, connections in user_sessions.items():
            user = connections[0]['name']
            ips = '، '.join(escape(x['ip']) for x in connections)
            granted = get_policy(principal)
            grants = [g['name'] for g in active_groups
                      if granted['can_change'] and {o['id'] for o in g['options']}.issubset(set(granted['allowed']))]
            svc = 'hotspot' if principal.startswith('hotspot:') else 'ppp'
            body += ('<div class="online-user"><div><strong>' + escape(user)
                     + '</strong> <button type="button" class="secondary"'
                     + ' data-grant-user="' + escape(user) + '"'
                     + ' data-grant-service="' + svc + '">دسترسی</button>'
                     + '<div class="permitted">گروه‌های مجاز: '
                     + escape('، '.join(grants) or 'تعریف نشده') + '</div></div>'
                     + '<div><div class="meta">' + escape(str(len(connections))) + ' اتصال · '
                     + ips + '</div>')
            for conn in connections:
                selected_ids=set(session_selection(conn))
                name=next((g['name'] for g in active_groups if {o['id'] for o in g['options']}==selected_ids),'بدون پروفایل')
                body += ('<div class="chosen">'+escape(conn['ip'])+' · '+escape(name)+'</div>'
                         + f'<form method="post" action="/admin/user/route">{csrf}<input type="hidden" name="principal" value="{escape(principal)}"><input type="hidden" name="ip" value="{escape(conn["ip"])}">'
                         + '<div class="online-route-buttons" role="group" aria-label="تغییر مسیر کاربر">'
                         + ''.join(f'<button type="submit" name="group_id" value="{g["id"]}" class="online-route-button {"is-active" if {o["id"] for o in g["options"]}==selected_ids else "secondary"}" aria-pressed="{str({o["id"] for o in g["options"]}==selected_ids).lower()}" {"disabled" if {o["id"] for o in g["options"]}==selected_ids else ""}>'+escape(g['icon'])+' '+escape(g['name'])+(' ✓' if {o['id'] for o in g['options']}==selected_ids else '')+'</button>' for g in active_groups)
                         + '</div></form>')
            body += '</div></div>'
        body += '</div></section>'
        online = body
        body = f'<section class="card"><h2>تغییر رمز ورود مدیر فعلی</h2><form method="post" action="/admin/change-password">{csrf}<label>رمز فعلی<input type="password" name="current" required></label><label>رمز جدید<input type="password" name="new" required></label><button>تغییر رمز</button></form></section>'
        settings_panel += body
        backup_panel = f'''<section class="card"><h2>بکاپ پروفایل‌ها و کاربران</h2>
        <p class="muted">این فایل شامل پروفایل‌ها، دسترسی کاربران و انتخاب‌های ذخیره‌شده است؛ رمزها و تنظیمات اتصال روتر در آن وجود ندارد. فایل را خصوصی نگه دارید.</p>
        <form method="post" action="/admin/backup/download">{csrf}<button type="submit">دانلود بکاپ</button></form></section>
        <section class="card"><h2>بازیابی پروفایل‌ها</h2>
        <p class="muted">فقط بکاپ همین روتر پذیرفته می‌شود. بازیابی جایگزین اطلاعات مسیر فعلی می‌شود و در همگام‌سازی بعدی روی کاربران اعمال خواهد شد. ابتدا بکاپ بگیرید.</p>
        <form method="post" action="/admin/backup/restore">{csrf}
        <label>فایل بکاپ JSON<input type="file" accept=".json,application/json" data-backup-file></label>
        <label>محتوای بکاپ<textarea name="backup_json" id="backup-json" rows="6" required dir="ltr"></textarea></label>
        <label><input type="checkbox" name="confirm_restore" value="yes" required> جایگزینی پروفایل‌ها و دسترسی‌ها را تأیید می‌کنم.</label>
        <button type="submit">بازیابی بکاپ</button></form></section>'''
        body = '<section class="card"><h2>رویدادهای اخیر</h2><table><tr><th>زمان</th><th>مدیر/کاربر</th><th>هدف</th><th>عملیات</th></tr>'
        for r in auditrows:
            body += '<tr><td>'+escape(time.strftime('%Y-%m-%d %H:%M',time.localtime(r['ts'])))+'</td><td>'+escape(r['actor'])+'</td><td>'+escape(r['target'])+'</td><td>'+escape(r['action'])+'</td></tr>'
        body += '</table></section>'
        audit_panel = body
        config=destination_config()
        dest=f'<section class="card"><h2>Destination Lists · <span data-i18n-ignore>{escape(meta["name"])}</span></h2><p class="muted">IPv4 · Telegram official CIDR / RIPEstat ASN. پوشش کامل برنامه‌ها تضمین نمی‌شود. نام مشترک یا مستقل وارد کنید.</p><form method="post" action="/admin/destinations/save">{csrf}'
        for key,(label,asns,suggest) in destination_catalog().items():
            checked='checked' if key in config else ''
            source=', '.join('AS'+str(n) for n in asns) or 'Official CIDR'
            dest+=f'<div class="permission-record"><label><input type="checkbox" name="enable_{key}" value="1" data-saved-list="{escape(config.get(key,""))}" {checked}> {escape(label)} · {escape(source)}</label><input name="list_{key}" list="router-lists" value="{escape(config.get(key,suggest))}" maxlength="64" placeholder="DST-VPN"></div>'
        interval=setting('destination_interval','24')
        auto='checked' if setting('destination_auto','0')=='1' else ''
        dest+='<datalist id="destination-lists">'+''.join('<option value="'+escape(n)+'">' for n in known_lists)+'</datalist>'
        dest=dest.replace('list="router-lists"','list="destination-lists"')
        dest+=f'<label><input type="checkbox" name="auto" value="1" {auto}> بروزرسانی خودکار</label><label>ساعت<select name="interval">'+''.join(f'<option value="{n}" {"selected" if str(n)==interval else ""}>{n}</option>' for n in (6,12,24,48))+'</select></label>'
        dest+='<div data-mapping-confirm hidden><label><input type="checkbox" name="confirm_mapping" value="1"> تغییر یا غیرفعال‌سازی سرویس و حذف Prefixهای قدیمی در لیست‌های همچنان فعال را تأیید می‌کنم.</label><p class="muted">Only previously managed prefixes in still-active lists may be removed. Inactive lists and manual entries are retained.</p></div><div class="profile-actions"><button>ذخیره مقصدها</button><button name="sync_now" value="1">Save &amp; Sync Now / ذخیره و اعمال</button></div><p class="muted">Save stores settings only; Sync Now writes to the selected router.</p></form>'
        dest+=f'<details class="card"><summary>+ افزودن سرویس ASN دلخواه</summary><form method="post" action="/admin/destinations/custom">{csrf}<label>نام سرویس<input name="service_name" maxlength="70" required placeholder="Amazon / Ubuntu / Company"></label><label>ASN<input name="asns" required placeholder="AS12345, AS67890"></label><label>Address List<input name="address_list" list="destination-lists" required maxlength="64" placeholder="DST-COMPANY"></label><button>افزودن سرویس</button><p class="muted">سرویس جدید ابتدا غیرفعال است؛ سپس آن را تیک بزنید و ذخیره کنید.</p></form></details>'
        library=f'<details class="card" id="asn-library"><summary>ASN Library / بانک ASN</summary><p class="muted">Selected common networks; not an exhaustive application inventory. / شبکه‌های مهم منتخب، نه تمام IPهای هر برنامه.</p><form method="post" action="/admin/destinations/library">{csrf}<label>Search / جست‌وجو<input data-asn-search type="search" placeholder="Cloudflare, Microsoft, AS13335"></label><label>Service<select name="library_key" required><option value="">انتخاب سرویس / Select a service</option>'
        existing={v[0].casefold() for v in destination_catalog().values()}
        for key,(label,asns,suggest) in dst.ASN_LIBRARY.items():
            source=', '.join('AS'+str(n) for n in asns)
            if label.casefold() not in existing:
                library+=f'<option value="{escape(key)}" data-list="{escape(suggest)}">{escape(label)} · {escape(source)}</option>'
        library+='</select></label><label>Address List<input name="address_list" list="destination-lists" maxlength="64" placeholder="Default suggested list"></label><button>افزودن سرویس</button></form><p><a href="https://stat.ripe.net/" target="_blank" rel="noopener noreferrer">RIPEstat — ASN lookup</a></p><p class="muted">برای ASNهای دیگر از RIPEstat جست‌وجو و در فرم سرویس دلخواه ثبت کنید. سرویس جدید تا زمان انتخاب و ذخیره فعال نیست.</p></details>'
        dest+=library
        custom=json.loads(setting('custom_destinations','{}'))
        if custom:
            dest+='<section class="card"><h3>Custom services / سرویس‌های سفارشی</h3><p class="muted">برای حذف سرویس فعال، ابتدا تیک آن را بردارید و مقصدها را ذخیره کنید. حذف تعریف، رکوردهای دستی و فایل‌های قبلی را تغییر نمی‌دهد.</p>'
            for key,(label,asns,suggest) in custom.items():
                source=', '.join('AS'+str(n) for n in asns)
                active=key in config
                dest+=f'<details class="permission-record"><summary><span data-i18n-ignore>{escape(label)}</span> · {escape(source)} · {"Active / فعال" if active else "Inactive / غیرفعال"}</summary><form method="post" action="/admin/destinations/custom/edit">{csrf}<input type="hidden" name="service_key" value="{escape(key)}"><label>نام سرویس<input name="service_name" maxlength="70" required value="{escape(label)}"></label><label>ASN<input name="asns" required value="{escape(source)}"></label><label>Default Address List<input name="address_list" list="destination-lists" maxlength="64" required value="{escape(suggest)}"></label>'
                if active:
                    dest+='<label><input type="checkbox" name="confirm_asn" value="1"> تأیید تغییر ASN سرویس فعال در Sync بعدی / Confirm ASN change on next sync</label><p class="muted">Active mapping is changed in Destination Lists above.</p>'
                dest+='<button class="router-action">ذخیره تغییرات</button></form>'
                if not active:
                    dest+=f'<form method="post" action="/admin/destinations/custom/delete" data-asn-delete="{escape(label)}">{csrf}<input type="hidden" name="service_key" value="{escape(key)}"><input type="hidden" name="confirm_delete" value="0"><button class="router-action danger-btn">حذف</button></form>'
                dest+='</details>'
            dest+='</section>'
        last=int(setting('destination_last','0'))
        stamp=time.strftime('%Y-%m-%d %H:%M UTC',time.gmtime(last)) if last else '—'
        state=setting('destination_state','success' if last else 'pending')
        status_labels={'success':'Success / موفق','failed':'Failed / ناموفق','pending':'Saved, not applied / ذخیره شده، اعمال نشده','running':'Running / در حال اجرا'}
        attempt=int(setting('destination_attempt','0'))
        attempted=time.strftime('%Y-%m-%d %H:%M UTC',time.gmtime(attempt)) if attempt else '—'
        dest+=f'<section class="card" id="destination-result"><h3>Sync Result / نتیجه همگام‌سازی</h3><p role="status">{escape(status_labels.get(state,state))}</p><p>Last attempt / آخرین تلاش: {escape(attempted)} · Last success / آخرین موفقیت: {escape(stamp)}</p>'
        try:
            result=json.loads(setting('destination_status','{}'))
        except (ValueError,TypeError):
            result={}
        if last and isinstance(result,dict):
            added=int(result.get('added',0));removed=int(result.get('removed',0));total=int(result.get('prefixes',0))
            dest+='<p class="muted">Last verified successful result / نتیجه آخرین همگام‌سازی موفق</p>'
            dest+=f'<table><tr><th>Address List</th><th>Added / اضافه</th><th>Removed / حذف</th><th>Unchanged / بدون تغییر</th><th>Desired total / مجموع</th></tr><tr><th>Total / کل</th><td>{added}</td><td>{removed}</td><td>{max(0,total-added)}</td><td>{total}</td></tr>'
            for list_name,counts in sorted(result.get('lists',{}).items()):
                n=int(counts['prefixes']);a=int(counts['added']);d=int(counts['removed'])
                dest+=f'<tr><td>{escape(list_name)}</td><td>{a}</td><td>{d}</td><td>{max(0,n-a)}</td><td>{n}</td></tr>'
            dest+='</table>'
        if state=='failed':
            dest+='<p role="alert">'+escape(setting('destination_error','Sync failed'))+'</p>'
        dest+=f'<form method="post" action="/admin/destinations/sync">{csrf}<button>Sync Now</button></form></section></section>'
        tabs = [('online','کاربران آنلاین',online+users),('profiles','پروفایل‌ها',profiles),('destinations','Destination Lists',dest),('settings','تنظیمات روتر',settings_panel),('backup','بکاپ و رویدادها',backup_panel+audit_panel)]
        if meta['mode']=='destination':
            tabs=[('destinations','Destination Lists',dest),('settings','تنظیمات روتر',settings_panel),('backup','رویدادها',audit_panel)]
        export_panel=f'<section class="card"><h2>File Exports (.rsc)</h2><p class="muted">بدون دسترسی REST یا ثبت روتر. فایل عمومی فقط شامل Prefix و نام Address List است. از HTTPS معتبر استفاده کنید.</p><form method="post" action="/admin/feeds/save">{csrf}<label>نام فایل<input name="feed_name" placeholder="DST-VPN" required maxlength="64"></label>'
        for key,(label,asns,suggest) in destination_catalog().items():
            export_panel+=f'<div class="permission-record"><label><input type="checkbox" name="feed_enable_{key}" value="1"> {escape(label)}</label><input name="feed_list_{key}" value="{escape(suggest)}" maxlength="64"></div>'
        export_panel+='<label><input type="checkbox" name="publish" value="1"> انتشار عمومی فایل و بروزرسانی خودکار هر ۲۴ ساعت</label><button>ذخیره فایل</button></form></section>'
        if urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('feed_error')==['1']:
            export_panel+='<section class="card"><p role="alert">تولید فایل ناموفق بود. وضعیت فایل را بررسی کنید. / Generation failed. Check the file status below.</p></section>'
        stopped_cards=[]
        for row in feed_rows():
            name=row['name']
            if unified.managed_legacy(UNIFIED_APP,name):
                continue
            path='/exports/'+name+'.rsc'
            try: size=feed_path(name).stat().st_size
            except FileNotFoundError: size=0
            stamp=time.strftime('%Y-%m-%d %H:%M:%S UTC',time.gmtime(row['last_success'])) if row['last_success'] else '—'
            attempted=time.strftime('%Y-%m-%d %H:%M:%S UTC',time.gmtime(row['attempt'])) if row['attempt'] else '—'
            current='Active / فعال' if row['enabled'] else 'Stopped / متوقف'
            feed_card=f'<section class="card feed-card"><div class="row"><h3 dir="ltr" data-i18n-ignore>{escape(name)}.rsc</h3><strong>{current}</strong></div><p role="status" dir="auto">{escape(row["status"])}</p><p class="muted" dir="ltr">Last generation: {escape(stamp)} · Last attempt: {escape(attempted)} · {size/1024:.1f} KiB</p>'
            if row['enabled'] and size:
                feed_card+=f'<p dir="ltr"><a href="{path}">{path}</a></p>'
            feed_card+='<div class="router-actions">'
            field=csrf+f'<input type="hidden" name="feed_name" value="{escape(name)}">'
            if row['enabled']:
                feed_card+=f'<form method="post" action="/admin/feeds/generate" data-feed-generate>{field}<button type="submit" class="router-action">Generate Now</button></form><form method="post" action="/admin/feeds/disable">{field}<button class="router-action">توقف انتشار</button></form>'
            else:
                feed_card+=f'<form method="post" action="/admin/feeds/enable">{field}<button class="router-action">Resume / فعال‌سازی مجدد</button></form>'
            feed_card+=f'<form method="post" action="/admin/feeds/delete" data-feed-delete="{escape(name)}">{field}<input type="hidden" name="confirm_delete" value="0"><button class="router-action danger-btn">حذف</button></form></div></section>'
            if row['enabled']:
                export_panel+=feed_card
            else:
                stopped_cards.append(feed_card)
        if stopped_cards:
            export_panel+='<details class="card"><summary>Stopped files / فایل‌های متوقف‌شده ('+str(len(stopped_cards))+')</summary>'+''.join(stopped_cards)+'</details>'
        if unified.migrated(UNIFIED_APP):
            base=os.getenv('PANEL_PUBLIC_URL','').strip() or 'http://'+self.headers.get('Host','localhost:'+str(PORT))
            new_dest=unified.render(UNIFIED_APP,csrf,base,meta['id'])
            # Multi-address legacy files retain the original filename and lifecycle.
            legacy=[r for r in feed_rows() if not unified.managed_legacy(UNIFIED_APP,r['name'])]
            if legacy:
                cards=export_panel[export_panel.index('</section>')+len('</section>'):]
                new_dest+='<details class="card"><summary>Existing multi-list files / فایل‌های چندلیستی قدیمی</summary>'+cards+'</details>'
            tabs=[(k,label,new_dest if k=='destinations' else panel) for k,label,panel in tabs]
        else:
            tabs.append(('exports','File Exports',export_panel))
        def tab_label(k,label):
            return '<span>'+label+'</span>'+(' · <span data-i18n-ignore>'+escape(meta['name'])+'</span>' if k=='profiles' else '')
        if adding:
            # Keep the existing router's navigation available via normal URLs.
            # Exiting the draft is a GET, not a save, and never edits the current router.
            current='/admin?router='+meta['id']
            cancel='<a class="cancel-add-router" data-cancel-add-router href="'+current+'#settings">انصراف و بازگشت</a>'
            buttons=''.join('<a class="admin-tab-link" data-admin-tab="'+k+'" aria-selected="false" href="'+current+'#'+k+'">'+tab_label(k,label)+'</a>' for k,label,_ in tabs)
            buttons+='<button type="button" data-admin-tab="add-router" aria-selected="true">افزودن روتر</button>'
            draft='<section class="card"><div class="row"><h2>افزودن روتر جدید</h2>'+cancel+'</div><p class="muted">تا زمان ذخیره، روتر فعلی و تنظیمات آن تغییر نمی‌کنند.</p></section>'
            panels='<div data-admin-panel="add-router">'+draft+settings_panel+'<section class="card">'+cancel+'</section></div>'
        else:
            buttons = ''.join('<button type="button" data-admin-tab="'+k+'" aria-selected="false">'+tab_label(k,label)+'</button>' for k,label,_ in tabs)
            panels = ''.join('<div data-admin-panel="'+k+'"'+(' hidden' if k!=tabs[0][0] else '')+'>'+content+'</div>' for k,_,content in tabs)
        style = '<style>.router-actions{display:flex;flex-wrap:wrap;gap:6px;align-items:center}.router-actions form{margin:0;padding:0;display:inline-flex}.router-actions .router-action{display:inline-flex;align-items:center;justify-content:center;min-height:36px;width:auto;padding:7px 12px;border:1px solid #6889b5;border-radius:8px;background:#27496d;color:#fff;text-decoration:none;font-size:12px;font-weight:600;white-space:nowrap;line-height:1.4;cursor:pointer}.router-actions .router-action:hover{background:#35608c}.router-actions .danger-btn{background:#8c3041;border-color:#bf6170}.router-actions .danger-btn:hover{background:#aa4052}.router-action:focus-visible{outline:2px solid #70a4ff;outline-offset:2px}[data-current-router] a[aria-current="true"]{outline:2px solid #70a4ff;outline-offset:2px}.admin-tabs{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0 18px}.admin-tabs button,.admin-tabs .admin-tab-link{flex:1;min-width:110px}.admin-tabs .admin-tab-link,.cancel-add-router{display:inline-flex;align-items:center;justify-content:center;min-height:42px;padding:8px 14px;border:1px solid #6889b5;border-radius:10px;background:#27496d;color:#fff;text-decoration:none;font-size:13px;font-weight:600;text-align:center}.admin-tabs .admin-tab-link:hover,.cancel-add-router:hover{background:#35608c}.admin-tabs .admin-tab-link:focus-visible,.cancel-add-router:focus-visible{outline:2px solid #70a4ff;outline-offset:2px}.admin-tabs button[aria-selected="true"]{outline:2px solid #70a4ff;outline-offset:2px}[data-admin-panel][hidden]{display:none!important}.online-route-buttons{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0 14px}.online-route-buttons .online-route-button{width:auto;min-height:38px;padding:7px 12px;border-radius:10px;font-size:12px;flex:0 0 auto}.online-route-buttons .online-route-button.is-active{background:linear-gradient(120deg,#307ee2,#7958e3)!important;border:1px solid #98b1ff!important;color:#fff!important;opacity:1!important;box-shadow:0 0 0 2px rgba(112,164,255,.23);cursor:default}.online-user .chosen{margin-top:10px}</style>'
        self.send_html(render(hero+style+'<nav class="admin-tabs" aria-label="Admin sections">'+buttons+'</nav>'+panels,'مدیریت'))


def sync_worker(rid,destinations=False):
    with router_scope(rid), ROUTER_LOCK:
        try:
            if rid not in {r['id'] for r in routers()}: return
            if not setting('router_user') or not setting('router_pass'): return
            if destinations:
                if unified.migrated(UNIFIED_APP): return
                if setting('destination_auto','0')=='1' and destination_config():
                    due=setting('destination_pending','0')=='1' or time.time()-int(setting('destination_last','0'))>=int(setting('destination_interval','24'))*3600
                    if due and time.time()-int(setting('destination_attempt','0'))>=300:
                        sync_destinations()
            elif router_meta()['mode']=='full':
                reconcile_all()
        except Exception:
            # Never print REST credentials or upstream response bodies.
            pass

def poll_loop():
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as routes, concurrent.futures.ThreadPoolExecutor(max_workers=2) as destinations:
        pending={}
        while True:
            for r in routers():
                for kind,pool in ((False,routes),(True,destinations)):
                    key=(r['id'],kind)
                    if key not in pending or pending[key].done():
                        pending[key]=pool.submit(sync_worker,r['id'],kind)
            time.sleep(30)

def run():
    init_db()
    unified.migrate(UNIFIED_APP)
    unified.recover(UNIFIED_APP)
    cleanup_disabled_feeds()
    server = ThreadingHTTPServer((HOST,PORT),Handler)
    server.cookie_key = session_secret()
    server.csrf_key = hmac.new(server.cookie_key,b'csrf',hashlib.sha256).digest()
    print(f'EMS Route Manager listening on {HOST}:{PORT}',flush=True)
    threading.Thread(target=poll_loop, daemon=True, name='routeros-sync').start()
    threading.Thread(target=feed_loop, daemon=True, name='legacy-destination-exports').start()
    threading.Thread(target=unified.loop,args=(UNIFIED_APP,),daemon=True,name='unified-destinations').start()
    threading.Thread(target=health_loop,daemon=True,name='router-health').start()
    server.serve_forever()

def option_ids_from_lists(names):
    mapping = {o['list_name']:o['id'] for o in all_options()}
    unknown = sorted(set(names)-mapping.keys())
    if unknown:
        raise ValueError('Unknown Address List option(s): '+', '.join(unknown))
    return sorted(set(mapping[x] for x in names))


def parse_lists(value):
    return [x.strip() for x in value.split(',') if x.strip()]


def cli(argv):
    parser = argparse.ArgumentParser(description='EMS Route Manager, web + single-container CLI')
    sub = parser.add_subparsers(dest='command',required=True)
    setup = sub.add_parser('setup', help='One-time setup: admin password and RouterOS connection')
    cfg = sub.add_parser('configure',help='Set router connection, securely prompt for password')
    cfg.add_argument('--host')
    cfg.add_argument('--port',type=int)
    cfg.add_argument('--user')
    cfg.add_argument('--password-prompt',action='store_true')
    cfg.add_argument('--tls-verify',choices=['yes','no'])
    sub.add_parser('show',help='Show configuration without secrets')
    reset = sub.add_parser('reset-admin',help='Reset a local admin password from container console')
    reset.add_argument('--user',default='admin')
    reset.add_argument('--password-prompt',action='store_true',required=True)
    d = sub.add_parser('set-default',help='Set default address list for new users')
    d.add_argument('--list',required=True)
    a = sub.add_parser('add-option',help='Add selectable Address List')
    a.add_argument('--group',required=True)
    a.add_argument('--name',required=True)
    a.add_argument('--list',required=True)
    a.add_argument('--default',action='store_true')
    permit = sub.add_parser('permit',help='Set permissions for PPP or HotSpot principal')
    permit.add_argument('--user',required=True)
    permit.add_argument('--can-change',choices=['yes','no'],required=True)
    permit.add_argument('--lists',default='')
    choose = sub.add_parser('select',help='Set memberships of an online user')
    choose.add_argument('--user',required=True)
    choose.add_argument('--lists',default='')
    sub.add_parser('sync',help='Sync active PPP and HotSpot sessions now')
    sub.add_parser('check',help='Check RouterOS REST connectivity')
    args = parser.parse_args(argv)
    init_db()
    if args.command=='setup':
        # One safe terminal command, no passwords in shell history or logs.
        with db() as cx:
            current_admin = cx.execute('SELECT username FROM admins ORDER BY username LIMIT 1').fetchone()
        admin_name = current_admin['username'] if current_admin else 'admin'
        print('EMS Route Manager setup')
        print('Administrator:', admin_name)
        admin_password = getpass.getpass('New admin password: ')
        if not admin_password:
            parser.error('admin password cannot be empty')
        confirmed = getpass.getpass('Confirm admin password: ')
        if not hmac.compare_digest(admin_password, confirmed):
            parser.error('admin passwords did not match')
        host = input('MikroTik IP/host [' + setting('router_host','192.168.88.1') + ']: ').strip() or setting('router_host','192.168.88.1')
        if not re.fullmatch(r'[a-zA-Z0-9.:-]{1,253}',host):
            parser.error('invalid MikroTik IP/host')
        port_text = input('HTTPS REST port [' + setting('router_port','443') + ']: ').strip() or setting('router_port','443')
        if not port_text.isdecimal() or not 1 <= int(port_text) <= 65535:
            parser.error('invalid REST port')
        prev_user = setting('router_user')
        router_user = input('RouterOS API username [' + (prev_user or 'optional') + ']: ').strip() or prev_user
        if router_user and (len(router_user)>100 or any(ch.isspace() for ch in router_user)):
            parser.error('invalid RouterOS username')
        router_password = getpass.getpass('RouterOS API password (Enter = keep/skip): ')
        verify_default = setting('router_verify_tls','true').lower() in ('true','yes','1')
        tls_prompt = 'Y/n' if verify_default else 'y/N'
        verify_input = input('Verify RouterOS TLS certificate [' + tls_prompt + ']: ').strip().lower()
        if verify_input not in ('','y','yes','n','no'):
            parser.error('answer Y or N for TLS verification')
        verify_tls = verify_default if not verify_input else verify_input in ('y','yes')
        with db() as cx:
            cx.execute('INSERT INTO admins(username,password_hash) VALUES(?,?) ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash',
                       (admin_name,password_hash(admin_password)))
            values = {'router_host':host,'router_port':str(int(port_text)),
                      'router_user':router_user,'router_verify_tls':'true' if verify_tls else 'false'}
            if router_password:
                values['router_pass'] = router_password
            for key,val in values.items():
                cx.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,val))
        print('Setup saved. Sign in at http://SERVER-IP:8088/login with user '+admin_name)
        if not router_user or not (router_password or setting('router_pass')):
            print('RouterOS sync stays paused until REST API credentials are provided.')
    elif args.command=='configure':
        settings = {}
        if args.host:
            if not re.fullmatch(r'[a-zA-Z0-9.:-]{1,253}',args.host):
                parser.error('invalid host')
            settings['router_host']=args.host
        if args.port is not None:
            if not 1<=args.port<=65535: parser.error('port must be 1-65535')
            settings['router_port']=str(args.port)
        if args.user is not None: settings['router_user']=args.user
        if args.password_prompt:
            pw = getpass.getpass('RouterOS API password: ')
            if not pw: parser.error('empty password')
            settings['router_pass']=pw
        if args.tls_verify:
            settings['router_verify_tls']='true' if args.tls_verify=='yes' else 'false'
        save_settings(**settings)
        print('Router configuration saved. Run check to test connection.')
    elif args.command=='reset-admin':
        pw=getpass.getpass('New local administrator password: ')
        if not pw: parser.error('password cannot be empty')
        with db() as cx:
            row=cx.execute('SELECT 1 FROM admins WHERE username=?',(args.user,)).fetchone()
            if not row: parser.error('administrator does not exist')
            cx.execute('UPDATE admins SET password_hash=? WHERE username=?',(password_hash(pw),args.user))
        print('Password updated for',args.user)
    elif args.command=='show':
        host,port=get_router_config()
        print(f'Router: {host}:{port}; user: {setting("router_user") or "NOT SET"}; API password: {"SET" if setting("router_pass") else "NOT SET"}; TLS verify: {setting("router_verify_tls")}')
        print('Defaults:',','.join(o['list_name'] for o in all_options() if o['is_default']))
    elif args.command=='set-default':
        if not VALID_LIST.fullmatch(args.list): parser.error('invalid list')
        with db() as cx:
            row = cx.execute('SELECT id FROM options WHERE list_name=?',(args.list,)).fetchone()
            if not row: parser.error('first create this address list option')
            cx.execute('UPDATE options SET is_default=0')
            cx.execute('UPDATE options SET is_default=1 WHERE id=?',(row['id'],))
        print('Default for NEW users:',args.list)
    elif args.command=='add-option':
        if not args.name.strip() or not VALID_LIST.fullmatch(args.list) or args.list in destination_reserved(): parser.error('invalid name or list')
        with db() as cx:
            row = cx.execute('SELECT id FROM groups WHERE name=?',(args.group,)).fetchone()
            if row: gid=row['id']
            else:
                gid = cx.execute('INSERT INTO groups(name) VALUES(?)',(args.group,)).lastrowid
            cx.execute('INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,?)',
                       (gid,args.name,args.list,int(args.default)))
        print('Option created:',args.group,args.name,args.list)
    elif args.command=='permit':
        if not re.fullmatch(r'(ppp|hotspot):[^\s]{1,100}',args.user): parser.error('invalid user identifier')
        ids = option_ids_from_lists(parse_lists(args.lists))
        with db() as cx:
            cx.execute('INSERT INTO policies(principal,can_change,allowed) VALUES(?,?,?) ON CONFLICT(principal) DO UPDATE SET can_change=excluded.can_change,allowed=excluded.allowed',
                       (args.user,int(args.can_change=='yes'),json.dumps(ids)))
        audit('cli',args.user,'permit',{'allowed':ids,'can_change':args.can_change})
        print('Saved permissions for',args.user)
    elif args.command=='select':
        ids=option_ids_from_lists(parse_lists(args.lists))
        result=set_selection('cli',args.user,ids,active_sessions(),privileged=True)
        print(json.dumps(result,ensure_ascii=False))
    elif args.command=='sync':
        print('Synced sessions:',reconcile_all())
    elif args.command=='check':
        print('RouterOS PPP active:',len(router_request('GET','ppp/active') or []))
        print('RouterOS HotSpot active:',len(router_request('GET','ip/hotspot/active') or []))
        print('REST API connection works')


if __name__=='__main__':
    import sys
    if len(sys.argv)==1 or sys.argv[1]=='serve':
        run()
    else:
        cli(sys.argv[1:])
