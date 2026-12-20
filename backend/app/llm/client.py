"""Async LLM client — Groq primary, fallback_client secondary, Ollama offline fallback."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import re
import shutil
import subprocess
import time
from collections.abc import Callable

import httpx

from app.common.background_work import in_background
from app.llm.priority_gate import BACKGROUND, FOREGROUND, PriorityGate

logger = logging.getLogger(__name__)

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
# gpt-oss-120b is the production default (llama-3.3-70b-versatile was deprecated by
# Groq 2026-06-30). It's a reasoning model, so __init__ auto-derives its
# reasoning_effort via reasoning_params_for_model() unless the caller passes params.
GROQ_DEFAULT_MODEL = "openai/gpt-oss-120b"
# A budget under this share of its limit counts as low: tokens start to pace,
# requests start to warn.
LOW_BUDGET_FRACTION = 0.20
OLLAMA_DEFAULT_URL = "http://localhost:11434"
OLLAMA_DEFAULT_MODEL = "llama3.2"


def reasoning_params_for_model(model: str) -> dict | None:
    """Extra Groq body params a given model needs, or None for plain instruct models.

    gpt-oss models are reasoning models: at the default effort they spend the
    entire ``max_completion_tokens`` budget on hidden reasoning tokens and return
    empty ``content``. Pinning ``reasoning_effort="low"`` (the floor Groq accepts —
    only low/medium/high are valid) keeps reasoning small enough that the JSON
    payload actually gets emitted. Setting this also flips the client to send
    ``max_completion_tokens`` instead of ``max_tokens`` (see ``_call_groq``).
    """
    if "gpt-oss" in model:
        return {"reasoning_effort": "low"}
    return None


def _parse_reset_duration(s: str) -> float:
    """Parse a Groq x-ratelimit-reset-* header, e.g. '500ms', '1m30s', '2h24m0s' → seconds."""
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?(?:(\d+)ms)?", s.strip())
    if m is None:
        return 0.0
    hours, minutes, seconds, millis = (float(g or 0) for g in m.groups())
    return hours * 3600 + minutes * 60 + seconds + millis / 1000


def _format_wait(seconds: float) -> str:
    """Seconds → '14m' or '2h24m', rounded up so a wait never reads as 0m."""
    hours, minutes = divmod(math.ceil(seconds / 60), 60)
    return f"{hours}h{minutes}m" if hours else f"{minutes}m"


class LLMError(Exception):
    """Raised when all LLM backends fail."""

    def __init__(self, message: str, attempts: list[dict] | None = None) -> None:
        super().__init__(message)
        self.attempts = attempts or []


class LLMQuotaExceededError(LLMError):
    """TT's own day-budget refusal — no request was sent."""


