# SPDX-License-Identifier: Apache-2.0
"""The model client: Qwen 4 on the Kaggle notebook's llama-server, through the official OpenAI Python SDK.

One agent on the server's one slot (``id_slot`` 0): its prompt cache is never shared with another conversation's.
Every call streams, with llama-server's own fields in ``extra_body``:

    id_slot            the slot (0), so the prompt cache stays the agent's
    return_progress    prompt-reading progress streams at once - measured: a cold 72k-token prompt sent its headers
                       after 4.5 s with it, 31 s without; Cloudflare's tunnel drops a request silent for 100 s

A healthy call is never silent for long - progress while the prompt is read, then token after token - so STALL (120 s)
ends one that is: a tunnel gone quiet. And Stop closes the call's connection, so it works even while nothing arrives
(measured 2026-12-06: a stalled call hung an eval turn 16 minutes - 600 s a try, retried - and Stop couldn't end it,
because the stream is only checked for Stop when a piece arrives).
    chat_template_kwargs   the thinking level (levels.py)
    top_k, min_p       Qwen 4's sampling

What the SDK doesn't cover - the server's props, exact token counting - goes to llama-server's own endpoints
(/props, /apply-template, /tokenize) with the same password.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx2 as httpx  # the HTTP library the OpenAI SDK itself uses (its errors, its transports)
import openai

from .endpoint import Endpoint
from .levels import DEFAULT, SAMPLING, SAMPLING_EXTRA, Level, template_kwargs

STALL = 120  # seconds a call may go without a byte (see above)

DEFAULT_SLOT_TOKENS = 168_448  # the notebook's one slot, until /props says
MARGIN = 256                  # tokens kept back from the reply's room
MIN_REPLY = 1_024             # the least room a reply is given, even when the prompt is near the slot's end
CALL_EVENT_CHARS = 400        # a tool call being written: an event every this many characters
CALL_START = 240              # ... with its first characters: where the arguments name the file
GATEWAY = {502, 504, *range(520, 531)}  # the router's or Cloudflare's "can't reach the model" (an HTML page)
SENT_KEYS = {"role", "content", "tool_calls", "tool_call_id", "reasoning_content", "name"}
STRAY_CALL = re.compile(r"<tool_call>.*?(?:</tool_call>|$)", re.DOTALL)

# on_event(kind, data):  progress {done, total, cached} · thinking {text} · text {text} · call {name, chars}
EventCallback = Callable[[str, dict], None]


class ModelError(RuntimeError):
    """A model call failed; the message is safe to show the user."""


class ModelUnavailable(ModelError):
    """The notebook can't be reached, is loading, or refused the password."""


class ContextTooLong(ModelError):
    def __init__(self, message: str, prompt_tokens: int | None = None, slot_tokens: int | None = None):
        super().__init__(message)
        self.prompt_tokens, self.slot_tokens = prompt_tokens, slot_tokens


class Cancelled(BaseException):
    """The user stopped the turn or the task. A BaseException (like asyncio's CancelledError), so the error
    boundaries around tools, which catch Exception, let a stop through."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # exactly as the model wrote them: replayed byte for byte, so the prompt cache holds

    @property
    def input(self) -> dict | None:
        """The arguments as an object, or None when they aren't a valid JSON object."""
        try:
            value = json.loads(self.arguments) if self.arguments.strip() else {}
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None

    def wire(self) -> dict:
        return {"id": self.id, "type": "function", "function": {"name": self.name, "arguments": self.arguments}}


@dataclass
class Usage:
    prompt_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    tokens_per_second: float = 0.0
    prompt_seconds: float = 0.0       # the server reading the prompt (its own timing)
    first_token_seconds: float = 0.0  # time to first token: the request sent -> its first word, thinking or call
    seconds: float = 0.0


