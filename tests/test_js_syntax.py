"""Validate the JavaScript that is actually embedded in the EMSebi Python server.

The production image still needs only Python stdlib. Node is optional for local
unit tests, and is available on the GitHub-hosted CI runner.
"""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / 'app.py'
spec = importlib.util.spec_from_file_location('ems_route_js', SOURCE)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class ClientSideJSTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is not installed')
    def test_admin_and_language_scripts_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            for label, script in (('admin', app.ADMIN_JS),
                                  ('i18n', app.I18N_JS)):
                path = Path(tmp) / (label + '.js')
                path.write_text(script, encoding='utf-8')
                result = subprocess.run(
                    ['node', '--check', str(path)],
                    capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0,
                                 label + ': ' + result.stderr)


if __name__ == '__main__':
    unittest.main()
