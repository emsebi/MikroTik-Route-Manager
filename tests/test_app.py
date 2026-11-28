import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]/'app.py'
spec = importlib.util.spec_from_file_location('route_manager',SOURCE)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class RouterFake:
    def __init__(self):
        self.sessions = [{'name':'EMS1','address':'10.8.0.10'},{'name':'EMS2','address':'10.8.0.11'}]
        self.entries = []
        self.next_id = 1
    def __call__(self, method, path, payload=None):
        if method == 'GET' and path == 'ppp/active': return self.sessions
        if method == 'GET' and path == 'ip/hotspot/active': return []
        if method == 'GET' and path == 'ip/firewall/address-list': return [dict(e) for e in self.entries]
        if method == 'PUT' and path == 'ip/firewall/address-list':
            if any(e['address'] == payload['address'] and e['list'] == payload['list'] for e in self.entries):
                raise RuntimeError('already have such entry')
            entry = dict(payload,**{'.id':'*'+str(self.next_id),'dynamic':'false'})
            self.next_id+=1
            self.entries.append(entry)
            return entry
        if method == 'DELETE' and path.startswith('ip/firewall/address-list/'):
            eid = path.rsplit('/',1)[1]
            self.entries = [e for e in self.entries if e['.id']!=eid]
            return None
        raise AssertionError((method,path,payload))


class TestRouteManager(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        app.BASE = Path(self.temp.name)
        app.DB_FILE = app.BASE/'test.sqlite3'
        os.environ['ADMIN_PASSWORD']='not-the-production-admin-secret'
        app.init_db()
        self.fake = RouterFake()
        app.router_request = self.fake
        with app.db() as cx:
            vpn = cx.execute("SELECT id FROM groups WHERE name='VPN'").fetchone()['id']
            ir = cx.execute("SELECT id FROM groups WHERE name='Iran'").fetchone()['id']
            cx.execute("INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,?)",(vpn,'VPN 1','vpn-1',1))
            cx.execute("INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,?)",(vpn,'VPN 2','vpn-2',0))
            cx.execute("INSERT INTO options(group_id,name,list_name,is_default) VALUES(?,?,?,?)",(ir,'Iran 1','iran-1',1))
        self.opts = app.all_options()
    def tearDown(self):
        self.temp.cleanup()
    def test_multi_membership_default_and_user_change(self):
        self.assertEqual(app.reconcile_all(),2)
        self.assertEqual(len(self.fake.entries),6)
        s=app.active_sessions()
        p='ppp:EMS1'
        allowed=[o['id'] for o in self.opts]
        with app.db() as cx:
            cx.execute('INSERT INTO policies VALUES(?,?,?)',(p,1,app.json.dumps(allowed)))
        ids=[o['id'] for o in self.opts if o['list_name'] in ('vpn-2','iran-1')]
        app.set_selection('user:'+p,p,ids,s)
        mine={e['list'] for e in self.fake.entries if e['address']=='10.8.0.10'}
        self.assertEqual(mine,{'vpn-2','iran-1'})
        self.assertEqual(len([e for e in self.fake.entries if e['address']=='10.8.0.11']),3)
    def test_restrict_user_but_admin_can_change(self):
        app.reconcile_all()
        s=app.active_sessions()
        with self.assertRaises(PermissionError):
            app.set_selection('user:ppp:EMS1','ppp:EMS1',[],s)
        app.set_selection('admin','ppp:EMS1',[],s,privileged=True)
        self.assertEqual(len([e for e in self.fake.entries if e['address']=='10.8.0.10']),0)
        # Empty selection remains empty instead of resetting defaults.
        self.assertEqual(app.selection_for('ppp:EMS1'),[])
    def test_stale_ip_removed_on_reconnect(self):
        app.reconcile_all()
        self.fake.sessions[0]['address']='10.8.0.99'
        app.reconcile_all()
        self.assertFalse(any(e['address']=='10.8.0.10' for e in self.fake.entries))
        self.assertEqual(len([e for e in self.fake.entries if e['address']=='10.8.0.99']),3)
    def test_unowned_dynamic_is_not_removed(self):
        app.reconcile_all()
        self.fake.entries.append({'.id':'*z','list':'vpn-2','address':'10.8.0.10','dynamic':'true','comment':'PPP'})
        app.reconcile_all()
        app.set_selection('admin','ppp:EMS1',[],app.active_sessions(),privileged=True)
        self.assertTrue(any(e.get('.id')=='*z' for e in self.fake.entries))
    def test_default_is_automatically_added_without_user_selection(self):
        app.reconcile_all()
        self.assertTrue(all(any(e['list']=='RM-DEFAULT' and e['address']==s['address']
                                for e in self.fake.entries) for s in self.fake.sessions))
        self.assertFalse(app.get_policy('ppp:EMS1')['can_change'])

    def test_option_is_removed_when_default_settings_change(self):
        app.reconcile_all()
        # Change default to an existing choice; previous choices remain until admin changes them.
        s=app.active_sessions()
        vpn2=next(x['id'] for x in self.opts if x['list_name']=='vpn-2')
        app.set_selection('admin','ppp:EMS1',[vpn2],s,privileged=True)
        self.assertFalse(any(e['address']=='10.8.0.10' and e['list']=='RM-DEFAULT'
                             for e in self.fake.entries))

    def test_stale_owned_record_in_removed_list_is_purged(self):
        app.reconcile_all()
        self.fake.entries.append({'.id':'*legacy','list':'NO-LONGER-AN-OPTION',
                                  'address':'10.8.0.10','dynamic':'false',
                                  'comment':'RouteMgr:ppp:EMS1'})
        app.reconcile_session(app.active_sessions()[0], app.selection_for('ppp:EMS1'))
        self.assertFalse(any(e['.id']=='*legacy' for e in self.fake.entries))

    def test_settings_are_saved_and_secrets_generated(self):
        app.save_settings(router_host='172.30.0.1',router_user='route-api',router_pass='secret')
        self.assertEqual(app.get_router_config(),('172.30.0.1',443))
        self.assertEqual(app.setting('router_user'),'route-api')
        k=app.session_secret()
        self.assertEqual(k, app.session_secret())
        self.assertGreaterEqual(len(k),32)

    def test_password_hash(self):
        rec = app.password_hash('super-strong')
        self.assertTrue(app.verify_password('super-strong',rec))
        self.assertFalse(app.verify_password('wrong',rec))


if __name__=='__main__':unittest.main()
