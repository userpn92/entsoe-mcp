"""Cross-cutting controls for tool calls: an audit log and a rate limit.

The audit log records which tool was called with which arguments, whether it worked and
how long it took. It never records returned data, and it strips the API key and bounds the length of what it
keeps. That is a best-effort control, not a guarantee against every possible leak."""
from __future__ import annotations

import functools
import json
import os
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from mcp.server.mcpserver.exceptions import ToolError

from .errors import RateLimitExceeded, UpstreamError


def _clean(text: str, limit: int = 300) -> str:
    """Make a string safe to keep in the log: no key, bounded length."""
    return re.sub(r"securityToken=[^&\s'\"]+", "securityToken=***", text)[:limit]


def _clean_args(value):
    if isinstance(value, str):
        return _clean(value, 100)
    if isinstance(value, dict):
        return {str(k)[:40]: _clean_args(v) for k, v in list(value.items())[:10]}
    if isinstance(value, (list, tuple)):
        return [_clean_args(v) for v in value[:10]]
    return value if isinstance(value, (int, float, bool, type(None))) else _clean(repr(value), 100)


def default_audit_path() -> Path:
    return Path(os.getenv("ENTSOE_MCP_AUDIT_LOG", Path.home() / ".entsoe-mcp" / "audit.jsonl"))


class RateLimiter:
    """At most `limit` calls in any `window` seconds, per process."""

    def __init__(self, limit: int = 60, window: float = 60.0, clock=time.monotonic):
        self.limit, self.window, self._clock = limit, window, clock
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def check(self) -> None:
        now = self._clock()
        with self._lock:
            while self._calls and now - self._calls[0] >= self.window:
                self._calls.popleft()
            if len(self._calls) >= self.limit:
                raise RateLimitExceeded(
                    f"rate limit exceeded: {self.limit} calls per {self.window:g}s")
            self._calls.append(now)


def guarded(tool: str, limiter: RateLimiter, audit_path: Callable[[], Path]):
    """Wrap a tool function: rate limit first, then run, then append one audit line."""
    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            started = time.monotonic()
            status, error = "ok", None
            try:
                limiter.check()
                return fn(*args, **kwargs)
            except (ValueError, UpstreamError, RateLimitExceeded) as e:
                # input mistakes, upstream failures and the rate limit: tell the agent why
                status, error = "error", _clean(f"{type(e).__name__}: {e}")
                raise ToolError(str(e)) from None
            except Exception as e:
                # unexpected: logged here, reported to the client only as a generic failure
                status, error = "error", _clean(f"{type(e).__name__}: {e}")
                raise
            finally:
                _write(audit_path(), {
                    "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "tool": tool, "args": _clean_args(kwargs or list(args)), "status": status,
                    "error": error,
                    "duration_ms": round((time.monotonic() - started) * 1000)})
        return wrapper
    return decorate


def _write(path: Path, record: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass  # an unwritable log must not break the tool
