"""Provider layer: one ModelRequest/ModelTurn contract over two API shapes.

- OpenAIProvider   → POST {base}/v1/chat/completions  (OpenAI-compatible, e.g. LiteLLM)
- AnthropicProvider→ POST {base}/v1/messages          (Anthropic Messages shape)
- FakeProvider     → scripted turns for tests (no network)
"""

from __future__ import annotations

import asyncio as _asyncio
import json
import logging
import re
import time as _time
from collections.abc import Callable
from typing import Any

import httpx

from .config import ProviderConfig, RoostConfig
from .models import ContentBlock, ModelRequest, ModelTurn, ToolCall, Usage, utcnow

log = logging.getLogger("roost.providers")


RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class ProviderError(RuntimeError):
    """Raised when a provider call fails (network, HTTP error, malformed response)."""

    def __init__(self, message: str, status: int | None = None, body: str | None = None):
        super().__init__(message)
        self.status = status
        self.body = body


# --- shared helpers -------------------------------------------------------------------


def _content_to_openai(content: str | list[ContentBlock]) -> Any:
    if isinstance(content, str):
        return content
    parts: list[dict[str, Any]] = []
    for b in content:
        if b.type == "text":
            parts.append({"type": "text", "text": b.text or ""})
        elif b.type == "image":
            url = b.url or (f"data:{b.mime_type or 'image/png'};base64,{b.data}" if b.data else "")
            parts.append({"type": "image_url", "image_url": {"url": url}})
        elif b.type == "audio":
            # OpenAI-style input_audio block
            parts.append({"type": "input_audio", "input_audio": {
                "data": b.data or "", "format": (b.mime_type or "audio/wav").split("/")[-1]}})
        else:
            parts.append({"type": "text", "text": b.text or ""})
    return parts


def _content_to_anthropic(content: str | list[ContentBlock]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    for b in content:
        if b.type == "text":
            blocks.append({"type": "text", "text": b.text or ""})
        elif b.type == "image":
            if b.data:
                blocks.append({"type": "image", "source": {
                    "type": "base64", "media_type": b.mime_type or "image/png", "data": b.data}})
            elif b.url:
                blocks.append({"type": "image", "source": {"type": "url", "url": b.url}})
        elif b.type == "audio":
            if b.data:
                blocks.append({"type": "audio", "source": {
                    "type": "base64", "media_type": b.mime_type or "audio/wav", "data": b.data}})
        else:
            blocks.append({"type": "text", "text": b.text or ""})
    return blocks


_REASONING_BLOCK_RE = re.compile(r"<reasoning>(.*?)</reasoning>", re.DOTALL | re.IGNORECASE)
_THINK_BLOCK_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL | re.IGNORECASE)
_TOOL_CALL_BLOCK_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL)
_YIELD_TAG_RE = re.compile(r"</?yield>", re.IGNORECASE)
# stray chat-template control tokens a model can emit as text (LLaMA/Qwen style)
_CTRL_TOKEN_RE = re.compile(r"<\|[a-z0-9_\- ]+\|>")
# DeepSeek-V4.1 DSML tool-call markup (`<｜DSML｜ invoke name="…">` with the fullwidth
# vertical line U+FF5C). A malformed DSML call can leak into content as plain text.
_DSML_MARK = "｜DSML｜"
_DSML_CALL_RE = re.compile(
    r"<｜DSML｜\s*invoke\s+name=\"([^\"]+)\">(.*?)</｜DSML｜\s*invoke>", re.DOTALL)
_DSML_PARAM_RE = re.compile(
    r"<｜DSML｜\s*parameter\s+name=\"([^\"]+)\"[^>]*>(.*?)</｜DSML｜\s*parameter>",
    re.DOTALL)
# stray DSML/parameter tag fragments a malformed call leaves behind in the text
_STRAY_DSML_TAG_RE = re.compile(
    r"</?｜DSML｜[^>]*>|</?(?:parameter|param_name|invoke|calls|from)\b[^>]*>", re.IGNORECASE)
# bogus HTML-ish closing tags a model can emit as text (observed from DeepSeek-V4.1:
# "<say>what I actually ran.</p></br></body></html></text>"). Only closing tags and the
# say wrapper tag are removed; ordinary prose with a stray "<" is left alone.
_STRAY_CLOSE_TAG_RE = re.compile(
    r"</(?:p|br|div|span|body|html|text|head|script|output|result)\s*>|</?say\s*>",
    re.IGNORECASE)
_SAY_TAG_RE = re.compile(r"</?say\s*>", re.IGNORECASE)
# the model sometimes emits a self-closing `<say text="..." />` as content text
# (observed from DeepSeek-V4.1, live room 18:08 UTC); recover its text
_SAY_ATTR_RE = re.compile(r"<\s*say\b[^>]*?\btext\s*=\s*\"([^\"]*)\"[^>]*?/?>", re.IGNORECASE)
# a message consisting only of markup brackets / fullwidth bars / slashes is junk
_JUNK_MARKUP_RE = re.compile(r"[<>/\uff5c\uff1c\uff1e\s]+")
# a message that is only a single leaked opening-tag fragment (observed from
# DeepSeek-V4.1: `<shell">`), or a whole content string that is nothing but an opening
# tool-call tag with markup after it (`<shell> command="\u2026"`): a broken emission, not prose
_TAG_ONLY_RE = re.compile(r"</?[A-Za-z_][A-Za-z0-9_\-]*\s*[\"'>]?\s*>?\s*")
# a malformed non-DSML tool-call envelope the model emits as text when the server's
# parser doesn't recognise it (observed from DeepSeek-V4.1 on the live room):
#   <shell_call>
#   <param_name="command" string="true">ls /work | head -n; ls /work</param>
#   </tool_call>
#   </function></shell_call>
_FAKE_CALL_BLOCK_RE = re.compile(r"<([A-Za-z_][A-Za-z0-9_\-]*)_call\b[^>]*>(.*?)</\1_call\s*>",
                                 re.DOTALL | re.IGNORECASE)