@dataclass
class Reply:
    text: str = ""
    thinking: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish: str = "stop"       # stop | tool_calls | length
    usage: Usage = field(default_factory=Usage)
    cut_call: dict | None = None  # a call the length limit cut part way: {"name", "chars"} - it never runs

    def message(self) -> dict:
        """The reply as an assistant message for the history (its thinking goes back with it: Qwen's templates
        show a step's thinking to the steps after it)."""
        msg: dict = {"role": "assistant", "content": self.text}
        if self.thinking:
            msg["reasoning_content"] = self.thinking
        if self.tool_calls:
            msg["tool_calls"] = [c.wire() for c in self.tool_calls]
        return msg


def wire(messages: list[dict]) -> list[dict]:
    """Messages as sent: only the keys the chat API knows (a stored message may carry more)."""
    return [{k: v for k, v in m.items() if k in SENT_KEYS} for m in messages]


class ModelClient:
    def __init__(self, endpoint: Endpoint, slot: int | None = None, cancel: threading.Event | None = None,
                 transport: httpx.BaseTransport | None = None, retries: int = 2):
        self.endpoint, self.slot, self.cancel = endpoint, slot, cancel
        self._transport, self._retries = transport, retries
        self.sdk = self._sdk()
        self.http = httpx.Client(base_url=endpoint.url, headers=endpoint.headers, timeout=30, transport=transport)
        self._slot_tokens: int | None = None

    def _sdk(self) -> openai.OpenAI:
        http = httpx.Client(transport=self._transport, timeout=httpx.Timeout(STALL, connect=20)) if self._transport else None
        # retries: the SDK tries a failed connection again before anything streamed (a tunnel drops one now and then)
        return openai.OpenAI(base_url=self.endpoint.url + "/v1", api_key=self.endpoint.password or "none",
                             max_retries=self._retries, timeout=httpx.Timeout(STALL, connect=20), http_client=http)

    def _stop_on_cancel(self, done: threading.Event) -> None:
        """Stop during a call closes its connection: the call ends now, not when a piece next arrives."""
        while not done.is_set():
            if self.cancel.wait(0.2):
                if not done.is_set():
                    self.sdk.close()
                return

    # ------------------------------------------------------------------ the server
    def props(self) -> dict:
        """llama-server's /props ({} when it doesn't answer); remembers the slot's size."""
        try:
            response = self.http.get("/props")
            props = response.json() if response.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            return {}
        n_ctx = (props.get("default_generation_settings") or {}).get("n_ctx") if isinstance(props, dict) else None
        if isinstance(n_ctx, int) and n_ctx > 0:
            self._slot_tokens = n_ctx
        return props if isinstance(props, dict) else {}

    @property
    def slot_tokens(self) -> int:
        if self._slot_tokens is None:
            self.props()
        return self._slot_tokens or DEFAULT_SLOT_TOKENS

    def health(self) -> tuple[str, str]:
        """('ready' | 'loading' | 'down', what to tell the user)."""
        try:
            response = self.http.get("/health", timeout=10)
        except httpx.HTTPError:
            return "down", "The notebook isn't answering. Start it, then paste its new Zen code."
        if response.status_code == 503 and "html" not in response.headers.get("content-type", ""):
            return "loading", "The model is still loading; it will be ready in a moment."
        if response.status_code != 200:
            return "down", "The notebook isn't answering. Start it, then paste its new Zen code."
        name = str(self.props().get("model_path") or "the model").replace("\\", "/").rsplit("/", 1)[-1]
        return "ready", name.removesuffix(".gguf")

    def count_tokens(self, messages: list[dict], tools: list[dict] | None = None, level: Level = DEFAULT) -> int:
        """The exact prompt size, as llama-server will read it: rendered with the model's own chat template (its
        markers and the tool declarations counted too), then tokenized. A guess only if the server can't say."""
        body = {"messages": wire(messages), "chat_template_kwargs": template_kwargs(level),
                **({"tools": tools} if tools else {})}
        try:
            prompt = self.http.post("/apply-template", json=body).json()["prompt"]
            return len(self.http.post("/tokenize", json={"content": prompt, "add_special": True}).json()["tokens"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return estimate_tokens(messages, tools)

    # ------------------------------------------------------------------ a model call
    def complete(self, messages: list[dict], tools: list[dict] | None = None, level: Level = DEFAULT, *,
                 on_event: EventCallback | None = None, prompt_tokens: int | None = None,
                 tool_choice: str = "auto", max_tokens: int | None = None, think: bool = True) -> Reply:
        """One streamed model call. ``messages`` are chat messages, the system prompt first; ``tools`` OpenAI tool
        specs. With ``prompt_tokens`` (counted), the reply gets all the room the slot has left - a cut in the
        middle of thinking breaks the work, so the prompt is capped instead (agents/context.py)."""
        extra = {**SAMPLING_EXTRA, "chat_template_kwargs": template_kwargs(level) if think else {"enable_thinking": False},
                 "return_progress": True,
                 "cache_prompt": True, **({"id_slot": self.slot} if self.slot is not None else {})}
        kwargs: dict = {"model": "qwen4", "messages": wire(messages), "stream": True, **SAMPLING, "extra_body": extra}
        if tools:
            kwargs.update(tools=tools, tool_choice=tool_choice)
        if prompt_tokens:
            kwargs["max_tokens"] = max(MIN_REPLY, self.slot_tokens - prompt_tokens - MARGIN)
        if max_tokens:  # a small call of the app's own (a chat's title)
            kwargs["max_tokens"] = max_tokens
        started = time.monotonic()
        if self.sdk.is_closed():  # a Stop closed the last call's connection
            self.sdk = self._sdk()
        done = threading.Event()
        if self.cancel is not None:
            threading.Thread(target=self._stop_on_cancel, args=(done,), daemon=True, name="stop-watch").start()
        try:
            with self.sdk.chat.completions.create(**kwargs) as stream:
                reply = self._read(stream, on_event, started)
        except Exception as exc:
            if self.cancel is not None and self.cancel.is_set():
                raise Cancelled from exc  # Stop closed the connection mid-call
            if isinstance(exc, openai.APIConnectionError):  # timeouts too: STALL ran out
                raise ModelUnavailable("The notebook isn't answering. Start it, then paste its new Zen code.") from exc
            if isinstance(exc, openai.APIStatusError):
                raise _status_error(exc) from exc
            if isinstance(exc, httpx.HTTPError):  # the connection dropped part way through the stream
                raise ModelError("The connection to the model dropped in the middle of the answer; try again.") from exc
            if isinstance(exc, openai.APIError):  # the server's own error, sent in the middle of the stream
                raise ModelError(f"The model stopped in the middle of the answer ({exc.message}); try again.") from exc
            raise
        finally:
            done.set()
        reply.usage.seconds = time.monotonic() - started
        return reply

    def _read(self, stream, on_event: EventCallback | None, started: float | None = None) -> Reply:
        text, thinking, finish, timings, first = "", "", None, {}, None
        partial: dict[int, dict] = {}
        told: dict[int, int] = {}
        for chunk in stream:
            if self.cancel is not None and self.cancel.is_set():
                raise Cancelled
            extra = chunk.model_extra or {}
            if extra.get("prompt_progress") and on_event:
                p = extra["prompt_progress"]
                on_event("progress", {"done": p.get("processed", 0), "total": p.get("total", 0),
                                      "cached": p.get("cache", 0)})
            timings = extra.get("timings") or timings
            for choice in chunk.choices or []:
                delta = choice.delta
                if first is None and delta is not None and (delta.content or delta.tool_calls
                                                            or (delta.model_extra or {}).get("reasoning_content")):
                    first = time.monotonic()
                said = (delta.model_extra or {}).get("reasoning_content") if delta is not None else None
                if said:
                    thinking += said
                    if on_event:
                        on_event("thinking", {"text": said})
                if delta is not None and delta.content:
                    text += delta.content
                    if on_event:
                        on_event("text", {"text": delta.content})
                for d in (delta.tool_calls if delta is not None else None) or []:
                    call = partial.setdefault(d.index, {"id": "", "name": "", "arguments": ""})
                    call["id"] = d.id or call["id"]
                    if d.function is not None:
                        call["name"] += d.function.name or ""
                        call["arguments"] += d.function.arguments or ""
                    if on_event and len(call["arguments"]) - told.get(d.index, -CALL_EVENT_CHARS) >= CALL_EVENT_CHARS:
                        told[d.index] = len(call["arguments"])
                        # its start (the page reads the file it writes from it) and its lines so far
                        on_event("call", {"name": call["name"], "chars": len(call["arguments"]),
                                          "start": call["arguments"][:CALL_START],
                                          "lines": call["arguments"].count("\\n")})  # JSON's \n
                finish = choice.finish_reason or finish
        if finish is None:  # a whole reply always ends with its reason: the model's program died, and what stands
            # between closed the stream as if it were done (2026-12-22: half an answer was shown as a finished one)
            raise ModelError("The model stopped in the middle of the answer: its program may have ended. Try again.")
        calls = [ToolCall(c["id"] or f"call_{i}_{int(time.time() * 1000)}", c["name"], c["arguments"])
                 for i, c in sorted(partial.items())]
        reply = Reply(text=STRAY_CALL.sub("", text).strip(), thinking=thinking, tool_calls=calls,
                      finish="tool_calls" if calls and finish != "length" else finish, usage=_usage(timings))
        if started is not None and first is not None:
            reply.usage.first_token_seconds = first - started
        if finish == "length" and calls:  # the limit came while a call was being written: it can't run
            reply.cut_call = {"name": calls[-1].name, "chars": len(calls[-1].arguments)}
            reply.tool_calls = []
        return reply


def _usage(t: dict) -> Usage:
    return Usage(prompt_tokens=int(t.get("prompt_n") or 0), cached_tokens=int(t.get("cache_n") or 0),
                 output_tokens=int(t.get("predicted_n") or 0),
                 tokens_per_second=float(t.get("predicted_per_second") or 0.0),
                 prompt_seconds=float(t.get("prompt_ms") or 0.0) / 1000)


def _status_error(exc: openai.APIStatusError) -> ModelError:
    """The server's own error in plain words; a gateway's HTML page is never shown as it is."""
    status = exc.status_code
    body = exc.body if isinstance(exc.body, dict) else {}
    body = body.get("error", body) if isinstance(body.get("error"), dict) else body
    if status in GATEWAY or "html" in (exc.response.headers.get("content-type", "") if exc.response else ""):
        return ModelUnavailable("The model can't be reached right now: the notebook or its tunnel is down.")
    if status == 401:
        return ModelUnavailable("The notebook refused the password: paste its Zen code again.")
    if status == 503:
        return ModelUnavailable("The model is still loading; try again in a moment.")
    if body.get("type") == "exceed_context_size_error":
        return ContextTooLong("The conversation is too long for the model's memory.",
                              body.get("n_prompt_tokens"), body.get("n_ctx"))
    return ModelError(f"The model server returned an error ({status}): {body.get('message') or exc.message}")


def estimate_tokens(messages: list[dict], tools: list[dict] | None = None) -> int:
    """A guess (3.5 characters a token; a picture 560) for when the server can't count."""
    pictures, plain = 0, []
    for m in wire(messages):
        if isinstance(m.get("content"), list):  # a picture counts as 560 tokens, not as its base64 text
            parts = [p for p in m["content"] if not (isinstance(p, dict) and p.get("type") == "image_url")]
            pictures += len(m["content"]) - len(parts)
            m = {**m, "content": parts}
        plain.append(m)
    text = json.dumps([plain, tools or []], ensure_ascii=False, default=str)
    return int(len(text) / 3.5) + 1 + pictures * 560
