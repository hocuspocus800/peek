"""Claude via the Anthropic Messages API (anthropic SDK 2.x).

- Structured output with `output_config.format` (json_schema). Forced tool calls
  return 400 on current models, so they are not used.
- No `thinking` parameter: all four models think adaptively by default (Fable and
  Opus 5.5 always do). No sampling parameters (400 on the current API version).
- Fable 5.2, Opus 5.5 and Sonnet 5.5 decline some requests on safety grounds
  (`stop_reason: "refusal"`). Peek opts into the server-side fallback, which re-runs
  a declined request on another Claude model in the same call, billed at that
  model's rates. Haiku 5.5 has no server-side fallback.
- The image carries `transformations.oversized_image: "error"`, so Claude never
  silently resizes it (which would shift the coordinates it returns).
"""

from __future__ import annotations

import base64
import contextlib
import logging
from collections.abc import Callable, Sequence

import anthropic
import httpx2

from peek.imaging import SentImage
from peek.providers.base import ModelInfo, ProviderError, SolveResult, VisionProvider
from peek.providers.catalog import CLAUDE_MODELS, PROVIDERS
from peek.relay import host_of
from peek.schema import request_format

log = logging.getLogger(__name__)

# The models offered in Settings (owner's choice, 2026-11-19): see catalog.py.
MODELS = list(CLAUDE_MODELS)
DEFAULT_MODEL = PROVIDERS["claude"].default_model
BEST_MODEL = PROVIDERS["claude"].best_model  # what Hard mode switches to
_NO_SERVER_FALLBACK = {"claude-haiku-5-5"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"

MAX_TOKENS = 32_000  # thinking counts against this; streaming keeps long turns safe
TIMEOUT = anthropic.Timeout(120.0, connect=10.0)


def _image_block(image: SentImage) -> dict:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": image.media_type,
            "data": base64.standard_b64encode(image.data).decode("ascii"),
        },
        "transformations": {"oversized_image": "error"},
    }


def display_name(model_id: str) -> str:
    return PROVIDERS["claude"].display_name(model_id)