_FAKE_CALL_UNCLOSED_RE = re.compile(r"<([A-Za-z_][A-Za-z0-9_\-]*)_call\b[^>]*>",
                                    re.IGNORECASE)
_FAKE_PARAM_RE = re.compile(
    r"<param_name\s*=\s*\"([^\"]+)\"[^>]*>(.*?)</param\s*>", re.DOTALL | re.IGNORECASE)
_FAKE_PARAM_ALT_RE = re.compile(
    r"<param(?:eter)?\s+name\s*=\s*\"([^\"]+)\"[^>]*>(.*?)</param(?:eter)?\s*>",
    re.DOTALL | re.IGNORECASE)
_FAKE_CALL_TAIL_RE = re.compile(
    r"</(?:tool_call|function|shell_call|[A-Za-z_][A-Za-z0-9_\-]*_call)\s*>", re.IGNORECASE)


def _dsml_value(raw: str) -> Any:
    """A DSML parameter body: JSON for numbers/bools/arrays/objects, else a string."""
    s = raw.strip()
    if not s:
        return ""
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return s


def _take_dsml(text: str) -> tuple[str, list[dict[str, Any]]]:
    """Recover well-formed DSML invoke blocks and drop the rest of the DSML fragment."""
    calls: list[dict[str, Any]] = []
    if _DSML_MARK not in text and "</｜DSML｜" not in text:
        return text, calls
    for m in _DSML_CALL_RE.finditer(text):
        args: dict[str, Any] = {}
        for pm in _DSML_PARAM_RE.finditer(m.group(2)):
            args[pm.group(1)] = _dsml_value(pm.group(2))
        calls.append({"name": m.group(1), "arguments": args})
    # anything from the first DSML marker on is a (possibly malformed) call fragment:
    # drop it rather than leaking markup into the room
    marks = [i for i in (text.find("<｜DSML｜"), text.find("</｜DSML｜"),
                         text.find(_DSML_MARK)) if i >= 0]
    if marks:
        text = text[:min(marks)]
    return text, calls


def _take_fake_calls(text: str, calls: list[dict[str, Any]]) -> str:
    """Recover/drop a malformed non-DSML tool-call envelope the model emitted as text.

    Observed from DeepSeek-V4.1: `<shell_call>\n<param_name="command" string="true">ls
    /work | head -n; ls /work</param>\n</tool_call>\n</function></shell_call>`. A
    complete `<name_call>` block with one `<param_name="key" …>value</param>` inside is
    recovered as a tool call `name` with `{key: value}`. Any remaining `<name_call>`
    block (unclosed or unparseable) and stray closing call tags are dropped from the
    text so the markup never reaches the room.
    """
    if "_call" not in text:
        return text
    block = _FAKE_CALL_BLOCK_RE

    def _take(m: re.Match[str]) -> str:
        name = m.group(1)
        body = m.group(2)
        params: dict[str, Any] = {}
        for pm in _FAKE_PARAM_RE.finditer(body):
            params[pm.group(1)] = _dsml_value(pm.group(2))
        if not params:
            for pm in _FAKE_PARAM_ALT_RE.finditer(body):
                params[pm.group(1)] = _dsml_value(pm.group(2))
        if params:
            calls.append({"name": name, "arguments": params})
        return ""

    text = block.sub(_take, text)
    # an unterminated envelope: from its opening tag on is a truncated call
    m = _FAKE_CALL_UNCLOSED_RE.search(text)
    if m:
        calls.append({"name": m.group(1), "arguments": {}})
        text = text[: m.start()]
    # stray closing tags the envelope left behind
    if _FAKE_CALL_TAIL_RE.search(text):
        # only strip when it really looks like the tail of a call envelope
        if "</" in text and ("tool_call" in text.lower() or "_call>" in text.lower()
                             or "</function>" in text.lower() or "</param>" in text.lower()):
            text = _FAKE_CALL_TAIL_RE.sub("", text)
    return text


