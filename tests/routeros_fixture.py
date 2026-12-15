"""Disposable RouterOS REST fixture for browser acceptance; never used in production."""
import base64
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

ROWS = []
LOCK = threading.Lock()
AUTH = 'Basic '+base64.b64encode(b'fixture-api:fixture-password-1234').decode()

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def reply(self,status,data):
        body=json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def authorized(self):
        if self.headers.get('Authorization')!=AUTH:
            self.reply(401,{'error':401,'message':'Unauthorized'})
            return False
        return True
    def do_GET(self):
        if not self.authorized(): return
        if self.path=='/rest/system/identity':
            return self.reply(200,{'name':'FIXTURE-ROUTER'})
        if self.path=='/rest/system/resource':
            return self.reply(200,{'board-name':'CHR-fixture','version':'7.fixture','uptime':'1d','cpu-load':'2'})
        if self.path=='/rest/ip/firewall/address-list':
            with LOCK: return self.reply(200,ROWS)
        if self.path in ('/rest/ppp/active','/rest/ip/hotspot/active','/rest/ppp/secret','/rest/ip/hotspot/user'):
            return self.reply(200,[])
        self.reply(404,{'error':404})
    def do_PUT(self):
        if not self.authorized(): return
        if self.path!='/rest/ip/firewall/address-list':
            return self.reply(404,{'error':404})
        with LOCK:
            row=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            row.update({'.id':'*'+str(len(ROWS)+1),'dynamic':'false','disabled':'false'})
            ROWS.append(row)
            self.reply(201,row)
    def do_DELETE(self):
        if not self.authorized(): return
        with LOCK:
            ROWS[:]=[r for r in ROWS if r['.id']!=self.path.rsplit('/',1)[1]]
            self.reply(200,{})

if __name__=='__main__':
    ThreadingHTTPServer(('0.0.0.0',8080),Handler).serve_forever()
