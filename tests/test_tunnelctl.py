import base64
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tunnelctl

KEY = base64.b64encode(bytes(range(32))).decode()


class TunnelTests(unittest.TestCase):
    def test_generate_config(self):
        plan = tunnelctl.render("10.222.0.1/30", "10.222.0.2", KEY,
                                "edge.example.net", allowed="192.168.20.0/24",
                                private_key="LOCAL_SECRET")
        self.assertIn("Address = 10.222.0.1/30", plan["wg_conf"])
        self.assertIn("192.168.20.0/24", plan["wg_conf"])
        self.assertIn("Table = off", plan["wg_conf"])
        self.assertIn("network_mode: host", plan["compose"])
        self.assertNotIn("LOCAL_SECRET", plan["compose"])
        self.assertNotIn("LOCAL_SECRET", plan["routeros"])

    def test_invalid_values(self):
        checks = [
            dict(local_ip="10.222.0.1/30", remote_ip="10.222.1.2"),
            dict(endpoint="bad;host"),
            dict(port=0),
            dict(name="../bad"),
            dict(allowed="0.0.0.0/0,not-a-subnet"),
            dict(remote_pub="not-a-key"),
        ]
        for updates in checks:
            opts = dict(local_ip="10.222.0.1/30", remote_ip="10.222.0.2",
                        remote_pub=KEY, endpoint="example.com")
            opts.update(updates)
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                tunnelctl.render(**opts)

    def test_refuse_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/"private.key").write_text("LOCAL_KEY\n")
            (root/"public.key").write_text(KEY+"\n")
            tunnelctl.write_bundle(root, local_ip="10.222.0.1/30",
                                   remote_ip="10.222.0.2",
                                   remote_pub=KEY, endpoint="example.com")
            self.assertEqual(os.stat(root/"config/wg_confs/wg0.conf").st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                tunnelctl.write_bundle(root, local_ip="10.222.0.1/30",
                                       remote_ip="10.222.0.2",
                                       remote_pub=KEY, endpoint="example.com")

    def test_keys_require_wg_binary(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch("subprocess.check_output", side_effect=[
                b"localprivate\n", (KEY+"\n").encode()]):
                pub = tunnelctl.generate_keys(temp)
                self.assertEqual(pub, KEY)
                self.assertEqual(os.stat(Path(temp)/"private.key").st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                tunnelctl.generate_keys(temp)


if __name__ == "__main__":
    unittest.main()
