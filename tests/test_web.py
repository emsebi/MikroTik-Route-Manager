import http.cookiejar
import importlib.util
import os
from pathlib import Path
import tempfile
import threading
from http.server import ThreadingHTTPServer
import urllib.parse
import urllib.request
import unittest
from unittest import mock
import hashlib
import hmac

SOURCE = Path(__file__).resolve().parents[1]/'app.py'
spec = importlib.util.spec_from_file_location('route_web', SOURCE)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

class WebTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        app.BASE = Path(self.temp.name)
        app.DB_FILE = app.BASE/'test.sqlite3'
        os.environ['ADMIN_PASSWORD']='web-testing-strong-password'
        app.init_db()
        self.patch_sessions = mock.patch.object(app, 'active_sessions', return_value=[])
        self.patch_sessions.start()
        self.server = ThreadingHTTPServer(('127.0.0.1',0), app.Handler)
        self.server.cookie_key=app.session_secret()
        self.server.csrf_key=hmac.new(self.server.cookie_key,b'csrf',hashlib.sha256).digest()
        self.thread=threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url='http://127.0.0.1:'+str(self.server.server_port)
        self.cookies = http.cookiejar.CookieJar()
        self.opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))
    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.patch_sessions.stop()
        self.temp.cleanup()
    def post(self,path,payload):
        req=urllib.request.Request(self.url+path, urllib.parse.urlencode(payload, doseq=True).encode())
        return self.opener.open(req,timeout=5).read().decode()
    def test_admin_login_and_router_credentials_form(self):
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        html=self.opener.open(self.url+'/admin',timeout=5).read().decode()
        self.assertIn('نام کاربری API روتر',html)
        self.assertIn('RM-DEFAULT',html)
        csrf=hmac.new(self.server.csrf_key,b'admin:admin',hashlib.sha256).hexdigest()
        self.post('/admin/router',{'csrf':csrf, 'host':'10.20.30.40','port':'443',
                                   'username':'route-manager-api','password':'test-api-pw','verify_tls':'1'})
        self.assertEqual(app.get_router_config(),('10.20.30.40',443))
        self.assertEqual(app.setting('router_user'),'route-manager-api')
        self.assertEqual(app.setting('router_pass'),'test-api-pw')
        # The admin page must not expose the router password to the browser.
        html=self.opener.open(self.url+'/admin',timeout=5).read().decode()
        self.assertNotIn('test-api-pw',html)


    def test_user_home_shows_active_route_and_allows_one_tap_switch(self):
        """VPN user sees the route page first; a fixed default stays selected."""
        with app.db() as cx:
            gid = cx.execute("SELECT id FROM groups WHERE name='VPN'").fetchone()['id']
            option_id = cx.execute(
                "INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,0)",
                (gid, 'VPN 1', 'VPN1')).lastrowid
            cx.execute('INSERT INTO policies(principal,can_change,allowed) VALUES(?,?,?)',
                       ('ppp:TEST',1,app.json.dumps([option_id])))
        sessions = [{'principal':'ppp:TEST','ip':'127.0.0.1',
                     'name':'TEST','kind':'OpenVPN / PPP'}]
        with mock.patch.object(app,'active_sessions',return_value=sessions), \
             mock.patch.object(app,'reconcile_session',
                               return_value={'added':[],'removed':[],'unmanaged_overlap':[]}):
            page = self.opener.open(self.url+'/',timeout=5).read().decode()
            self.assertIn('انتخاب مسیر',page)
            self.assertIn('پروفایل فعلی شما',page)
            self.assertIn('RM-DEFAULT',page)
            self.assertIn('VPN1',page)
            self.assertIn('action="/select-profile"',page)
            self.assertIn('href="/login"',page)
            self.assertNotIn('رمز عبور',page)

            csrf = hmac.new(self.server.csrf_key,b'user:127.0.0.1',hashlib.sha256).hexdigest()
            saved = self.post('/select-profile',{'csrf':csrf,'group_id':str(gid)})
            self.assertIn('پروفایل با موفقیت تغییر کرد',saved)
            active_lists = {o['list_name'] for o in app.all_options()
                            if o['id'] in app.selection_for('ppp:TEST')}
            self.assertEqual(active_lists,{'VPN1'})
            self.post('/select-profile',{'csrf':csrf,'group_id':str(gid)})
            active_lists = {o['list_name'] for o in app.all_options()
                            if o['id'] in app.selection_for('ppp:TEST')}
            self.assertEqual(active_lists,{'VPN1'})

    def test_protected_profile_requires_correct_password_then_switches(self):
        with app.db() as cx:
            gid = cx.execute("SELECT id FROM groups WHERE name='VPN'").fetchone()['id']
            cx.execute("INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,0)",
                       (gid, 'VPN Protected','VPN-P'))
        app.save_group('Germany',['VPN-P'],gid,require_password=True,
                       new_password='123456',icon='🔑')
        sessions = [{'principal':'ppp:TEST','ip':'127.0.0.1','name':'TEST','kind':'OpenVPN / PPP'}]
        with mock.patch.object(app,'active_sessions',return_value=sessions), \
             mock.patch.object(app,'reconcile_session',return_value={
                'added':[],'removed':[],'unmanaged_overlap':[]}):
            page=self.opener.open(self.url+'/',timeout=5).read().decode()
            self.assertIn('Germany',page)
            self.assertIn('🔑 ورود با رمز',page)
            self.assertNotIn('123456',page)
            self.assertIn('نام کاربر',page)
            csrf=hmac.new(self.server.csrf_key,b'user:127.0.0.1',hashlib.sha256).hexdigest()
            previous=set(app.selection_for('ppp:TEST'))
            response=self.post('/select-profile',{'csrf':csrf,'group_id':str(gid),
                                                  'profile_password':'bad'})
            self.assertIn('رمز پروفایل صحیح نیست',response)
            self.assertEqual(set(app.selection_for('ppp:TEST')),previous)
            response=self.post('/select-profile',{'csrf':csrf,'group_id':str(gid),
                                                  'profile_password':'123456'})
            self.assertIn('پروفایل با موفقیت تغییر کرد',response)
            lists={o['list_name'] for o in app.all_options()
                   if o['id'] in app.selection_for('ppp:TEST')}
            self.assertEqual(lists,{'VPN-P'})
            with self.assertRaises(urllib.error.HTTPError) as bypass:
                self.post('/toggle-group',{'csrf':csrf,'group_id':str(gid)})
            self.assertEqual(bypass.exception.code,403)

    def test_group_password_does_not_leak_to_admin_html(self):
        gid=app.save_group('Locked',['LOCKED1'],require_password=True,
                           new_password='top-secret',icon='🔐')
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        page=self.opener.open(self.url+'/admin',timeout=5).read().decode()
        self.assertIn('نام گروه',page)
        self.assertIn('رمز گروه',page)
        self.assertIn('🔐',page)
        self.assertNotIn('top-secret',page)
        self.assertTrue(next(g for g in app.all_groups() if g['id']==gid)['requires_password'])

    def test_home_without_vpn_explains_connection_and_offers_admin_link(self):
        page = self.opener.open(self.url+'/',timeout=5).read().decode()
        self.assertIn('اتصال فعالی برای این دستگاه پیدا نشد',page)
        self.assertIn('href="/login"',page)
        self.assertNotIn('نام کاربری<input',page)

    def test_user_cannot_toggle_unpermitted_route(self):
        with app.db() as cx:
            gid = cx.execute("SELECT id FROM groups WHERE name='VPN'").fetchone()['id']
            option_id = cx.execute(
                "INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,0)",
                (gid,'VPN 2','VPN2')).lastrowid
        sessions = [{'principal':'ppp:TEST','ip':'127.0.0.1',
                     'name':'TEST','kind':'OpenVPN / PPP'}]
        with app.db() as cx:
            cx.execute('INSERT INTO policies(principal,can_change,allowed) VALUES(?,?,?)',('ppp:TEST',0,'[]'))
        with mock.patch.object(app,'active_sessions',return_value=sessions), \
             mock.patch.object(app,'reconcile_session',
                               return_value={'added':[],'removed':[],'unmanaged_overlap':[]}):
            csrf = hmac.new(self.server.csrf_key,b'user:127.0.0.1',hashlib.sha256).hexdigest()
            with self.assertRaises(urllib.error.HTTPError) as rejection:
                self.post('/select-profile',{'csrf':csrf,'group_id':str(gid)})
            self.assertEqual(rejection.exception.code,400)
            self.assertNotIn(option_id,app.selection_for('ppp:TEST'))


    def test_admin_group_editor_plus_and_default_group_controls(self):
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        html = self.opener.open(self.url+'/admin',timeout=5).read().decode()
        self.assertIn('action="/admin/group/save"',html)
        self.assertIn('data-add-list',html)
        self.assertIn('action="/admin/group/default"',html)
        self.assertIn('action="/admin/group/delete"',html)
        js = self.opener.open(self.url+'/assets/admin.js',timeout=5).read().decode()
        self.assertIn('data-add-list',js)
        self.assertIn('profile-list-row',js)
        csrf = hmac.new(self.server.csrf_key,b'admin:admin',hashlib.sha256).hexdigest()
        self.post('/admin/group/save',{'csrf':csrf,'name':'Custom VPN',
              'list_name':['MYVPN1','MYVPN2']})
        group = next(g for g in app.all_groups() if g['name']=='Custom VPN')
        self.assertEqual({o['list_name'] for o in group['options']},
                         {'MYVPN1','MYVPN2'})
        self.post('/admin/group/default',{'csrf':csrf,'group_id':str(group['id'])})
        group = next(g for g in app.all_groups() if g['name']=='Custom VPN')
        self.assertTrue(group['is_default'])
        self.post('/admin/group/save',{'csrf':csrf,'group_id':str(group['id']),
             'name':'Fast VPN','list_name':['MYVPN1','MYVPN2','MYVPN3']})
        self.assertEqual(len(next(g for g in app.all_groups() if g['id']==group['id'])['options']),3)
        with mock.patch.object(app,'router_request',return_value=[]):
            self.post('/admin/group/delete',{'csrf':csrf,'group_id':str(group['id'])})
        self.assertFalse(any(g['id']==group['id'] for g in app.all_groups()))

if __name__=='__main__': unittest.main()
