"""Relay: Claude requests go to the user's own server instead of api.anthropic.com.

Settings → Relay: a switch ("Use relay", off by default) and the relay's address.
With it on, Claude's requests (captures and Test connection) are sent to that
address, and the relay passes them on to Anthropic. The Anthropic SDK keeps any
path in the address and adds /v1/... after it, so "https://example.com/peek"
receives POST /peek/v1/messages. Only Claude uses the relay for now; ChatGPT and
Gemini always connect directly.

The address is not a secret (settings.json, shown in plain text); the API key still
lives in the Keychain and travels in the request's "Authorization: Bearer" header
(the SDK's current API version), so the relay sees it, and the screenshots: use only
a relay you run. A relay must pass that header, anthropic-version and anthropic-beta
on unchanged and stream the response back (server-sent events).
"""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

from peek.providers.base import ProviderError

RELAYED_PROVIDERS = ("claude",)  # for now
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def check_url(text: str) -> tuple[str, str | None]:
    """(the address as Peek will use it, None) or ("", what is wrong with it)."""
    t = (text or "").strip()
    if not t:
        return "", "Paste your relay's address"
    try:
        parts = urlsplit(t)
        host = parts.hostname
        parts.port  # noqa: B018 (raises ValueError for a bad port)
    except ValueError:
        return "", "That isn't a valid address"
    if parts.scheme not in ("https", "http") or not host:
        return "", "Use a full address that starts with https://"
    if parts.scheme == "http" and host not in LOCAL_HOSTS:
        return "", "Use https:// (plain http only for a relay on this Mac)"
    if parts.username is not None or parts.password is not None:
        return "", "Leave out the user name and password"
    if parts.query or parts.fragment:
        return "", "Leave out anything after ? or #"
    path = parts.path.rstrip("/")
    if any(segment.lower() == "v1" for segment in path.split("/")):
        # A pasted endpoint (".../v1/messages") would become .../v1/messages/v1/...
        return "", "Leave out /v1 and anything after it; Peek adds it"
    return urlunsplit((parts.scheme, parts.netloc, path, "", "")), None


def host_of(url: str) -> str:
    """The relay's host, for messages and the log (its path may hold a secret)."""
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def base_url(provider: str, use_relay: bool, url: str) -> str | None:
    """Where *provider*'s requests go: the relay's address, or None for the
    provider's own servers. Raises ProviderError when the relay is on but its
    address can't be used: never fall back to a direct connection unannounced."""
    if not use_relay or provider not in RELAYED_PROVIDERS:
        return None
    checked, problem = check_url(url)
    if problem:
        raise ProviderError(
            "relay", f"Relay is on, but its address needs fixing in Settings → Relay ({problem})"
        )
    return checked
