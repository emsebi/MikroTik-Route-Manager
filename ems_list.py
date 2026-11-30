"""Local container-console administration. Never print stored passwords."""
import getpass
import hmac
import os
import re
import socket
import sys
import app

def addresses():
    public = os.getenv('PANEL_PUBLIC_URL','').strip()
    bind = os.getenv('PANEL_BIND','').strip()
    if public:
        url = public.rstrip('/')
        print('Panel:',url,'| Admin:',url+'/login')
    elif bind and bind != '0.0.0.0':
        url = 'http://' + bind + ':' + os.getenv('PANEL_PORT','8088')
        print('Panel:',url,'| Admin:',url+'/login')
    else:
        print('Container web port:',app.PORT)
        try:
            with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
                sock.connect(('192.0.2.1',9))
                ip = sock.getsockname()[0]
            if ip != '0.0.0.0':
                print('Container address:',f'http://{ip}:{app.PORT}/login')
        except OSError:
            pass
        print('Use your VETH IP or the address/port published by the router or Docker host.')

def reset(initial_only=False):
    with app.db() as cx:
        names = [r['username'] for r in cx.execute('SELECT username FROM admins ORDER BY username')]
    if initial_only and names:
        print('Administrator already configured; keeping existing account.')
        return
    old = names[0] if len(names)==1 else ''
    if len(names)>1:
        print('Existing administrators:',', '.join(names))
        old = input('Administrator to replace: ').strip()
        if old not in names:
            raise ValueError('Unknown administrator')
    name = input('New administrator username ['+(old or 'admin')+']: ').strip() or old or 'admin'
    if not re.fullmatch(r'[a-zA-Z0-9_.-]{1,64}',name):
        raise ValueError('Invalid administrator username')
    pw = getpass.getpass('New password: ')
    confirm = getpass.getpass('Confirm password: ')
    if not 12 <= len(pw) <= 256 or pw=='EMSebi-Setup-2026' or not hmac.compare_digest(pw.encode(),confirm.encode()):
        raise ValueError('Use at least 12 characters, and confirm the new password.')
    digest = app.password_hash(pw)
    with app.db() as cx:
        cx.execute('BEGIN IMMEDIATE')
        current=[r['username'] for r in cx.execute('SELECT username FROM admins ORDER BY username')]
        if current != names:
            raise ValueError('Administrator state changed; retry.')
        if name != old and name in current:
            raise ValueError('Username already exists')
        if old:
            cx.execute('UPDATE admins SET username=?,password_hash=? WHERE username=?',(name,digest,old))
        else:
            cx.execute('INSERT INTO admins VALUES(?,?)',(name,digest))
    print('Administrator saved:',name)
    addresses()

def main():
    app.init_db()
    if len(sys.argv)>1:
        if sys.argv[1:] == ['reset']:
            reset()
        elif sys.argv[1:] == ['init']:
            reset(initial_only=True)
        elif sys.argv[1:] == ['show']:
            addresses()
            app.cli(['show'])
        else:
            raise SystemExit('Usage: ems-list [init|reset|show]')
        return
    while True:
        print('\nEMS Route Manager\n1. Create / reset administrator username and password\n2. Show panel address and settings\n0. Exit')
        try:
            choice=input('Select: ').strip()
            if choice=='1':
                reset()
            elif choice=='2':
                addresses()
                app.cli(['show'])
            elif choice=='0':
                return
        except (EOFError,KeyboardInterrupt):
            return
        except ValueError as exc:
            print('Error:',exc)

if __name__=='__main__':
    main()
