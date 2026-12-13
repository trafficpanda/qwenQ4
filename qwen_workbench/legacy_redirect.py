"""Retire the two original test origins without serving HTML to their JSON APIs."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

URL = 'http://127.0.0.1:18100'


class Redirect(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def output(self, status, body, kind):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def do_GET(self):
        path = self.path.split('?')[0]
        if path == '/redirect-status':
            self.output(200, json.dumps({'application': 'qwen-workbench-redirect', 'url': URL}).encode(), 'application/json')
        elif path == '/service-worker.js':
            body = ("self.addEventListener('install',()=>self.skipWaiting());self.addEventListener('activate',e=>e.waitUntil((async()=>{await self.registration.unregister();for(const k of await caches.keys())await caches.delete(k);for(const c of await self.clients.matchAll({type:'window'}))c.navigate('" + URL + "');})()));").encode()
            self.output(200, body, 'application/javascript')
        elif path in ('/', '/ready', '/status'):
            self.send_response(302)
            self.send_header('Location', URL)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', '0')
            self.end_headers()
        else:
            self.moved()

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        self.moved()

    def do_DELETE(self):
        self.moved()

    def do_PUT(self):
        self.moved()

    def moved(self):
        self.output(410, json.dumps({'error': {'code': 'moved', 'message': 'Старый тестовый интерфейс заменён. Откройте ' + URL}}, ensure_ascii=False).encode(), 'application/json; charset=utf-8')


if __name__ == '__main__':
    servers = []
    for port in (18080, 18082):
        try:
            server = ThreadingHTTPServer(('127.0.0.1', port), Redirect)
        except OSError:
            continue
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    if servers:
        threading.Event().wait()