class ClaudeProvider(VisionProvider):
    name = "claude"

    def __init__(self, api_key: str, *, base_url: str | None = None) -> None:
        """*base_url*: the user's relay (Settings → Relay), which passes the requests
        on to Anthropic; None for api.anthropic.com."""
        if not api_key:
            raise ProviderError("not_configured", "Add your Anthropic API key in Settings")
        self._relay = host_of(base_url) if base_url else None
        # Through a relay, a redirect is its website answering (often to its home
        # page), never Anthropic: don't follow it, so it reads as the relay's error.
        # And no automatic retry through it: Relay → Fall back must know what became
        # of the only attempt (a hidden first try may have reached Anthropic).
        http_client = anthropic.DefaultHttpxClient(follow_redirects=False) if base_url else None
        self._client = anthropic.Anthropic(
            api_key=api_key,
            base_url=base_url,
            timeout=TIMEOUT,
            max_retries=0 if base_url else 1,
            http_client=http_client,
        )

    def list_models(self) -> list[ModelInfo]:
        return list(MODELS)

    def test_connection(self, model: str) -> None:
        """models.retrieve: checks the key and that the model is available to this
        account, without running (or paying for) any inference."""
        try:
            info = self._client.models.retrieve(model)
        except anthropic.APIError as exc:
            raise _map_error(exc, self._relay) from None
        except httpx2.TimeoutException:
            raise ProviderError("timeout", "Anthropic did not answer in time") from None
        except httpx2.HTTPError:
            raise ProviderError("network", _cant_reach(self._relay)) from None
        if self._relay and (
            getattr(info, "type", None) != "model" or not getattr(info, "id", None)
        ):
            # A website that answers every path with a page (status 200).
            raise _relay_did_not_forward(self._relay)
        caps = getattr(info, "capabilities", None)
        image = getattr(caps, "image_input", None) if caps is not None else None
        if image is not None and getattr(image, "supported", True) is False:
            raise ProviderError(
                "model_unavailable", f"{display_name(model)} does not accept images"
            )

    def solve(
        self,
        image: SentImage,
        user_text: str,
        model: str,
        *,
        extra_images: Sequence[tuple[str, SentImage]] = (),
        on_stream: Callable[[Callable[[], None]], None] | None = None,
        show_work: bool = False,
    ) -> SolveResult:
        """extra_images are (caption, image) pairs sent after the screenshot, each
        caption just before its image (the zoomed figure views). on_stream receives
        the open stream's close() so the pipeline can abort a request whose capture
        has been superseded."""
        content = [_image_block(image)]
        for caption, extra in extra_images:
            content += [{"type": "text", "text": caption}, _image_block(extra)]
        content.append({"type": "text", "text": user_text})
        system, schema = request_format(show_work)
        kwargs = dict(
            model=model,
            max_tokens=MAX_TOKENS,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_config={"format": {"type": "json_schema", "schema": schema}},
        )
        try:
            if model in _NO_SERVER_FALLBACK:
                manager = self._client.messages.stream(**kwargs)
            else:
                manager = self._client.beta.messages.stream(
                    betas=[_FALLBACK_BETA], fallbacks="default", **kwargs
                )
            with manager as stream:
                if on_stream is not None:
                    on_stream(stream.close)
                if self._relay and "event-stream" not in str(
                    stream.response.headers.get("content-type", "")
                ):
                    # Judged by what arrives, not the label: a website's page has no
                    # events (the AssertionError below), Anthropic's answer has them.
                    log.warning("The relay's answer isn't labelled as an event stream")
                try:
                    message = stream.get_final_message()
                except AssertionError:
                    # The SDK's own check: the stream ended without a message.
                    if self._relay:
                        raise _relay_did_not_forward(self._relay) from None
                    raise ProviderError("malformed", "Claude's answer arrived incomplete") from None
        except anthropic.APIError as exc:
            raise _map_error(exc, self._relay) from None
        # Once the response has started, the SDK lets transport errors through
        # unwrapped (a Wi-Fi change or sleep in the middle of a long answer).
        except httpx2.TimeoutException:
            raise ProviderError("timeout", "Claude did not answer in time; try again") from None
        except httpx2.HTTPError:
            where = f"your relay ({self._relay})" if self._relay else "Anthropic"
            raise ProviderError("network", f"Lost the connection to {where}; try again") from None

        if message.stop_reason == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None) if details else None
            raise ProviderError(
                "refused",
                "Claude declined to answer this screen"
                + (f" (safety category: {category})" if category else ""),
            )
        if message.stop_reason == "max_tokens":
            raise ProviderError("truncated", "Claude's answer was cut off; try fewer questions")
        text = "".join(b.text for b in message.content if getattr(b, "type", None) == "text")
        if not text.strip():
            raise ProviderError("malformed", "Claude returned no answer")
        usage = getattr(message, "usage", None)
        iterations = getattr(usage, "iterations", None) or []
        return SolveResult(
            text=text,
            model=getattr(message, "model", model) or model,
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            fallback_used=any(getattr(i, "type", "") == "fallback_message" for i in iterations),
        )


def _cant_reach(relay: str | None) -> str:
    if relay:
        return f"Can't reach your relay ({relay}); check it's running and its address"
    return "Can't reach Anthropic; check your connection"


def _map_error(exc: anthropic.APIError, relay: str | None = None) -> ProviderError:
    """Peek's error for *exc*; through a relay (*relay*: its host), marked
    relay_failed when Anthropic certainly never answered (Settings → Relay → Fall
    back may then send the request straight to Anthropic)."""
    error = _classify(exc, relay)
    if relay and _never_reached_anthropic(exc):
        error.relay_failed = True
    return error


def _never_reached_anthropic(exc: anthropic.APIError) -> bool:
    """Certainly never passed on to Anthropic, so sending it straight there can't be
    paid for twice: no connection to the relay at all (refused, DNS, TLS, connect
    timeout), or the relay answered for itself before forwarding (a 3xx/4xx without
    Anthropic's error body: its website, a redirect, its own 404/413/429). Not: a
    connection lost after the request went out, any 5xx (a gateway timing out while
    Anthropic works), an error inside a stream that had started (2xx)."""
    cause = exc.__cause__ or exc.__context__
    if isinstance(exc, anthropic.APITimeoutError):
        return isinstance(cause, httpx2.ConnectTimeout)
    if isinstance(exc, anthropic.APIConnectionError):
        return isinstance(cause, httpx2.ConnectError)
    if isinstance(exc, anthropic.APIResponseValidationError):
        return True  # not even JSON: its website
    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code < 300 or exc.status_code >= 500:
            return False
        body = exc.body if isinstance(exc.body, dict) else None
        return not (body and body.get("type") == "error")
    return False


