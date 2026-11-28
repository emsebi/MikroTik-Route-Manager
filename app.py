#!/usr/bin/env python3
"""MikroTik Route Manager: small self-service multi-address-list panel.
Only Python standard library. RouterOS 7 HTTPS REST API backend.
"""
import argparse
import base64
import getpass
import hashlib
import hmac
import html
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
from contextlib import contextmanager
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
ROUTER_LOCK = threading.RLock()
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
        cx = sqlite3.connect(DB_FILE, timeout=10)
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
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS admins (username TEXT PRIMARY KEY, password_hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
        CREATE TABLE IF NOT EXISTS options (
          id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
          name TEXT NOT NULL, list_name TEXT NOT NULL UNIQUE, is_default INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS policies (
          principal TEXT PRIMARY KEY, can_change INTEGER NOT NULL DEFAULT 0,
          allowed TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS selections (
          principal TEXT PRIMARY KEY, selected TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS audit (
          id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, actor TEXT NOT NULL,
          target TEXT NOT NULL, action TEXT NOT NULL, details TEXT NOT NULL);
        ''')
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
        if not cx.execute('SELECT 1 FROM admins').fetchone():
            admin_name = os.getenv('ADMIN_USER','admin')
            admin_password = os.getenv('ADMIN_PASSWORD','')
            generated = False
            if not admin_password:
                admin_password = secrets.token_urlsafe(20)
                generated = True
            if 'REPLACE' in admin_password.upper():
                raise RuntimeError('ADMIN_PASSWORD override must not use the placeholder value')
            cx.execute('INSERT INTO admins VALUES (?,?)', (admin_name,password_hash(admin_password)))
            if generated:
                print(f'FIRST START ADMIN LOGIN: username={admin_name} password={admin_password}',flush=True)
                print('Change this temporary password from the administration page.',flush=True)
        # New installations start with a real selectable default address list.
        if not cx.execute('SELECT 1 FROM groups').fetchone():
            cx.execute("INSERT INTO groups(name) VALUES('Default')")
            cx.execute("INSERT INTO groups(name) VALUES('VPN')")
            cx.execute("INSERT INTO groups(name) VALUES('Iran')")
            default_group = cx.execute("SELECT id FROM groups WHERE name='Default'").fetchone()['id']
            cx.execute('INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,1)',
                       (default_group,'Default','RM-DEFAULT'))
        # Migration from v0.1: retain configured defaults; seed one if none exists.
        if not cx.execute('SELECT 1 FROM options WHERE is_default=1').fetchone():
            row = cx.execute("SELECT id FROM groups WHERE name='Default'").fetchone()
            if row:
                group_id = row['id']
            else:
                group_id = cx.execute("INSERT INTO groups(name) VALUES('Default')").lastrowid
            existing = cx.execute("SELECT id FROM options WHERE list_name='RM-DEFAULT'").fetchone()
            if existing:
                cx.execute('UPDATE options SET is_default=1 WHERE id=?',(existing['id'],))
            else:
                cx.execute('INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,1)',
                           (group_id,'Default','RM-DEFAULT'))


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


def router_request(method, path, payload=None):
    router_user = setting('router_user')
    router_pass = setting('router_pass')
    if not router_user or not router_pass:
        raise RuntimeError('Set the RouterOS API username and password in Admin > MikroTik connection')
    host, port = get_router_config()
    # No forwarding of arbitrary external URLs: paths are fixed in code, host admin-only.
    url = f'https://{host}:{port}/rest/{path}'
    content = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, method=method, data=content)
    req.add_header('Authorization', 'Basic ' + base64.b64encode(f'{router_user}:{router_pass}'.encode()).decode())
    req.add_header('Accept', 'application/json')
    if payload is not None:
        req.add_header('Content-Type', 'application/json')
    if setting('router_verify_tls','true').lower() in ('1','true','yes'):
        context = ssl.create_default_context(cafile=ROUTER_CA_BUNDLE or None)
    else:
        context = ssl._create_unverified_context()
    # Avoid environment-derived HTTPS proxies: source IP should stay the container's.
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=8) as res:
            raw = res.read(2_000_000)
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read(200).decode(errors='replace')
        raise RuntimeError(f'RouterOS HTTP {exc.code}: {detail}') from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f'RouterOS connection failed: {exc}') from exc


def active_sessions():
    """Read active identities directly from router. Never trust usernames from browser."""
    ppp = router_request('GET', 'ppp/active')
    hotspot = router_request('GET', 'ip/hotspot/active')
    sessions = []
    for item in ppp or []:
        ip = normalize_address(item.get('address', ''))
        name = item.get('name', '')
        if ip and name:
            sessions.append({'principal':'ppp:'+name, 'ip':ip, 'name':name, 'kind':'OpenVPN / PPP'})
    for item in hotspot or []:
        ip = normalize_address(item.get('address', ''))
        name = item.get('user') or item.get('name')
        if ip and name:
            sessions.append({'principal':'hotspot:'+name, 'ip':ip, 'name':name, 'kind':'HotSpot'})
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
                and str(entry.get('comment','')).startswith('RouteMgr:')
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
                for table,field in (('selections','selected'),('policies','allowed')):
                    rows = cx.execute(f'SELECT principal,{field} FROM {table}').fetchall()
                    for row in rows:
                        current = set(json.loads(row[field]))
                        belonged_to_group = bool(old_ids) and old_ids.issubset(current)
                        changed = current - removed_ids
                        if belonged_to_group:
                            changed.update(added_ids)
                        if changed != current:
                            cx.execute(f'UPDATE {table} SET {field}=? WHERE principal=?',
                                       (json.dumps(sorted(changed)),row['principal']))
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
            for table,field in (('selections','selected'),('policies','allowed')):
                for row in cx.execute(f'SELECT principal,{field} FROM {table}').fetchall():
                    current = set(json.loads(row[field]))
                    new = current - removed_ids
                    if current != new:
                        cx.execute(f'UPDATE {table} SET {field}=? WHERE principal=?',
                                   (json.dumps(sorted(new)),row['principal']))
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


def save_user_groups(principal, group_ids):
    if not re.fullmatch(r'(ppp|hotspot):[^\s:]{1,100}', principal):
        raise ValueError('Invalid MikroTik user identity')
    groups = [g for g in all_groups() if g['options']]
    group_by_id = {g['id']:g for g in groups}
    ids = set(group_ids)
    if not ids.issubset(group_by_id):
        raise ValueError('Unknown or empty group')
    allowed_options = sorted({o['id'] for g in groups if g['id'] in ids for o in g['options']})
    with db() as cx:
        cx.execute('INSERT INTO policies(principal,can_change,allowed) VALUES(?,?,?) '
                   'ON CONFLICT(principal) DO UPDATE SET can_change=excluded.can_change,allowed=excluded.allowed',
                   (principal,int(bool(ids)),json.dumps(allowed_options)))
    return allowed_options


def delete_user_groups(principal):
    if not re.fullmatch(r'(ppp|hotspot):[^\s:]{1,100}', principal):
        raise ValueError('Invalid MikroTik user identity')
    with db() as cx:
        cx.execute('DELETE FROM policies WHERE principal=?',(principal,))


def selection_for(principal):
    with db() as cx:
        row = cx.execute('SELECT selected FROM selections WHERE principal=?', (principal,)).fetchone()
        if row:
            return json.loads(row['selected'])
        # First encounter only. Empty list later is intentionally preserved.
        defaults = [r['id'] for r in cx.execute('SELECT id FROM options WHERE is_default=1')]
        cx.execute('INSERT OR IGNORE INTO selections(principal,selected) VALUES(?,?)',(principal,json.dumps(defaults)))
        return defaults


def audit(actor, target, action, details):
    with db() as cx:
        cx.execute('INSERT INTO audit(ts,actor,target,action,details) VALUES(?,?,?,?,?)',
                   (int(time.time()), actor, target, action, json.dumps(details,ensure_ascii=False)))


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
    target = authorize_profile(principal,group_id,password,ip)
    if set(selection_for(principal)) == set(target):
        return []
    return set_selection(actor,principal,target,sessions,privileged=True)



def reconcile_session(sess, selected):
    """Only add/remove records with the exact app ownership comment.
    Do not delete PPP-created dynamic or manually owned address-list entries.
    """
    ip = sess['ip']
    principal = sess['principal']
    opts = all_options()
    chosen = {o['list_name'] for o in opts if o['id'] in selected}
    managed_names = {o['list_name'] for o in opts}
    marker = 'RouteMgr:' + principal
    with ROUTER_LOCK:
        entries = router_request('GET', 'ip/firewall/address-list') or []
        matching = [e for e in entries if normalize_address(e.get('address','')) == ip and (e.get('list') in managed_names or e.get('comment') == marker)]
        removed, added, conflicts = [], [], []
        for entry in matching:
            if entry.get('comment') == marker and entry['list'] not in chosen and not bool_ros(entry.get('dynamic','false')):
                router_request('DELETE', 'ip/firewall/address-list/'+entry['.id'])
                removed.append(entry['list'])
        for name in chosen:
            present = [e for e in matching if e['list'] == name and not (e.get('comment') == marker and name in removed)]
            if not present:
                router_request('PUT', 'ip/firewall/address-list', {'list':name,'address':ip,'comment':marker})
                added.append(name)
            elif any(e.get('comment') != marker for e in present):
                conflicts.append(name)
        # Overlapping entries from PPP or manual config will not be silently deleted.
        for entry in matching:
            if entry['list'] not in chosen and entry.get('comment') != marker:
                conflicts.append(entry['list'])
    return {'added':added,'removed':removed,'unmanaged_overlap':sorted(set(conflicts))}


def apply_for_principal(principal, sessions):
    chosen = selection_for(principal)
    target = [s for s in sessions if s['principal'] == principal]
    if not target:
        return []
    return [reconcile_session(s, chosen) for s in target]


def reconcile_all():
    """Periodically bootstrap defaults, reapply saved choices, and purge stale
    records after disconnect/IP reassignment. Only app-owned records are purged.
    """
    opts = all_options()
    if not opts:
        return 0
    sessions = active_sessions()
    current = {(s['principal'],s['ip']) for s in sessions}
    managed_names = {o['list_name'] for o in opts}
    with ROUTER_LOCK:
        records = router_request('GET', 'ip/firewall/address-list') or []
        for e in records:
            comment = e.get('comment','')
            ip = normalize_address(e.get('address',''))
            if (comment.startswith('RouteMgr:')
                    and (comment[len('RouteMgr:'):], ip) not in current
                    and not bool_ros(e.get('dynamic','false'))):
                router_request('DELETE','ip/firewall/address-list/'+e['.id'])
    for principal in sorted({s['principal'] for s in sessions}):
        apply_for_principal(principal,sessions)
    return len(sessions)


def poll_loop():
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


def set_selection(actor, principal, chosen_ids, sessions, privileged=False):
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
        cx.execute('INSERT INTO selections(principal,selected) VALUES(?,?) ON CONFLICT(principal) DO UPDATE SET selected=excluded.selected', (principal, json.dumps(sorted(chosen_ids))))
    audit(actor, principal, 'set_selection', {'before':old,'after':chosen_ids,'sync':results})
    return results


def render(body, title='انتخاب مسیر', message=''):
    """Shared shell: user route selection is the home page; admin sign-in is secondary."""
    notice = f'<div class="notice" role="status">{escape(message)}</div>' if message else ''
    is_admin = title == 'مدیریت'
    nav = '<a class="admin-link" href="/">بازگشت به انتخاب مسیر</a> · <a class="admin-link" href="/logout">خروج</a>' if is_admin else '<a class="admin-link" href="/login" aria-label="ورود مدیر">⚙ ورود مدیر</a>'
    script_tag = '<script src="/assets/admin.js" defer></script>' if is_admin else ''
    return f'''<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="color-scheme" content="light">
    <title>{escape(title)} | MikroTik Route Manager</title>
    <style>
    :root{{font-family:Tahoma,"Segoe UI",Arial,sans-serif;color:#17243d;background:#f3f6fb}}
    *{{box-sizing:border-box}}
    body{{margin:0;min-height:100vh;background:radial-gradient(ellipse at 8% 0%,#e7efff 0,transparent 35%),#f3f6fb;line-height:1.75}}
    main{{max-width:{'1050' if is_admin else '760'}px;margin:0 auto;padding:24px 17px 40px}}
    .topbar{{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:26px;flex-wrap:wrap}}
    .identity{{display:flex;align-items:center;gap:11px;direction:ltr}}
    .logo{{display:grid;place-items:center;width:38px;height:38px;background:#245bd2;color:white;border-radius:12px;font-weight:800;font-family:Arial,sans-serif;font-size:14px}}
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
    </style></head><body><main>
    <header class="topbar"><div class="identity"><span class="logo" aria-hidden="true">MR</span><span class="brand">MikroTik Route Manager</span></div><nav>{nav}</nav></header>
    {notice}{body}<p class="footer-note">انتخاب مسیر · بدون نیاز به نام کاربری یا رمز جداگانه برای کاربران VPN</p>
    {script_tag}</main></body></html>'''

ADMIN_JS = r"""
document.addEventListener('click', function(event) {
  const emoji = event.target.closest('[data-icon]');
  if (emoji) {
    const form = emoji.closest('form');
    const field = form && form.querySelector('input[name="icon"]');
    if (field) { field.value=emoji.dataset.icon; field.focus(); }
    return;
  }
  const grant = event.target.closest('[data-grant-user]');
  if (grant) {
    const form = document.getElementById('grant-user-form');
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
  const generateRouter = event.target.closest('[data-generate-router-script]');
  if (generateRouter) {
    const form = document.getElementById('router-api-script');
    const output = document.getElementById('router-script-output');
    const status = document.getElementById('router-script-status');
    if (!form || !output || !status) return;
    const val = (key) => form.querySelector('[name="' + key + '"]').value.trim();
    const group = val('api_group'), user = val('api_user');
    const password = form.querySelector('[name="api_password"]').value;
    const source = val('api_source');
    const nameRE = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,39}$/;
    const [host,mask] = source.split('/');
    const octets = (host || '').split('.');
    const validSource = octets.length === 4 && octets.every(x =>
      /^\d{1,3}$/.test(x) && Number(x) <= 255) &&
      /^\d{1,2}$/.test(mask || '') && Number(mask) <= 32;
    if (!nameRE.test(group) || !nameRE.test(user) || !password || !validSource ||
        /[\r\n]/.test(password)) {
      output.value = '';
      status.textContent = 'نام گروه، نام کاربر، رمز یا IP مجاز نامعتبر است.';
      return;
    }
    const quote = (value) => '"' + value.replace(/\\/g,'\\\\')
       .replace(/"/g,'\\"').replace(/\$/g,'\\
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
    server_version = 'RouteManager/0.2'
    def log_message(self, format, *args):
        # No logging of session cookies, credentials or form content.
        print('%s %s' % (self.address_string(), format % args), flush=True)

    def send_html(self, body, status=200, cookies=None):
        data = body.encode()
        self.send_response(status)
        self.send_header('Content-Type','text/html; charset=utf-8')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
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
</style></head><body>''' + body + notification + '</body></html>')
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
                         "script-src 'unsafe-inline'; form-action 'self'; "
                         "base-uri 'none'; frame-ancestors " + frames)
        self.end_headers()
        self.wfile.write(data)

    def hotspot_widget(self):
        ip = self.client_ip()
        try:
            sessions = active_sessions()
            own = [s for s in sessions if s['ip'] == ip
                   and s['principal'].startswith('hotspot:')]
            if len({s['principal'] for s in own}) != 1:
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
            selected = set(selection_for(principal))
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
            expected = hmac.new(self.server.cookie_key, data.encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected): return None
            name, stamp = json.loads(base64.urlsafe_b64decode(data+'='*(-len(data)%4)))
            if time.time()-int(stamp)>SESSION_TTL: return None
            with db() as cx:
                exists = cx.execute('SELECT 1 FROM admins WHERE username=?',(name,)).fetchone()
            return name if exists else None
        except Exception:
            return None

    def make_cookie(self, name):
        data = base64.urlsafe_b64encode(json.dumps([name,int(time.time())]).encode()).decode().rstrip('=')
        sig = hmac.new(self.server.cookie_key,data.encode(),hashlib.sha256).hexdigest()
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
        return hmac.new(self.server.csrf_key, identity.encode(), hashlib.sha256).hexdigest()

    def csrf_field(self):
        return f'<input type="hidden" name="csrf" value="{self.csrf_token()}">'

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        try:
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
            if path == '/login':
                return self.login_page()
            if path == '/logout':
                return self.redirect('/', 'rm_admin=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0')
            if path.startswith('/admin'):
                if not self.admin_name(): return self.redirect('/login')
                return self.admin_page()
            if path == '/':
                return self.user_page()
            self.send_html(render('<p>404</p>'),404)
        except Exception as exc:
            self.send_html(render('<section class="card"><h2>خطا در اتصال</h2><p>'+escape(exc)+'</p></section>'),503)

    def read_form(self):
        length = int(self.headers.get('Content-Length','0'))
        if length <= 0 or length > 20_000:
            raise ValueError('Invalid form length')
        body = self.rfile.read(length).decode('utf-8')
        return urllib.parse.parse_qs(body, keep_blank_values=True)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        try:
            values = self.read_form()
            value = lambda key, default='': values.get(key,[default])[0]
            if path == '/login':
                username, password = value('username'), value('password')
                with db() as cx:
                    r = cx.execute('SELECT password_hash FROM admins WHERE username=?',(username,)).fetchone()
                if r and verify_password(password, r['password_hash']):
                    return self.redirect('/admin', self.make_cookie(username))
                return self.login_page(error=True)
            if not hmac.compare_digest(value('csrf'), self.csrf_token()):
                return self.send_html(render('<p>CSRF token invalid</p>'),403)
            if path == '/hotspot/select':
                sessions = active_sessions()
                ip = self.client_ip()
                own = [s for s in sessions if s['ip'] == ip
                       and s['principal'].startswith('hotspot:')]
                if len({s['principal'] for s in own}) != 1:
                    raise PermissionError('No unique active HotSpot identity')
                principal = own[0]['principal']
                select_profile('hotspot:'+principal,principal,int(value('group_id')),
                               '',sessions,ip)
                return self.redirect('/hotspot/widget?updated=1')
            if path == '/select-profile':
                sessions = active_sessions()
                ip = self.client_ip()
                own = [s for s in sessions if s['ip'] == ip]
                if len({s['principal'] for s in own}) != 1:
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
                return self.redirect('/login')
            actor = self.admin_name()
            if path == '/admin/group/save':
                group_id = int(value('group_id')) if value('group_id') else None
                group_id = save_group(value('name'), values.get('list_name', []), group_id,
                                      require_password=False, icon=value('icon','🌐'))
                audit(actor, str(group_id), 'save_group', {'group_name':value('name')})
            elif path == '/admin/user/save':
                principal = value('principal').strip()
                if not principal:
                    principal = user_principal(value('username'), value('service','ppp'))
                group_ids = sorted({int(v) for v in values.get('group_id',[])})
                allowed = save_user_groups(principal, group_ids)
                audit(actor,principal,'save_user_groups',{'group_ids':group_ids,'allowed_options':allowed})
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
                if not updates['router_user']:
                    raise ValueError('RouterOS API username is required')
                if value('password'):
                    updates['router_pass'] = value('password')
                save_settings(**updates)
                audit(actor,'router','configuration',{'host':host,'port':port,'username':updates['router_user']})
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
                with db() as cx:
                    row = cx.execute('SELECT password_hash FROM admins WHERE username=?',(actor,)).fetchone()
                    if not row or not verify_password(current,row['password_hash']):
                        raise PermissionError('Current password is incorrect')
                    cx.execute('UPDATE admins SET password_hash=? WHERE username=?',(password_hash(new),actor))
                audit(actor,actor,'password_changed',{})
                return self.redirect('/login','rm_admin=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0')
            elif path == '/admin/group':
                name = value('name').strip()
                if not name or len(name)>70: raise ValueError('Invalid group name')
                with db() as cx: cx.execute('INSERT INTO groups(name) VALUES(?)',(name,))
                audit(actor,name,'add_group',{})
            elif path == '/admin/option':
                name, lst = value('name').strip(), value('list').strip()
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
                with db() as cx: cx.execute('INSERT INTO admins VALUES (?,?)',(name,password_hash(pw)))
                audit(actor,name,'new_admin',{})
            else:
                return self.send_html(render('Not found'),404)
            self.redirect('/admin')
        except Exception as exc:
            self.send_html(render('<section class="card"><h2>تغییر انجام نشد</h2><p>'+escape(exc)+'</p><p><a href="/admin">بازگشت</a></p></section>'),400)

    def login_page(self, error=False):
        # Standalone, mobile-first login with no external resources.
        notice = '<div class="error" role="alert">نام کاربری یا رمز عبور صحیح نیست.</div>' if error else ''
        page = '''<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light">
<title>ورود مدیریت | MikroTik Route Manager</title>
<style>
:root{font-family:Tahoma,"Segoe UI",Arial,sans-serif;color:#17243d;background:#f3f6fb}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;padding:24px 16px;background:radial-gradient(ellipse at 18% 9%,#e4eeff 0,transparent 46%),#f3f6fb}
.shell{width:100%;max-width:420px}
.brand{display:flex;align-items:center;gap:12px;justify-content:center;margin-bottom:26px;direction:ltr}
.logo{width:44px;height:44px;display:grid;place-items:center;background:linear-gradient(135deg,#2764dd,#133c94);border-radius:14px;color:white;font:bold 18px "Segoe UI",Arial,sans-serif;box-shadow:0 8px 22px #174ba327}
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
<div class="brand"><div class="logo" aria-hidden="true">MR</div><span class="brand-name">MikroTik Route Manager</span></div>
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
<p class="caption">MikroTik Route Manager · Standalone</p>
</main>
</body></html>'''
        self.send_html(page.replace('<!--LOGIN_ERROR-->', notice))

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
        if len({s['principal'] for s in own}) != 1:
            body = ('<section class="card hero"><p class="eyebrow">انتخاب مسیر اینترنت</p>'
                    '<h1>انتخاب مسیر</h1><p class="muted">برای مشاهده مسیرهای خود، ابتدا اتصال VPN یا HotSpot را برقرار کنید.</p>'
                    '<div class="warning-notice">اتصال فعالی برای این دستگاه پیدا نشد.</div>'
                    '<p class="muted">IP فعلی: <code>' + escape(ip) + '</code></p></section>')
            return self.send_html(render(body))
        principal = own[0]['principal']
        selected = selection_for(principal)
        policy = get_policy(principal)
        options = all_options()
        try:
            synced = apply_for_principal(principal, sessions)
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
        hero = (
            '<section class="card user-summary" aria-label="وضعیت اتصال شما">'
            '<div><p class="eyebrow">مسیر اینترنت</p><h1>انتخاب مسیر</h1>'
            '<div class="user-meta"><span>کاربر: <strong>' + escape(own[0]['name']) + '</strong></span>'
            '<span>' + escape(own[0]['kind']) + '</span>'
            '<span>IP <code>' + escape(ip) + '</code></span></div></div>'
            '<div class="active-summary"><span>✓ فعال:</span>' + active_html + '</div></section>')
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        message = ('<div class="success-notice" role="status">✓ پروفایل تغییر کرد.</div>'
                   if query.get('updated') == ['1'] else '')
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
        self.send_html(render(hero + message + profile_html + warning_html))


    def admin_page(self):
        router_error = ''
        try:
            sessions = active_sessions()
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
                    router_request('GET','ip/firewall/address-list') or []) if x.get('list')})[:400]
            except Exception:
                pass
            for mode, endpoint in (('ppp','ppp/secret'),('hotspot','ip/hotspot/user')):
                try:
                    known_users[mode] = {str(x['name']) for x in (
                        router_request('GET',endpoint) or []) if x.get('name')}
                except Exception:
                    pass
        with db() as cx:
            groups = [dict(r) for r in cx.execute('SELECT * FROM groups ORDER BY id')]
            policies = [dict(r) for r in cx.execute('SELECT * FROM policies ORDER BY principal')]
            auditrows = [dict(r) for r in cx.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 12')]
        host,port = get_router_config()
        router_user = setting('router_user')
        tls_checked = setting('router_verify_tls','true').lower() in ('true','1','yes')
        csrf = self.csrf_field()
        testmsg = ('❌ اتصال به روتر برقرار نیست: '+router_error) if router_error else f'✅ اتصال به روتر برقرار است؛ {len(sessions)} نشست آنلاین'
        groups = all_groups()
        body = f'<section class="card hero"><h1>مدیریت مسیر کاربران</h1><p class="muted">دسترسی انتخاب پروفایل بر اساس نام کاربری VPN/HotSpot تعریف می‌شود؛ برای گروه‌ها رمز جداگانه لازم نیست.</p></section>'
        body += f'''<section class="card"><h2>ساخت گروه جدید</h2>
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
        if active_groups:
            body += f'<section class="card"><h2>پروفایل پیش‌فرض کاربران جدید</h2><form method="post" action="/admin/group/default">{csrf}<div class="grid"><select name="group_id">'
            body += ''.join(
                f'<option value="{g["id"]}" {"selected" if g["is_default"] else ""}>{escape(g["name"])}</option>'
                for g in active_groups)
            body += '</select><button>ذخیره پیش‌فرض</button></div></form><p class="muted">این انتخاب برای کاربرانی اعمال می‌شود که هنوز انتخابی ذخیره نکرده‌اند.</p></section>'
        # Permissions are intentionally based on the RouterOS username, NEVER on IP.
        body += f'<section class="card"><h2>دسترسی کاربران</h2><p class="muted">نام کاربر میکروتیک را بنویسید و گروه‌های قابل انتخاب را مشخص کنید. هیچ رمز جداگانه‌ای لازم نیست.</p>'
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
        body += '</div><p class="muted">گروهی انتخاب نشود، کاربر اجازه تغییر مسیر ندارد.</p><button type="submit">ذخیره دسترسی کاربر</button></form></section>'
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
            body += ('</div><button type="submit">ذخیره تغییرات</button></form>'
                     + f'<form class="subtle-form" method="post" action="/admin/user/delete">{csrf}'
                     + f'<input type="hidden" name="principal" value="{escape(principal)}">'
                     + '<button type="submit" class="danger-btn" data-delete-user>حذف دسترسی کاربر</button></form></details>')
        body += '</section>'
        body += '<h2 style="margin:24px 3px 10px">گروه‌های موجود · ویرایش یا حذف</h2>'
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
        body += f'''<details class="card"><summary>تنظیمات اتصال MikroTik</summary>
        <p class="muted">{escape(testmsg)}. اتصال از طریق REST API است.</p>
        <form method="post" action="/admin/router">{csrf}<div class="grid">
        <label>IP یا DNS روتر<input name="host" value="{escape(host)}" required></label>
        <label>پورت HTTPS REST<input type="number" min="1" max="65535" name="port" value="{port}" required></label>
        <label>نام کاربری API روتر<input name="username" value="{escape(router_user)}" required></label>
        <label>رمز API روتر (خالی = بدون تغییر)<input type="password" name="password" autocomplete="new-password"></label></div>
        <label><input type="checkbox" name="verify_tls" value="1" {'checked' if tls_checked else ''}> بررسی گواهی HTTPS</label>
        <button>ذخیره اتصال</button></form></details>'''
        body += '''<details class="card"><summary>ساخت اسکریپت یوزر API میکروتیک</summary>
        <p class="muted">گروه با دسترسی حداقلی و یک کاربر REST API می‌سازد. دستور را کپی کرده و روی ترمینال روتر اجرا کنید. رمز فقط در مرورگر پردازش می‌شود.</p>
        <form id="router-api-script" autocomplete="off">
        <div class="grid">
          <label>نام گروه در روتر<input name="api_group" value="mrm-rest" maxlength="40" required></label>
          <label>نام کاربر در روتر<input name="api_user" value="mrm-api" maxlength="40" required></label>
          <label>رمز کاربر<input name="api_password" type="password" autocomplete="new-password" required></label>
          <label>نوع دسترسی<select name="api_role"><option value="read">فقط مشاهده</option>
              <option value="write" selected>مدیریت Address List (دسترسی Write در RouterOS)</option></select></label>
          <label>فقط از IP پنل<input name="api_source" value="10.1.1.5/32" placeholder="10.1.1.5/32" required></label>
        </div>
        <button type="button" data-generate-router-script>ایجاد اسکریپت کانفیگ</button>
        <label>خروجی قابل کپی<textarea id="router-script-output" rows="5" readonly
             placeholder="با انتخاب «ایجاد اسکریپت»، دستورات RouterOS اینجا ساخته می‌شوند."></textarea></label>
        <button type="button" class="secondary" data-copy-router-script>کپی اسکریپت</button>
        <span id="router-script-status" class="muted" role="status"></span></form>
        <p class="muted">نکته: سطح write فقط برای Address List نیست و در RouterOS می‌تواند تنظیمات دیگری را نیز تغییر دهد؛ این حساب را صرفاً به IP پنل محدود کنید.</p></details>'''
        body += f'<section class="card"><div class="row"><h2>کاربران آنلاین ({len({s["principal"] for s in sessions})})</h2><span class="muted">هر نام کاربری یک ردیف</span></div><div class="online-list">'
        user_sessions = {}
        for sess in sessions:
            user_sessions.setdefault(sess['principal'],[]).append(sess)
        for principal, connections in user_sessions.items():
            selected_ids = set(selection_for(principal))
            active_names = [
                g['name'] for g in groups if g['options']
                and {o['id'] for o in g['options']} == selected_ids
            ]
            name = active_names[0] if active_names else 'بدون پروفایل'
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
                     + ips + '</div><div class="chosen">مسیر فعلی: ' + escape(name)
                     + '</div></div></div>')
        body += '</div></section>'
        body += f'<section class="card"><h2>تغییر رمز ورود مدیر فعلی</h2><form method="post" action="/admin/change-password">{csrf}<label>رمز فعلی<input type="password" name="current" required></label><label>رمز جدید<input type="password" name="new" required></label><button>تغییر رمز</button></form></section>'
        body += '<section class="card"><h2>رویدادهای اخیر</h2><table><tr><th>زمان</th><th>مدیر/کاربر</th><th>هدف</th><th>عملیات</th></tr>'
        for r in auditrows:
            body += '<tr><td>'+escape(time.strftime('%Y-%m-%d %H:%M',time.localtime(r['ts'])))+'</td><td>'+escape(r['actor'])+'</td><td>'+escape(r['target'])+'</td><td>'+escape(r['action'])+'</td></tr>'
        body += '</table></section>'
        self.send_html(render(body,'مدیریت'))


def run():
    init_db()
    server = ThreadingHTTPServer((HOST,PORT),Handler)
    server.cookie_key = session_secret()
    server.csrf_key = hmac.new(server.cookie_key,b'csrf',hashlib.sha256).digest()
    print(f'Route Manager listening on {HOST}:{PORT}',flush=True)
    threading.Thread(target=poll_loop, daemon=True, name='routeros-sync').start()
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
    parser = argparse.ArgumentParser(description='MikroTik Route Manager, web + single-container CLI')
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
        print('MikroTik Route Manager setup')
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
        if not args.name.strip() or not VALID_LIST.fullmatch(args.list): parser.error('invalid name or list')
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
) + '"';
    const policy = val('api_role') === 'write'
       ? 'read,write,api,rest-api' : 'read,api,rest-api';
    output.value = '/user group add name=' + quote(group) + ' policy=' + policy + '\n'
      + '/user add name=' + quote(user) + ' group=' + quote(group)
      + ' password=' + quote(password) + ' address=' + source;
    status.textContent = 'اسکریپت ساخته شد. فقط روی روتر موردنظر اجرا کنید.';
    return;
  }
  const copyRouter = event.target.closest('[data-copy-router-script]');
  if (copyRouter) {
    const output = document.getElementById('router-script-output');
    const status = document.getElementById('router-script-status');
    if (!output || !output.value) return;
    output.select();
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(output.value).then(() => {
        if (status) status.textContent = 'اسکریپت کپی شد.';
      }).catch(() => { if(status) status.textContent = 'متن انتخاب شده؛ Ctrl+C را بزنید.'; });
    } else {
      if(status) status.textContent = 'متن انتخاب شده؛ Ctrl+C را بزنید.';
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
    server_version = 'RouteManager/0.2'
    def log_message(self, format, *args):
        # No logging of session cookies, credentials or form content.
        print('%s %s' % (self.address_string(), format % args), flush=True)

    def send_html(self, body, status=200, cookies=None):
        data = body.encode()
        self.send_response(status)
        self.send_header('Content-Type','text/html; charset=utf-8')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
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
</style></head><body>''' + body + notification + '</body></html>')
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
                         "script-src 'unsafe-inline'; form-action 'self'; "
                         "base-uri 'none'; frame-ancestors " + frames)
        self.end_headers()
        self.wfile.write(data)

    def hotspot_widget(self):
        ip = self.client_ip()
        try:
            sessions = active_sessions()
            own = [s for s in sessions if s['ip'] == ip
                   and s['principal'].startswith('hotspot:')]
            if len({s['principal'] for s in own}) != 1:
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
            selected = set(selection_for(principal))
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
            expected = hmac.new(self.server.cookie_key, data.encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected): return None
            name, stamp = json.loads(base64.urlsafe_b64decode(data+'='*(-len(data)%4)))
            if time.time()-int(stamp)>SESSION_TTL: return None
            with db() as cx:
                exists = cx.execute('SELECT 1 FROM admins WHERE username=?',(name,)).fetchone()
            return name if exists else None
        except Exception:
            return None

    def make_cookie(self, name):
        data = base64.urlsafe_b64encode(json.dumps([name,int(time.time())]).encode()).decode().rstrip('=')
        sig = hmac.new(self.server.cookie_key,data.encode(),hashlib.sha256).hexdigest()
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
        return hmac.new(self.server.csrf_key, identity.encode(), hashlib.sha256).hexdigest()

    def csrf_field(self):
        return f'<input type="hidden" name="csrf" value="{self.csrf_token()}">'

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        try:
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
            if path == '/login':
                return self.login_page()
            if path == '/logout':
                return self.redirect('/', 'rm_admin=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0')
            if path.startswith('/admin'):
                if not self.admin_name(): return self.redirect('/login')
                return self.admin_page()
            if path == '/':
                return self.user_page()
            self.send_html(render('<p>404</p>'),404)
        except Exception as exc:
            self.send_html(render('<section class="card"><h2>خطا در اتصال</h2><p>'+escape(exc)+'</p></section>'),503)

    def read_form(self):
        length = int(self.headers.get('Content-Length','0'))
        if length <= 0 or length > 20_000:
            raise ValueError('Invalid form length')
        body = self.rfile.read(length).decode('utf-8')
        return urllib.parse.parse_qs(body, keep_blank_values=True)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        try:
            values = self.read_form()
            value = lambda key, default='': values.get(key,[default])[0]
            if path == '/login':
                username, password = value('username'), value('password')
                with db() as cx:
                    r = cx.execute('SELECT password_hash FROM admins WHERE username=?',(username,)).fetchone()
                if r and verify_password(password, r['password_hash']):
                    return self.redirect('/admin', self.make_cookie(username))
                return self.login_page(error=True)
            if not hmac.compare_digest(value('csrf'), self.csrf_token()):
                return self.send_html(render('<p>CSRF token invalid</p>'),403)
            if path == '/hotspot/select':
                sessions = active_sessions()
                ip = self.client_ip()
                own = [s for s in sessions if s['ip'] == ip
                       and s['principal'].startswith('hotspot:')]
                if len({s['principal'] for s in own}) != 1:
                    raise PermissionError('No unique active HotSpot identity')
                principal = own[0]['principal']
                select_profile('hotspot:'+principal,principal,int(value('group_id')),
                               '',sessions,ip)
                return self.redirect('/hotspot/widget?updated=1')
            if path == '/select-profile':
                sessions = active_sessions()
                ip = self.client_ip()
                own = [s for s in sessions if s['ip'] == ip]
                if len({s['principal'] for s in own}) != 1:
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
                return self.redirect('/login')
            actor = self.admin_name()
            if path == '/admin/group/save':
                group_id = int(value('group_id')) if value('group_id') else None
                group_id = save_group(value('name'), values.get('list_name', []), group_id,
                                      require_password=False, icon=value('icon','🌐'))
                audit(actor, str(group_id), 'save_group', {'group_name':value('name')})
            elif path == '/admin/user/save':
                principal = value('principal').strip()
                if not principal:
                    principal = user_principal(value('username'), value('service','ppp'))
                group_ids = sorted({int(v) for v in values.get('group_id',[])})
                allowed = save_user_groups(principal, group_ids)
                audit(actor,principal,'save_user_groups',{'group_ids':group_ids,'allowed_options':allowed})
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
                if not updates['router_user']:
                    raise ValueError('RouterOS API username is required')
                if value('password'):
                    updates['router_pass'] = value('password')
                save_settings(**updates)
                audit(actor,'router','configuration',{'host':host,'port':port,'username':updates['router_user']})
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
                with db() as cx:
                    row = cx.execute('SELECT password_hash FROM admins WHERE username=?',(actor,)).fetchone()
                    if not row or not verify_password(current,row['password_hash']):
                        raise PermissionError('Current password is incorrect')
                    cx.execute('UPDATE admins SET password_hash=? WHERE username=?',(password_hash(new),actor))
                audit(actor,actor,'password_changed',{})
                return self.redirect('/login','rm_admin=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0')
            elif path == '/admin/group':
                name = value('name').strip()
                if not name or len(name)>70: raise ValueError('Invalid group name')
                with db() as cx: cx.execute('INSERT INTO groups(name) VALUES(?)',(name,))
                audit(actor,name,'add_group',{})
            elif path == '/admin/option':
                name, lst = value('name').strip(), value('list').strip()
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
                with db() as cx: cx.execute('INSERT INTO admins VALUES (?,?)',(name,password_hash(pw)))
                audit(actor,name,'new_admin',{})
            else:
                return self.send_html(render('Not found'),404)
            self.redirect('/admin')
        except Exception as exc:
            self.send_html(render('<section class="card"><h2>تغییر انجام نشد</h2><p>'+escape(exc)+'</p><p><a href="/admin">بازگشت</a></p></section>'),400)

    def login_page(self, error=False):
        # Standalone, mobile-first login with no external resources.
        notice = '<div class="error" role="alert">نام کاربری یا رمز عبور صحیح نیست.</div>' if error else ''
        page = '''<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light">
<title>ورود مدیریت | MikroTik Route Manager</title>
<style>
:root{font-family:Tahoma,"Segoe UI",Arial,sans-serif;color:#17243d;background:#f3f6fb}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;padding:24px 16px;background:radial-gradient(ellipse at 18% 9%,#e4eeff 0,transparent 46%),#f3f6fb}
.shell{width:100%;max-width:420px}
.brand{display:flex;align-items:center;gap:12px;justify-content:center;margin-bottom:26px;direction:ltr}
.logo{width:44px;height:44px;display:grid;place-items:center;background:linear-gradient(135deg,#2764dd,#133c94);border-radius:14px;color:white;font:bold 18px "Segoe UI",Arial,sans-serif;box-shadow:0 8px 22px #174ba327}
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
<div class="brand"><div class="logo" aria-hidden="true">MR</div><span class="brand-name">MikroTik Route Manager</span></div>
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
<p class="caption">MikroTik Route Manager · Standalone</p>
</main>
</body></html>'''
        self.send_html(page.replace('<!--LOGIN_ERROR-->', notice))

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
        if len({s['principal'] for s in own}) != 1:
            body = ('<section class="card hero"><p class="eyebrow">انتخاب مسیر اینترنت</p>'
                    '<h1>انتخاب مسیر</h1><p class="muted">برای مشاهده مسیرهای خود، ابتدا اتصال VPN یا HotSpot را برقرار کنید.</p>'
                    '<div class="warning-notice">اتصال فعالی برای این دستگاه پیدا نشد.</div>'
                    '<p class="muted">IP فعلی: <code>' + escape(ip) + '</code></p></section>')
            return self.send_html(render(body))
        principal = own[0]['principal']
        selected = selection_for(principal)
        policy = get_policy(principal)
        options = all_options()
        try:
            synced = apply_for_principal(principal, sessions)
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
        hero = (
            '<section class="card user-summary" aria-label="وضعیت اتصال شما">'
            '<div><p class="eyebrow">مسیر اینترنت</p><h1>انتخاب مسیر</h1>'
            '<div class="user-meta"><span>کاربر: <strong>' + escape(own[0]['name']) + '</strong></span>'
            '<span>' + escape(own[0]['kind']) + '</span>'
            '<span>IP <code>' + escape(ip) + '</code></span></div></div>'
            '<div class="active-summary"><span>✓ فعال:</span>' + active_html + '</div></section>')
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        message = ('<div class="success-notice" role="status">✓ پروفایل تغییر کرد.</div>'
                   if query.get('updated') == ['1'] else '')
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
        self.send_html(render(hero + message + profile_html + warning_html))


    def admin_page(self):
        router_error = ''
        try:
            sessions = active_sessions()
        except Exception as exc:
            sessions = []
            router_error = str(exc)
        options = all_options()
        # Read-only suggestions from RouterOS. Admin may still enter a custom value.
        known_lists = []
        known_users = {'ppp':set(), 'hotspot':set()}
        try:
            known_lists = sorted({str(x['list']) for x in (
                router_request('GET','ip/firewall/address-list') or []) if x.get('list')})[:400]
        except Exception:
            pass
        for mode, endpoint in (('ppp','ppp/secret'),('hotspot','ip/hotspot/user')):
            try:
                known_users[mode] = {str(x['name']) for x in (
                    router_request('GET',endpoint) or []) if x.get('name')}
            except Exception:
                pass
        with db() as cx:
            groups = [dict(r) for r in cx.execute('SELECT * FROM groups ORDER BY id')]
            policies = [dict(r) for r in cx.execute('SELECT * FROM policies ORDER BY principal')]
            auditrows = [dict(r) for r in cx.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 12')]
        host,port = get_router_config()
        router_user = setting('router_user')
        tls_checked = setting('router_verify_tls','true').lower() in ('true','1','yes')
        csrf = self.csrf_field()
        testmsg = ('❌ اتصال به روتر برقرار نیست: '+router_error) if router_error else f'✅ اتصال به روتر برقرار است؛ {len(sessions)} نشست آنلاین'
        groups = all_groups()
        body = f'<section class="card hero"><h1>مدیریت مسیر کاربران</h1><p class="muted">دسترسی انتخاب پروفایل بر اساس نام کاربری VPN/HotSpot تعریف می‌شود؛ برای گروه‌ها رمز جداگانه لازم نیست.</p></section>'
        body += f'''<section class="card"><h2>ساخت گروه جدید</h2>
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
        if active_groups:
            body += f'<section class="card"><h2>پروفایل پیش‌فرض کاربران جدید</h2><form method="post" action="/admin/group/default">{csrf}<div class="grid"><select name="group_id">'
            body += ''.join(
                f'<option value="{g["id"]}" {"selected" if g["is_default"] else ""}>{escape(g["name"])}</option>'
                for g in active_groups)
            body += '</select><button>ذخیره پیش‌فرض</button></div></form><p class="muted">این انتخاب برای کاربرانی اعمال می‌شود که هنوز انتخابی ذخیره نکرده‌اند.</p></section>'
        # Permissions are intentionally based on the RouterOS username, NEVER on IP.
        body += f'<section class="card"><h2>دسترسی کاربران</h2><p class="muted">نام کاربر میکروتیک را بنویسید و گروه‌های قابل انتخاب را مشخص کنید. هیچ رمز جداگانه‌ای لازم نیست.</p>'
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
        body += '</div><p class="muted">گروهی انتخاب نشود، کاربر اجازه تغییر مسیر ندارد.</p><button type="submit">ذخیره دسترسی کاربر</button></form></section>'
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
            body += ('</div><button type="submit">ذخیره تغییرات</button></form>'
                     + f'<form class="subtle-form" method="post" action="/admin/user/delete">{csrf}'
                     + f'<input type="hidden" name="principal" value="{escape(principal)}">'
                     + '<button type="submit" class="danger-btn" data-delete-user>حذف دسترسی کاربر</button></form></details>')
        body += '</section>'
        body += '<h2 style="margin:24px 3px 10px">گروه‌های موجود · ویرایش یا حذف</h2>'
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
        body += f'''<details class="card"><summary>تنظیمات اتصال MikroTik</summary>
        <p class="muted">{escape(testmsg)}. اتصال از طریق REST API است.</p>
        <form method="post" action="/admin/router">{csrf}<div class="grid">
        <label>IP یا DNS روتر<input name="host" value="{escape(host)}" required></label>
        <label>پورت HTTPS REST<input type="number" min="1" max="65535" name="port" value="{port}" required></label>
        <label>نام کاربری API روتر<input name="username" value="{escape(router_user)}" required></label>
        <label>رمز API روتر (خالی = بدون تغییر)<input type="password" name="password" autocomplete="new-password"></label></div>
        <label><input type="checkbox" name="verify_tls" value="1" {'checked' if tls_checked else ''}> بررسی گواهی HTTPS</label>
        <button>ذخیره اتصال</button></form></details>'''
        body += '''<details class="card"><summary>ساخت اسکریپت یوزر API میکروتیک</summary>
        <p class="muted">گروه با دسترسی حداقلی و یک کاربر REST API می‌سازد. دستور را کپی کرده و روی ترمینال روتر اجرا کنید. رمز فقط در مرورگر پردازش می‌شود.</p>
        <form id="router-api-script" autocomplete="off">
        <div class="grid">
          <label>نام گروه در روتر<input name="api_group" value="mrm-rest" maxlength="40" required></label>
          <label>نام کاربر در روتر<input name="api_user" value="mrm-api" maxlength="40" required></label>
          <label>رمز کاربر<input name="api_password" type="password" autocomplete="new-password" required></label>
          <label>نوع دسترسی<select name="api_role"><option value="read">فقط مشاهده</option>
              <option value="write" selected>مدیریت Address List (دسترسی Write در RouterOS)</option></select></label>
          <label>فقط از IP پنل<input name="api_source" value="10.1.1.5/32" placeholder="10.1.1.5/32" required></label>
        </div>
        <button type="button" data-generate-router-script>ایجاد اسکریپت کانفیگ</button>
        <label>خروجی قابل کپی<textarea id="router-script-output" rows="5" readonly
             placeholder="با انتخاب «ایجاد اسکریپت»، دستورات RouterOS اینجا ساخته می‌شوند."></textarea></label>
        <button type="button" class="secondary" data-copy-router-script>کپی اسکریپت</button>
        <span id="router-script-status" class="muted" role="status"></span></form>
        <p class="muted">نکته: سطح write فقط برای Address List نیست و در RouterOS می‌تواند تنظیمات دیگری را نیز تغییر دهد؛ این حساب را صرفاً به IP پنل محدود کنید.</p></details>'''
        body += f'<section class="card"><div class="row"><h2>کاربران آنلاین ({len({s["principal"] for s in sessions})})</h2><span class="muted">هر نام کاربری یک ردیف</span></div><div class="online-list">'
        user_sessions = {}
        for sess in sessions:
            user_sessions.setdefault(sess['principal'],[]).append(sess)
        for principal, connections in user_sessions.items():
            selected_ids = set(selection_for(principal))
            active_names = [
                g['name'] for g in groups if g['options']
                and {o['id'] for o in g['options']} == selected_ids
            ]
            name = active_names[0] if active_names else 'بدون پروفایل'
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
                     + ips + '</div><div class="chosen">مسیر فعلی: ' + escape(name)
                     + '</div></div></div>')
        body += '</div></section>'
        body += f'<section class="card"><h2>تغییر رمز ورود مدیر فعلی</h2><form method="post" action="/admin/change-password">{csrf}<label>رمز فعلی<input type="password" name="current" required></label><label>رمز جدید<input type="password" name="new" required></label><button>تغییر رمز</button></form></section>'
        body += '<section class="card"><h2>رویدادهای اخیر</h2><table><tr><th>زمان</th><th>مدیر/کاربر</th><th>هدف</th><th>عملیات</th></tr>'
        for r in auditrows:
            body += '<tr><td>'+escape(time.strftime('%Y-%m-%d %H:%M',time.localtime(r['ts'])))+'</td><td>'+escape(r['actor'])+'</td><td>'+escape(r['target'])+'</td><td>'+escape(r['action'])+'</td></tr>'
        body += '</table></section>'
        self.send_html(render(body,'مدیریت'))


def run():
    init_db()
    server = ThreadingHTTPServer((HOST,PORT),Handler)
    server.cookie_key = session_secret()
    server.csrf_key = hmac.new(server.cookie_key,b'csrf',hashlib.sha256).digest()
    print(f'Route Manager listening on {HOST}:{PORT}',flush=True)
    threading.Thread(target=poll_loop, daemon=True, name='routeros-sync').start()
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
    parser = argparse.ArgumentParser(description='MikroTik Route Manager, web + single-container CLI')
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
        print('MikroTik Route Manager setup')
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
        if not args.name.strip() or not VALID_LIST.fullmatch(args.list): parser.error('invalid name or list')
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
