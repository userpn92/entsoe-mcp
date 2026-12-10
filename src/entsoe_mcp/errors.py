"""Errors whose message is safe to show to the calling agent.

Anything else raised inside a tool stays on the server: the MCP SDK reports it to the
client only as a generic failure."""
from __future__ import annotations


class UpstreamError(RuntimeError):
    """The price source failed. The message never contains the request URL or key."""


class RateLimitExceeded(RuntimeError):
    """Too many calls in the current window."""
