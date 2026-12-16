"""A stdlib HTTP client for the API under test.

Deliberately stdlib only. The production image carries fastapi, uvicorn and
python-multipart and nothing else; adding httpx or requests just for the tests
would widen the gap between the image that ships and the image that is tested,
which is the one thing this suite exists to avoid.
"""
from __future__ import annotations

import http.cookiejar
import json
import mimetypes
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path


class ApiError(RuntimeError):
    def __init__(self, method: str, path: str, status: int, body: str):
        self.method, self.path, self.status, self.body = method, path, status, body
        super().__init__(f"{method} {path} -> HTTP {status}: {body[:400]}")


class Response:
    def __init__(self, status: int, body: bytes, headers: dict, seconds: float):
        self.status, self.body, self.headers, self.seconds = status, body, headers, seconds

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.body)


class Client:
    def __init__(self, base_url: str, timeout: float = 120.0):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        # Holds the sign-in cookie, in memory only, for this run.
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    # -- transport -------------------------------------------------------

    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str | None = None,
        timeout: float | None = None,
        expect: int | tuple[int, ...] | None = 200,
    ) -> Response:
        url = f"{self.base}{path}"
        request = urllib.request.Request(url, data=body, method=method)
        if content_type:
            request.add_header("Content-Type", content_type)
        started = time.monotonic()
        try:
            with self._opener.open(request, timeout=timeout or self.timeout) as answer:
                response = Response(
                    answer.status, answer.read(), dict(answer.headers), time.monotonic() - started
                )
        except urllib.error.HTTPError as error:
            response = Response(
                error.code, error.read(), dict(error.headers or {}), time.monotonic() - started
            )
        if expect is not None:
            wanted = (expect,) if isinstance(expect, int) else expect
            if response.status not in wanted:
                raise ApiError(method, path, response.status, response.text)
        return response

    def get(self, path: str, **kwargs) -> Response:
        return self.request("GET", path, **kwargs)

    def delete(self, path: str, **kwargs) -> Response:
        return self.request("DELETE", path, **kwargs)

    # -- readiness -------------------------------------------------------

    def wait_until_ready(self, seconds: float = 60.0) -> Response:
        """Poll /api/health until it answers.

        compose already waits on the container's healthcheck, but a run started
        any other way should not fail with a connection error that says nothing.
        """
        deadline = time.monotonic() + seconds
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                return self.get("/api/health", timeout=5)
            except Exception as error:  # connection refused, DNS, 503
                last = error
                time.sleep(0.5)
        raise RuntimeError(f"{self.base} never became ready: {last}")

    # -- the API ---------------------------------------------------------

    def login(self, username: str, password: str) -> Response:
        """Sign in as an admin. Every route but health needs it."""
        return self.request(
            "POST",
            "/api/auth/login",
            body=json.dumps({"username": username, "password": password}).encode(),
            content_type="application/json",
        )

    def health(self) -> Response:
        return self.get("/api/health")

    def diagnostics(self, target: int | None = None) -> Response:
        query = f"?target={target}" if target is not None else ""
        return self.get(f"/api/diagnostics{query}")

    def upload(self, path: Path, timeout: float | None = None) -> Response:
        """POST /api/sessions as multipart/form-data, field name `file`."""
        boundary = f"----requesttree{uuid.uuid4().hex}"
        mime = mimetypes.guess_type(path.name)[0] or "application/json"
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        ).encode()
        tail = f"\r\n--{boundary}--\r\n".encode()
        return self.request(
            "POST",
            "/api/sessions",
            body=head + path.read_bytes() + tail,
            content_type=f"multipart/form-data; boundary={boundary}",
            timeout=timeout or max(self.timeout, 180.0),
            expect=201,
        )

    def session(self, session_id: str) -> Response:
        return self.get(f"/api/sessions/{session_id}")

    def graph(self, session_id: str, target: int) -> Response:
        return self.get(f"/api/sessions/{session_id}/graph?target={target}")

    def script(self, session_id: str, target: int) -> Response:
        return self.get(f"/api/sessions/{session_id}/path.sh?target={target}")

    def subtree_har(self, session_id: str, target: int, scope: str = "tree") -> Response:
        return self.get(
            f"/api/sessions/{session_id}/subtree.har?target={target}"
            f"&scope={urllib.parse.quote(scope)}"
        )

    def drop(self, session_id: str) -> Response:
        return self.delete(f"/api/sessions/{session_id}", expect=(204, 404))
