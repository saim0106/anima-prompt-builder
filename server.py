"""Prompt Builder server (standard library only).

Serves the builder page on 127.0.0.1:8077 and proxies:
  POST /api/chat        -> Ollama /api/chat
  POST /api/chat-strata -> Strata /v1/chat/completions (OpenAI style);
            Ollama's loaded models are unloaded first, because the two
            engines must not share one GPU (see unload_ollama)
  GET  /api/models      -> Ollama /api/tags
  GET  /api/strata-status -> Strata /v1/models (short timeout)
  GET  /api/cast        -> the active cast.yaml (see find_cast_yaml)
  POST /comfy/prompt    -> ComfyUI /prompt
  GET  /comfy/history/<id>, /comfy/view?... -> ComfyUI

Environment:
  HOST      bind address (default 127.0.0.1; set 0.0.0.0 only if you
            understand that anyone on your network can then use your
            Ollama and ComfyUI through this server)
  PORT      listen port (default 8077)
  OLLAMA    Ollama base URL (default http://127.0.0.1:11434)
  STRATA    Strata base URL (default http://127.0.0.1:8080)
  COMFY     ComfyUI base URL (default http://127.0.0.1:8189)
  CAST_YAML path to cast.yaml (overrides the search below)

Concurrency: at most 64 requests are processed at once and at most
32 more may wait for a worker; connections beyond that are refused
(closed immediately) instead of queueing without bound.
"""
import json
import os
import socket
import threading
import urllib.error
from concurrent.futures import ThreadPoolExecutor
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8077"))
OLLAMA = os.environ.get("OLLAMA", "http://127.0.0.1:11434")
STRATA = os.environ.get("STRATA", "http://127.0.0.1:8080")
COMFY = os.environ.get("COMFY", "http://127.0.0.1:8189")
LOOPBACK_BIND = HOST in ("127.0.0.1", "localhost", "::1")
MAX_BODY = 1 << 20          # 1 MiB for JSON posts
MAX_RESPONSE = 64 << 20     # 64 MiB for proxied responses (images)

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    _NoRedirect())


def find_cast_yaml():
    """Return (path, label) for the active cast file, or (None, error)."""
    env = os.environ.get("CAST_YAML")
    if env:
        p = Path(env)
        if p.is_file():
            return p, "CAST_YAML"
        return None, "CAST_YAML is set but the file does not exist"
    p = HERE / "cast.yaml"
    if p.is_file():
        return p, "cast.yaml (server folder)"
    p = HERE.parent / "cast" / "cast.yaml"
    if p.is_file():
        return p, "cast.yaml (../cast folder)"
    return None, None


def proxy(url, method, body=None, content_type=None, timeout=660):
    """One bounded, redirect-free, proxy-free upstream call."""
    req = urllib.request.Request(url, data=body, method=method)
    if content_type:
        req.add_header("Content-Type", content_type)
    try:
        with _opener.open(req, timeout=timeout) as r:
            return r.status, r.headers.get("Content-Type"), \
                r.read(MAX_RESPONSE + 1)
    except urllib.error.HTTPError as e:
        ctype = e.headers.get("Content-Type") if e.headers else None
        try:
            data = e.read(MAX_RESPONSE + 1)
        except Exception:
            data = json.dumps(
                {"error": "upstream error body unreadable"}).encode()
            ctype = "application/json"
        finally:
            e.close()
        return e.code, ctype, data
    except Exception as e:
        if isinstance(e, TimeoutError) or \
                isinstance(getattr(e, "reason", None), TimeoutError):
            return 504, "application/json", json.dumps(
                {"error": "upstream timeout"}).encode()
        return 502, "application/json", json.dumps(
            {"error": "upstream unreachable: " + type(e).__name__}).encode()


def unload_ollama():
    """Best-effort: free the VRAM Ollama holds before a Strata call.

    Measured 2026-12-13: with Ollama's model resident on the same GPU,
    Strata saw 0 MiB free, Windows paged GPU memory out to system RAM
    and Strata's decode collapsed to ~2.8 tok/s. The two engines must
    not co-reside; Ollama reloads its model on demand in seconds.
    Failures here never block the Strata call itself.
    """
    try:
        code, _, body = proxy(OLLAMA + "/api/ps", "GET", timeout=5)
        if code != 200:
            return
        models = json.loads(body).get("models") or []
    except Exception:
        return
    for m in models:
        name = m.get("name")
        if not name:
            continue
        payload = json.dumps({"model": name, "keep_alive": 0}).encode()
        try:
            proxy(OLLAMA + "/api/generate", "POST", payload,
                  "application/json", timeout=30)
        except Exception:
            pass


