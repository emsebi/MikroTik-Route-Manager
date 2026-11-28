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
        req=urllib.request.Request(self.url+path, urllib.parse.urlencode(payload).encode())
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

if __name__=='__main__': unittest.main()