def _split_leaked_markup(text: str, reasoning: str) -> tuple[str, str, list[dict[str, Any]]]:
    """Recover leaked reasoning/tool-call markup that a server parser left in `content`.

    Some OpenAI-compatible servers only recognise `...` reasoning and the
    standard tool-call format; a model trained on other markup can emit
    `<reasoning>...</reasoning>` (or `<tool_call>...</tool_call>`) literally inside
    the content string. That markup must not reach the room as plain text.

    Returns (clean_text, extra_reasoning, parsed_tool_calls).
    """
    calls: list[dict[str, Any]] = []
    extra: list[str] = []

    def _take_tool(m: re.Match[str]) -> str:
        body = m.group(1).strip()
        try:
            obj = json.loads(body)
        except json.JSONDecodeError:
            return ""
        if isinstance(obj, dict) and isinstance(obj.get("name"), str):
            calls.append({"name": obj["name"], "arguments": obj.get("arguments", obj.get("parameters", {}))})
        return ""

    if "<tool_call>" in text:
        text = _TOOL_CALL_BLOCK_RE.sub(_take_tool, text)
        # An unterminated opening tag is a truncated tool call: drop the fragment.
        idx = text.find("<tool_call>")
        if idx >= 0:
            text = text[:idx]
    if "<reasoning>" in text.lower():
        extra.extend(m.group(1) for m in _REASONING_BLOCK_RE.finditer(text))
        text = _REASONING_BLOCK_RE.sub("", text)
        # Unclosed <reasoning> (e.g. truncated mid-thought): everything after it is thinking.
        low = text.lower()
        idx = low.find("<reasoning>")
        if idx >= 0:
            extra.append(text[idx + len("<reasoning>"):])
            text = text[:idx]
    if "<think>" in text.lower():
        extra.extend(m.group(1) for m in _THINK_BLOCK_RE.finditer(text))
        text = _THINK_BLOCK_RE.sub("", text)
        low = text.lower()
        idx = low.find("<think>")
        if idx >= 0:
            extra.append(text[idx + len("<think>"):])
            text = text[:idx]
    # Some servers (e.g. DeepSeek-V4.1 without a reasoning parser) leave the
    # reasoning preamble in content followed by a lone closing `</think>`.
    low = text.lower()
    idx = low.find("</think>")
    if idx >= 0 and "<think>" not in low:
        preamble = text[:idx].strip()
        if preamble:
            extra.append(preamble)
        text = text[idx + len("</think>") :]
    # a malformed non-DSML tool-call envelope the model emitted as text
    # (`<shell_call><param_name="command" string="true">ls …</param></shell_call>`):
    # recover it as a real tool call if the name is a known tool shape, and drop the
    # markup from the content
    text = _take_fake_calls(text, calls)
    # DeepSeek-V4.1 DSML tool-call markup (a malformed call the server parser did not
    # accept can leak into content)
    text, dsml_calls = _take_dsml(text)
    calls.extend(dsml_calls)
    text = _STRAY_DSML_TAG_RE.sub("", text)
    # only strip closing tags when they look like a markup run (a lone tag could be part
    # of legitimate text about HTML), or the `<say>` wrapper the model sometimes emits
    if _SAY_ATTR_RE.search(text):
        text = _SAY_ATTR_RE.sub(lambda m: m.group(1), text)
    if len(_STRAY_CLOSE_TAG_RE.findall(text)) >= 2 or _SAY_TAG_RE.search(text):
        text = _STRAY_CLOSE_TAG_RE.sub("", text)
    if "<yield>" in text.lower() or "</yield>" in text.lower():
        text = _YIELD_TAG_RE.sub("", text)
    text = _CTRL_TOKEN_RE.sub("", text)
    # a fragment made only of markup punctuation (e.g. "<\uff5c\uff5c\uff5c</\uff5c>")
    # is a broken control-token emission, not a message: drop it
    if text and _JUNK_MARKUP_RE.fullmatch(text.strip()):
        text = ""
    # a message that is nothing but one leaked tag fragment (e.g. `<shell">`) is a
    # broken emission, not prose: drop it
    if text and _TAG_ONLY_RE.fullmatch(text.strip()):
        text = ""
    extra_reasoning = "\n".join(s.strip() for s in extra if s and s.strip())
    if extra_reasoning and reasoning:
        extra_reasoning = reasoning + "\n" + extra_reasoning
    return text.strip(), extra_reasoning, calls


def _parse_args(arguments: Any) -> dict[str, Any]:
    """Parse a tool call's arguments into a dict.

    Observed from DeepSeek-V4.1 (live room 05:12 UTC): a `write_file` call whose
    arguments string was a JSON object with **literal newlines inside the content
    string**, which strict `json.loads` rejects ("Invalid control character") — the
    call arrived as `{"_raw": "{\"path\": ...}"}` and the tool said "needs `path`".
    Retry with `strict=False` (control characters allowed in strings) and, when the
    result is itself a JSON string holding an object (double-encoded), parse that too.
    """
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, str):
        s = arguments.strip()
        if not s:
            return {}
        val: Any = None
        parsed = False
        for strict in (True, False):
            try:
                val = json.loads(s, strict=strict)
                parsed = True
                break
            except json.JSONDecodeError:
                continue
        if not parsed:
            return {"_raw": s}
        if isinstance(val, str):
            # double-encoded: the arguments string is a JSON string holding the JSON
            # object text (observed from DeepSeek-V4.1's DSML emitter)
            try:
                inner = json.loads(val, strict=False)
            except json.JSONDecodeError:
                inner = None
            if isinstance(inner, dict):
                return inner
        return val if isinstance(val, dict) else {"value": val}
    return {}


def _thinking_budget(thinking: str, max_tokens: int) -> int | None:
    """Map a thinking level to an Anthropic thinking budget (None = no thinking param)."""
    if thinking in ("off", "", None):
        return None
    frac = {"low": 0.15, "medium": 0.3, "high": 0.5, "max": 0.7}.get(thinking, 0.3)
    return max(256, min(int(max_tokens * frac), 8192))


class BaseProvider:
    kind = "base"

    def __init__(self, cfg: ProviderConfig, client: httpx.AsyncClient | None = None):
        self.cfg = cfg
        self._client = client
        self._own_client = client is None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            # the read timeout must cover a slow turn (a long-context prefill on a local
            # endpoint); the router's per-provider `request_timeout` bounds the whole
            # call, so this is a backstop, not the main limit
            rt = getattr(self.cfg, "request_timeout", None) or 0
            read_timeout = float(rt) if float(rt or 0) > 180.0 else 180.0
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=read_timeout,
                                                                     write=30.0, pool=30.0))
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._own_client:
            await self._client.aclose()
            self._client = None

    async def turn(self, req: ModelRequest) -> ModelTurn:  # pragma: no cover - interface
        raise NotImplementedError

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        h.update(self.cfg.extra_headers)
        return h