class LLMClient:
    def __init__(
        self,
        groq_api_key: str | None = None,
        groq_model: str = GROQ_DEFAULT_MODEL,
        timeout: float = 30.0,
        max_retries_429: int = 3,
        max_retry_after_s: float = 10.0,
        ollama_url: str = OLLAMA_DEFAULT_URL,
        ollama_model: str = OLLAMA_DEFAULT_MODEL,
        groq_extra_body_params: dict | None = None,
        on_call: Callable[[dict], None] | None = None,
        fallback_client: LLMClient | None = None,
        usage_ledger=None,
        allow_fallback: bool = False,
        tokens_per_day_limit: int = 200_000,
        requests_per_day_limit: int = 100,
    ) -> None:
        self.groq_api_key = groq_api_key
        self.groq_model = groq_model
        self.timeout = timeout
        self.max_retries_429 = max_retries_429
        self.max_retry_after_s = max_retry_after_s
        self.ollama_url = ollama_url
        self.ollama_model = ollama_model
        # Derive reasoning params from the model when the caller didn't pass any, so
        # a model-only construction (e.g. LLMClient(groq_model=settings.llm_model))
        # still gets reasoning_effort=low for gpt-oss instead of burning the whole
        # completion budget on reasoning and returning empty content. An explicit
        # value (including {}) is respected as-is.
        self.groq_extra_body_params = (
            groq_extra_body_params if groq_extra_body_params is not None else reasoning_params_for_model(groq_model)
        )
        self.on_call = on_call
        self.fallback_client = fallback_client
        self.allow_fallback = allow_fallback
        self.last_provider: str | None = None
        # Metadata of the most recent successful completion. finish_reason=="length"
        # means the content was cut off at the completion-token cap — callers that
        # parse the content as JSON use this to distinguish truncation from junk.
        self.last_finish_reason: str | None = None
        self.last_usage: dict = {}
        # Rate-limit visibility (GET /api/llm/rate-limit): headers from the most
        # recent Groq response (success or 429), the most recent 429, and an
        # optional persistent token tally (the daily cap has no header).
        self.last_rate_limits: dict | None = None
        self.last_429: dict | None = None
        self.usage_ledger = usage_ledger
        self.tokens_per_day_limit = tokens_per_day_limit
        self.requests_per_day_limit = requests_per_day_limit
        # Health tracking — consecutive Groq failures and last error detail.
        self.consecutive_primary_failures: int = 0
        self.last_primary_error: dict | None = None
        self._next_call_at: float = 0.0
        # Monotonic instant the next request refills, set when Groq says none are left.
        self._requests_refill_at: float = 0.0
        self._gate: PriorityGate | None = None
        self._gate_loop: asyncio.AbstractEventLoop | None = None
        self._groq_call_delay: float = 0.0
        self._last_429_at: float = 0.0

    def _admission_gate(self) -> PriorityGate:
        """The gate for the running event loop.

        One per loop because its events bind to the loop that first awaits
        them; the app has one loop, but a client can outlive a test's loop.
        """
        loop = asyncio.get_running_loop()
        if self._gate is None or self._gate_loop is not loop:
            self._gate = PriorityGate(ready_at=lambda: self._next_call_at)
            self._gate_loop = loop
        return self._gate

    def _fire_callback(
        self,
        *,
        provider: str,
        model: str,
        latency_ms: int,
        status: str | int,
        prompt: str = "",
        response_text: str | None = None,
        error: str | None = None,
        rate_limits: dict | None = None,
        is_fallback: bool = False,
    ) -> None:
        if self.on_call is None:
            return
        info: dict = {
            "timestamp": time.time(),
            "provider": provider,
            "model": model,
            "latency_ms": latency_ms,
            "status": status,
            "is_fallback": is_fallback,
        }
        if prompt:
            info["prompt_preview"] = prompt[:80]
        if response_text is not None:
            info["response_preview"] = response_text[:200]
        if error is not None:
            info["error"] = error
        if rate_limits is not None:
            info["rate_limits"] = rate_limits
        if self.groq_extra_body_params and "reasoning_effort" in self.groq_extra_body_params:
            info["reasoning_effort"] = self.groq_extra_body_params["reasoning_effort"]
        self.on_call(info)

    @staticmethod
    def _make_attempt(provider: str, model: str, status: str | int, error: str, latency_ms: int) -> dict:
        return {"provider": provider, "model": model, "status": status, "error": error, "latency_ms": latency_ms}

    def _update_health_after_groq(
        self, *, success: bool, status: str | int | None = None, message: str | None = None
    ) -> None:
        if success:
            self.consecutive_primary_failures = 0
            self.last_primary_error = None
        else:
            self.consecutive_primary_failures += 1
            self.last_primary_error = {
                "status": status,
                "message": message,
                "at": time.time(),
            }

    async def complete(
        self,
        prompt: str,
        system_prompt: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        *,
        now: float | None = None,
        call_site: str = "",
    ) -> str:
        """Try Groq, then fallback_client, then Ollama; raise LLMError if all fail.

        ``now`` feeds ONLY the day-budget refusal (so tests can pin an absolute
        instant); pacing and 429 timestamps always use the real clock.

        ``call_site`` is the ledger label for the route that made this call
        (bead 6zzu2 Stage 2) — see ``app.llm.call_sites.CallSite``. The default
        ``""`` writes ``-`` to the ledger, so legacy callers keep working; the
        ``check_llm_call_sites.py`` gate ensures product code never relies on
        that default. The label is forwarded to the fallback client too — the
        fallback is the SAME route, not a new one.
        """
        if not self.groq_api_key:
            raise LLMError("No GROQ_API_KEY configured")

        attempts: list[dict] = []

        try:
            return await self._call_groq(
                prompt,
                system_prompt=system_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                now=now,
                call_site=call_site,
            )
        except LLMError as e:
            attempts.extend(e.attempts)
            if not self.allow_fallback:
                raise
            logger.warning("Groq failed, trying fallback: %s", e)
            if self.fallback_client is not None:
                try:
                    result = await self.fallback_client.complete(
                        prompt,
                        system_prompt=system_prompt,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        call_site=call_site,
                    )
                except LLMError as fe:
                    attempts.extend(fe.attempts)
                    logger.warning("Fallback client also failed: %s", fe)
                else:
                    # Mirror the winning client's metadata so callers reading
                    # last_provider/last_finish_reason see the response they got.
                    self.last_provider = getattr(self.fallback_client, "last_provider", None)
                    self.last_finish_reason = getattr(self.fallback_client, "last_finish_reason", None)
                    self.last_usage = getattr(self.fallback_client, "last_usage", None) or {}
                    return result

        try:
            return await self._call_ollama(
                prompt,
                max_tokens,
                system_prompt=system_prompt,
                temperature=temperature,
                is_fallback=True,
            )
        except LLMError as e:
            attempts.extend(e.attempts)
            logger.warning("Ollama also failed: %s", e)

        msgs = "; ".join(f"{a['provider']}: {a['error']}" for a in attempts)
        raise LLMError(f"All LLM backends failed: {msgs}", attempts)

    async def _call_groq(
        self,
        prompt: str,
        system_prompt: str | None,
        temperature: float,
        max_tokens: int,
        now: float | None = None,
        call_site: str = "",
    ) -> str:
        headers = {
            "Authorization": f"Bearer {self.groq_api_key}",
            "Content-Type": "application/json",
        }
        messages: list[dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        body: dict = {
            "model": self.groq_model,
            "messages": messages,
            "temperature": temperature,
        }
        if self.groq_extra_body_params:
            body.update(self.groq_extra_body_params)
            if "max_completion_tokens" not in body:
                body["max_completion_tokens"] = max_tokens
        else:
            body["max_tokens"] = max_tokens

        if self.usage_ledger is not None:
            status = self.usage_ledger.budget(
                tokens_limit=self.tokens_per_day_limit,
                requests_limit=self.requests_per_day_limit,
                now=now,
            )
            if status.exceeded:
                if status.exceeded == "tokens per day":
                    used, limit = status.tokens_used, status.tokens_limit
                else:
                    used, limit = status.requests_used, status.requests_limit
                # Deliberately avoids the "rate-limited"/"Ollama" substrings the
                # pipeline backoff retries on: a day-budget wall cannot be retried.
                raise LLMQuotaExceededError(
                    f"Daily Groq budget exhausted: {status.exceeded} "
                    f"({used:,} of {limit:,}); full budget restored in {_format_wait(status.reset_in_s)}"
                )

        # One call at a time, foreground first (tunatale-rwkz.3): see
        # app/llm/priority_gate.py for why a shared timestamp was not enough.
        gate = self._admission_gate()
        priority = BACKGROUND if in_background() else FOREGROUND
        ticket = gate.ticket()
        async with httpx.AsyncClient(timeout=self.timeout) as http:
            for attempt in range(self.max_retries_429 + 1):
                if self._groq_call_delay > 0 and time.monotonic() - self._last_429_at > 60:
                    self._groq_call_delay = 0.0
                wait = self._next_call_at - time.monotonic()
                if wait > 0:
                    logger.info(
                        "Groq RPM pacing: waiting %.1fs (priority=%s, queued=%d)",
                        wait,
                        "background" if priority == BACKGROUND else "foreground",
                        gate.waiting(),
                    )
                await gate.acquire(priority, ticket)
                try:
                    # Asked after the gate, so callers already queued when the last
                    # request went are refused too.
                    refill_in_s = self._requests_refill_at - time.monotonic()
                    if refill_in_s > 0:
                        raise LLMQuotaExceededError(
                            f"Daily Groq budget exhausted: requests per day (0 of {self.requests_per_day_limit:,} "
                            f"left); next request in {_format_wait(refill_in_s)}"
                        )
                    start = time.monotonic()
                    try:
                        response = await http.post(GROQ_API_URL, headers=headers, json=body)
                    except httpx.TransportError as err:
                        # TransportError covers timeout AND connect/read/protocol errors
                        # (network down, DNS failure, connection refused). All must raise
                        # LLMError so complete()'s fallback chain engages — a raw
                        # ConnectError would escape it entirely.
                        latency_ms = int((time.monotonic() - start) * 1000)
                        if isinstance(err, httpx.TimeoutException):
                            status: str = "timeout"
                            msg = f"Groq timed out after {self.timeout}s"
                        else:
                            status = "connect_error"
                            msg = f"Groq transport error: {err}"
                        self._fire_callback(
                            provider="groq",
                            model=self.groq_model,
                            latency_ms=latency_ms,
                            status=status,
                            prompt=prompt,
                            error=msg,
                        )
                        self._update_health_after_groq(success=False, status=status, message=msg)
                        raise LLMError(
                            msg, [self._make_attempt("groq", self.groq_model, status, msg, latency_ms)]
                        ) from err
                    latency_ms = int((time.monotonic() - start) * 1000)

                    # Log rate-limit headers
                    rl_tokens_remaining = response.headers.get("x-ratelimit-remaining-tokens", "?")
                    rl_tokens_limit = response.headers.get("x-ratelimit-limit-tokens", "?")
                    rl_requests_remaining = response.headers.get("x-ratelimit-remaining-requests", "?")
                    rl_requests_limit = response.headers.get("x-ratelimit-limit-requests", "?")
                    logger.info(
                        "Groq rate-limit: tokens=%s/%s requests=%s/%s",
                        rl_tokens_remaining,
                        rl_tokens_limit,
                        rl_requests_remaining,
                        rl_requests_limit,
                    )
                    rl_snapshot = self._snapshot_rate_limits(response)
                    if rl_snapshot is not None:
                        self.last_rate_limits = rl_snapshot
                        self._adopt_requests_limit(rl_snapshot["requests_limit"])

                    if response.status_code == 429:
                        if self.usage_ledger is not None:
                            self.usage_ledger.record(0, call_site=call_site)
                        retry_after_raw = response.headers.get("retry-after", "2")
                        try:
                            retry_after = float(retry_after_raw)
                        except ValueError:
                            retry_after = 2.0
                        msg = f"Groq returned 429 Too Many Requests (retry after {retry_after_raw}s)"
                        self.last_429 = {"at": time.time(), "retry_after_s": retry_after}
                        if retry_after <= self.max_retry_after_s:
                            self._last_429_at = time.monotonic()
                            self._groq_call_delay = retry_after
                        if attempt < self.max_retries_429 and retry_after <= self.max_retry_after_s:
                            logger.warning(
                                "Groq 429, retry %d/%d after %.1fs", attempt + 1, self.max_retries_429, retry_after
                            )
                            self._fire_callback(
                                provider="groq",
                                model=self.groq_model,
                                latency_ms=latency_ms,
                                status=429,
                                prompt=prompt,
                                error=msg,
                            )
                            # The gate enforces the wait, so the slot is free for a
                            # foreground call while this one backs off.
                            self._next_call_at = max(self._next_call_at, time.monotonic() + retry_after)
                            continue
                        self._fire_callback(
                            provider="groq",
                            model=self.groq_model,
                            latency_ms=latency_ms,
                            status=429,
                            prompt=prompt,
                            error=msg,
                        )
                        self._update_health_after_groq(success=False, status=429, message=msg)
                        raise LLMError(msg, [self._make_attempt("groq", self.groq_model, 429, msg, latency_ms)])

                    if not response.is_success:
                        if self.usage_ledger is not None:
                            self.usage_ledger.record(0, call_site=call_site)
                        msg = f"Groq returned HTTP {response.status_code}"
                        try:
                            body_text = response.text
                            if body_text:
                                try:
                                    body_json = response.json()
                                    detail = body_json.get("error", {}).get("message", "")
                                    if not detail:
                                        detail = body_text
                                except Exception:
                                    detail = body_text
                                # `detail` is always truthy here (either the parsed
                                # message or the guaranteed-non-empty body_text
                                # fallback) — a non-string message (e.g. a number)
                                # fails the slice and is caught below instead.
                                detail = detail[:200]
                                msg += f" — {detail}"
                        except Exception:
                            pass
                        self._fire_callback(
                            provider="groq",
                            model=self.groq_model,
                            latency_ms=latency_ms,
                            status=response.status_code,
                            prompt=prompt,
                            error=msg,
                        )
                        self._update_health_after_groq(success=False, status=response.status_code, message=msg)
                        raise LLMError(
                            msg, [self._make_attempt("groq", self.groq_model, response.status_code, msg, latency_ms)]
                        )

                    try:
                        data = response.json()
                        content = data["choices"][0]["message"]["content"]
                        content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
                    except (ValueError, KeyError, IndexError, TypeError) as err:
                        # 2xx with an unexpected body (non-JSON, missing keys, null
                        # content) must raise LLMError, not escape as a decode/key
                        # error, so the fallback chain engages.
                        if self.usage_ledger is not None:
                            # The response arrived, so Groq counted it against RPD —
                            # unparseable to us is still spent.
                            self.usage_ledger.record(0, call_site=call_site)
                        msg = "Groq returned malformed response body"
                        self._fire_callback(
                            provider="groq",
                            model=self.groq_model,
                            latency_ms=latency_ms,
                            status="malformed",
                            prompt=prompt,
                            error=msg,
                        )
                        self._update_health_after_groq(success=False, status="malformed", message=msg)
                        raise LLMError(
                            msg, [self._make_attempt("groq", self.groq_model, "malformed", msg, latency_ms)]
                        ) from err
                    self.last_provider = "groq"
                    self.last_finish_reason = data["choices"][0].get("finish_reason")
                    self.last_usage = data.get("usage") or {}
                    total_tokens = self.last_usage.get("total_tokens")
                    if self.usage_ledger is not None:
                        prompt_tokens = self.last_usage.get("prompt_tokens")
                        completion_tokens = self.last_usage.get("completion_tokens")
                        usage_details = self.last_usage.get("completion_tokens_details") or {}
                        reasoning_tokens = usage_details.get("reasoning_tokens")
                        # Missing or non-int split fields degrade to None (unknown),
                        # never 0 — same guard pattern as total_tokens above.
                        self.usage_ledger.record(
                            total_tokens if isinstance(total_tokens, int) else 0,
                            prompt_tokens=prompt_tokens if isinstance(prompt_tokens, int) else None,
                            completion_tokens=completion_tokens if isinstance(completion_tokens, int) else None,
                            reasoning_tokens=reasoning_tokens if isinstance(reasoning_tokens, int) else None,
                            call_site=call_site,
                        )
                    if self.last_finish_reason == "length":
                        logger.warning(
                            "Groq response truncated at the completion-token cap (finish_reason=length, cap=%s)",
                            body.get("max_completion_tokens") or body.get("max_tokens"),
                        )
                    self._update_health_after_groq(success=True)
                    logger.info("Groq success: model=%s latency=%dms", self.groq_model, latency_ms)

                    if self.on_call:
                        _rl: dict = {}
                        if rl_tokens_remaining.isdigit():
                            _rl["tokens_remaining"] = int(rl_tokens_remaining)
                        if rl_tokens_limit.isdigit():
                            _rl["tokens_limit"] = int(rl_tokens_limit)
                        if rl_requests_remaining.isdigit():
                            _rl["requests_remaining"] = int(rl_requests_remaining)
                        if rl_requests_limit.isdigit():
                            _rl["requests_limit"] = int(rl_requests_limit)
                        self._fire_callback(
                            provider="groq",
                            model=self.groq_model,
                            latency_ms=latency_ms,
                            status="success",
                            prompt=prompt,
                            response_text=content,
                            rate_limits=_rl if _rl else None,
                        )

                    # Proactive pacing. Requests never wait on a day budget (see
                    # _request_pacing_delay); tokens refill every minute, so they do.
                    proactive_delay = self._request_pacing_delay(rl_snapshot)

                    rem_tok_raw = response.headers.get("x-ratelimit-remaining-tokens", "")
                    rst_tok_raw = response.headers.get("x-ratelimit-reset-tokens", "")
                    lim_tok_raw = response.headers.get("x-ratelimit-limit-tokens", "")
                    if rem_tok_raw.isdigit() and rst_tok_raw and lim_tok_raw.isdigit():
                        rem_tok = int(rem_tok_raw)
                        rst_tok_s = _parse_reset_duration(rst_tok_raw)
                        lim_tok = int(lim_tok_raw)
                        if rem_tok == 0 and rst_tok_s > 0:
                            proactive_delay = max(proactive_delay, rst_tok_s)
                        elif rem_tok > 0 and rst_tok_s > 0 and lim_tok > 0 and rem_tok < lim_tok * LOW_BUDGET_FRACTION:
                            tokens_per_call = body.get("max_completion_tokens") or body.get("max_tokens") or max_tokens
                            calls_left = max(rem_tok / max(tokens_per_call, 1), 1.0)
                            tok_delay = rst_tok_s / calls_left
                            proactive_delay = max(proactive_delay, tok_delay)

                    if proactive_delay > 0.5:
                        logger.info(
                            "Groq proactive pacing: req=%s/%s tok=%s/%s → %.2fs delay",
                            rl_requests_remaining,
                            response.headers.get("x-ratelimit-reset-requests", "?"),
                            rem_tok_raw,
                            rst_tok_raw,
                            proactive_delay,
                        )
                    delay = max(self._groq_call_delay, proactive_delay)
                    self._next_call_at = time.monotonic() + delay
                    return content
                finally:
                    gate.release()

        raise LLMError("Groq call loop exhausted", [])  # pragma: no cover

    def _adopt_requests_limit(self, limit: int | None) -> None:
        """Take the day's request limit from the header; the setting is only a first guess.

        Groq cut this model from 1,000 to 100 requests a day between 2026-08-13 and
        2026-12-19 without a word, and TT's own ledger went on allowing 1,000.
        """
        if limit and limit != self.requests_per_day_limit:
            logger.warning(
                "Groq allows %d requests a day for %s, not the %d TT assumed; using Groq's number",
                limit,
                self.groq_model,
                self.requests_per_day_limit,
            )
            self.requests_per_day_limit = limit

    def _request_pacing_delay(self, snapshot: dict | None) -> float:
        """Seconds the next call must wait for the REQUEST budget: 0 unless it is empty.

        The reset header is the time until the budget is FULL again, so it grows with
        every call: 100 a day reads 14m24s after one call and 57m36s after four.
        Spreading what is left over that time made each call wait longer than the last
        with 96% unspent (tunatale-hx93). So a low budget warns, and an empty one
        refuses until a request refills, so that callers fall back rather than sleep.
        """
        if snapshot is None or snapshot["requests_remaining"] is None or snapshot["requests_reset_s"] is None:
            return 0.0
        remaining, reset_s = snapshot["requests_remaining"], snapshot["requests_reset_s"]
        limit = snapshot["requests_limit"] or self.requests_per_day_limit
        if remaining < limit * LOW_BUDGET_FRACTION:
            logger.warning(
                "Groq request budget low: %d of %d left, full again in %s", remaining, limit, _format_wait(reset_s)
            )
        if remaining > 0:
            return 0.0
        refill_s = reset_s / limit
        if refill_s <= self.max_retry_after_s:
            return refill_s
        self._requests_refill_at = time.monotonic() + refill_s
        return 0.0

    @staticmethod
    def _snapshot_rate_limits(response: httpx.Response) -> dict | None:
        """Parse Groq rate-limit headers (present on 2xx AND 429) into a snapshot.

        Header semantics per Groq docs: *-requests is the daily request window,
        *-tokens is the per-minute token window. Returns None when the response
        carries no rate-limit headers at all (e.g. a 5xx) so a real snapshot is
        never clobbered by an empty one.
        """
        headers = response.headers

        def _int(name: str) -> int | None:
            value = headers.get(name, "")
            return int(value) if value.isdigit() else None

        def _reset(name: str) -> float | None:
            value = headers.get(name, "")
            seconds = _parse_reset_duration(value) if value else 0.0
            return seconds if seconds > 0 else None

        snapshot = {
            "requests_limit": _int("x-ratelimit-limit-requests"),
            "requests_remaining": _int("x-ratelimit-remaining-requests"),
            "requests_reset_s": _reset("x-ratelimit-reset-requests"),
            "tokens_limit": _int("x-ratelimit-limit-tokens"),
            "tokens_remaining": _int("x-ratelimit-remaining-tokens"),
            "tokens_reset_s": _reset("x-ratelimit-reset-tokens"),
        }
        if all(v is None for v in snapshot.values()):
            return None
        return {"captured_at": time.time(), **snapshot}

    async def probe_rate_limits(self) -> dict | None:
        """Fire a minimal Groq request purely to refresh rate-limit headers.

        Deliberately bypasses complete()'s fallback chain: a probe must never
        cascade into Ollama, and even a 429 refreshes the snapshot (the headers
        are captured before the error is raised).
        """
        with contextlib.suppress(LLMError):
            await self._call_groq("ping", system_prompt=None, temperature=0.0, max_tokens=1)
        return self.last_rate_limits

    async def _start_ollama(self) -> bool:  # pragma: no cover
        """Try to start 'ollama serve' in the background. Returns True if started."""
        if shutil.which("ollama") is None:
            logger.warning("ollama binary not found in PATH")
            return False
        try:
            subprocess.Popen(
                ["ollama", "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            logger.info("Started 'ollama serve', waiting for it to be ready...")
            for _ in range(20):  # up to 10s
                await asyncio.sleep(0.5)
                try:
                    async with httpx.AsyncClient(timeout=2.0) as http:
                        resp = await http.get(f"{self.ollama_url}/api/tags")
                        if resp.is_success:
                            logger.info("Ollama is ready")
                            return True
                except Exception:
                    pass
            logger.warning("Ollama started but not ready after 10s")
            return False
        except OSError as e:
            logger.warning("Failed to start ollama: %s", e)
            return False

    async def _call_ollama(
        self,
        prompt: str,
        max_tokens: int,
        system_prompt: str | None = None,
        temperature: float = 0.7,
        is_fallback: bool = False,
    ) -> str:
        body: dict = {
            "model": self.ollama_model,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        if system_prompt:
            body["system"] = system_prompt

        start = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as http:
                response = await http.post(f"{self.ollama_url}/api/generate", json=body)
        except httpx.ConnectError:
            if await self._start_ollama():  # pragma: no cover
                start = time.monotonic()  # pragma: no cover
                try:  # pragma: no cover
                    async with httpx.AsyncClient(timeout=self.timeout) as http:  # pragma: no cover
                        response = await http.post(f"{self.ollama_url}/api/generate", json=body)  # pragma: no cover
                except (httpx.ConnectError, httpx.TimeoutException) as err:  # pragma: no cover
                    latency_ms = int((time.monotonic() - start) * 1000)  # pragma: no cover
                    status = (
                        "timeout" if isinstance(err, httpx.TimeoutException) else "connect_error"
                    )  # pragma: no cover
                    msg = f"Ollama {status} at {self.ollama_url} (after auto-start)"  # pragma: no cover
                    self._fire_callback(
                        provider="ollama",
                        model=self.ollama_model,
                        latency_ms=latency_ms,  # pragma: no cover
                        status=status,
                        prompt=prompt,
                        error=msg,
                        is_fallback=is_fallback,
                    )
                    raise LLMError(
                        msg, [self._make_attempt("ollama", self.ollama_model, status, msg, latency_ms)]
                    ) from err  # pragma: no cover
            else:
                latency_ms = int((time.monotonic() - start) * 1000)
                msg = f"Ollama connection refused at {self.ollama_url} (auto-start failed)"
                self._fire_callback(
                    provider="ollama",
                    model=self.ollama_model,
                    latency_ms=latency_ms,
                    status="connect_error",
                    prompt=prompt,
                    error=msg,
                    is_fallback=is_fallback,
                )
                raise LLMError(
                    msg, [self._make_attempt("ollama", self.ollama_model, "connect_error", msg, latency_ms)]
                ) from None
        except httpx.TimeoutException as err:
            latency_ms = int((time.monotonic() - start) * 1000)
            msg = f"Ollama timed out after {self.timeout}s"
            self._fire_callback(
                provider="ollama",
                model=self.ollama_model,
                latency_ms=latency_ms,
                status="timeout",
                prompt=prompt,
                error=msg,
                is_fallback=is_fallback,
            )
            raise LLMError(msg, [self._make_attempt("ollama", self.ollama_model, "timeout", msg, latency_ms)]) from err
        except httpx.TransportError as err:
            # Read/protocol errors (not connect — that auto-starts above — nor
            # timeout) must also raise LLMError, not escape uncaught.
            latency_ms = int((time.monotonic() - start) * 1000)
            msg = f"Ollama transport error at {self.ollama_url}: {err}"
            self._fire_callback(
                provider="ollama",
                model=self.ollama_model,
                latency_ms=latency_ms,
                status="connect_error",
                prompt=prompt,
                error=msg,
                is_fallback=is_fallback,
            )
            raise LLMError(
                msg, [self._make_attempt("ollama", self.ollama_model, "connect_error", msg, latency_ms)]
            ) from err

        latency_ms = int((time.monotonic() - start) * 1000)

        if not response.is_success:
            msg = f"Ollama returned HTTP {response.status_code}"
            self._fire_callback(
                provider="ollama",
                model=self.ollama_model,
                latency_ms=latency_ms,
                status=response.status_code,
                prompt=prompt,
                error=msg,
                is_fallback=is_fallback,
            )
            raise LLMError(
                msg, [self._make_attempt("ollama", self.ollama_model, response.status_code, msg, latency_ms)]
            )

        try:
            data = response.json()
            result = data["response"].strip()
        except (ValueError, KeyError, IndexError, TypeError) as err:
            msg = "Ollama returned malformed response body"
            self._fire_callback(
                provider="ollama",
                model=self.ollama_model,
                latency_ms=latency_ms,
                status="malformed",
                prompt=prompt,
                error=msg,
                is_fallback=is_fallback,
            )
            raise LLMError(
                msg, [self._make_attempt("ollama", self.ollama_model, "malformed", msg, latency_ms)]
            ) from err
        logger.info("Ollama success: model=%s latency=%dms", self.ollama_model, latency_ms)
        self.last_provider = "ollama"
        self.last_finish_reason = None
        self.last_usage = {}
        self._fire_callback(
            provider="ollama",
            model=self.ollama_model,
            latency_ms=latency_ms,
            status="success",
            prompt=prompt,
            response_text=result,
            is_fallback=is_fallback,
        )
        return result

    async def health(self) -> dict:
        """Return which backends are available."""
        result = {"groq": bool(self.groq_api_key), "ollama": False}
        try:
            async with httpx.AsyncClient(timeout=3.0) as http:
                response = await http.get(f"{self.ollama_url}/api/tags")
                result["ollama"] = response.is_success
        except Exception:
            pass
        return result
