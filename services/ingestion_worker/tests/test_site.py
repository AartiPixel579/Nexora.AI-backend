"""A small local website for the crawler tests (runs in a thread on 127.0.0.1)."""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LONG_TEXT = "This help centre explains how to reset your password and manage your account. " * 4


def page(title: str, links: list[str] = (), text: str = LONG_TEXT) -> str:
    anchors = "".join(f'<a href="{href}">{href}</a> ' for href in links)
    head = f"<html><head><title>{title}</title></head>"
    return f"{head}<body><h1>{title}</h1><p>{text}</p>{anchors}</body></html>"


JS_PAGE = """<html><body><div id="root"></div><script>
document.getElementById("root").innerHTML =
  "<h1>Built by " + "JavaScript</h1><p>"
  + "This text only exists after the script ran. ".repeat(10) + "</p>";
</script></body></html>"""


class LocalSite:
    """Serves `pages` ({path: (status, content_type, body)}); records every request path."""

    def __init__(self, pages: dict[str, tuple[int, str, str | bytes]]):
        self.pages = pages
        self.requests: list[str] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 (name required by http.server)
                site.requests.append(self.path)
                status, content_type, body = site.pages.get(self.path, (404, "text/html", "nope"))
                if status == "slow":
                    time.sleep(3)
                    status = 200
                if status in (301, 302):
                    self.send_response(status)
                    self.send_header("Location", body)
                    self.end_headers()
                    return
                data = body.encode() if isinstance(body, str) else body
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def host(self) -> str:
        return f"127.0.0.1:{self.server.server_port}"

    def url(self, path: str = "/") -> str:
        return f"http://{self.host}{path}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