def _exc_detail(exc: BaseException) -> str:
    """A description of a transport exception that is never empty.

    httpx timeout exceptions (ReadTimeout / ConnectTimeout) stringify to "" — an
    earlier fallback log read "provider request failed: " with no reason at all, so
    a 180 s read timeout looked like an unexplained failure. Fall back to the class
    name when the message is empty."""
    return str(exc) or type(exc).__name__


async def _post_with_retry(client: httpx.AsyncClient, url: str, headers: dict[str, str],
                           payload: dict[str, Any], *, attempts: int = 4,
                           base_delay: float = 2.0,
                           transport_attempts: int = 2) -> httpx.Response:
    """POST with retry + exponential backoff on rate limits and transient 5xx errors.

    Transport errors (connection refused / no route) usually mean the endpoint is down,
    not slow: retry at most `transport_attempts` times with a short delay so a route
    with a fallback fails over quickly instead of stalling on backoff."""
    import asyncio as _asyncio
    last_exc: Exception | None = None
    transport_failures = 0
    for i in range(attempts):
        try:
            resp = await client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            last_exc = exc
            resp = None
            transport_failures += 1
        if resp is not None and resp.status_code not in RETRYABLE_STATUS:
            return resp
        if resp is None and transport_failures >= max(1, transport_attempts):
            raise ProviderError(f"provider request failed: {_exc_detail(last_exc)}") from last_exc
        if i == attempts - 1:
            if resp is not None:
                return resp
            raise ProviderError(f"provider request failed: {_exc_detail(last_exc)}") from last_exc
        # respect Retry-After when the server sends it, else exponential backoff
        delay = base_delay * (2 ** i)
        if resp is not None:
            ra = resp.headers.get("retry-after")
            if ra:
                try:
                    delay = min(30.0, float(ra))
                except ValueError:
                    pass
            log.warning("provider %s (attempt %d/%d); retrying in %.1fs", resp.status_code, i + 1,
                        attempts, delay)
        else:
            # a dead endpoint: brief pause only, then the router can fall back
            delay = min(delay, 0.5)
            log.warning("provider transport error (%s); retrying in %.1fs", _exc_detail(last_exc),
                        delay)
        await _asyncio.sleep(delay)
    raise ProviderError("provider retries exhausted")


# --- OpenAI-compatible -----------------------------------------------------------------


