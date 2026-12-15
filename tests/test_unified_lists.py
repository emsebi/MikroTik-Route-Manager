import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import unified_lists as u
from test_destination_multi import FakeRouter

class UnifiedTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.original=(app.BASE,app.DB_FILE)
        app.BASE=Path(self.temp.name)
        app.DB_FILE=app.BASE/'db.sqlite3'
        app.init_db()
        self.a=app.UNIFIED_APP
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.restore)

    def restore(self):
        app.BASE,app.DB_FILE=self.original

    def test_migration_preserves_router_and_legacy_file_definitions(self):
        app.save_destinations({'meta':'DST-MSG','telegram':'DST-MSG','google':'DST-G'})
        app.save_settings(destination_auto='1')
        app.feed_save('one',{'meta':'DST-MSG'},True)
        app.feed_save('bundle',{'meta':'DST-A','google':'DST-B'},True)
        with patch.object(app.dst,'prefixes',return_value={'8.8.8.0/24'}):
            app.generate_feed('one')
        old=app.feed_path('one').read_bytes()
        with patch.object(app,'router_request',side_effect=AssertionError('migration must not contact router')):
            u.migrate(self.a)
            u.migrate(self.a)
        rows=u.rows(self.a)
        self.assertEqual(len(rows),3)
        msg=next(r for r in rows if r['address']=='DST-MSG' and r['router']=='main')
        self.assertIn(62041,{n for _,nums in json.loads(msg['sources']) for n in nums})
        self.assertEqual(app.feed_path('one').read_bytes(),old)
        self.assertTrue(u.publication(self.a,'one'))
        self.assertIsNone(u.publication(self.a,'bundle'))
        self.assertEqual(app.destination_config()['meta'],'DST-MSG')
        u.change(self.a,next(r['id'] for r in rows if r['filename']=='one'),'pause')
        self.assertFalse(u.publication(self.a,'one'))
        self.assertFalse(app.feed_path('one').exists())

    def test_union_direct_and_file_uses_cache_and_preserves_partial(self):
        u.migrate(self.a)
        app.save_settings(router_user='test',router_pass='fixture')
        lid=u.save(self.a,'','Combined','DST','main',[['A',[15169]],['B',[32934]]],'combined',True)
        other=u.save(self.a,'','File only','DST-OTHER','',[['A',[15169]]],'other',False)
        fake=FakeRouter()
        fake.rows=[{'.id':'manual','list':'DST','address':'1.1.1.0/24','comment':'manual'}]
        def fetch(asn):
            return ({'8.8.8.0/24'} if asn==15169 else {'157.240.0.0/16'},'fixture')
        with patch.object(app,'router_request',side_effect=fake), patch.object(u,'fetch_asn',side_effect=fetch) as loader:
            u.update(self.a,lid)
            u.update(self.a,other)
            self.assertEqual(loader.call_count,2)
        old_file=app.feed_path('combined').read_bytes()
        self.assertIn(b'157.240.0.0/16',old_file)
        self.assertIn(b'8.8.8.0/24',old_file)
        with app.admin_db() as cx:
            cx.execute('UPDATE unified_asn_cache SET fetched=0')
        def partial(asn):
            if asn==32934: raise RuntimeError('AS32934 upstream unavailable')
            return {'9.9.9.0/24'},'fixture'
        with patch.object(app,'router_request',side_effect=fake), patch.object(u,'fetch_asn',side_effect=partial):
            u.update(self.a,lid)
        self.assertIn('Partial',u.get(self.a,lid)['status'])
        self.assertEqual(app.feed_path('combined').read_bytes(),old_file)
        self.assertTrue({'1.1.1.0/24','157.240.0.0/16','8.8.8.0/24','9.9.9.0/24'}.issubset({r['address'] for r in fake.rows}))
        self.assertFalse(any(c[0]=='DELETE' for c in fake.calls))
        with self.assertRaises(ValueError):
            u.save(self.a,'','Conflict','DST','main',[['A',[15169]]],'another',True)
        with self.assertRaises(ValueError):
            app.save_group('Conflict',['DST'])
        u.change(self.a,lid,'delete')
        self.assertFalse(app.feed_path('combined').exists())
        self.assertTrue(fake.rows)

    def test_unavailable_first_asn_does_not_remove_existing_prefixes(self):
        u.migrate(self.a)
        lid=u.save(self.a,'','Test','DST','main',[['A',[15169]],['B',[32934]]],'test',True)
        fake=FakeRouter()
        fake.rows=[{'.id':'previous','list':'DST','address':'157.240.0.0/16','comment':app.dst.MARKER}]
        def load(asn):
            if asn==32934: raise RuntimeError('AS32934 unavailable')
            return {'8.8.8.0/24'},'fixture'
        with patch.object(app,'router_request',side_effect=fake), patch.object(u,'fetch_asn',side_effect=load):
            u.update(self.a,lid)
        self.assertFalse(app.feed_path('test').exists())
        self.assertTrue(any(r['.id']=='previous' for r in fake.rows))
        self.assertTrue(any(r['address']=='8.8.8.0/24' for r in fake.rows))
        self.assertIn('No verified snapshot',u.get(self.a,lid)['status'])

    def test_retry_ripe_and_safe_scripts(self):
        payload=json.dumps({'status':'ok','data':{'prefixes':[{'prefix':'8.8.8.0/24'}]}}).encode()
        with patch.object(app.dst,'fetch_bytes',side_effect=[OSError('first'),OSError('second'),payload]) as fetch:
            prefixes,provider=u.fetch_asn(15169)
            self.assertEqual(prefixes,{'8.8.8.0/24'})
            self.assertEqual(provider,'data.stat.ripe.net')
            self.assertEqual(fetch.call_count,3)
        body,scheduler=u.download_script('http://192.0.2.10:8088','example')
        self.assertIn('http://192.0.2.10:8088/exports/example.rsc',body)
        self.assertLess(body.index('status'),body.index('/import'))
        self.assertNotIn('check-certificate',body)
        self.assertIn('interval=1d',scheduler)
        self.assertIn(u.ros_quote(body),scheduler)
        self.assertIn('check-certificate=yes',u.download_script('https://example.org','example')[0])
        with self.assertRaises(ValueError):
            u.download_script('http://example.org/path','example')