class Handler(BaseHTTPRequestHandler):
    server_version = "PromptBuilder/1.2"

    def setup(self):
        super().setup()
        # Bounds header reads and idle keep-alive connections.
        self.connection.settimeout(60)

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, ctype, body):
        if len(body) > MAX_RESPONSE:
            code, ctype = 502, "application/json"
            body = b'{"error": "upstream response too large"}'
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, "application/json; charset=utf-8",
                     json.dumps(obj).encode())

    def _host_ok(self):
        # Strict in the default loopback mode. A non-loopback HOST is an
        # explicit opt-in to LAN exposure (see README), where the client
        # legitimately uses the machine's LAN name/address as Host.
        if not LOOPBACK_BIND:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        allowed = {"127.0.0.1:%d" % PORT, "localhost:%d" % PORT,
                   "[::1]:%d" % PORT, "127.0.0.1", "localhost", "[::1]"}
        return host in allowed

    def _origin_ok(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        return origin.rstrip("/").lower() == "http://" + host

    def do_GET(self):
        if not self._host_ok():
            return self._json(403, {"error": "host not allowed"})
        path = urllib.parse.urlparse(self.path).path
        if path in ("/", "/index.html"):
            try:
                body = (HERE / "index.html").read_bytes()
            except OSError:
                return self._json(500, {"error": "index.html not found "
                                               "next to server.py"})
            return self._send(200, "text/html; charset=utf-8", body)
        if path == "/api/cast":
            p, label = find_cast_yaml()
            if p is None:
                if label:
                    return self._json(500, {"error": label})
                return self._json(404, {"error": "cast.yaml not found"})
            try:
                text = p.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as e:
                return self._json(500, {"error": "cast.yaml unreadable: "
                                                + type(e).__name__})
            return self._json(200, {"source": label, "text": text})
        if path == "/api/models":
            code, ctype, body = proxy(OLLAMA + "/api/tags", "GET")
            return self._send(code, ctype or "application/json", body)
        if path == "/api/strata-status":
            code, ctype, body = proxy(STRATA + "/v1/models", "GET",
                                      timeout=5)
            return self._send(code, ctype or "application/json", body)
        if path == "/comfy/view" or \
                (path.startswith("/comfy/history/") and
                 "/" not in path[len("/comfy/history/"):] and
                 len(path) > len("/comfy/history/")):
            code, ctype, body = proxy(COMFY + self.path[len("/comfy"):], "GET")
            return self._send(code, ctype or "application/json", body)
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok():
            return self._json(403, {"error": "host not allowed"})
        if not self._origin_ok():
            return self._json(403, {"error": "origin not allowed"})
        path = urllib.parse.urlparse(self.path).path
        if path not in ("/api/chat", "/api/chat-strata", "/comfy/prompt"):
            return self._json(404, {"error": "not found"})
        if self.headers.get("Transfer-Encoding") is not None:
            return self._json(501, {"error": "Transfer-Encoding "
                                            "not supported"})
        lengths = self.headers.get_all("Content-Length") or []
        if not lengths:
            return self._json(411, {"error": "Content-Length required"})
        if len(set(lengths)) > 1:
            return self._json(400, {"error": "conflicting Content-Length"})
        try:
            length = int(lengths[0])
        except ValueError:
            return self._json(400, {"error": "invalid Content-Length"})
        if length < 0:
            return self._json(400, {"error": "invalid Content-Length"})
        if length > MAX_BODY:
            return self._json(413, {"error": "request body too large"})
        self.connection.settimeout(30)
        try:
            body = self.rfile.read(length) if length else b""
        except Exception:
            return self._json(408, {"error": "request body read timed out"})
        if len(body) != length:
            return self._json(400, {"error": "incomplete request body"})
        ctype = self.headers.get("Content-Type", "application/json")
        if path == "/api/chat":
            code, rctype, rbody = proxy(OLLAMA + "/api/chat", "POST",
                                        body, ctype)
        elif path == "/api/chat-strata":
            unload_ollama()
            code, rctype, rbody = proxy(
                STRATA + "/v1/chat/completions", "POST", body, ctype)
        else:
            code, rctype, rbody = proxy(COMFY + "/prompt", "POST",
                                        body, ctype)
        return self._send(code, rctype or "application/json", rbody)


class Server(ThreadingHTTPServer):
    """Threading server with bounded admission: a fixed worker pool
    (64) plus a bounded waiting room (32). Connections beyond that are
    refused immediately, so accepted sockets can never queue without
    bound."""

    daemon_threads = True

    def __init__(self, address, handler):
        super().__init__(address, handler)
        self.pool = ThreadPoolExecutor(max_workers=64)
        self.admission = threading.BoundedSemaphore(64 + 32)

    def process_request(self, request, client_address):
        if not self.admission.acquire(blocking=False):
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            request.close()
            return
        self.pool.submit(self._run, request, client_address)

    def _run(self, request, client_address):
        try:
            self.process_request_thread(request, client_address)
        finally:
            self.admission.release()

    def server_close(self):
        super().server_close()
        self.pool.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    _server = Server((HOST, PORT), Handler)
    try:
        _server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _server.server_close()
