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
                                  ('i18n', app.I18N_JS), ('public-ip', app.PUBLIC_IP_JS)):
                path = Path(tmp) / (label + '.js')
                path.write_text(script, encoding='utf-8')
                result = subprocess.run(
                    ['node', '--check', str(path)],
                    capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0,
                                 label + ': ' + result.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node is not installed')
    def test_router_bootstrap_uses_same_form_fields_and_enables_https(self):
        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / 'admin.js'
            script_path.write_text(app.ADMIN_JS, encoding='utf-8')
            runner = Path(tmp) / 'runner.cjs'
            runner.write_text(r"""
const vm = require('node:vm');
const fs = require('node:fs');
let listener = null;
const values = {
  host: '10.55.0.1', port: '9443', username: 'ems-api',
  password: 'secret$"test', api_group: 'ems-group',
  api_source: '10.8.1.5/32', api_role: 'write'
};
const output = {value:'',style:{},scrollHeight:740};
const status = {textContent:''};
const form = {querySelector(selector) {
  const match = selector.match(/\[name="([^"]+)"\]/);
  if (!match) throw new Error('missing field '+selector);
  return {value:values[match[1]]};
}};
const document = {
  addEventListener(name, fn) { if (name==='click') listener=fn; },
  getElementById(id) {
    return id==='router-connection-form' ? form :
           id==='router-script-output' ? output :
           id==='router-script-status' ? status : null;
  }
};
vm.runInNewContext(fs.readFileSync(process.argv[2],'utf8'),{document,window:{},console});
const target={closest(selector) {
  return selector==='[data-generate-router-script]' ? {dataset:{}} : null;
}};
listener({target});
for(const part of [
  '/ip service set $emsService port=9443 disabled=no',
  'address=10.8.1.5/32',
  'name="ems-group"',
  'name="ems-api"',
  'policy=read,write,api,rest-api',
  'www-ssl',
  '/certificate sign',
  'ca="EMS-REST-CA"',
  'EMS TLS fingerprint:'
]) if(!output.value.includes(part))throw new Error('Missing '+part);
if(output.value.includes('available-from=') || output.value.includes('/ip service set $emsService address='))throw new Error('Existing service restrictions must be preserved');
if(output.style.height!=='748px')throw new Error('Script textarea should resize');
if(!output.value.includes('secret'+String.fromCharCode(92,36)))throw new Error('dollar not escaped');
if(!output.value.includes(String.fromCharCode(92,34)+'test'))throw new Error('quote not escaped');
values.scheme='http'; values.port='8080'; values.api_source='';
listener({target});
for(const part of ['where name="www"','port=8080 disabled=no','rest-api','name="ems-api"']) if(!output.value.includes(part))throw new Error('HTTP missing '+part);
for(const part of ['/certificate','EMS TLS fingerprint','www-ssl','address=','available-from=']) if(output.value.includes(part))throw new Error('Unexpected HTTP script part '+part);
""", encoding='utf-8')
            result = subprocess.run(
                ['node', str(runner), str(script_path)],
                capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)



if __name__ == '__main__':
    unittest.main()
