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

    def test_missing_file_queues_even_without_daily_updates_and_recovers(self):
        import time
        u.migrate(self.a)
        lid=u.save(self.a,'','File','DST','',[['Google',[15169]]],'download',False)
        row=u.get(self.a,lid)
        self.assertEqual(row['status'],'Queued')
        self.assertTrue(u.due_for_update(self.a,row,time.time()))
        html=u.render(self.a,'','https://example.org')
        self.assertIn('File not ready',html)
        self.assertNotIn('Copy Scheduler',html)
        with patch.object(u,'fetch_asn',return_value=({'8.8.8.0/24'},'fixture')):
            u.update(self.a,lid)
        self.assertTrue(app.feed_path('download').is_file())
        self.assertFalse(u.due_for_update(self.a,u.get(self.a,lid),time.time()+600))
        self.assertIn('Copy Scheduler',u.render(self.a,'','https://example.org'))
        app.feed_path('download').unlink()
        row=u.get(self.a,lid)
        self.assertFalse(u.due_for_update(self.a,row,row['attempted']+299))
        self.assertTrue(u.due_for_update(self.a,row,row['attempted']+300))
        u.change(self.a,lid,'pause')
        self.assertFalse(u.due_for_update(self.a,u.get(self.a,lid),time.time()+600))
        u.change(self.a,lid,'resume')
        self.assertEqual(u.get(self.a,lid)['status'],'Queued')

    def test_file_published_before_router_sync_and_survives_router_failure(self):
        u.migrate(self.a)
        lid=u.save(self.a,'','Both','DST','main',[['Google',[15169]]],'both',False)
        def fail_router(*args,**kwargs):
            self.assertTrue(app.feed_path('both').is_file())
            self.assertIn(b'8.8.8.0/24',app.feed_path('both').read_bytes())
            self.assertEqual(json.loads(u.get(self.a,lid)['result'])['file'],'Published')
            raise RuntimeError('Router unavailable')
        with patch.object(app,'router_request',side_effect=fail_router) as request, patch.object(u,'fetch_asn',return_value=({'8.8.8.0/24'},'fixture')):
            result=u.update(self.a,lid)
        self.assertTrue(request.called)
        self.assertEqual(result['file'],'Published')
        self.assertIn('Router unavailable',u.get(self.a,lid)['status'])
        self.assertTrue(u.publication(self.a,'both'))
        self.assertTrue(app.feed_path('both').is_file())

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

    def test_exact_asn_comments_and_ownership_migration(self):
        u.migrate(self.a)
        lid=u.save(self.a,'','Messengers','DST','main',
                   [['Google',[15169]],['Meta',[32934]]],'messengers',False)
        class CommentRouter(FakeRouter):
            def __call__(self,method,path,payload=None,timeout=8):
                if method=='PATCH':
                    self.calls.append((method,path,payload))
                    row=next(r for r in self.rows if r['.id']==path.rsplit('/',1)[1])
                    row.update(payload)
                    return row
                return super().__call__(method,path,payload,timeout)
        router=CommentRouter()
        router.rows=[
            {'.id':'old','list':'DST','address':'8.8.8.0/24','comment':app.dst.MARKER},
            {'.id':'manual','list':'DST','address':'157.240.0.0/16','comment':'My own note'},
            {'.id':'stale','list':'DST','address':'1.1.1.0/24','comment':app.dst.MARKER+' | AS15169 Google'},
            {'.id':'other','list':'DST','address':'9.9.9.0/24','comment':'EMS-FEED:other | AS15169 Google'}]
        def fetch(asn):
            if asn==15169:
                return {'8.8.8.0/24','8.8.4.0/24'},'fixture'
            return {'8.8.8.0/24','157.240.0.0/16'},'fixture'
        with patch.object(app,'router_request',side_effect=router), patch.object(u,'fetch_asn',side_effect=fetch):
            u.update(self.a,lid)
            self.assertEqual(u.get(self.a,lid)['status'],'Success')
            before=len([x for x in router.calls if x[0] in ('PUT','PATCH','DELETE')])
            u.update(self.a,lid)
            self.assertEqual(before,len([x for x in router.calls if x[0] in ('PUT','PATCH','DELETE')]))
        by_ip={x['address']:x for x in router.rows}
        self.assertEqual(by_ip['8.8.8.0/24']['.id'],'old')
        self.assertEqual(by_ip['8.8.8.0/24']['comment'],'EMS-DST:v1 | AS15169 Google; AS32934 Meta')
        self.assertEqual(by_ip['8.8.4.0/24']['comment'],'EMS-DST:v1 | AS15169 Google')
        self.assertEqual(by_ip['157.240.0.0/16']['comment'],'My own note')
        self.assertNotIn('1.1.1.0/24',by_ip)
        self.assertIn('9.9.9.0/24',by_ip)
        self.assertIn('EMS-FEED:messengers | AS15169 Google; AS32934 Meta',app.feed_path('messengers').read_text())
        self.assertIn('EMS-FEED:messengers | AS32934 Meta',app.feed_path('messengers').read_text())

    def test_verified_counts_and_previous_results_survive_failed_update(self):
        u.migrate(self.a)
        lid=u.save(self.a,'','Report','DST','main',[['Google',[15169]]],'report',False)
        class ReportRouter(FakeRouter):
            def __call__(self,method,path,payload=None,timeout=8):
                if method=='PATCH':
                    self.calls.append((method,path,payload))
                    row=next(r for r in self.rows if r['.id']==path.rsplit('/',1)[1])
                    row.update(payload)
                    return row
                return super().__call__(method,path,payload,timeout)
        router=ReportRouter()
        router.rows=[
            {'.id':'old','list':'DST','address':'8.8.8.0/24','comment':app.dst.MARKER},
            {'.id':'stale','list':'DST','address':'1.1.1.0/24','comment':app.dst.MARKER},
            {'.id':'manual','list':'DST','address':'157.240.0.0/16','comment':'Manual'},
            {'.id':'other','list':'OTHER','address':'9.9.9.0/24','comment':'Manual'}]
        with patch.object(app,'router_request',side_effect=router), patch.object(u,'fetch_asn',return_value=({'8.8.8.0/24','8.8.4.0/24'},'fixture')):
            result=u.update(self.a,lid)
        self.assertEqual(result['prefixes'],2)
        self.assertEqual({k:result['router'][k] for k in ('added','removed','updated','unchanged','verified_prefixes','router_records','managed_records')},
                         {'added':1,'removed':1,'updated':1,'unchanged':1,'verified_prefixes':2,'router_records':3,'managed_records':2})
        report=result['last_verified']
        self.assertEqual(report['file']['count'],2)
        self.assertEqual(report['generated']['count'],2)
        self.assertEqual(report['generated']['services'],[{'label':'Google','asns':[15169],'count':2,'complete':True}])
        html=u.render(self.a,'','https://example.org')
        self.assertIn('AS15169 · 2 · OK',html)
        self.assertIn('Service prefixes / Prefix سرویس',html)
        self.assertIn('Manual ASN / ثبت دستی ASN',html)
        self.assertIn('ASN Library / لیست‌های آماده',html)
        self.assertIn('Total prefixes across lists',html)
        self.assertIn('Sync details / جزئیات بروزرسانی',html)
        for label in ('Router total records','Verified desired','Updated comments','Published prefixes','List overview'):
            self.assertIn(label,html)
        with patch.object(app,'router_request',side_effect=RuntimeError('Router unavailable')):
            failed=u.update(self.a,lid)
        self.assertNotIn('router',failed)
        self.assertEqual(failed['last_verified']['router'],report['router'])
        self.assertEqual(failed['last_verified']['file']['count'],2)
        self.assertIn('Previous verified counts',u.render(self.a,'','https://example.org'))
        u.save(self.a,lid,'Report','DST-NEW','main',[['Google',[15169]]],'report',False)
        self.assertEqual(json.loads(u.get(self.a,lid)['result']),{})

    def test_comments_are_bounded_and_rsc_encoded(self):
        import feed_exports as f
        label='فارسی ' + chr(34) + chr(36) + chr(92) + ' newline\n' + 'x'*500
        note=app.dst.annotated_comment('EMS-FEED:test',[(15169,label)])
        self.assertLessEqual(len(note.encode('utf-8')),240)
        self.assertNotIn('\n',note)
        quoted=f.ros_string(note)
        self.assertTrue(quoted.isascii())
        self.assertIn(r'\22',quoted)
        self.assertIn(r'\24',quoted)
        self.assertIn(r'\5C',quoted)
        self.assertIn(r'\D9',quoted)
        rendered=f.render('test',{'DST':{'8.8.8.8/32'}},{('DST','8.8.8.8/32'):{(15169,label)}}).decode('ascii')
        self.assertIn('DST|8.8.8.8',rendered)
        self.assertIn('ownerPrefix',rendered)
        self.assertIn('comment=$newNote',rendered)
        self.assertTrue(app.dst.owner_comment('EMS-DST:v1 | AS15169 Google',app.dst.MARKER))
        self.assertFalse(app.dst.owner_comment('EMS-DST:v10 | AS15169 Google',app.dst.MARKER))

    def test_parallel_fetch_and_phase_timing(self):
        import threading
        import time
        barrier=threading.Barrier(3)
        def fetch(asn):
            barrier.wait(timeout=5)
            return {'8.8.8.0/24'},'fixture'
        u.migrate(self.a)
        lid=u.save(self.a,'','Timing','DST','',[['A',[15169,32934,36040]]],'timing',False)
        with patch.object(u,'fetch_asn',side_effect=fetch) as loader:
            result=u.update(self.a,lid)
            self.assertEqual(loader.call_count,3)
        self.assertEqual(u.get(self.a,lid)['status'],'Success')
        self.assertEqual(result['prefixes'],1)
        self.assertGreaterEqual(result['fetch_seconds'],0)
        self.assertGreaterEqual(result['elapsed_seconds'],0)
        self.assertIn('file_seconds',result)

    def test_parallel_mutations_preserve_scope_and_failure_barrier(self):
        import threading
        from contextvars import ContextVar
        scope=ContextVar('fixture_router',default='wrong')
        token=scope.set('correct')
        self.addCleanup(scope.reset,token)
        barrier=threading.Barrier(3)
        observed=[]
        def request(method,path,payload=None):
            observed.append(scope.get())
            barrier.wait(timeout=5)
        jobs=[('PUT','ip/firewall/address-list',{'address':str(i)}) for i in range(3)]
        app.dst.run_writes(request,jobs,workers=3)
        self.assertEqual(observed,['correct']*3)
        fake=FakeRouter()
        fake.rows=[{'.id':'old','list':'DST','address':'1.1.1.0/24','comment':app.dst.MARKER}]
        fake.fail=True
        with self.assertRaises(RuntimeError):
            app.dst.sync({'meta':'DST'},fake,lambda _: {'8.8.8.0/24','9.9.9.0/24','157.240.0.0/16'},workers=3)
        self.assertTrue(any(r['.id']=='old' for r in fake.rows))
        self.assertFalse(any(c[0]=='DELETE' for c in fake.calls))
        self.assertEqual(len([c for c in fake.calls if c[0]=='PUT']),3)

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
