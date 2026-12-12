import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import feed_exports as feeds


class ExportTest(unittest.TestCase):
    def test_render_and_validation(self):
        data=feeds.render('DST-VPN',{'DST-VPN':{'157.240.0.0/16','8.8.8.8/32'}}).decode()
        self.assertIn('address="8.8.8.8"',data)
        self.assertIn('comment="EMS-FEED:DST-VPN"',data)
        self.assertLess(data.rfind('address-list add'),data.index('address-list remove'))
        self.assertIn('dynamic=no and disabled=no',data)
        for bad in ('../bad','x"','a/b'):
            with self.assertRaises(ValueError):
                feeds.render(bad,{'DST':{'8.8.8.0/24'}})
        with self.assertRaises(ValueError):
            feeds.render('safe',{'DST':{'0.0.0.0/0'}})
        with self.assertRaises(ValueError):
            feeds.render('safe',{'bad"':{'8.8.8.0/24'}})

    def test_independent_export_and_last_valid(self):
        with tempfile.TemporaryDirectory() as temp:
            old=(app.BASE,app.DB_FILE)
            app.BASE=Path(temp)
            app.DB_FILE=app.BASE/'route-manager.sqlite3'
            try:
                app.init_db()
                app.feed_save('DST-VPN',{'meta':'DST-VPN'},True)
                with patch.object(app,'router_request',side_effect=AssertionError('REST must not be called')):
                    with patch.object(app.dst,'prefixes',return_value={'157.240.0.0/16'}):
                        app.generate_feed('DST-VPN')
                    path=app.BASE/'exports'/'DST-VPN.rsc'
                    data=path.read_bytes()
                    self.assertIn(b'157.240.0.0/16',data)
                    with patch.object(app.dst,'prefixes',side_effect=RuntimeError('feed down')):
                        with self.assertRaises(RuntimeError):
                            app.generate_feed('DST-VPN')
                    self.assertEqual(path.read_bytes(),data)
                    self.assertIn('Failed',app.feed_rows()[0]['status'])
            finally:
                app.BASE,app.DB_FILE=old