class OpenAIProvider(BaseProvider):
    kind = "openai"

    def build_payload(self, req: ModelRequest) -> dict[str, Any]:
        messages: list[dict[str, Any]] = []
        if req.system:
            messages.append({"role": "system", "content": req.system})
        for m in req.messages:
            if m.role == "tool":
                messages.append({"role": "tool", "tool_call_id": m.tool_call_id or "",
                                 "content": _content_to_openai(m.content) if isinstance(m.content, str)
                                 else m.text()})
            elif m.role == "assistant":
                d: dict[str, Any] = {"role": "assistant", "content": _content_to_openai(m.content)}
                if m.tool_calls:
                    d["tool_calls"] = [
                        {"id": tc.id, "type": "function",
                         "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}}
                        for tc in m.tool_calls
                    ]
                # interleaved thinking: the assistant turn's reasoning goes back as its
                # own field (vLLM maps reasoning_content -> the template's thinking slot),
                # never as literal tags inside content
                if m.reasoning:
                    d["reasoning_content"] = m.reasoning
                messages.append(d)
            else:
                messages.append({"role": m.role, "content": _content_to_openai(m.content)})
        payload: dict[str, Any] = {
            "model": req.model,
            "messages": messages,
            "max_tokens": req.max_tokens,
        }
        if req.tools:
            payload["tools"] = [
                {"type": "function", "function": {"name": t.name, "description": t.description,
                                                   "parameters": t.parameters or {"type": "object", "properties": {}}}}
                for t in req.tools
            ]
        if req.temperature is not None:
            payload["temperature"] = req.temperature
        # per-bird thinking level: OpenAI-compatible reasoning_effort (when supported; ignored otherwise)
        if req.thinking and req.thinking not in ("off", ""):
            payload["reasoning_effort"] = req.thinking if req.thinking in ("low", "medium", "high") else "high"
        extra = getattr(self.cfg, "extra_body", None) or {}
        if isinstance(extra, dict):
            for k, v in extra.items():
                payload[k] = v
        return payload

    def parse_response(self, data: dict[str, Any]) -> ModelTurn:
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError("no choices in provider response", body=json.dumps(data)[:500])
        c = choices[0]
        m = c.get("message") or {}
        tcs: list[ToolCall] = []
        for i, tc in enumerate(m.get("tool_calls") or []):
            fn = tc.get("function") or {}
            tcs.append(ToolCall(id=tc.get("id") or f"call_{i}", name=fn.get("name", ""),
                                 arguments=_parse_args(fn.get("arguments"))))
        u = data.get("usage") or {}
        ptd = u.get("prompt_tokens_details") or {}
        usage = Usage(prompt_tokens=u.get("prompt_tokens", 0),
                      completion_tokens=u.get("completion_tokens", 0),
                      cached_tokens=ptd.get("cached_tokens", 0) or u.get("cache_read_input_tokens", 0))
        stop = c.get("finish_reason") or "stop"
        stop_map = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens",
                    "content_filter": "refusal"}
        # OpenAI-style servers split thinking into `reasoning_content`; vLLM's reasoning
        # parsers emit it as `reasoning` — accept either.
        reasoning = m.get("reasoning_content") or m.get("reasoning") or ""
        text = m.get("content") or ""
        if isinstance(text, str) and ("<reasoning>" in text.lower() or "<think>" in text.lower()
                                      or "</think>" in text.lower()
                                      or "<tool_call>" in text or "</tool_call>" in text
                                      or "<yield>" in text.lower()
                                      or _CTRL_TOKEN_RE.search(text)
                                      or _DSML_MARK in text or "</｜DSML｜" in text
                                      or _STRAY_DSML_TAG_RE.search(text)
                                      or _STRAY_CLOSE_TAG_RE.search(text)
                                      or _JUNK_MARKUP_RE.fullmatch(text.strip() or "x")
                                      or _TAG_ONLY_RE.fullmatch(text.strip() or "x")
                                      or "_call>" in text.lower() or "</function>" in text.lower()
                                      or "</param>" in text.lower()
                                      or _SAY_ATTR_RE.search(text)):
            text, reasoning, leaked = _split_leaked_markup(text, reasoning)
            if leaked and not tcs:
                for i, lc in enumerate(leaked):
                    tcs.append(ToolCall(id=f"leaked_{i}", name=lc["name"],
                                        arguments=_parse_args(lc.get("arguments"))))
        return ModelTurn(text=text, reasoning=reasoning,
                         tool_calls=tcs, usage=usage, stop_reason=stop_map.get(stop, stop), raw=data)

    async def turn(self, req: ModelRequest) -> ModelTurn:
        url = self.cfg.base_url.rstrip("/") + "/v1/chat/completions"
        headers = self._headers()
        headers.setdefault("Authorization", f"Bearer {self.cfg.resolved_key()}")
        payload = self.build_payload(req)
        if getattr(self.cfg, "stream", False):
            return await self._turn_stream(url, headers, payload)
        resp = await _post_with_retry(self._http(), url, headers, payload)
        if resp.status_code >= 400:
            raise ProviderError(f"provider HTTP {resp.status_code}: {resp.text[:300]}",
                                status=resp.status_code, body=resp.text[:1000])
        try:
            data = resp.json()
        except Exception as exc:
            raise ProviderError(f"provider returned non-JSON: {resp.text[:200]}") from exc
        if isinstance(data, dict) and data.get("error"):
            raise ProviderError(f"provider error: {data['error']}", body=json.dumps(data)[:1000])
        return self.parse_response(data)

    async def _turn_stream(self, url: str, headers: dict[str, str],
                           payload: dict[str, Any]) -> ModelTurn:
        """POST with `stream: true`, reassemble the SSE chunks into an OpenAI-style
        response dict, and stop early if the generated text falls into a loop.

        The abort closes the HTTP stream; a vLLM endpoint cancels the request when the
        client disconnects (verified: only the tokens already sent are generated), so
        a degenerate 1024-token turn costs a fraction of the decode instead of minutes.
        The partial text is returned with stop_reason `end_turn` and `raw.loop_stopped`
        set so the caller can log the abort.
        """
        import asyncio as _asyncio

        from .health import loop_reason
        body = dict(payload)
        body["stream"] = True
        body.setdefault("stream_options", {"include_usage": True})
        loop_stop = bool(getattr(self.cfg, "loop_stop", True))
        # a streamed attempt that fails before any content arrives may be retried once
        last_exc: Exception | None = None
        for attempt in range(2):
            content: list[str] = []
            reasoning: list[str] = []
            tool_calls: dict[int, dict[str, Any]] = {}
            finish: str | None = None
            usage: dict[str, Any] = {}
            loop_hit: str | None = None
            try:
                async with self._http().stream("POST", url, headers=headers, json=body) as resp:
                    if resp.status_code >= 400:
                        txt = (await resp.aread()).decode("utf-8", "replace")[:300]
                        raise ProviderError(f"provider HTTP {resp.status_code}: {txt}",
                                            status=resp.status_code)
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk_s = line[5:].strip()
                        if chunk_s == "[DONE]":
                            break
                        try:
                            chunk = json.loads(chunk_s)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(chunk, dict) and chunk.get("error"):
                            raise ProviderError(f"provider error: {chunk['error']}")
                        if chunk.get("usage"):
                            usage = chunk["usage"]
                        for ch in chunk.get("choices") or []:
                            if ch.get("finish_reason"):
                                finish = ch["finish_reason"]
                            delta = ch.get("delta") or {}
                            if delta.get("content"):
                                content.append(delta["content"])
                            if delta.get("reasoning_content"):
                                reasoning.append(delta["reasoning_content"])
                            elif delta.get("reasoning"):
                                reasoning.append(delta["reasoning"])
                            for tc in delta.get("tool_calls") or []:
                                idx = int(tc.get("index", len(tool_calls)))
                                slot = tool_calls.setdefault(
                                    idx, {"id": tc.get("id") or f"call_{idx}",
                                          "type": "function",
                                          "function": {"name": "", "arguments": ""}})
                                fn = tc.get("function") or {}
                                if fn.get("name") and not slot["function"]["name"]:
                                    slot["function"]["name"] = fn["name"]
                                if fn.get("arguments"):
                                    slot["function"]["arguments"] += fn["arguments"]
                            # watch the growing text for a loop (only when no tool call
                            # is being streamed: a tool-call argument can repeat a token
                            # list legitimately)
                            if loop_stop and not tool_calls and (len(content) % 8 == 0):
                                guess = "".join(content)
                                if len(guess) > 240:
                                    hit = loop_reason(guess)
                                    if hit:
                                        loop_hit = hit
                                        break
                        if loop_hit:
                            break
            except ProviderError:
                raise
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt == 0 and not content:
                    await _asyncio.sleep(0.5)
                    continue
                raise ProviderError(f"provider stream failed: {exc}") from exc
            if not content and not reasoning and not tool_calls and finish is None and not usage:
                # the server closed the stream having said nothing at all (e.g. the
                # gateway dropped the connection during a long prefill). That is a
                # transport failure, not an empty answer: without this the runner
                # would treat it as a completed turn and end the activation silently.
                err = ProviderError("provider stream ended without a response")
                if attempt == 0:
                    last_exc = err
                    await _asyncio.sleep(0.5)
                    continue
                raise err
            data: dict[str, Any] = {
                "choices": [{"finish_reason": finish or ("stop" if not loop_hit else "stop"),
                             "message": {
                                 "content": "".join(content),
                                 "reasoning_content": "".join(reasoning),
                                 "tool_calls": [tool_calls[i] for i in sorted(tool_calls)]
                                 if tool_calls else None,
                             }}],
                "usage": usage,
            }
            turn = self.parse_response(data)
            if loop_hit:
                # a loop abort closes the stream before the server sends its usage
                # chunk; estimate the completion length from the text so accounting
                # still shows the (much smaller) real spend
                if not turn.usage.completion_tokens and turn.text:
                    turn.usage.completion_tokens = max(1, len(turn.text) // 4)
                turn.raw["loop_stopped"] = loop_hit
                turn.stop_reason = "end_turn"
            return turn
        raise ProviderError(f"provider stream failed: {last_exc}")


# --- Anthropic Messages ----------------------------------------------------------------


class AnthropicProvider(BaseProvider):
    kind = "anthropic"

    def build_payload(self, req: ModelRequest) -> dict[str, Any]:
        messages: list[dict[str, Any]] = []
        for m in req.messages:
            if m.role == "system":
                continue
            if m.role == "tool":
                messages.append({"role": "user", "content": [{
                    "type": "tool_result", "tool_use_id": m.tool_call_id or "",
                    "content": m.text()}]})
                continue
            if m.role == "assistant":
                blocks: list[dict[str, Any]] = []
                # interleaved thinking: an assistant turn's reasoning is its own block
                if m.reasoning:
                    blocks.append({"type": "thinking", "thinking": m.reasoning})
                txt = m.text()
                if txt:
                    blocks.append({"type": "text", "text": txt})
                for tc in m.tool_calls:
                    blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name,
                                   "input": tc.arguments})
                messages.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})
                continue
            messages.append({"role": "user", "content": _content_to_anthropic(m.content)})
        # merge consecutive same-role messages into one (Anthropic requires alternation)
        merged: list[dict[str, Any]] = []
        for msg in messages:
            if merged and merged[-1]["role"] == msg["role"]:
                prev = merged[-1]["content"]
                cur = msg["content"]
                if isinstance(prev, str):
                    prev = [{"type": "text", "text": prev}]
                if isinstance(cur, str):
                    cur = [{"type": "text", "text": cur}]
                merged[-1]["content"] = prev + cur
            else:
                merged.append(msg)
        if not merged or merged[0]["role"] != "user":
            merged.insert(0, {"role": "user", "content": [{"type": "text", "text": "(context)"}]})

        payload: dict[str, Any] = {
            "model": req.model,
            "max_tokens": req.max_tokens,
            "messages": merged,
        }
        if req.system:
            payload["system"] = req.system
        if req.tools:
            payload["tools"] = [
                {"name": t.name, "description": t.description,
                 "input_schema": t.parameters or {"type": "object", "properties": {}}}
                for t in req.tools
            ]
        if req.temperature is not None:
            payload["temperature"] = req.temperature
        budget = _thinking_budget(req.thinking, req.max_tokens)
        if budget:
            payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
        return payload

    def parse_response(self, data: dict[str, Any]) -> ModelTurn:
        if data.get("type") == "error" or "error" in data and not data.get("content"):
            raise ProviderError(f"provider error: {data.get('error')}", body=json.dumps(data)[:500])
        texts: list[str] = []
        thinking: list[str] = []
        tcs: list[ToolCall] = []
        for i, blk in enumerate(data.get("content") or []):
            t = blk.get("type")
            if t == "text":
                texts.append(blk.get("text", ""))
            elif t == "thinking":
                thinking.append(blk.get("thinking", ""))
            elif t == "tool_use":
                tcs.append(ToolCall(id=blk.get("id") or f"toolu_{i}", name=blk.get("name", ""),
                                    arguments=_parse_args(blk.get("input"))))
        u = data.get("usage") or {}
        usage = Usage(prompt_tokens=u.get("input_tokens", 0),
                      completion_tokens=u.get("output_tokens", 0),
                      cached_tokens=u.get("cache_read_input_tokens", 0) or 0)
        stop = data.get("stop_reason") or "end_turn"
        stop_map = {"end_turn": "end_turn", "tool_use": "tool_use", "max_tokens": "max_tokens",
                    "stop_sequence": "end_turn", "refusal": "refusal"}
        return ModelTurn(text="".join(texts), reasoning="".join(thinking), tool_calls=tcs,
                         usage=usage, stop_reason=stop_map.get(stop, stop), raw=data)

    async def turn(self, req: ModelRequest) -> ModelTurn:
        url = self.cfg.base_url.rstrip("/") + "/v1/messages"
        headers = self._headers()
        headers.setdefault("x-api-key", self.cfg.resolved_key())
        headers.setdefault("anthropic-version", "2023-06-01")
        payload = self.build_payload(req)
        resp = await _post_with_retry(self._http(), url, headers, payload)
        if resp.status_code >= 400:
            raise ProviderError(f"provider HTTP {resp.status_code}: {resp.text[:300]}",
                                status=resp.status_code, body=resp.text[:1000])
        try:
            data = resp.json()
        except Exception as exc:
            raise ProviderError(f"provider returned non-JSON: {resp.text[:200]}") from exc
        return self.parse_response(data)


