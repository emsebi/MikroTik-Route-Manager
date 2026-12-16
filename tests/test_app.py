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
        with app.db() as cx:
            cx.execute('INSERT INTO policies VALUES(?,?,?)',('ppp:EMS1',0,'[]'))
        with self.assertRaises(PermissionError):
            app.set_selection('user:ppp:EMS1','ppp:EMS1',[],s)
        app.set_selection('admin','ppp:EMS1',[],s,privileged=True)
        self.assertEqual(len([e for e in self.fake.entries if e['address']=='10.8.0.10']),0)
        # Empty selection remains empty instead of resetting defaults.
        self.assertEqual(app.session_selection(s[0]),[])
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
        self.assertTrue(all(any(e['list']=='EMS-DEFAULT' and e['address']==s['address']
                                for e in self.fake.entries) for s in self.fake.sessions))
        self.assertFalse(app.get_policy('ppp:EMS1')['can_change'])

    def test_option_is_removed_when_default_settings_change(self):
        app.reconcile_all()
        # Change default to an existing choice; previous choices remain until admin changes them.
        s=app.active_sessions()
        vpn2=next(x['id'] for x in self.opts if x['list_name']=='vpn-2')
        app.set_selection('admin','ppp:EMS1',[vpn2],s,privileged=True)
        self.assertFalse(any(e['address']=='10.8.0.10' and e['list']=='EMS-DEFAULT'
                             for e in self.fake.entries))

    def test_stale_owned_record_in_removed_list_is_purged(self):
        app.reconcile_all()
        self.fake.entries.append({'.id':'*legacy','list':'NO-LONGER-AN-OPTION',
                                  'address':'10.8.0.10','dynamic':'false',
                                  'comment':'RouteMgr:ppp:EMS1'})
        app.reconcile_session(app.active_sessions()[0], app.selection_for('ppp:EMS1'))
        self.assertFalse(any(e['.id']=='*legacy' for e in self.fake.entries))

    def test_existing_legacy_routeros_comments_do_not_duplicate_or_disappear(self):
        # Existing RouteMgr membership remains valid after an EMSebi-branded upgrade.
        principal = 'ppp:EMS1'
        opt = next(o for o in app.all_options() if o['list_name'] == 'EMS-DEFAULT')
        self.fake.entries.append({
            '.id':'*old','list':'EMS-DEFAULT','address':'10.8.0.10',
            'dynamic':'false','comment':'RouteMgr:'+principal})
        result=app.reconcile_session(app.active_sessions()[0], [opt['id']])
        self.assertEqual(result['added'], [])
        self.assertFalse(result['unmanaged_overlap'])
        self.assertTrue(any(e.get('.id')=='*old' for e in self.fake.entries))
        # A legitimate change does remove this old owned record.
        app.reconcile_session(app.active_sessions()[0], [])
        self.assertFalse(any(e.get('.id')=='*old' for e in self.fake.entries))

    def test_existing_database_preserves_original_default_list_name(self):
        with app.db() as cx:
            cx.execute("UPDATE options SET list_name='RM-DEFAULT' WHERE list_name='EMS-DEFAULT'")
        app.init_db()
        self.assertTrue(any(o['list_name']=='RM-DEFAULT' and o['is_default']
                            for o in app.all_options()))
        self.assertFalse(any(o['list_name']=='EMS-DEFAULT' for o in app.all_options()))

    def test_settings_are_saved_and_secrets_generated(self):
        app.save_settings(router_host='172.30.0.1',router_user='route-api',router_pass='secret')
        self.assertEqual(app.get_router_config(),('172.30.0.1',443))
        self.assertEqual(app.setting('router_user'),'route-api')
        k=app.session_secret()
        self.assertEqual(k, app.session_secret())
        self.assertGreaterEqual(len(k),32)

    def test_all_new_sessions_follow_admin_default_not_legacy_choice(self):
        first = app.save_group('First default',['TEST_FIRST'])
        second = app.save_group('Second default',['TEST_SECOND'])
        app.set_default_group(first)
        first_ids = [o['id'] for o in app.all_options() if o['list_name']=='TEST_FIRST']
        self.assertEqual(app.selection_for('ppp:UNKNOWN'),first_ids)
        app.save_user_groups('ppp:KNOWN',[first,second])
        with app.db() as cx:
            cx.execute('INSERT INTO selections VALUES(?,?)',('ppp:KNOWN',app.json.dumps(first_ids)))
        app.set_default_group(second)
        second_ids = [o['id'] for o in app.all_options() if o['list_name']=='TEST_SECOND']
        self.assertEqual(app.selection_for('ppp:UNKNOWN'),second_ids)
        self.assertEqual(app.selection_for('ppp:KNOWN'),second_ids)
        app.delete_user_groups('ppp:KNOWN')
        self.assertEqual(app.selection_for('ppp:KNOWN'),second_ids)

    def test_panel_source_prefill(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {'PANEL_BIND':'192.0.2.20','PANEL_API_SOURCE':''}):
            self.assertEqual(app.default_panel_source(),'192.0.2.20/32')
        with patch.dict(os.environ, {'PANEL_BIND':'127.0.0.1','PANEL_API_SOURCE':''}):
            self.assertEqual(app.default_panel_source(),'')
        with patch.dict(os.environ, {'PANEL_BIND':'192.0.2.20','PANEL_API_SOURCE':'198.51.100.5/32'}):
            self.assertEqual(app.default_panel_source(),'198.51.100.5/32')

    def test_personal_default_and_online_admin_override(self):
        a=app.save_group('Personal',['PERSONAL_A'])
        b=app.save_group('Override',['PERSONAL_B'])
        principal='ppp:EMS1'
        app.save_user_groups(principal,[a],a)
        def lists():
            return {o['list_name'] for o in app.all_options() if o['id'] in app.selection_for(principal)}
        self.assertEqual(lists(),{'PERSONAL_A'})
        target=[o['id'] for o in app.all_options() if o['list_name']=='PERSONAL_B']
        app.set_selection('admin',principal,target,app.active_sessions(),privileged=True,register=True)
        self.assertEqual(lists(),{'PERSONAL_A'})
        self.assertEqual({e['list'] for e in self.fake.entries if e['address']=='10.8.0.10'},{'PERSONAL_B'})
        self.assertFalse(set(target).issubset(set(app.get_policy(principal)['allowed'])))
        self.fake.sessions[0]['address']='10.8.0.99'
        app.reconcile_all()
        self.assertEqual({e['list'] for e in self.fake.entries if e['address']=='10.8.0.99'},{'PERSONAL_A'})
        app.save_user_groups(principal,[a],a)
        self.assertEqual(lists(),{'PERSONAL_A'})
        app.save_user_groups(principal,[a],0)
        self.assertNotEqual(lists(),{'PERSONAL_B'})
        app.set_selection('admin','ppp:EMS2',target,app.active_sessions(),privileged=True,register=True)
        self.assertEqual(app.session_selection(next(s for s in app.active_sessions() if s['principal']=='ppp:EMS2')),target)
        self.assertFalse(app.get_policy('ppp:EMS2')['can_change'])

    def test_user_route_isolated_between_sessions_and_reconnect(self):
        from unittest.mock import patch
        a=app.save_group('Default test',['TEST_DEFAULT'])
        b=app.save_group('Changed test',['TEST_CHANGED'])
        principal='ppp:EMS1'
        app.save_user_groups(principal,[a,b],a)
        one={'principal':principal,'ip':'10.8.0.10','session_id':'*11'}
        two={'principal':principal,'ip':'10.8.0.20','session_id':'*12'}
        default=app.selection_for(principal)
        target=[o['id'] for o in app.all_options() if o['group_id']==b]
        with patch.object(app,'reconcile_session',return_value={} ) as sync:
            app.select_profile('user:'+principal,principal,b,'',[one,two],one['ip'])
            sync.assert_called_once_with(one,target)
        self.assertEqual(app.session_selection(one),target)
        self.assertEqual(app.session_selection(two),default)
        self.assertEqual(app.selection_for(principal),default)
        self.assertEqual(app.session_selection(dict(one,session_id='*13')),default)
        self.assertEqual(app.session_selection(dict(one,ip='10.8.0.30')),default)

    def test_profile_backup_roundtrip_and_invalid_restore_is_atomic(self):
        gid=app.save_group('Backup profile',['BACKUP_TEST'])
        app.save_user_groups('ppp:EMS1',[gid],gid)
        app.save_settings(router_pass='private-router-secret')
        snap=app.export_profile_backup()
        raw=app.json.dumps(snap)
        self.assertNotIn('private-router-secret',raw)
        self.assertNotIn('password_hash',raw)
        app.save_group('Temporary profile',['TEMP_TEST'])
        app.restore_profile_backup(raw)
        self.assertEqual(app.export_profile_backup(),snap)
        self.assertEqual(app.setting('router_pass'),'private-router-secret')
        broken=app.json.loads(raw)
        broken['options'][0]['group_id']=999999
        with self.assertRaises(ValueError):
            app.restore_profile_backup(app.json.dumps(broken))
        self.assertEqual(app.export_profile_backup(),snap)

    def test_password_hash(self):
        rec = app.password_hash('super-strong')
        self.assertTrue(app.verify_password('super-strong',rec))
        self.assertFalse(app.verify_password('wrong',rec))


    def test_group_create_edit_default_and_delete(self):
        gid = app.save_group('Fast VPN',['VPN_FAST','VPN_BACKUP'])
        group = next(x for x in app.all_groups() if x['id']==gid)
        self.assertEqual({o['list_name'] for o in group['options']},{'VPN_FAST','VPN_BACKUP'})
        app.set_default_group(gid)
        self.assertTrue(next(x for x in app.all_groups() if x['id']==gid)['is_default'])
        new_sess = 'ppp:NEW'
        self.assertEqual({o['list_name'] for o in app.all_options()
                          if o['id'] in app.selection_for(new_sess)}, {'VPN_FAST','VPN_BACKUP'})
        # Existing selections of a fully selected group pick up added list entries.
        app.save_group('Faster VPN',['VPN_FAST','VPN_NEW'],gid)
        self.assertEqual({o['list_name'] for o in app.all_options()
                          if o['id'] in app.selection_for(new_sess)}, {'VPN_FAST','VPN_NEW'})
        self.assertEqual(next(x for x in app.all_groups() if x['id']==gid)['name'],'Faster VPN')
        # Deleting a selected default group cleans users' saved options and picks a fallback.
        app.delete_group(gid)
        self.assertFalse(any(x['id']==gid for x in app.all_groups()))
        self.assertEqual(set(app.selection_for(new_sess)), {o['id'] for o in app.all_options() if o['is_default']})
        self.assertTrue(any(x['is_default'] for x in app.all_groups()))
        self.assertTrue(any(x['list_name']=='EMS-DEFAULT' for x in app.all_options()))

    def test_profile_retires_only_owned_router_address_list(self):
        gid=app.save_group('Temporary VPN',['TEMP_ROUTE'])
        opt=next(o for o in app.all_options() if o['list_name']=='TEMP_ROUTE')
        app.set_selection('admin','ppp:EMS1',[opt['id']],app.active_sessions(),privileged=True)
        self.assertTrue(any(e['list']=='TEMP_ROUTE' and
                            e.get('comment')=='EMSebi:ppp:EMS1' for e in self.fake.entries))
        # A manually owned entry in the same list must not be removed.
        self.fake.entries.append({'.id':'*manual','list':'TEMP_ROUTE','address':'10.8.0.12',
                                  'dynamic':'false','comment':'manually added'})
        app.save_group('Temporary VPN',['OTHER_ROUTE'],gid)
        self.assertFalse(any(e['list']=='TEMP_ROUTE' and
                             e.get('comment','').startswith('EMSebi:') for e in self.fake.entries))
        self.assertTrue(any(e.get('.id')=='*manual' for e in self.fake.entries))

    def test_group_rename_without_router_connection(self):
        gid=app.save_group('Route A',['A1'])
        old_router=app.router_request
        def fail(*args):
            raise RuntimeError('Router offline')
        app.router_request=fail
        try:
            app.save_group('Route B',['A1'],gid)
            self.assertEqual(next(x for x in app.all_groups() if x['id']==gid)['name'],'Route B')
            with self.assertRaises(RuntimeError):
                app.save_group('Route B',['A2'],gid)
        finally:
            app.router_request=old_router
        self.assertEqual([o['list_name'] for o in next(
            x for x in app.all_groups() if x['id']==gid)['options']],['A1'])


    def test_same_vpn_username_two_ips_keep_independent_profiles(self):
        self.fake.sessions.append({'name':'EMS1','address':'10.8.0.13'})
        app.reconcile_all()
        germany=app.save_group('Germany',['GER1','GER2'],icon='🇩🇪')
        england=app.save_group('England',['UK1'])
        app.save_user_groups('ppp:EMS1',[germany,england])
        app.select_profile('user:ppp:EMS1','ppp:EMS1',germany,'',app.active_sessions(),'10.8.0.10')
        app.reconcile_all()
        def lists(ip):
            return {e['list'] for e in self.fake.entries if e['address']==ip}
        self.assertEqual(lists('10.8.0.10'),{'GER1','GER2'})
        self.assertEqual(lists('10.8.0.13'),{'EMS-DEFAULT','vpn-1','iran-1'})
        app.select_profile('user:ppp:EMS1','ppp:EMS1',england,'',app.active_sessions(),'10.8.0.13')
        app.reconcile_all()
        self.assertEqual(lists('10.8.0.10'),{'GER1','GER2'})
        self.assertEqual(lists('10.8.0.13'),{'UK1'})
        app.save_group('England',['UK1','UK2'],england)
        app.reconcile_all()
        self.assertEqual(lists('10.8.0.13'),{'UK1','UK2'})
        self.assertEqual(lists('10.8.0.10'),{'GER1','GER2'})
        self.fake.sessions.pop()
        app.reconcile_all()
        self.assertEqual(lists('10.8.0.13'),set())
        self.fake.sessions.append({'name':'EMS1','address':'10.8.0.14'})
        app.reconcile_all()
        self.assertEqual(lists('10.8.0.14'),{'UK1','UK2'})
        self.assertEqual(lists('10.8.0.10'),{'GER1','GER2'})

    def test_permissions_are_username_based_and_group_edit_updates_access(self):
        germany=app.save_group('Germany',['DE1','DE2'])
        iran=app.save_group('Iran Route',['IR1'])
        principal=app.user_principal('EMS1')
        self.assertEqual(principal,'ppp:EMS1')
        self.assertEqual(app.user_principal('Guest','hotspot'),'hotspot:Guest')
        app.save_user_groups(principal,[germany,iran])
        self.assertEqual(
            {o['list_name'] for o in app.all_options()
             if o['id'] in app.get_policy(principal)['allowed']},
            {'DE1','DE2','IR1'})
        app.save_group('Germany',['DE1','DE2','DE3'],germany)
        self.assertEqual(
            {o['list_name'] for o in app.all_options()
             if o['id'] in app.get_policy(principal)['allowed']},
            {'DE1','DE2','DE3','IR1'})
        app.save_user_groups(principal,[iran])
        self.assertEqual(
            {o['list_name'] for o in app.all_options()
             if o['id'] in app.get_policy(principal)['allowed']},
            {'IR1'})
        app.save_user_groups(principal,[])
        self.assertFalse(app.get_policy(principal)['can_change'])
        app.delete_user_groups(principal)
        self.assertFalse(app.get_policy(principal)['can_change'])
        with self.assertRaises(ValueError):
            app.save_user_groups(principal,[99999])
        with self.assertRaises(ValueError):
            app.user_principal('bad name')

    def test_removing_old_group_passwords_does_not_touch_admin_password(self):
        gid=app.save_group('Old Protected',['OLD-SECURE'],require_password=True,
                           new_password='old-pass')
        with app.db() as cx:
            self.assertTrue(cx.execute('SELECT password_hash FROM groups WHERE id=?',(gid,)).fetchone()['password_hash'])
        app.init_db()
        with app.db() as cx:
            self.assertEqual(cx.execute('SELECT password_hash FROM groups WHERE id=?',(gid,)).fetchone()['password_hash'],'')
            self.assertTrue(cx.execute('SELECT password_hash FROM admins WHERE username=?',
                                       ('admin',)).fetchone()['password_hash'])


if __name__=='__main__':unittest.main()
