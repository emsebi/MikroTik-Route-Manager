import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SOURCE = Path(__file__).resolve().parents[1] / 'app.py'
spec = importlib.util.spec_from_file_location('route_manager_setup', SOURCE)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class SetupTest(unittest.TestCase):
    def test_one_command_configures_admin_and_router(self):
        with tempfile.TemporaryDirectory() as directory:
            app.BASE = Path(directory)
            app.DB_FILE = app.BASE / 'test.sqlite3'
            with mock.patch.dict(os.environ, {'ADMIN_PASSWORD': 'previous-testing-password'}):
                app.init_db()
            with mock.patch('builtins.input', side_effect=['10.20.30.40', '443', 'router-api', 'y']), \
                 mock.patch.object(app.getpass, 'getpass', side_effect=[
                     '1234', '1234', 'router-api-password'
                 ]):
                app.cli(['setup'])
            with app.db() as cx:
                row = cx.execute('SELECT password_hash FROM admins WHERE username=?', ('admin',)).fetchone()
            self.assertTrue(app.verify_password('1234', row['password_hash']))
            self.assertFalse(app.verify_password('previous-testing-password', row['password_hash']))
            self.assertEqual(app.setting('router_host'), '10.20.30.40')
            self.assertEqual(app.setting('router_user'), 'router-api')
            self.assertEqual(app.setting('router_pass'), 'router-api-password')
            self.assertEqual(app.setting('router_verify_tls'), 'true')


    def test_reset_admin_accepts_short_password(self):
        with tempfile.TemporaryDirectory() as directory:
            app.BASE = Path(directory)
            app.DB_FILE = app.BASE / 'test.sqlite3'
            with mock.patch.dict(os.environ, {'ADMIN_PASSWORD': 'initial-password'}):
                app.init_db()
            with mock.patch.object(app.getpass, 'getpass', return_value='1'):
                app.cli(['reset-admin','--user','admin','--password-prompt'])
            with app.db() as cx:
                row = cx.execute('SELECT password_hash FROM admins WHERE username=?',('admin',)).fetchone()
            self.assertTrue(app.verify_password('1', row['password_hash']))



if __name__ == '__main__':
    unittest.main()