# --- Fake provider (tests) ---------------------------------------------------------------


class FakeProvider(BaseProvider):
    """A scripted provider. `script` is a list of ModelTurn or callables(req)->ModelTurn.

    When the script is exhausted, it falls back to `default` (or an empty end_turn).
    `calls` records every ModelRequest for assertions.
    """

    kind = "fake"

    def __init__(self, script: list[Any] | None = None,
                 default: Callable[[ModelRequest], ModelTurn] | ModelTurn | None = None):
        super().__init__(ProviderConfig(kind="openai", base_url="http://fake", api_key="fake"))
        self.script: list[Any] = list(script or [])
        self.default = default
        self.calls: list[ModelRequest] = []

    async def turn(self, req: ModelRequest, *, deadline: float | None = None) -> ModelTurn:
        # `deadline` is accepted (and ignored) so a FakeProvider can stand in for the
        # router in the runner's router slot.
        self.calls.append(req)
        if self.script:
            item = self.script.pop(0)
            if callable(item):
                return item(req)
            return item
        if callable(self.default):
            return self.default(req)
        if isinstance(self.default, ModelTurn):
            return self.default
        return ModelTurn(text="", stop_reason="end_turn")


# --- Router ----------------------------------------------------------------------------


class ProviderRouter:
    """Holds provider instances and dispatches a ModelRequest by provider name."""

    def __init__(self, cfg: RoostConfig, client: httpx.AsyncClient | None = None,
                 fake: FakeProvider | None = None):
        self.cfg = cfg
        self._client = client
        self.fake = fake
        self._instances: dict[str, BaseProvider] = {}
        self._lock_ready = True
        self.stats: dict[str, Any] = {
            "fallback_attempts": 0, "fallbacks_used": 0, "by_provider": {},
            "turns_by_provider": {},
            "last_fallback_at": None, "last_fallback_from": None, "last_error": None,
        }

    def _make(self, name: str, pc: ProviderConfig) -> BaseProvider:
        if self.fake is not None:
            return self.fake
        if pc.kind == "anthropic":
            return AnthropicProvider(pc, self._client)
        if pc.kind == "fake":
            return FakeProvider()
        return OpenAIProvider(pc, self._client)

    def provider_for(self, name: str) -> BaseProvider:
        """Return the provider instance for a provider NAME (creating it on demand).

        Unlike `resolve()` — which takes a *model ref* and falls back to the default
        provider when the ref names nothing — this always returns the named provider.
        """
        if name not in self._instances:
            pc = self.cfg.providers.get(name) or ProviderConfig(
                kind="openai", base_url="http://127.0.0.1:4000")
            self._instances[name] = self._make(name, pc)
        return self._instances[name]

    def resolve(self, model_ref: str | None) -> tuple[str, BaseProvider, str]:
        """Return (provider_name, provider, model_id)."""
        ref = model_ref or self.cfg.default_model
        name: str | None = None
        model = ref
        if ref in self.cfg.model_routes:
            r = self.cfg.model_routes[ref]
            name, model = r.provider, r.model
        elif "/" in ref:
            head, tail = ref.split("/", 1)
            if head in self.cfg.providers and tail:
                name, model = head, tail
            elif head in ("openai", "anthropic") and tail:
                model = tail
            # otherwise: a slash-bearing model id (e.g. a vLLM absolute path or an
            # upstream id like Qwen/Qwen3-32B) is passed through verbatim
        if name is None:
            if self.cfg.default_provider in self.cfg.providers:
                name = self.cfg.default_provider
            elif self.cfg.providers:
                name = next(iter(self.cfg.providers))
            else:
                name = "__default__"
        return name, self.provider_for(name), model

    def resolve_chain(self, model_ref: str | None) -> list[tuple[str, BaseProvider, str]]:
        """All (provider_name, provider, model_id) targets for a request: the primary
        first, then the route's `fallbacks` in order (deduplicated).

        Each fallback entry is itself a model ref — `provider/model`, a route name, or a
        bare model id — resolved with the same rules as the primary.
        """
        name, provider, model = self.resolve(model_ref)
        chain: list[tuple[str, BaseProvider, str]] = [(name, provider, model)]
        route = self.cfg.model_routes.get(model_ref or "")
        for fb in (route.fallbacks if route else []):
            try:
                fname, fprov, fmodel = self.resolve(str(fb))
            except Exception:  # a malformed fallback entry must not break the primary
                log.warning("ignoring malformed fallback %r on route %r", fb, model_ref)
                continue
            if any(fname == c[0] and fmodel == c[2] for c in chain):
                continue
            chain.append((fname, fprov, fmodel))
        return chain

    async def turn(self, req: ModelRequest, *, deadline: float | None = None) -> ModelTurn:
        """Send the request to the primary provider; on a ProviderError fall through
        the route's fallbacks in order. Fallback use is counted in `self.stats`.

        A provider configured with `request_timeout` is wrapped in its own timeout, so a
        hung primary (open connection, no reply) becomes a ProviderError and the
        fallback gets its turn instead of the whole activation stalling.

        `deadline` is an optional `time.monotonic()` timestamp for the whole turn.
        When given, each attempt is bounded by the time left, split evenly across the
        remaining attempts in the chain: a primary whose own `request_timeout` is
        longer than the deadline (e.g. 600 s provider timeout under a 420 s turn cap)
        is cut short so the fallback provider still gets a chance to serve the turn.
        """
        import asyncio as _asyncio
        chain = self.resolve_chain(req.model)
        last: ProviderError | None = None
        for i, (name, provider, model) in enumerate(chain):
            if deadline is not None:
                remaining = deadline - _time.monotonic()
                if remaining <= 0:
                    # no budget left for another attempt: stop rather than start one
                    raise last or ProviderError("turn deadline exceeded")
            req2 = ModelRequest(model=model, system=req.system, messages=req.messages,
                                tools=req.tools, max_tokens=req.max_tokens,
                                temperature=req.temperature, thinking=req.thinking)
            pcfg = self.cfg.providers.get(name) or getattr(provider, "cfg", None)
            ptimeout = getattr(pcfg, "request_timeout", None) if pcfg is not None else None
            timeout: float | None = float(ptimeout) if ptimeout and float(ptimeout) > 0 else None
            if deadline is not None:
                attempts_left = len(chain) - i
                if timeout is None or timeout >= remaining:
                    # the provider timeout would outlive the deadline: split what is
                    # left evenly so the fallback can still run
                    timeout = remaining / attempts_left
                timeout = max(timeout, 0.05)
            try:
                if timeout is not None:
                    try:
                        turn = await _asyncio.wait_for(provider.turn(req2), timeout=timeout)
                    except TimeoutError as exc:
                        raise ProviderError(
                            f"provider {name} timed out after {timeout:.0f}s") from exc
                else:
                    turn = await provider.turn(req2)
            except ProviderError as exc:
                last = exc
                if i < len(chain) - 1:
                    self.stats["fallback_attempts"] += 1
                    self.stats["last_fallback_at"] = utcnow()
                    self.stats["last_fallback_from"] = name
                    self.stats["last_error"] = str(exc)[:300]
                    log.warning("provider %s failed (%s); trying fallback %s",
                                name, str(exc)[:160], chain[i + 1][0])
                    continue
                raise
            self.stats["turns_by_provider"][name] = self.stats["turns_by_provider"].get(name, 0) + 1
            if i > 0:
                self.stats["fallbacks_used"] += 1
                self.stats["by_provider"][name] = self.stats["by_provider"].get(name, 0) + 1
            return turn
        raise last or ProviderError("no provider in chain succeeded")

    def stats_snapshot(self) -> dict[str, Any]:
        """Router status for /api/metrics and diagnostics."""
        return {
            "providers": sorted(self.cfg.providers),
            "context_size": {name: p.context_size for name, p in self.cfg.providers.items()},
            "routes": {name: {"provider": r.provider, "model": r.model,
                              "fallbacks": list(r.fallbacks)}
                       for name, r in self.cfg.model_routes.items()},
            "fallback_attempts": self.stats["fallback_attempts"],
            "fallbacks_used": self.stats["fallbacks_used"],
            "by_provider": dict(self.stats["by_provider"]),
            "turns_by_provider": dict(self.stats["turns_by_provider"]),
            "last_fallback_at": self.stats["last_fallback_at"],
            "last_fallback_from": self.stats["last_fallback_from"],
            "last_error": self.stats["last_error"],
        }

    async def aclose(self) -> None:
        for p in self._instances.values():
            await p.aclose()
        self._instances.clear()


