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
    def test_first_web_setup_once_and_existing_password_preserved(self):
        with app.db() as cx:
            cx.execute('DELETE FROM admins')
        with mock.patch.dict(os.environ, {'ADMIN_PASSWORD':''}):
            app.init_db()
        self.assertTrue(app.setup_pending())
        page=self.opener.open(self.url+'/',timeout=5).read().decode()
        self.assertIn('action="/setup"',page)
        self.assertNotIn('name="current"',page)
        csrf=hmac.new(self.server.csrf_key,b'user:127.0.0.1',hashlib.sha256).hexdigest()
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/setup',{'csrf':'wrong','password':'new-admin-secret-123','confirm':'new-admin-secret-123'})
        self.assertEqual(error.exception.code,403)
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/setup',{'csrf':csrf,'password':'new-admin-secret-123','confirm':'different-secret-123'})
        self.assertEqual(error.exception.code,400)
        self.assertTrue(app.setup_pending())
        result=self.post('/setup',{'csrf':csrf,'password':'new-admin-secret-123','confirm':'new-admin-secret-123'})
        self.assertIn('router-connection-form',result)
        self.assertIn('id="router-advanced-options" ',result)
        self.assertNotIn('id="router-advanced-options" open',result)
        self.assertIn('value="http" selected',result)
        self.assertIn('name="port" value="80"',result)
        self.assertIn('value="ems-route-api"',result)
        self.assertIn('id="router-script-box" hidden',result)
        self.assertIn('Save &amp; Check',result)
        self.assertFalse(app.setup_pending())
        self.assertFalse(app.create_first_admin('another-secret-123','another-secret-123'))
        with mock.patch.dict(os.environ, {'ADMIN_PASSWORD':''}):
            app.init_db()
        with app.db() as cx:
            row=cx.execute("SELECT password_hash FROM admins WHERE username='admin'").fetchone()
        self.assertTrue(app.verify_password('new-admin-secret-123',row['password_hash']))
        self.assertNotIn('action="/setup"',self.opener.open(self.url+'/login',timeout=5).read().decode())
        self.assertIn('router-connection-form',self.post('/login',{'username':'admin','password':'new-admin-secret-123'}))

    def test_console_reset_invalidates_existing_web_session(self):
        import sys
        from unittest.mock import patch
        import importlib.util
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        self.assertIn('router-connection-form',self.opener.open(self.url+'/admin').read().decode())
        menu_spec=importlib.util.spec_from_file_location('ems_list_test',SOURCE.parent/'ems_list.py')
        menu=importlib.util.module_from_spec(menu_spec)
        with patch.dict(sys.modules,{'app':app}):
            menu_spec.loader.exec_module(menu)
        with patch('builtins.input',return_value='newadmin'), patch.object(menu.getpass,'getpass',side_effect=['new-console-secret-123']*2), patch.object(menu,'addresses'):
            menu.reset()
        self.assertNotIn('router-connection-form',self.opener.open(self.url+'/admin').read().decode())
        self.assertIn('router-connection-form',self.post('/login',{'username':'newadmin','password':'new-console-secret-123'}))

    def test_bilingual_switch_and_translation_asset_on_every_page(self):
        login=self.opener.open(self.url+'/login',timeout=5).read().decode()
        self.assertIn('data-set-lang="fa"',login)
        self.assertIn('data-set-lang="en"',login)
        self.assertIn('src="/assets/i18n.js"',login)
        self.assertIn('dir="rtl"',login)
        script_res=self.opener.open(self.url+'/assets/i18n.js',timeout=5)
        self.assertIn('application/javascript',script_res.headers.get('Content-Type',''))
        script=script_res.read().decode()
        self.assertIn('Choose Route',script)
        self.assertIn('Create Group',script)
        self.assertIn("emsebi.language",script)
        self.assertIn("document.documentElement.dir",script)
        home=self.opener.open(self.url+'/',timeout=5).read().decode()
        self.assertIn('data-set-lang="en"',home)
        self.assertIn('src="/assets/i18n.js"',home)
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        page=self.opener.open(self.url+'/admin',timeout=5).read().decode()
        self.assertIn('data-set-lang="fa"',page)
        self.assertIn('src="/assets/i18n.js"',page)
        widget=self.opener.open(self.url+'/hotspot/widget',timeout=5).read().decode()
        self.assertIn('src="/assets/i18n.js"',widget)

    def test_admin_login_and_router_credentials_form(self):
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        html=self.opener.open(self.url+'/admin',timeout=5).read().decode()
        self.assertIn('نام کاربری API روتر',html)
        self.assertIn('EMS-DEFAULT',html)
        csrf=hmac.new(self.server.csrf_key,b'admin:admin',hashlib.sha256).hexdigest()
        self.post('/admin/router',{'csrf':csrf, 'host':'10.20.30.40','port':'443',
                                   'username':'route-manager-api','password':'test-api-pw','verify_tls':'1'})
        self.assertEqual(app.get_router_config(),('10.20.30.40',443))
        self.assertEqual(app.setting('router_user'),'route-manager-api')
        self.assertEqual(app.setting('router_pass'),'test-api-pw')
        # The admin page must not expose the router password to the browser.
        html=self.opener.open(self.url+'/admin',timeout=5).read().decode()
        self.assertNotIn('test-api-pw',html)


    def test_router_registry_forms_and_scoped_profiles(self):
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        def token(rid=None):
            return hmac.new(self.server.csrf_key,('admin:admin'+(':'+rid if rid else '')).encode(),hashlib.sha256).hexdigest()
        def router(name,host,cidrs,new=False,mode='full',rid='main',multi=False):
            return self.post('/admin/router',{'csrf':token(rid if multi else None),'router_id':rid,'router_name':name,
                'host':host,'port':'443','username':'ems-api','password':'test-secret','cidrs':cidrs,'router_mode':mode,
                'new_router':'1' if new else '0'})
        with mock.patch.object(app,'router_request',return_value=[]):
            draft=self.opener.open(self.url+'/admin?router=main&new=1#settings').read().decode()
            self.assertIn('Registered Routers',draft)
            self.assertIn('data-admin-panel="add-router"',draft)
            self.assertIn('data-cancel-add-router href="/admin?router=main#settings"',draft)
            for tab in ('online','profiles','destinations','settings','backup'):
                self.assertIn('data-admin-tab="'+tab+'" aria-selected="false" href="/admin?router=main#'+tab+'"',draft)
            self.assertEqual(len(app.routers()),1)
            with self.assertRaises(urllib.error.HTTPError) as failure:
                router('Second','192.0.2.2','10.10.2.0/24',True)
            self.assertIn('Set the existing router client ranges',failure.exception.read().decode())
            router('First','192.0.2.1','10.10.1.0/24')
            html=router('Second','192.0.2.2','10.10.2.0/24',True)
            other=next(r['id'] for r in app.routers() if r['name']=='Second')
            self.assertIn('/admin?router='+other+'#profiles',html)
            self.assertIn('action="/admin/router/delete"',html)
            self.post('/admin/group/save',{'csrf':token(other),'router_id':other,'name':'Second only','icon':'🌐','list_name':'SRC-B'})
            self.assertNotIn('Second only',[g['name'] for g in app.all_groups()])
            with app.router_scope(other):
                self.assertIn('Second only',[g['name'] for g in app.all_groups()])
            html=router('Second renamed','192.0.2.2','10.10.2.0/24',rid=other,multi=True)
            self.assertIn('Second renamed',html)
            self.post('/admin/router/delete',{'csrf':token(other),'router_id':other,'confirm_delete':'1'})
            self.assertEqual([r['id'] for r in app.routers()],['main'])
            self.assertTrue((app.BASE/('router-'+other+'.sqlite3')).exists())

    def test_asn_library_and_custom_forms(self):
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        csrf=hmac.new(self.server.csrf_key,b'admin:admin',hashlib.sha256).hexdigest()
        fields={'csrf':csrf}
        with mock.patch.object(app,'router_request',return_value=[]):
            page=self.opener.open(self.url+'/admin',timeout=5).read().decode()
            self.assertIn('ASN Library',page)
            self.assertIn('AS13335',page)
            page=self.post('/admin/destinations/library',{**fields,'library_key':'cloudflare','address_list':'DST-CF'})
            key=next(k for k,v in app.destination_catalog().items() if v[0]=='Cloudflare')
            self.assertIn('DST-CF',page)
            self.assertNotIn(key,app.destination_config())
            self.post('/admin/destinations/custom/edit',{**fields,'service_key':key,'service_name':'Custom CF','asns':'13335','address_list':'DST-CF2'})
            self.assertEqual(app.destination_catalog()[key][0],'Custom CF')
            self.post('/admin/destinations/custom/delete',{**fields,'service_key':key,'confirm_delete':'1'})
            self.assertNotIn(key,app.destination_catalog())

    def test_export_http_lifecycle_and_feedback(self):
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        csrf=hmac.new(self.server.csrf_key,b'admin:admin',hashlib.sha256).hexdigest()
        fields={'csrf':csrf,'feed_name':'web-feed'}
        with mock.patch.object(app,'router_request',return_value=[]), mock.patch.object(app.dst,'prefixes',return_value={'8.8.8.0/24'}):
            self.post('/admin/feeds/save',{**fields,'feed_enable_meta':'1','feed_list_meta':'DST','publish':'1'})
            page=self.post('/admin/feeds/generate',fields)
            self.assertIn('1 prefixes',page)
            self.assertIn('/exports/web-feed.rsc',page)
            self.assertIn(b'8.8.8.0/24',self.opener.open(self.url+'/exports/web-feed.rsc').read())
            page=self.post('/admin/feeds/disable',fields)
            self.assertIn('Stopped; file removed',page)
            self.assertNotIn('data-feed-generate',page)
            self.assertFalse(app.feed_path('web-feed').exists())
            with self.assertRaises(urllib.error.HTTPError) as err:
                self.opener.open(self.url+'/exports/web-feed.rsc')
            self.assertEqual(err.exception.code,404)
            self.post('/admin/feeds/enable',fields)
            with mock.patch.object(app.dst,'prefixes',side_effect=RuntimeError('test upstream failure')):
                page=self.post('/admin/feeds/generate',fields)
                self.assertIn('Generation failed',page)
                self.assertIn('Failed; no file available',page)
            self.post('/admin/feeds/generate',fields)
            self.assertTrue(app.feed_path('web-feed').exists())
            page=self.post('/admin/feeds/delete',{**fields,'confirm_delete':'1'})
            self.assertNotIn('web-feed.rsc',page)
            self.assertFalse(app.feed_path('web-feed').exists())

    def test_unified_router_connection_and_copyable_routeros_bootstrap(self):
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        html=self.opener.open(self.url+'/admin',timeout=5).read().decode()
        self.assertEqual(html.count('id="router-connection-form"'),1)
        self.assertNotIn('id="router-api-script"',html)
        self.assertIn('اتصال MikroTik و ساخت کانفیگ REST API',html)
        self.assertIn('data-save-generate',html)
        self.assertIn('data-copy-router-script',html)
        self.assertIn('name="port"',html)
        self.assertIn('name="api_source"',html)
        self.assertIn('name="api_role"',html)
        script=self.opener.open(self.url+'/assets/admin.js',timeout=5).read().decode()
        self.assertIn("document.getElementById('router-connection-form')",script)
        self.assertIn("const host=val('host'),port=Number(val('port')),username=val('username')",script)
        self.assertIn("const password=get('password').value",script)
        self.assertIn('/ip service set $emsService port=',script)
        self.assertIn('/certificate sign',script)
        self.assertIn('rest-api',script)
        self.assertIn("address='+source",script)
        csrf=hmac.new(self.server.csrf_key,b'admin:admin',hashlib.sha256).hexdigest()
        self.post('/admin/router',{'csrf':csrf,'host':'10.55.0.1','port':'9443',
                'username':'ems-api','password':'secret-save-test','verify_tls':'0',
                'api_group':'ems-rest-api','api_role':'write','api_source':'10.8.1.5/32'})
        self.assertEqual(app.get_router_config(),('10.55.0.1',9443))
        self.assertEqual(app.setting('router_api_group'),'ems-rest-api')
        self.assertEqual(app.setting('router_api_policy'),'write')
        self.assertEqual(app.setting('router_allow_source'),'10.8.1.5/32')
        updated=self.opener.open(self.url+'/admin',timeout=5).read().decode()
        self.assertIn('value="10.8.1.5/32"',updated)
        self.assertIn('value="ems-rest-api"',updated)
        self.assertNotIn('secret-save-test',updated)
        # Saving without retyping the password preserves existing settings.
        self.post('/admin/router',{'csrf':csrf,'host':'10.55.0.1','port':'8443',
                'username':'ems-api','password':'','api_group':'ems-rest-api',
                'api_role':'read','api_source':'10.8.1.5/32'})
        self.assertEqual(app.setting('router_pass'),'secret-save-test')
        self.assertEqual(app.setting('router_api_policy'),'read')
        # HTTP ignores unrelated stale TLS fields and preserves the router password.
        with mock.patch.object(app,'router_request',return_value=[]):
            self.post('/admin/router',{'csrf':csrf,'host':'10.55.0.1','port':'80',
                'username':'ems-api','password':'','api_group':'ems-rest-api',
                'api_role':'write','api_source':'','scheme':'http','ca_pem':'not-a-ca','tls_pin':'invalid'})
            self.assertEqual(app.setting('router_scheme'),'http')
            self.assertEqual(app.get_router_config(),('10.55.0.1',80))
            self.assertEqual(app.setting('router_pass'),'secret-save-test')
            page=self.opener.open(self.url+'/admin',timeout=5).read().decode()
            self.assertIn('id="router-tls-options" hidden',page)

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
            self.assertIn('پروفایل‌های شما',page)
            self.assertIn('Default',page)
            self.assertIn('VPN',page)
            self.assertIn('action="/select-profile"',page)
            self.assertIn('href="/login"',page)
            self.assertNotIn('رمز عبور',page)

            csrf = hmac.new(self.server.csrf_key,b'user:127.0.0.1',hashlib.sha256).hexdigest()
            saved = self.post('/select-profile',{'csrf':csrf,'group_id':str(gid)})
            self.assertIn('پروفایل تغییر کرد',saved)
            active_lists = {o['list_name'] for o in app.all_options()
                            if o['id'] in app.session_selection(sessions[0])}
            self.assertEqual(active_lists,{'VPN1'})
            self.post('/select-profile',{'csrf':csrf,'group_id':str(gid)})
            active_lists = {o['list_name'] for o in app.all_options()
                            if o['id'] in app.session_selection(sessions[0])}
            self.assertEqual(active_lists,{'VPN1'})

    def test_user_home_and_admin_login_do_not_wait_for_destination_sync(self):
        # A long destination sync holds the same router lock as the user page.
        ready=threading.Event()
        release=threading.Event()
        def background_update():
            with app.router_scope('main'), app.ROUTER_LOCK:
                ready.set()
                release.wait(timeout=15)
        worker=threading.Thread(target=background_update,daemon=True)
        worker.start()
        self.assertTrue(ready.wait(2))
        try:
            with self.opener.open(self.url+'/',timeout=3) as response:
                self.assertEqual(response.geturl(),self.url+'/')
                html=response.read().decode()
            self.assertIn('Router update in progress',html)
            self.assertIn('href="/login"',html)
            self.assertNotIn('action="/login"',html)
            with mock.patch.object(app,'router_request',return_value=[]):
                self.assertIn('router-connection-form',self.post('/login',{'username':'admin','password':'web-testing-strong-password'}))
            self.opener.open(self.url+'/logout',timeout=3).close()
            csrf=hmac.new(self.server.csrf_key,b'user:127.0.0.1',hashlib.sha256).hexdigest()
            with self.assertRaises(urllib.error.HTTPError) as err:
                self.post('/select-profile',{'csrf':csrf,'group_id':'1'})
            self.assertEqual(err.exception.code,503)
            self.assertIn('Profile not changed',err.exception.read().decode())
        finally:
            release.set()
            worker.join(timeout=3)
        sessions=[{'principal':'ppp:TEST','ip':'127.0.0.1','name':'TEST','kind':'OpenVPN / PPP'}]
        with mock.patch.object(app,'active_sessions',return_value=sessions), mock.patch.object(app,'reconcile_session',return_value={'added':[],'removed':[],'unmanaged_overlap':[]}):
            page=self.opener.open(self.url+'/',timeout=5).read().decode()
            self.assertIn('data-public-ip-panel="initial"',page)
            self.assertNotIn('action="/login"',page)

    def test_homepage_outside_registered_client_ranges_still_renders(self):
        app.save_router_meta('Full router','10.20.30.0/24',{'router_host':'192.0.2.1','router_user':'fixture','router_pass':'fixture'})
        page=self.opener.open(self.url+'/',timeout=3).read().decode()
        self.assertIn('No matching connection or client range',page)
        self.assertIn('href="/login"',page)
        self.assertNotIn('action="/login"',page)
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/select-profile',{'group_id':'1'})
        self.assertEqual(err.exception.code,400)

    def test_user_homepage_is_not_admin_login(self):
        # A configured system never redirects the user landing page to admin login.
        with self.opener.open(self.url+'/',timeout=5) as response:
            self.assertEqual(response.geturl(),self.url+'/')
            page=response.read().decode()
        self.assertIn('href="/login"',page)
        self.assertIn('اتصال فعالی برای این دستگاه پیدا نشد.',page)
        self.assertNotIn('action="/login"',page)
        with self.opener.open(self.url+'/admin',timeout=5) as response:
            self.assertEqual(response.geturl(),self.url+'/login')
            self.assertIn('action="/login"',response.read().decode())
        # User-facing URL printed by the actual installer, without running Docker.
        import subprocess
        source=(SOURCE.parent/'install.sh').read_text()
        start=source.index('show_url() {')
        end=source.index('\nport_busy() {',start)
        (app.BASE/'.env').write_text('PANEL_BIND=127.0.0.1\nPANEL_PORT=8088\n')
        output=subprocess.check_output(['bash','-c',source[start:end]+'\nshow_url'],cwd=app.BASE,text=True)
        self.assertIn('User panel: http://127.0.0.1:8088/\n',output)
        self.assertIn('Administration: http://127.0.0.1:8088/admin\n',output)
        self.assertNotIn('8088/login',output)

    def test_compact_profile_cards_and_highlight_active_on_mobile(self):
        gid=app.save_group('Germany',['GER-LIST'],icon='🇩🇪')
        app.save_user_groups('ppp:TEST',[gid])
        sessions=[{'principal':'ppp:TEST','ip':'127.0.0.1','name':'TEST','kind':'OpenVPN / PPP'}]
        with mock.patch.object(app,'active_sessions',return_value=sessions), \
             mock.patch.object(app,'reconcile_session',return_value={
                 'added':[],'removed':[],'unmanaged_overlap':[]}):
            with self.opener.open(self.url+'/',timeout=5) as response:
                self.assertEqual(response.geturl(),self.url+'/')
                page=response.read().decode()
            self.assertNotIn('action="/login"',page)
            self.assertIn('class="profile-grid"',page)
            self.assertIn('class="profile-tile',page)
            self.assertIn('aria-current="true"',page)
            self.assertIn('🇩🇪',page)
            self.assertIn('class="card user-summary"',page)
            self.assertIn('IP داخلی</span> <code dir="ltr">127.0.0.1</code>',page)
            self.assertIn('data-public-ip-panel="initial"',page)
            self.assertIn('/assets/public-ip.js',page)
            self.assertIn('repeat(2,minmax(0,1fr))',page)
            self.assertNotIn('<span class="list-name"',page)
            self.assertNotIn('🔑 ورود با رمز',page)

    def test_personal_default_and_online_override_forms(self):
        a=app.save_group('Personal route',['PERSONAL_ROUTE'])
        b=app.save_group('Admin route',['ADMIN_ROUTE'])
        sessions=[{'principal':'ppp:TEST','ip':'192.0.2.11','name':'TEST','kind':'PPP'},
                  {'principal':'ppp:TEST','ip':'192.0.2.12','name':'TEST','kind':'PPP'}]
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        csrf=hmac.new(self.server.csrf_key,b'admin:admin',hashlib.sha256).hexdigest()
        self.post('/admin/user/save',{'csrf':csrf,'username':'TEST','service':'ppp','group_id':str(a),'default_group_id':str(a)})
        a_ids=[o['id'] for o in app.all_options() if o['group_id']==a]
        b_ids=[o['id'] for o in app.all_options() if o['group_id']==b]
        self.assertEqual(app.selection_for('ppp:TEST'),a_ids)
        with mock.patch.object(app,'active_sessions',return_value=sessions), mock.patch.object(app,'reconcile_session',return_value={'added':[],'removed':[],'unmanaged_overlap':[]}) as sync:
            html=self.opener.open(self.url+'/admin',timeout=5).read().decode()
            self.assertIn('name="default_group_id"',html)
            self.assertIn('action="/admin/user/route"',html)
            import re
            forms=re.findall(r'<form method="post" action="/admin/user/route">(.*?)</form>',html,re.S)
            self.assertEqual(len(forms),2)
            for form in forms:
                self.assertNotIn('<select',form)
                self.assertIn('class="online-route-buttons"',form)
                self.assertIn(f'value="{a}" class="online-route-button is-active" aria-pressed="true" disabled',form)
            self.post('/admin/user/route',{'csrf':csrf,'principal':'ppp:TEST','group_id':str(b),'ip':'192.0.2.11'})
            self.assertEqual(sync.call_count,1)
            self.assertEqual(app.session_selection(sessions[0]),b_ids)
            self.assertEqual(app.session_selection(sessions[1]),a_ids)
            refreshed=self.opener.open(self.url+'/admin',timeout=5).read().decode()
            forms=re.findall(r'<form method="post" action="/admin/user/route">(.*?)</form>',refreshed,re.S)
            self.assertIn(f'value="{b}" class="online-route-button is-active" aria-pressed="true" disabled',forms[0])
            self.assertIn(f'value="{a}" class="online-route-button is-active" aria-pressed="true" disabled',forms[1])
            self.assertEqual(app.selection_for('ppp:TEST'),a_ids)
            self.assertEqual(app.session_selection(dict(sessions[0],session_id='new-session')),a_ids)
            self.assertEqual(app.get_policy('ppp:TEST')['allowed'],a_ids)

    def test_admin_online_sessions_are_compact_by_username(self):
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        sessions=[
           {'principal':'ppp:TEST','ip':'100.100.1.96','name':'TEST','kind':'OpenVPN / PPP'},
           {'principal':'ppp:TEST','ip':'100.100.1.97','name':'TEST','kind':'OpenVPN / PPP'}]
        with mock.patch.object(app,'active_sessions',return_value=sessions):
            page=self.opener.open(self.url+'/admin',timeout=5).read().decode()
            self.assertIn('کاربران آنلاین (1)',page)
            self.assertIn('2 اتصال',page)
            self.assertIn('100.100.1.96',page)
            self.assertIn('100.100.1.97',page)
            self.assertEqual(page.count('class="online-user"'),1)

    def test_unlisted_vpn_user_cannot_switch_until_admin_grants_group(self):
        gid = app.save_group('Germany',['GER-1'],icon='🇩🇪')
        sessions = [{'principal':'ppp:TEST','ip':'127.0.0.1',
                     'name':'TEST','kind':'OpenVPN / PPP'}]
        with mock.patch.object(app,'active_sessions',return_value=sessions), \
             mock.patch.object(app,'reconcile_session',return_value={
                 'added':[],'removed':[],'unmanaged_overlap':[]}):
            csrf = hmac.new(self.server.csrf_key,b'user:127.0.0.1',hashlib.sha256).hexdigest()
            before=set(app.selection_for('ppp:TEST'))
            page=self.opener.open(self.url+'/',timeout=5).read().decode()
            self.assertNotIn('Germany',page)  # Unauthorized profiles are hidden.
            self.assertIn('نام کاربر',page)
            with self.assertRaises(urllib.error.HTTPError) as denied:
                self.post('/select-profile',{'csrf':csrf,'group_id':str(gid)})
            self.assertEqual(denied.exception.code,400)
            self.assertEqual(set(app.selection_for('ppp:TEST')),before)
            app.save_user_groups('ppp:TEST',[gid])
            page=self.opener.open(self.url+'/',timeout=5).read().decode()
            self.assertIn('action="/select-profile"',page)
            saved=self.post('/select-profile',{'csrf':csrf,'group_id':str(gid)})
            self.assertIn('پروفایل تغییر کرد',saved)
            selected={o['list_name'] for o in app.all_options()
                      if o['id'] in app.session_selection(sessions[0])}
            self.assertEqual(selected,{'GER-1'})
            app.delete_user_groups('ppp:TEST')
            self.assertFalse(app.get_policy('ppp:TEST')['can_change'])
            with self.assertRaises(urllib.error.HTTPError):
                self.post('/select-profile',{'csrf':csrf,'group_id':str(gid)})

    def test_admin_permission_add_edit_delete_by_username(self):
        vpn=app.save_group('VPN Fast',['VPN_FAST'],icon='🌐')
        iran=app.save_group('Iran Route',['IRAN1'],icon='🇮🇷')
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        html=self.opener.open(self.url+'/admin',timeout=5).read().decode()
        self.assertIn('دسترسی کاربران',html)
        self.assertIn('دسترسی‌های ثبت‌شده',html)
        self.assertIn('action="/admin/user/save"',html)
        self.assertIn('نام کاربر',html)
        self.assertIn('name="group_id"',html)
        self.assertNotIn('name="group_password"',html)
        self.assertNotIn('name="require_password"',html)
        csrf=hmac.new(self.server.csrf_key,b'admin:admin',hashlib.sha256).hexdigest()
        self.post('/admin/user/save',{
            'csrf':csrf,'username':'EMSebi1','service':'ppp','group_id':[str(vpn),str(iran)]})
        expected={o['id'] for o in app.all_options() if o['group_id'] in (vpn,iran)}
        self.assertEqual(set(app.get_policy('ppp:EMSebi1')['allowed']),expected)
        html=self.opener.open(self.url+'/admin',timeout=5).read().decode()
        self.assertIn('EMSebi1',html)
        self.assertIn('VPN Fast',html)
        self.assertIn('Iran Route',html)
        self.assertIn('action="/admin/user/delete"',html)
        # Editing replaces the allowed group list.
        self.post('/admin/user/save',{
            'csrf':csrf,'principal':'ppp:EMSebi1','group_id':[str(vpn)]})
        expected={o['id'] for o in app.all_options() if o['group_id']==vpn}
        self.assertEqual(set(app.get_policy('ppp:EMSebi1')['allowed']),expected)
        # No checkboxes means explicit disabled permission, not allow-all.
        self.post('/admin/user/save',{'csrf':csrf,'principal':'ppp:EMSebi1'})
        self.assertFalse(app.get_policy('ppp:EMSebi1')['can_change'])
        # Delete revokes the policy.
        self.post('/admin/user/delete',{'csrf':csrf,'principal':'ppp:EMSebi1'})
        with app.db() as cx:
            self.assertIsNone(cx.execute('SELECT 1 FROM policies WHERE principal=?',
                                         ('ppp:EMSebi1',)).fetchone())
        # The second type is supported without RADIUS.
        self.post('/admin/user/save',{
            'csrf':csrf,'username':'hotspot-user','service':'hotspot','group_id':[str(iran)]})
        self.assertTrue(app.get_policy('hotspot:hotspot-user')['can_change'])
        # Unknown groups fail closed.
        with self.assertRaises(urllib.error.HTTPError):
            self.post('/admin/user/save',{'csrf':csrf,'username':'other',
                         'service':'ppp','group_id':['999999']})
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


    def test_hotspot_widget_hidden_without_explicit_user_grant(self):
        sessions=[{'principal':'hotspot:USER1','ip':'127.0.0.1','name':'USER1','kind':'HotSpot'}]
        with mock.patch.object(app,'active_sessions',return_value=sessions):
            response=self.opener.open(self.url+'/hotspot/widget',timeout=5)
            content=response.read().decode()
            self.assertIn('visible:false',content)
            self.assertNotIn('action="/hotspot/select"',content)
            self.assertNotIn('X-Frame-Options',dict(response.headers))
            self.assertIn('frame-ancestors http://10.1.1.240',
                          response.headers.get('Content-Security-Policy'))
        with mock.patch.object(app,'active_sessions',return_value=[
           {'principal':'ppp:USER1','ip':'127.0.0.1','name':'USER1','kind':'PPP'}]):
            content=self.opener.open(self.url+'/hotspot/widget',timeout=5).read().decode()
            self.assertIn('visible:false',content)

    def test_save_and_generate_with_existing_password_and_identity(self):
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        csrf=hmac.new(self.server.csrf_key,b'admin:admin',hashlib.sha256).hexdigest()
        fields={'csrf':csrf,'host':'192.0.2.1','port':'80','username':'fixture-api','scheme':'http',
                'api_group':'fixture-group','api_role':'write'}
        def request(method,path,payload=None,timeout=8):
            if path=='system/identity': return {'name':'TEST-ROUTER'}
            if path=='system/resource': return {'version':'7.20','board-name':'CHR','uptime':'1d','cpu-load':'2'}
            return []
        with mock.patch.object(app,'router_request',side_effect=request):
            page=self.post('/admin/router',{**fields,'password':'fixture-secret','generate_script':'1'})
            self.assertIn('Saved &amp; script generated',page)
            self.assertIn('fixture-secret',page)
            self.assertIn('action="/admin/router/test"',page)
            self.assertEqual(app.setting('router_pass'),'fixture-secret')
            page=self.post('/admin/router',{**fields,'password':'','generate_script':'1'})
            self.assertIn('fixture-secret',page)
            page=self.post('/admin/router/test',{'csrf':csrf})
            self.assertIn('TEST-ROUTER',page)
            self.assertIn('Connected',page)
            self.assertNotIn('fixture-secret',page)

    def test_unified_destination_web_and_publication(self):
        app.unified.migrate(app.UNIFIED_APP)
        self.post('/login',{'username':'admin','password':'web-testing-strong-password'})
        csrf=hmac.new(self.server.csrf_key,b'admin:admin',hashlib.sha256).hexdigest()
        with mock.patch.object(app,'router_request',return_value=[]):
            page=self.opener.open(self.url+'/admin',timeout=5).read().decode()
            self.assertIn('New Destination List',page)
            self.assertNotIn('data-admin-tab="exports"',page)
            page=self.post('/admin/lists/save',{'csrf':csrf,'label':'Test file','address':'DST-TEST',
                'target_router':'','asn_label':['Fixture'],'asn_value':['15169'],'publish':'1',
                'filename':'test-file','auto':'0','update_now':'1'})
            row=app.unified.rows(app.UNIFIED_APP)[0]
            self.assertEqual(row['status'],'Queued')
            self.assertIn('File not ready',page)
            self.assertNotIn('Copy Scheduler',page)
            with self.assertRaises(urllib.error.HTTPError) as err:
                self.opener.open(self.url+'/exports/test-file.rsc')
            self.assertEqual(err.exception.code,404)
            with mock.patch.object(app.unified,'fetch_asn',return_value=({'8.8.8.0/24'},'test')):
                app.unified.update(app.UNIFIED_APP,row['id'])
            page=self.opener.open(self.url+'/admin',timeout=5).read().decode()
            self.assertIn('Copy Scheduler',page)
            self.assertIn('href="/exports/test-file.rsc"',page)
            data=self.opener.open(self.url+'/exports/test-file.rsc').read()
            self.assertIn(b'8.8.8.0/24',data)
            self.post('/admin/lists/pause',{'csrf':csrf,'list_id':row['id']})
            with self.assertRaises(urllib.error.HTTPError) as err:
                self.opener.open(self.url+'/exports/test-file.rsc')
            self.assertEqual(err.exception.code,404)

    def test_hotspot_widget_shows_only_allowed_groups_and_updates_router(self):
        default_gid=next(x['id'] for x in app.all_groups() if x['name']=='Default')
        germany=app.save_group('Germany',['GERMANY'],icon='🇩🇪')
        app.save_user_groups('hotspot:USER1',[default_gid,germany])
        sessions=[{'principal':'hotspot:USER1','ip':'127.0.0.1','name':'USER1','kind':'HotSpot'}]
        with mock.patch.object(app,'active_sessions',return_value=sessions), \
             mock.patch.object(app,'reconcile_session',return_value={
                 'added':[],'removed':[],'unmanaged_overlap':[]}):
            response=self.opener.open(self.url+'/hotspot/widget',timeout=5)
            page=response.read().decode()
            self.assertIn('visible:true',page)
            self.assertIn('Germany',page)
            self.assertIn('action="/hotspot/select"',page)
            self.assertIn('class="profile active"',page)
            self.assertNotIn('admin',page.lower())
            self.assertNotIn('user:pw',page)
            csrf=hmac.new(self.server.csrf_key,b'user:127.0.0.1',hashlib.sha256).hexdigest()
            changed=self.post('/hotspot/select',{'csrf':csrf,'group_id':str(germany)})
            self.assertIn('✓ مسیر اینترنت تغییر کرد',changed)
            self.assertEqual({o['list_name'] for o in app.all_options()
                              if o['id'] in app.session_selection(sessions[0])},
                             {'GERMANY'})
            app.delete_user_groups('hotspot:USER1')
            with self.assertRaises(urllib.error.HTTPError) as rejection:
                self.post('/hotspot/select',{'csrf':csrf,'group_id':str(default_gid)})
            self.assertEqual(rejection.exception.code,503 if rejection.exception.code==503 else 400)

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
