"""Serve public Python packages to an experiment through one Unix socket."""

import re
import shutil
from contextlib import suppress
from http.client import HTTPException, HTTPSConnection
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import UnixStreamServer
from typing import ClassVar


class ExperimentPackages(UnixStreamServer):
    def __init__(self, socket_path: Path) -> None:
        super().__init__(str(socket_path), _PackageRequest)

    def handle_error(self, request: object, client_address: object) -> None:
        # A cancelled command can disconnect while writing a request or reading a reply.
        pass


class _PackageRequest(BaseHTTPRequestHandler):
    # Only package index pages and package files. No redirects, proxying,
    # cookies, caller-supplied headers, or requests with a body go upstream.
    _INDEX: ClassVar[re.Pattern[str]] = re.compile(r"/simple/[a-z0-9][a-z0-9._-]*/")
    _FILE: ClassVar[re.Pattern[str]] = re.compile(
        r"/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/[A-Za-z0-9_.%+-]+"
    )
    timeout = 10

    def do_GET(self) -> None:
        # The bridge checks the Unix socket and HTTP listener before running a command.
        if self.path == "/health":
            self.send_response(204)
            self.end_headers()
            return
        is_index = self._INDEX.fullmatch(self.path) is not None
        if not is_index and not self._FILE.fullmatch(self.path):
            self.send_error(404, "Only public PyPI downloads are available")
            return

        origin = "pypi.org" if is_index else "files.pythonhosted.org"
        connection = HTTPSConnection(origin, timeout=self.timeout)
        response_started = False
        try:
            connection.request(
                "GET", self.path, headers={"Accept": "text/html"} if is_index else {}
            )
            with connection.getresponse() as response:
                response_started = True
                if response.status != 200:
                    self.send_error(404 if response.status == 404 else 502)
                elif is_index:
                    # Bound index page memory use. Package files are streamed.
                    limit = 32 * 1024 * 1024
                    page = response.read(limit + 1)
                    if len(page) > limit:
                        self.send_error(502, "The package index page is too large")
                        return
                    page = page.replace(b"https://files.pythonhosted.org/packages/", b"/packages/")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(page)))
                    self.end_headers()
                    self.wfile.write(page)
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    if (length := response.getheader("Content-Length")) is not None:
                        self.send_header("Content-Length", length)
                    self.end_headers()
                    shutil.copyfileobj(response, self.wfile, length=64 * 1024)
        except (OSError, HTTPException):
            # Close a partial reply. For package files pip checks the index's hash.
            self.close_connection = True
            if not response_started:
                with suppress(OSError):
                    self.send_error(502, "The public package service could not be reached")
        finally:
            connection.close()

    def log_message(self, format: str, *args: object) -> None:
        pass


# The listener and its child command share the sandbox's loopback interface.
# The host service validates every request even if the experiment skips this relay.
PACKAGE_RELAY = """
import os
import shutil
import socket
import subprocess
import sys
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

class Relay(BaseHTTPRequestHandler):
    def do_GET(self):
        with socket.socket(socket.AF_UNIX) as upstream:
            upstream.settimeout(15)
            upstream.connect("/packages.sock")
            upstream.sendall(("GET " + self.path + " HTTP/1.0\\r\\n\\r\\n").encode("ascii"))
            with upstream.makefile("rb") as response:
                shutil.copyfileobj(response, self.wfile, length=65536)

    def log_message(self, *args):
        pass

with ThreadingHTTPServer(("127.0.0.1", 0), Relay) as server:
    Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_port
    probe = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        probe.request("GET", "/health")
        if probe.getresponse().status != 204:
            raise RuntimeError("the PyPI relay failed its preflight")
    finally:
        probe.close()
    os.environ["PIP_INDEX_URL"] = f"http://127.0.0.1:{port}/simple/"
    os.environ["PIP_CONFIG_FILE"] = "/dev/null"
    os.environ["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    sys.exit(subprocess.call(sys.argv[1:]))
"""