def _classify(exc: anthropic.APIError, relay: str | None = None) -> ProviderError:
    """Most specific first. Messages are Peek's own copy, never the server body.
    *relay*: the relay's host when requests go through one (Settings → Relay)."""
    if isinstance(exc, anthropic.APITimeoutError):
        return ProviderError("timeout", "Claude did not answer in time; try again")
    if isinstance(exc, anthropic.APIConnectionError):
        return ProviderError("network", _cant_reach(relay))
    if relay and _not_from_anthropic(exc):
        # A relay that doesn't pass this request on: its website answered instead.
        log.warning("The relay answered for itself (%s)", type(exc).__name__)
        return _relay_did_not_forward(relay)
    if isinstance(exc, anthropic.AuthenticationError):
        return ProviderError("bad_key", "Anthropic rejected the API key")
    if isinstance(exc, anthropic.PermissionDeniedError):
        return ProviderError("permission", "This API key may not use that model")
    if isinstance(exc, anthropic.NotFoundError):
        return ProviderError("model_unavailable", "That model isn't available to this API key")
    if isinstance(exc, anthropic.PaymentRequiredError):
        return ProviderError("no_credit", "Your Anthropic account is out of credit")
    if isinstance(
        exc, anthropic.EnforcedSpendLimitReachedError | anthropic.ContractSpendLimitReachedError
    ):
        return ProviderError("spend_limit", "Your Anthropic spend limit has been reached")
    if isinstance(exc, anthropic.RateLimitError):
        retry_after = None
        with contextlib.suppress(TypeError, ValueError, AttributeError):
            retry_after = float(exc.response.headers.get("retry-after"))
        return ProviderError(
            "rate_limited",
            "Anthropic rate limit reached; try again shortly",
            retry_after=retry_after,
        )
    if isinstance(exc, anthropic.OverloadedError):
        return ProviderError("overloaded", "Claude is overloaded right now; try again")
    if isinstance(exc, anthropic.BadRequestError):
        message = str(getattr(exc, "message", "") or "").lower()
        if "credit balance" in message:
            return ProviderError("no_credit", "Your Anthropic account is out of credit")
        if "spend limit" in message:
            return ProviderError("spend_limit", "Your Anthropic spend limit has been reached")
        if "image" in message and (
            "downsized" in message or "too large" in message or "exceed" in message
        ):
            return ProviderError("image_too_large", "The screenshot was too large for Claude")
        log.warning("Anthropic rejected the request (400, type %s)", getattr(exc, "type", None))
        return ProviderError("failed", "Anthropic rejected the request; see the log")
    if isinstance(exc, anthropic.APIStatusError) and exc.status_code >= 500:
        return ProviderError("server", "Anthropic had a server error; try again")
    # Errors sent as an event inside a 200 stream carry only their type.
    error_type = getattr(exc, "type", None)
    if error_type == "overloaded_error":
        return ProviderError("overloaded", "Claude is overloaded right now; try again")
    if error_type == "rate_limit_error":
        return ProviderError("rate_limited", "Anthropic rate limit reached; try again shortly")
    if error_type == "api_error":
        return ProviderError("server", "Anthropic had a server error; try again")
    status = getattr(exc, "status_code", None)
    log.warning("Unexpected Anthropic error %s (status %s)", type(exc).__name__, status)
    return ProviderError("failed", "Claude request failed; see the log")


def _relay_did_not_forward(relay: str) -> ProviderError:
    return ProviderError(
        "relay",
        f"Your relay ({relay}) didn't pass the request on to Anthropic; "
        "check its address in Settings → Relay",
        relay_failed=True,
    )


def _not_from_anthropic(exc: anthropic.APIError) -> bool:
    """An error answer that can't be Anthropic's: a web page on a 3xx/4xx (the
    relay's website), or a 404/405 without Anthropic's error body (a route the relay
    doesn't forward). Anthropic's own error body, and gateway errors (5xx, 408, 413,
    429, e.g. Cloudflare in front of Anthropic), keep their usual meaning."""
    if isinstance(exc, anthropic.APIResponseValidationError):
        return True
    if not isinstance(exc, anthropic.APIStatusError):
        return False
    body = exc.body if isinstance(exc.body, dict) else None
    if body and body.get("type") == "error":
        return False  # Anthropic's own error, whatever the Content-Type
    if exc.status_code >= 500 or exc.status_code in (408, 413, 429):
        return False
    content_type = str(exc.response.headers.get("content-type", ""))
    if "json" not in content_type and "event-stream" not in content_type:
        return True
    return exc.status_code in (404, 405)
