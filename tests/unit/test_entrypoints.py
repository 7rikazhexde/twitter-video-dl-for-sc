"""Unit tests for the CLI (twitter-video-dl-for-sc.py) and the browser
extension's HTTP server (twitter-video-dl-server.py). Downloads are faked."""

import http.server
import io
import runpy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CLI = str(ROOT / "twitter-video-dl-for-sc.py")
SERVER = str(ROOT / "twitter-video-dl-server.py")


@pytest.fixture
def downloads(tvdl, monkeypatch):
    calls = []
    monkeypatch.setattr(tvdl, "download_video_for_sc", lambda *args: calls.append(args))
    return calls


class TestCli:
    def test_downloads_the_given_url(self, downloads, monkeypatch):
        monkeypatch.setattr(
            sys, "argv", ["twitter-video-dl-for-sc.py", "https://x.com/u/status/1", "f"]
        )

        runpy.run_path(CLI, run_name="__main__")

        assert downloads == [("https://x.com/u/status/1", "f")]

    def test_requires_both_arguments(self, downloads, monkeypatch, capsys):
        monkeypatch.setattr(sys, "argv", ["twitter-video-dl-for-sc.py"])

        with pytest.raises(SystemExit):
            runpy.run_path(CLI, run_name="__main__")

        assert downloads == []
        assert "required" in capsys.readouterr().err

    def test_does_nothing_on_import(self, downloads):
        runpy.run_path(CLI)

        assert downloads == []


@pytest.fixture
def server():
    """The server script's globals, loaded without starting the server."""
    return runpy.run_path(SERVER)


def handle(server_globals, path):
    """Run the request handler for GET `path` without a socket."""
    handler = server_globals["RequestHandler"].__new__(server_globals["RequestHandler"])
    handler.path = path
    handler.command = "GET"
    handler.request_version = "HTTP/1.1"
    handler.requestline = f"GET {path} HTTP/1.1"
    handler.client_address = ("127.0.0.1", 50000)
    handler.wfile = io.BytesIO()
    handler.do_GET()
    return handler.wfile.getvalue()


class TestServerHandler:
    def test_downloads_the_url_with_a_cleaned_file_name(self, server, downloads):
        raw = handle(
            server,
            "/?url=https%3A%2F%2Fx.com%2Fu%2Fstatus%2F1"
            "&fileName=my%20clip%E3%80%80a%2Fb",
        )

        assert downloads == [("https://x.com/u/status/1", "my_clip_a-b")]
        # BaseHTTPRequestHandler answers as HTTP/1.0 by default.
        assert raw.startswith(b"HTTP/1.0 200")
        assert raw.endswith(b"URL received")

    def test_without_a_url(self, server, downloads):
        raw = handle(server, "/?fileName=x")

        assert downloads == []
        assert raw.endswith(b"No URL received")

    def test_logs_only_in_debug_mode(self, server, downloads, capsys):
        handle(server, "/")
        assert capsys.readouterr().err == ""

        # run_path() returns a copy of the script's globals; the handler reads
        # DCEBUG_MODE from the namespace its methods were defined in.
        server["RequestHandler"].log_message.__globals__["DCEBUG_MODE"] = True
        handle(server, "/")
        assert '"GET / HTTP/1.1" 200' in capsys.readouterr().err


class FakeHTTPServer:
    instances = []

    def __init__(self, address, handler):
        self.address = address
        self.handler = handler
        self.served = False
        FakeHTTPServer.instances.append(self)

    def serve_forever(self):
        self.served = True


class TestServerRun:
    def test_run_serves_on_the_given_port(self, server, capsys):
        server["run"](server_class=FakeHTTPServer, port=4321)

        httpd = FakeHTTPServer.instances[-1]
        assert httpd.address == ("", 4321)
        assert httpd.handler is server["RequestHandler"]
        assert httpd.served
        assert "Starting server on port 4321" in capsys.readouterr().out

    def test_main_serves_on_port_3000(self, monkeypatch):
        monkeypatch.setattr(http.server, "HTTPServer", FakeHTTPServer)

        runpy.run_path(SERVER, run_name="__main__")

        httpd = FakeHTTPServer.instances[-1]
        assert httpd.address == ("", 3000)
        assert httpd.served
