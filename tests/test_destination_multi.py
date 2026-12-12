import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import destination_lists as dst


class FakeRouter:
    def __init__(self):
        self.rows=[]
        self.calls=[]
        self.fail=False
    def __call__(self, method, path, payload=None, timeout=8):
        self.calls.append((method,path,payload))
        if method=='GET' and path=='ip/firewall/address-list':
            return [dict(r) for r in self.rows]
        if method=='PUT':
            if self.fail:
                raise RuntimeError('write failed')
            self.rows.append(dict(payload, **{'.id':str(len(self.calls)),'dynamic':'false'}))
            return
        if method=='DELETE':
            self.rows=[r for r in self.rows if r['.id']!=path.rsplit('/',1)[1]]
            return
        if path=='ppp/active':
            return [{'name':'same','address':'10.10.1.10','.id':'*1'},{'name':'same','address':'10.10.2.10','.id':'*2'}]
        if path=='ip/hotspot/active':
            return []
        raise AssertionError(path)


class DestinationTest(unittest.TestCase):
    def test_feed_and_union(self):
        def fetch(url):
            if 'telegram' in url:
                return b'91.108.4.0/22\n2001:67c:4e8::/48'
            return json.dumps({'status':'ok','data':{'prefixes':[{'prefix':'157.240.0.0/16'}]}}).encode()
        self.assertEqual(dst.prefixes('telegram',fetch),{'91.108.4.0/22'})
        self.assertEqual(dst.prefixes('meta',fetch),{'157.240.0.0/16'})
        wanted=dst.desired_lists({'telegram':'DST-VPN','meta':'DST-VPN'},lambda k:dst.prefixes(k,fetch))
        self.assertEqual(wanted,{'DST-VPN':{'91.108.4.0/22','157.240.0.0/16'}})

    def test_sync_and_manual_preservation(self):
        r=FakeRouter()
        r.rows=[{'.id':'manual','list':'DST','address':'8.8.8.0/24','comment':'manual'},
                {'.id':'dynamic','list':'DST','address':'9.9.9.0/24','dynamic':'true','comment':dst.MARKER},
                {'.id':'stale','list':'DST','address':'1.1.1.0/24','comment':dst.MARKER},
                {'.id':'user','list':'SRC','address':'10.0.0.1','comment':'EMSebi:ppp:user'}]
        config={'meta':'DST'}
        loader=lambda _: {'157.240.0.0/16'}
        self.assertEqual(dst.sync(config,r,loader),{'added':1,'removed':1,'prefixes':1,'lists':{'DST':{'added':1,'removed':1,'prefixes':1}}})
        self.assertTrue({'manual','dynamic','user'}.issubset({x['.id'] for x in r.rows}))
        self.assertEqual(dst.sync(config,r,loader),{'added':0,'removed':0,'prefixes':1,'lists':{'DST':{'added':0,'removed':0,'prefixes':1}}})
        r.fail=True
        with self.assertRaises(RuntimeError):
            dst.sync(config,r,lambda _: {'31.13.64.0/18'})
        self.assertTrue(any(x['address']=='157.240.0.0/16' for x in r.rows))
        calls=len(r.calls)
        with self.assertRaises(ValueError):
            dst.sync(config,r,lambda _:set())
        self.assertEqual(len(r.calls),calls)


class RouterIsolationTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.old=(app.BASE,app.DB_FILE)
        app.BASE=Path(self.tmp.name)
        app.DB_FILE=app.BASE/'route-manager.sqlite3'
        app.init_db()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.restore)
    def restore(self):
        app.BASE,app.DB_FILE=self.old
    def config(self,host):
        return {'router_host':host,'router_port':'443','router_user':'ems','router_pass':'test-secret','router_verify_tls':'true'}
    def test_destination_only_and_custom_asn(self):
        app.save_router_meta('Feed only','',self.config('192.0.2.1'),mode='destination')
        fake=FakeRouter()
        with patch.object(app,'router_request',side_effect=fake):
            self.assertEqual(app.active_sessions(),[])
            self.assertEqual(app.reconcile_all(),0)
            self.assertEqual(fake.calls,[])
            with self.assertRaises(PermissionError):
                app.select_router('10.10.1.10')
            key=app.add_custom_destination('Example company','AS15169, 36040','DST-COMPANY')
            self.assertEqual(app.destination_config(),{})
            self.assertEqual(tuple(app.destination_catalog()[key][1]),(15169,36040))
            app.save_destinations({key:'DST-COMPANY'})
            with patch.object(dst,'prefixes',return_value={'8.8.8.0/24'}):
                self.assertEqual(app.sync_destinations()['added'],1)
            self.assertEqual(fake.rows[0]['list'],'DST-COMPANY')
            self.assertFalse(any('ppp/' in c[1] or 'hotspot/' in c[1] for c in fake.calls))
        other=app.save_router_meta('Full','10.10.1.0/24',self.config('192.0.2.2'),True)
        self.assertEqual(app.select_router('10.10.1.10'),other)
        with app.router_scope(other):
            self.assertNotIn(key,app.destination_catalog())
        for value in ('AS0','4294967296','ASx','https://example.com'):
            with self.assertRaises(ValueError):
                dst.parse_asns(value)
    def test_library_and_custom_service_lifecycle(self):
        with patch.object(app,'router_request',side_effect=AssertionError('Must not contact router')):
            key=app.add_library_destination('cloudflare')
            self.assertEqual(tuple(app.destination_catalog()[key][1]),(13335,))
            self.assertEqual(app.destination_config(),{})
            with self.assertRaises(ValueError):
                app.add_library_destination('cloudflare')
            app.save_destinations({key:'DST-CLOUDFLARE'})
            with self.assertRaises(ValueError):
                app.delete_custom_destination(key)
            with self.assertRaises(ValueError):
                app.update_custom_destination(key,'Cloudflare edited','13335,8075','DST-NEW')
            app.update_custom_destination(key,'Cloudflare edited','13335,8075','DST-NEW',True)
            self.assertEqual(app.destination_config(),{key:'DST-CLOUDFLARE'})
            self.assertEqual(app.setting('destination_state'),'pending')
            app.feed_save('snapshot',{key:'DST-FILE'},True)
            app.save_destinations({},True)
            app.delete_custom_destination(key)
            self.assertNotIn(key,app.destination_catalog())
            self.assertIn('DST-CLOUDFLARE',app.destination_reserved())
            self.assertIn('Cloudflare edited',app.feed_rows()[0]['config'])
            with self.assertRaises(ValueError):
                app.delete_custom_destination('meta')
    def test_archive_is_scoped_and_retains_primary_database(self):
        app.save_router_meta('First','10.10.1.0/24',self.config('192.0.2.1'))
        other=app.save_router_meta('Second','10.10.2.0/24',self.config('192.0.2.2'),True)
        app.save_group('Retained',['SRC-FIRST'])
        self.assertEqual(app.archive_router('main'),other)
        self.assertEqual([r['id'] for r in app.routers()],[other])
        self.assertIn('Retained',[g['name'] for g in app.all_groups()])
        self.assertEqual(app.select_router('10.10.2.10'),other)
        with self.assertRaises(PermissionError):
            app.select_router('10.10.1.10')
        with self.assertRaises(ValueError):
            app.archive_router(other)
        app.init_db()
        self.assertEqual([r['id'] for r in app.routers()],[other])

    def test_pending_and_success_stats_are_preserved(self):
        app.save_destinations({'meta':'DST'})
        self.assertEqual(app.setting('destination_state'),'pending')
        fake=FakeRouter()
        with patch.object(app,'router_request',side_effect=fake), patch.object(dst,'sync',side_effect=lambda config,req:dst_sync(config,req)):
            result=app.sync_destinations()
            self.assertEqual(result['added'],1)
        stamp=app.setting('destination_last')
        self.assertEqual(app.setting('destination_state'),'success')
        app.save_destinations({'meta':'DST','telegram':'DST'})
        self.assertEqual(app.setting('destination_state'),'pending')
        self.assertEqual(app.setting('destination_last'),stamp)
        with self.assertRaises(ValueError):
            app.save_destinations({'telegram':'DST'})
        with patch.object(dst,'sync',side_effect=RuntimeError('test failure')):
            with self.assertRaises(RuntimeError):
                app.sync_destinations()
        self.assertEqual(app.setting('destination_state'),'failed')
        self.assertEqual(app.setting('destination_last'),stamp)

    def test_isolation_and_legacy_preservation(self):
        app.save_group('Existing',['SOURCE-A'])
        app.save_router_meta('First','10.10.1.0/24',self.config('192.0.2.1'))
        other=app.save_router_meta('Second','10.10.2.0/24',self.config('192.0.2.2'),True)
        self.assertEqual(app.select_router('10.10.1.10'),'main')
        self.assertEqual(app.select_router('10.10.2.10'),other)
        with self.assertRaises(PermissionError):
            app.select_router('10.10.3.10')
        with self.assertRaises(ValueError):
            app.save_router_meta('Third','10.10.2.128/25',self.config('192.0.2.3'),True)
        fake_a,fake_b=FakeRouter(),FakeRouter()
        def request(*args,**kwargs):
            return (fake_a if app.ROUTER_ID.get()=='main' else fake_b)(*args,**kwargs)
        with patch.object(app,'router_request',side_effect=request):
            self.assertEqual([s['ip'] for s in app.active_sessions()],['10.10.1.10'])
            app.save_destinations({'meta':'DST-VPN'})
            with app.router_scope(other):
                self.assertEqual([s['ip'] for s in app.active_sessions()],['10.10.2.10'])
                self.assertNotIn('Existing',[g['name'] for g in app.all_groups()])
                self.assertEqual(app.destination_config(),{})
                app.save_group('Existing',['SOURCE-A'])
                app.save_destinations({'telegram':'DST-VPN'})
                with patch.object(dst,'sync',side_effect=lambda config,req:dst_sync(config,req)):
                    app.sync_destinations()
                self.assertEqual(len(fake_a.calls),2)
                with self.assertRaises(ValueError):
                    app.save_group('Bad',['DST-VPN'])
            self.assertEqual(app.destination_config(),{'meta':'DST-VPN'})
            self.assertEqual(app.get_router_config(),('192.0.2.1',443))
            self.assertTrue(any(x['list']=='DST-VPN' for x in fake_b.rows))

dst_sync_original=dst.sync
def dst_sync(config,request):
    return dst_sync_original(config,request,lambda _: {'91.108.4.0/22'})