async def detect_context_size(provider: BaseProvider, model_id: str | None = None,
                              timeout: float = 5.0) -> tuple[int | None, str]:
    """Ask an OpenAI-compatible endpoint for its served context window.

    Reads GET {base_url}/v1/models and looks for `max_model_len` (vLLM), or
    `context_window` / `max_input_tokens` on the matching model entry (or the first
    entry when there is only one). Returns (None, reason) when the endpoint does not
    advertise it — callers keep the configured `context_size`."""
    base = (provider.cfg.base_url or "").rstrip("/")
    if not base:
        return None, "no base_url"
    url = base + "/v1/models"
    headers = provider._headers()
    headers.setdefault("Authorization", f"Bearer {provider.cfg.resolved_key()}")
    try:
        client = provider._http()
        resp = await _asyncio.wait_for(client.get(url, headers=headers), timeout=timeout)
        if resp.status_code >= 400:
            return None, f"HTTP {resp.status_code}"
        data = resp.json()
    except Exception as exc:
        return None, str(exc)[:120]
    entries = data.get("data") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        return None, "no models in /v1/models"
    cands = [e for e in entries if isinstance(e, dict)]
    pick = None
    if model_id:
        pick = next((e for e in cands if e.get("id") == model_id), None)
        if pick is None and "/" in model_id:
            tail = model_id.rsplit("/", 1)[-1]
            pick = next((e for e in cands if e.get("id") == tail), None)
    if pick is None and len(cands) == 1:
        pick = cands[0]
    if pick is None:
        return None, "model not listed"
    for key in ("max_model_len", "context_window", "max_input_tokens", "max_context_length"):
        v = pick.get(key)
        if isinstance(v, (int, float)) and v > 0:
            return int(v), key
    return None, "no context field in /v1/models entry"
