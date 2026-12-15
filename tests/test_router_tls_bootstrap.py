import hashlib
import http.client
import ssl
import unittest
from unittest.mock import patch, Mock

import app


class RouterTLSBootstrapTests(unittest.TestCase):
    def test_pin_normalization_and_invalid_input(self):
        self.assertEqual(app.normalize_router_pin(':'.join(['AB'] * 32)), 'ab' * 32)
        for invalid in ('', 'not-a-pin', 'a' * 63, 'g' * 64):
            with self.assertRaises(ValueError):
                app.normalize_router_pin(invalid)

    def test_pin_matches_peer_certificate(self):
        der = b'fixture-certificate'
        conn = app.PinnedRouterConnection('router.example', fingerprint=hashlib.sha256(der).hexdigest())
        conn.sock = Mock()
        conn.sock.getpeercert.return_value = der
        with patch.object(http.client.HTTPSConnection, 'connect'):
            conn.connect()
        conn.sock.getpeercert.assert_called_once_with(binary_form=True)
        conn.close()

    def test_pin_mismatch_closes_before_request(self):
        conn = app.PinnedRouterConnection('router.example', fingerprint='ab' * 32)
        conn.sock = Mock()
        conn.sock.getpeercert.return_value = b'wrong-certificate'
        sock = conn.sock
        with patch.object(http.client.HTTPSConnection, 'connect'):
            with self.assertRaises(ssl.SSLCertVerificationError):
                conn.connect()
        sock.close.assert_called_once()

    def test_reject_invalid_ca_or_private_key(self):
        for invalid in ('not PEM', '-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----',
                        '-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----'):
            with self.assertRaises(ValueError):
                app.validate_router_ca(invalid)

    def test_http_skips_tls_and_uses_explicit_protocol(self):
        settings = {'router_scheme':'http','router_user':'fixture-user','router_pass':'fixture-pass',
                    'router_tls_pin':'ab'*32,'router_ca_pem':'invalid-stale-ca'}
        from unittest.mock import MagicMock
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value = b'[]'
        with patch.object(app,'setting',side_effect=lambda key,default='':settings.get(key,default)), \
             patch.object(app,'get_router_config',return_value=('192.0.2.1',8080)), \
             patch.object(app,'router_ssl_context',side_effect=AssertionError('HTTP must not initialize TLS')), \
             patch.object(app.urllib.request,'build_opener',return_value=opener):
            self.assertEqual(app.router_request('GET','system/resource'),[])
        req = opener.open.call_args.args[0]
        self.assertEqual(req.full_url,'http://192.0.2.1:8080/rest/system/resource')

    def test_generated_script_has_ca_signing_and_fingerprint(self):
        script = app.ADMIN_JS
        self.assertIn("caName='EMS-REST-CA'", script)
        self.assertIn('key-usage=key-cert-sign,crl-sign', script)
        self.assertIn("ca='+quote(caName)", script)
        self.assertIn('EMS TLS fingerprint:', script)
        self.assertNotIn('set $emsService available-from=', script)
        self.assertNotIn('set $emsService address=', script)


if __name__ == '__main__':
    unittest.main()
