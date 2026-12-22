import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app as orgscrapper  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture()
def A(monkeypatch):
    """The app module with every network source replaced by an offline stub."""
    orgscrapper._SEARCH_CACHE.clear()
    orgscrapper._INTL_CACHE.clear()
    monkeypatch.setattr(orgscrapper, "LOCAL_ONLY", False)
    monkeypatch.setattr(orgscrapper, "SEARXNG_DELAY_S", 0)
    monkeypatch.setattr(orgscrapper, "BUILTIN_DELAY_S", 0)
    monkeypatch.setattr(orgscrapper, "fetch_wikidata", lambda name: (
        [orgscrapper.make_person("Jane Boss", "CEO", sources=["Wikidata"])],
        {"ok": True, "entity": None, "count": 1, "message": ""}))
    monkeypatch.setattr(orgscrapper, "fetch_public_pages", lambda qid: ([], {}))
    return orgscrapper


@pytest.fixture()
def client(A):
    return TestClient(A.app)


@pytest.fixture()
def root():
    return ROOT


class _SearxState:
    def __init__(self):
        self.mode = "ok"
        self.calls = []


@pytest.fixture()
def searx():
    """A local fake SearXNG answering /search?format=json."""
    state = _SearxState()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            state.calls.append((time.monotonic(), q.get("q", [""])[0], q.get("pageno", [""])[0]))
            if state.mode == "403":
                self.send_response(403)
                self.end_headers()
                return
            n = len(state.calls)
            results = [
                {"url": f"https://fr.linkedin.com/in/user{n}?trk=x", "title": f"User N{n} - Data Engineer - Acme | LinkedIn",
                 "content": "Data Engineer at Acme"},
                {"url": "https://www.linkedin.com/in/dup/", "title": "Dup Person - Head of Sales at Acme - Acme | LinkedIn",
                 "content": "Acme"},
                {"url": "https://www.linkedin.com/in/other/", "title": "Other - Dev - Globex", "content": "Globex"},
            ]
            body = json.dumps({"results": results}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()
