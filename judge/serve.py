"""Serves the judging page and saves each answer as it's given. usage: serve.py PAIRS.json ANSWERS.json PORT"""
import json, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
pairs, answers, port = json.load(open(sys.argv[1])), sys.argv[2], int(sys.argv[3])
here = os.path.dirname(os.path.abspath(__file__))
load = lambda: json.load(open(answers)) if os.path.exists(answers) else {}
class H(BaseHTTPRequestHandler):
    def send(self, body, kind):
        self.send_response(200); self.send_header("Content-Type", kind); self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        if self.path == "/": return self.send(open(f"{here}/page.html", "rb").read(), "text/html; charset=utf-8")
        if self.path == "/data":  # the program's own answer is never sent to the page
            out = [{k: v for k, v in p.items() if k not in ("joined", "overture_id")} for p in pairs]
            return self.send(json.dumps({"pairs": out, "answers": load()}).encode(), "application/json")
        self.send_error(404)
    def do_POST(self):
        b = json.loads(self.rfile.read(min(int(self.headers["Content-Length"]), 999)))
        if b.get("answer") not in ("yes", "no", "unsure") or not 0 <= int(b["i"]) < len(pairs): return self.send_error(400)
        d = load(); d[str(int(b["i"]))] = b["answer"]
        json.dump(d, open(answers + ".tmp", "w")); os.replace(answers + ".tmp", answers); self.send(b"{}", "application/json")
    def log_message(self, *a): pass
ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
