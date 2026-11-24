"""Tests for the same-origin Mid Test UI proxy (stdlib only)."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "midtest_ui_server.py"
WEB = ROOT / "web"


def _load_module():
    spec = importlib.util.spec_from_file_location("midtest_ui_server", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("Cannot load midtest_ui_server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


server_module = _load_module()


class UpstreamState:
    requests: ClassVar[list[dict]] = []
    lock = threading.Lock()

    @classmethod
    def reset(cls) -> None:
        with cls.lock:
            cls.requests.clear()

    @classmethod
    def record(cls, handler: BaseHTTPRequestHandler, body: bytes) -> None:
        with cls.lock:
            cls.requests.append(
                {
                    "method": handler.command,
                    "path": handler.path,
                    "headers": dict(handler.headers.items()),
                    "body": body,
                }
            )


class FakeUpstream(BaseHTTPRequestHandler):
    server_version = "FakeUpstream/1.0"

    def log_message(self, *_args):
        return

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _json(self, status: int, payload: dict, content_type="application/json"):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        body = self._read_body()
        UpstreamState.record(self, body)
        if self.path == "/v1/bootstrap":
            self._json(
                200,
                {
                    "api_version": "workspace-api/1",
                    "data": {"workspace_id": "w1", "members": []},
                },
            )
            return
        if self.path == "/v1/midtest/provider-config":
            self._json(
                200,
                {
                    "api_version": "workspace-api/1",
                    "data": {
                        "configured": True,
                        "base_url": "https://api1.hkgai.net/v1",
                        "model": "t2_hkgai-v3_fp8_1m_e7",
                        "max_output_tokens": 4096,
                    },
                },
            )
            return
        if self.path == "/v1/midtest/group?group_id=g1":
            self._json(
                200,
                {
                    "api_version": "workspace-api/1",
                    "host_schema": "midtest/1",
                    "data": {
                        "group_id": "g1",
                        "name": "Demo",
                        "roles": {"lead": "role_1"},
                    },
                },
            )
            return
        if self.path.startswith("/v1/midtest/history?"):
            self._json(
                200,
                {
                    "api_version": "workspace-api/1",
                    "host_schema": "midtest/1",
                    "data": {
                        "group_id": "g1",
                        "messages": [
                            {
                                "message_id": "msg_1",
                                "sequence": 1,
                                "question_id": "question_1",
                                "question_number": 1,
                                "kind": "question",
                                "author_id": "owner",
                                "role": "lead",
                                "role_id": "role_1",
                                "reply_to": None,
                                "text": "first?",
                                "provider": "b-mock",
                                "hkgai": "not_run",
                                "artifacts": [],
                            }
                        ],
                    },
                },
            )
            return
        if self.path.startswith("/v1/midtest/receipts?"):
            self._json(
                200,
                {
                    "api_version": "workspace-api/1",
                    "host_schema": "midtest/1",
                    "data": {
                        "group_id": "g1",
                        "receipts": [
                            {
                                "input_message_id": "msg_1",
                                "sequence": 1,
                                "observation": "recorded",
                                "receipt": {
                                    "request_id": "request_" + "a" * 32,
                                    "outcome": "publishable_text",
                                    "provider": "hkgai",
                                    "model": "t2_hkgai-v3_fp8_1m_e7",
                                    "target_role": "lead",
                                    "http_status": 200,
                                    "request_sent": True,
                                    "request_attempts": 1,
                                    "finish_reason": "stop",
                                    "elapsed_ms": 12.5,
                                    "max_output_tokens": 4096,
                                    "usage": {
                                        "prompt_tokens": None,
                                        "completion_tokens": None,
                                        "total_tokens": None,
                                    },
                                    "error_type": None,
                                },
                            }
                        ],
                    },
                },
            )
            return
        if self.path.startswith("/v1/midtest/artifact?"):
            self._json(
                200,
                {
                    "api_version": "workspace-api/1",
                    "host_schema": "midtest/1",
                    "data": {
                        "artifact_id": "artifact_" + "b" * 32,
                        "group_id": "g1",
                        "message_id": "msg_2",
                        "name": "question-1-brief.md",
                        "text": "first?",
                        "sha256": "c" * 64,
                    },
                },
            )
            return
        if self.path.startswith("/v1/midtest/group?"):
            self._json(
                403,
                {
                    "api_version": "workspace-api/1",
                    "error": {"code": "group_scope_denied"},
                },
            )
            return
        if self.path == "/v1/html":
            data = b"<html>not json</html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._json(
            404,
            {"api_version": "midtest-api/1", "error": {"code": "endpoint_not_found"}},
        )

    def do_POST(self):
        body = self._read_body()
        UpstreamState.record(self, body)
        if self.path == "/v1/midtest/provider-config":
            try:
                parsed = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._json(400, {"error": {"code": "invalid_request"}})
                return
            self._json(
                200,
                {
                    "api_version": "workspace-api/1",
                    "data": {
                        "configured": True,
                        "base_url": parsed.get("base_url"),
                        "model": parsed.get("model"),
                        "max_output_tokens": parsed.get("max_output_tokens", 4096),
                    },
                },
            )
            return
        if self.path == "/v1/midtest/groups":
            try:
                parsed = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._json(400, {"error": {"code": "invalid_request"}})
                return
            self._json(
                200,
                {
                    "api_version": "workspace-api/1",
                    "host_schema": "midtest/1",
                    "data": {
                        "group_id": "g1",
                        "name": parsed.get("name"),
                        "roles": {"lead": "role_1"},
                    },
                },
            )
            return
        if self.path in {"/v1/midtest/questions", "/v1/midtest/answers"}:
            try:
                parsed = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._json(400, {"error": {"code": "invalid_request"}})
                return
            text = parsed.get("text")
            role = parsed.get("role", "lead")
            self._json(
                200,
                {
                    "api_version": "workspace-api/1",
                    "host_schema": "midtest/1",
                    "data": {
                        "group_id": "g1",
                        "input": {
                            "message_id": "m1",
                            "sequence": 1,
                            "question_id": "question_1",
                            "question_number": 1,
                            "kind": "question" if self.path.endswith("questions") else "answer",
                            "author_id": "owner",
                            "role": role,
                            "role_id": "role_1",
                            "reply_to": parsed.get("reply_to"),
                            "text": text,
                            "provider": "b-mock",
                            "hkgai": "not_run",
                            "artifacts": [],
                        },
                        "reply": {
                            "message_id": "m2",
                            "sequence": 2,
                            "question_id": "question_1",
                            "question_number": 1,
                            "kind": "role_reply",
                            "author_id": "role_1",
                            "role": role,
                            "role_id": "role_1",
                            "reply_to": "m1",
                            "text": "ok",
                            "provider": "b-mock",
                            "hkgai": "not_run",
                            "artifacts": [],
                        },
                        "artifacts": [],
                        "provider": "b-mock",
                        "hkgai": "not_run",
                        "receipt": {
                            "request_id": "request_" + "a" * 32,
                            "outcome": "publishable_text",
                            "provider": "hkgai",
                            "model": "t2_hkgai-v3_fp8_1m_e7",
                            "target_role": role,
                            "http_status": 200,
                            "request_sent": True,
                            "request_attempts": 1,
                            "finish_reason": "stop",
                            "elapsed_ms": 12.5,
                            "max_output_tokens": 4096,
                            "usage": {
                                "prompt_tokens": 11,
                                "completion_tokens": 7,
                                "total_tokens": 18,
                            },
                            "error_type": None,
                        },
                    },
                },
            )
            return
        self._json(
            404,
            {"api_version": "midtest-api/1", "error": {"code": "endpoint_not_found"}},
        )


def _start(server) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.daemon = True
    thread.start()
    return thread


def _request(port: int, method: str, path: str, body: bytes | None = None, headers=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request(method, path, body=body, headers=headers or {})
    response = connection.getresponse()
    data = response.read()
    result = (response.status, dict(response.getheaders()), data)
    connection.close()
    return result


class TestMidtestUIProxy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
        cls.upstream.daemon_threads = True
        _start(cls.upstream)
        cls.tempdir = tempfile.TemporaryDirectory()
        cls.token_file = Path(cls.tempdir.name) / "tokens.json"
        cls.token_file.write_text(
            json.dumps(
                {
                    "api_version": "workspace-api/1",
                    "workspace_id": "w1",
                    "tokens": {"alice": "owner-secret-token"},
                }
            ),
            encoding="utf-8",
        )
        upstream_port = cls.upstream.server_address[1]
        cls.proxy = server_module.MidtestUIServer(
            ("127.0.0.1", 0),
            static_root=WEB,
            upstream=f"http://localhost:{upstream_port}",
            token_file=cls.token_file,
            user_id=None,
            upstream_timeout=5.0,
        )
        _start(cls.proxy)
        cls.port = cls.proxy.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.proxy.shutdown()
        cls.upstream.shutdown()
        cls.proxy.server_close()
        cls.upstream.server_close()
        cls.tempdir.cleanup()

    def setUp(self):
        UpstreamState.reset()

    def test_static_index_has_security_headers(self):
        status, headers, body = _request(self.port, "GET", "/")
        self.assertEqual(status, 200, body)
        self.assertIn(b'<html lang="en">', body)
        self.assertTrue(headers["Content-Type"].startswith("text/html"))
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_health_reports_token_without_exposing_it(self):
        status, _headers, body = _request(self.port, "GET", "/__ui/health")
        self.assertEqual(status, 200, body)
        payload = json.loads(body)
        self.assertEqual(payload["owner_token"], "configured")
        self.assertEqual(payload["user_id"], "alice")
        self.assertNotIn("owner-secret-token", body.decode())

    def test_localhost_authority_is_accepted(self):
        status, _headers, body = _request(
            self.port,
            "GET",
            "/__ui/health",
            headers={"Host": f"localhost:{self.port}", "Origin": f"http://localhost:{self.port}"},
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["owner_token"], "configured")

    def test_get_proxy_adds_owner_token_and_relays_json(self):
        status, headers, body = _request(
            self.port, "GET", "/v1/midtest/provider-config"
        )
        self.assertEqual(status, 200, body)
        self.assertTrue(headers["Content-Type"].startswith("application/json"))
        payload = json.loads(body)
        self.assertEqual(payload["data"]["model"], "t2_hkgai-v3_fp8_1m_e7")
        self.assertNotIn("owner-secret-token", body.decode())
        self.assertEqual(
            UpstreamState.requests[-1]["headers"]["Authorization"],
            "Bearer owner-secret-token",
        )
        self.assertEqual(
            UpstreamState.requests[-1]["headers"]["Host"],
            f"127.0.0.1:{self.upstream.server_port}",
        )

    def test_post_proxy_forwards_body_and_csrf(self):
        body = json.dumps(
            {
                "base_url": "https://api1.hkgai.net/v1",
                "model": "t2_hkgai-v3_fp8_1m_e7",
                "api_key": "provider-secret",
                "max_output_tokens": 2048,
            }
        ).encode()
        status, _headers, response = _request(
            self.port,
            "POST",
            "/v1/midtest/provider-config",
            body,
            {"Content-Type": "application/json", "X-MACP-CSRF": "workspace-v1"},
        )
        self.assertEqual(status, 200, response)
        self.assertEqual(json.loads(response)["data"]["max_output_tokens"], 2048)
        recorded = UpstreamState.requests[-1]
        self.assertEqual(recorded["headers"]["X-MACP-CSRF"], "workspace-v1")
        self.assertEqual(recorded["headers"]["Content-Type"], "application/json")
        self.assertEqual(recorded["body"], body)
        self.assertEqual(
            recorded["headers"]["Authorization"], "Bearer owner-secret-token"
        )

    def test_cross_origin_post_is_rejected_before_upstream(self):
        body = json.dumps(
            {"base_url": "https://x.example/v1", "model": "m", "api_key": "k"}
        )
        status, _headers, response = _request(
            self.port,
            "POST",
            "/v1/midtest/provider-config",
            body.encode(),
            {
                "Content-Type": "application/json",
                "Origin": "http://evil.example",
                "X-MACP-CSRF": "workspace-v1",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(response)["error"]["code"], "origin_denied")
        self.assertEqual(UpstreamState.requests, [])

    def test_upstream_error_envelope_is_relayed(self):
        status, headers, body = _request(
            self.port, "GET", "/v1/midtest/group?group_id=missing"
        )
        self.assertEqual(status, 403)
        self.assertTrue(headers["Content-Type"].startswith("application/json"))
        self.assertEqual(json.loads(body)["error"]["code"], "group_scope_denied")

    def test_non_json_upstream_response_is_not_relayed(self):
        status, _headers, body = _request(self.port, "GET", "/v1/html")
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body)["error"]["code"], "invalid_upstream_response")

    def test_static_path_traversal_is_not_served(self):
        status, _headers, body = _request(self.port, "GET", "/../README.md")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "not_found")

    def test_questions_proxy_round_trip(self):
        body = json.dumps(
            {
                "group_id": "g1",
                "role": "lead",
                "text": "first?",
                "idempotency_key": "key-1",
            }
        ).encode()
        status, _headers, response = _request(
            self.port,
            "POST",
            "/v1/midtest/questions",
            body,
            {"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200, response)
        payload = json.loads(response)
        self.assertEqual(payload["data"]["reply"]["role"], "lead")
        self.assertEqual(payload["data"]["receipt"]["outcome"], "publishable_text")
        self.assertEqual(UpstreamState.requests[-1]["headers"]["X-MACP-CSRF"], "workspace-v1")

    def test_group_and_history_round_trip(self):
        status, _headers, response = _request(
            self.port, "GET", "/v1/midtest/group?group_id=g1"
        )
        self.assertEqual(status, 200, response)
        self.assertEqual(json.loads(response)["data"]["name"], "Demo")
        status, _headers, response = _request(
            self.port, "GET", "/v1/midtest/history?group_id=g1&after=0&limit=32"
        )
        self.assertEqual(status, 200, response)
        messages = json.loads(response)["data"]["messages"]
        self.assertEqual(messages[0]["message_id"], "msg_1")
        self.assertEqual(messages[0]["kind"], "question")

    def test_missing_token_file_returns_owner_token_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            proxy = server_module.MidtestUIServer(
                ("127.0.0.1", 0),
                static_root=WEB,
                upstream=f"http://127.0.0.1:{self.upstream.server_address[1]}",
                token_file=Path(directory) / "missing.json",
                user_id=None,
                upstream_timeout=2.0,
            )
            _start(proxy)
            try:
                status, _headers, body = _request(
                    proxy.server_address[1], "GET", "/v1/midtest/provider-config"
                )
                self.assertEqual(status, 503)
                self.assertEqual(
                    json.loads(body)["error"]["code"], "owner_token_unavailable"
                )
            finally:
                proxy.shutdown()
                proxy.server_close()

    def test_upstream_offline_returns_502(self):
        with tempfile.TemporaryDirectory() as directory:
            token_file = Path(directory) / "tokens.json"
            token_file.write_text(
                json.dumps({"tokens": {"alice": "t"}}), encoding="utf-8"
            )
            proxy = server_module.MidtestUIServer(
                ("127.0.0.1", 0),
                static_root=WEB,
                upstream="http://127.0.0.1:9",
                token_file=token_file,
                user_id=None,
                upstream_timeout=0.5,
            )
            _start(proxy)
            try:
                status, _headers, body = _request(
                    proxy.server_address[1], "GET", "/v1/midtest/provider-config"
                )
                self.assertEqual(status, 502)
                self.assertEqual(
                    json.loads(body)["error"]["code"], "upstream_unavailable"
                )
            finally:
                proxy.shutdown()
                proxy.server_close()

    def test_unknown_route_is_404(self):
        status, _headers, body = _request(self.port, "GET", "/nope")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"]["code"], "not_found")
