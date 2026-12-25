import hashlib, http.server, os, threading
from klipper import fastget

DATA = os.urandom(20 << 20)


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        rg = self.headers.get("Range")
        a, b = (int(x) if x else None for x in rg[6:].split("-")) if rg else (0, None)
        b = len(DATA) - 1 if b is None else min(b, len(DATA) - 1)
        self.send_response(206 if rg else 200)
        if rg: self.send_header("Content-Range", f"bytes {a}-{b}/{len(DATA)}")
        self.send_header("Content-Length", str(b - a + 1)); self.end_headers()
        self.wfile.write(DATA[a:b + 1])


def test_parallel_download_matches(tmp_path):
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    p = tmp_path / "f.bin"; seen = []
    fastget.download(f"http://127.0.0.1:{s.server_port}/f", str(p), lambda g, t: seen.append((g, t)))
    s.shutdown()
    assert hashlib.sha256(p.read_bytes()).digest() == hashlib.sha256(DATA).digest()
    assert seen[-1] == (len(DATA), len(DATA))
