"""Thin Paperclip REST client.

Only GET requests are retried (connection errors and 5xx). Writes are never
retried blindly: callers rely on Paperclip idempotency keys and replay the same
call instead.
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

RETRYABLE_STATUS = {502, 503, 504}


class PaperclipError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, code: str | None = None, body: Any = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.body = body

    def to_dict(self) -> dict[str, Any]:
        return {"message": str(self), "status": self.status, "code": self.code}


class PaperclipUnavailable(PaperclipError):
    """Network-level failure: Paperclip did not answer."""


def normalize_api_base(url: str) -> str:
    parts = urlsplit(url.rstrip("/"))
    path = parts.path.rstrip("/")
    if not path.endswith("/api"):
        path = path + "/api"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def ui_origin(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


class PaperclipClient:
    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        *,
        run_id: str | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
        get_retries: int = 3,
        backoff: float = 0.5,
    ):
        self.base = normalize_api_base(base_url)
        self.origin = ui_origin(base_url)
        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self.run_id = run_id
        self.get_retries = get_retries
        self.backoff = backoff
        self._http = httpx.Client(base_url=self.base, headers=headers, timeout=timeout, transport=transport)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "PaperclipClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def request(self, method: str, path: str, *, json: Any = None, params: dict[str, Any] | None = None) -> Any:
        method = method.upper()
        headers = {}
        if method != "GET" and self.run_id:
            headers["X-Paperclip-Run-Id"] = self.run_id
        attempts = self.get_retries + 1 if method == "GET" else 1
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                resp = self._http.request(method, path, json=json, params=_clean(params), headers=headers)
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    time.sleep(self.backoff * (2**attempt))
                    continue
                raise PaperclipUnavailable(f"Paperclip unreachable at {self.base}: {exc}") from exc
            if resp.status_code in RETRYABLE_STATUS and attempt + 1 < attempts:
                time.sleep(self.backoff * (2**attempt))
                continue
            return _parse(resp, method, path)
        raise PaperclipUnavailable(f"Paperclip unreachable at {self.base}: {last_exc}")

    def get(self, path: str, **params: Any) -> Any:
        return self.request("GET", path, params=params or None)

    def post(self, path: str, body: Any = None) -> Any:
        return self.request("POST", path, json=body if body is not None else {})

    def patch(self, path: str, body: Any) -> Any:
        return self.request("PATCH", path, json=body)

    def put(self, path: str, body: Any) -> Any:
        return self.request("PUT", path, json=body)

    def get_optional(self, path: str, **params: Any) -> Any | None:
        try:
            return self.get(path, **params)
        except PaperclipError as exc:
            if exc.status == 404:
                return None
            raise


def _clean(params: dict[str, Any] | None) -> dict[str, Any] | None:
    if not params:
        return None
    return {k: v for k, v in params.items() if v is not None}


def _parse(resp: httpx.Response, method: str, path: str) -> Any:
    try:
        body = resp.json() if resp.content else None
    except ValueError:
        body = resp.text
    if resp.status_code >= 400:
        message = None
        code = None
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                message = err.get("message")
                code = err.get("code")
            elif isinstance(err, str):
                message = err
            message = message or body.get("message")
            code = code or body.get("code")
        raise PaperclipError(
            f"{method} {path} -> HTTP {resp.status_code}: {message or str(body)[:300]}",
            status=resp.status_code,
            code=code,
            body=body,
        )
    return body


def items(payload: Any) -> list[dict[str, Any]]:
    """Paperclip list endpoints return either a bare list or an envelope."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "data", "issues", "runs", "comments", "agents", "projects", "companies", "goals", "documents", "revisions"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return []
