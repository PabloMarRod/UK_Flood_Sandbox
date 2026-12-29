"""Every download names the app and where to find it, as OpenStreetMap and other data services ask of clients."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import requests
import net


def test_downloads_identify_the_app():
    seen = {}
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            seen["ua"] = self.headers.get("User-Agent")
            self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()
        def log_message(self, *a): pass
    s = ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        requests.get(f"http://127.0.0.1:{s.server_address[1]}/", timeout=10)
        with requests.Session() as ses:
            ses.get(f"http://127.0.0.1:{s.server_address[1]}/", timeout=10)
    finally:
        s.shutdown()
    assert seen["ua"] == net.USER_AGENT
    assert "https://github.com/PabloMarRod/UK_Flood_Sandbox" in net.USER_AGENT
