# SPDX-License-Identifier: Apache-2.0
"""The model layer against a fake llama-server (httpx's MockTransport): no model, no network."""

import json
import threading
import time

import httpx2 as httpx
import pytest

from harness.model import (Cancelled, ContextTooLong, Endpoint, Level, ModelClient, ModelError, ModelUnavailable,
                           ScriptedModel, call, estimate_tokens, load, make_code, parse_code, save, wire)

END = Endpoint("https://notebook.example", "secret")


def sse(*chunks) -> bytes:
    lines = [f"data: {json.dumps(c)}\n\n" for c in chunks] + ["data: [DONE]\n\n"]
    return "".join(lines).encode()


def chunk(delta=None, finish=None, **extra):
    base = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "qwen4",
            "choices": [] if delta is None and finish is None else
            [{"index": 0, "delta": delta or {}, "finish_reason": finish}]}
    return {**base, **extra}


class Fake:
    """llama-server's endpoints, answered from a script; every request kept."""

    def __init__(self, stream=b"", status=200, n_ctx=168_448, headers=None):
        self.stream, self.status, self.n_ctx, self.headers = stream, status, n_ctx, headers or {}
        self.seen: list[tuple[str, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.seen.append((request.url.path, body, request.headers.get("authorization")))
        path = request.url.path
        if path == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": self.n_ctx},
                                             "model_path": "/m/Qwen4-35B-A3B-UD-Q4_K_S-00001-of-00002.gguf"})
        if path == "/apply-template":
            return httpx.Response(200, json={"prompt": "x" * 40})
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": list(range(len(body["content"]) // 4))})
        if path == "/v1/chat/completions":
            if self.status != 200:
                return httpx.Response(self.status, content=self.stream, headers=self.headers)
            return httpx.Response(200, content=self.stream, headers={"content-type": "text/event-stream"})
        return httpx.Response(404)


def client(fake, **kw) -> ModelClient:
    return ModelClient(END, transport=httpx.MockTransport(fake), retries=0, **kw)


# ---------------------------------------------------------------- the Zen code and the settings file
def test_zen_code_round_trips_and_tolerates_its_label():
    code = make_code(END)
    assert parse_code(code) == END
    assert parse_code("  Zen code: " + code) == END
    assert parse_code("zen1.not-base64!!") is None and parse_code("hello") is None


def test_saving_the_endpoint_keeps_the_files_other_lines(tmp_path):
    path = tmp_path / "model.env"
    path.write_text("# mine\nOTHER=1\nKAGGLE_URL=https://old\n", encoding="utf-8")
    save(path, END)
    text = path.read_text(encoding="utf-8")
    assert "# mine" in text and "OTHER=1" in text and text.count("KAGGLE_URL=") == 1
    assert load(path) == END and load(tmp_path / "none.env") is None


# ---------------------------------------------------------------- a streamed call
def test_a_stream_gives_thinking_text_calls_progress_and_timings():
    args = json.dumps({"path": "sales.csv", "start": 0})
    fake = Fake(sse(
        chunk(prompt_progress={"total": 900, "cache": 100, "processed": 450}),
        chunk({"reasoning_content": "Read the file "}), chunk({"reasoning_content": "first."}),
        chunk({"content": "Looking."}),
        chunk({"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                               "function": {"name": "read", "arguments": args[:10]}}]}),
        chunk({"tool_calls": [{"index": 0, "function": {"arguments": args[10:]}}]}),
        chunk(finish="tool_calls", timings={"prompt_n": 900, "cache_n": 100, "predicted_n": 42,
                                            "predicted_per_second": 47.5, "prompt_ms": 1100})))
    events = []
    reply = client(fake, slot=1).complete([{"role": "user", "content": "hi", "stored_only": 1}],
                                          tools=[{"type": "function", "function": {"name": "read"}}],
                                          level=Level.MAX, on_event=lambda k, d: events.append(k),
                                          prompt_tokens=1_000)
    assert reply.thinking == "Read the file first." and reply.text == "Looking."
    assert [(c.name, c.input) for c in reply.tool_calls] == [("read", {"path": "sales.csv", "start": 0})]
    assert reply.tool_calls[0].arguments == args  # byte for byte, for the prompt cache
    assert reply.finish == "tool_calls" and reply.usage.prompt_tokens == 900 and reply.usage.cached_tokens == 100
    assert reply.usage.tokens_per_second == 47.5 and abs(reply.usage.prompt_seconds - 1.1) < 1e-9
    assert {"progress", "thinking", "text"} <= set(events)
    sent = next(body for path, body, _ in fake.seen if path == "/v1/chat/completions")
    assert sent["id_slot"] == 1 and sent["return_progress"] is True and sent["top_k"] == 20
    assert sent["chat_template_kwargs"] == {"enable_thinking": True, "reasoning_effort": "xhigh"}
    assert sent["max_tokens"] == 168_448 - 1_000 - 256  # all the room the slot has left
    assert sent["messages"] == [{"role": "user", "content": "hi"}]  # stored-only keys are not sent
    assert all(auth == "Bearer secret" for _, _, auth in fake.seen)


def test_a_call_cut_by_the_length_limit_never_runs():
    fake = Fake(sse(chunk({"tool_calls": [{"index": 0, "id": "c", "function": {"name": "write",
                                                                               "arguments": '{"path": "a.html", "con'}}]}),
                    chunk(finish="length")))
    reply = client(fake).complete([{"role": "user", "content": "make a game"}])
    assert reply.tool_calls == [] and reply.finish == "length"
    assert reply.cut_call == {"name": "write", "chars": 23}


def test_the_reply_message_carries_its_thinking_and_calls_for_the_history():
    fake = Fake(sse(chunk({"reasoning_content": "plan"}),
                    chunk({"tool_calls": [{"index": 0, "id": "c9", "function": {"name": "read", "arguments": "{}"}}]}),
                    chunk(finish="tool_calls")))
    msg = client(fake).complete([{"role": "user", "content": "q"}]).message()
    assert msg == {"role": "assistant", "content": "", "reasoning_content": "plan",
                   "tool_calls": [{"id": "c9", "type": "function", "function": {"name": "read", "arguments": "{}"}}]}


# ---------------------------------------------------------------- errors, in plain words
@pytest.mark.parametrize("status,body,headers,kind", [
    (401, b'{"error": {"message": "Invalid API Key"}}', {"content-type": "application/json"}, ModelUnavailable),
    (502, b"<html>Bad gateway</html>", {"content-type": "text/html"}, ModelUnavailable),
    (530, b"<html>Cloudflare</html>", {"content-type": "text/html"}, ModelUnavailable),
])
def test_an_unreachable_notebook_is_said_plainly(status, body, headers, kind):
    with pytest.raises(kind) as caught:
        client(Fake(body, status=status, headers=headers)).complete([{"role": "user", "content": "q"}])
    assert "<html>" not in str(caught.value)


def test_a_prompt_too_long_for_the_slot_says_how_long():
    body = json.dumps({"error": {"code": 400, "type": "exceed_context_size_error", "message": "too long",
                                 "n_prompt_tokens": 90_000, "n_ctx": 168_448}}).encode()
    with pytest.raises(ContextTooLong) as caught:
        client(Fake(body, status=400, headers={"content-type": "application/json"})).complete(
            [{"role": "user", "content": "q"}])
    assert (caught.value.prompt_tokens, caught.value.slot_tokens) == (90_000, 168_448)


def test_no_server_at_all_is_unavailable():
    def refuse(request):
        raise httpx.ConnectError("refused")
    with pytest.raises(ModelUnavailable):
        ModelClient(END, transport=httpx.MockTransport(refuse), retries=0).complete([{"role": "user", "content": "q"}])


def test_a_stop_ends_the_stream():
    stop = threading.Event()
    stop.set()
    with pytest.raises(Cancelled):
        client(Fake(sse(chunk({"content": "a"}), chunk(finish="stop"))), cancel=stop).complete(
            [{"role": "user", "content": "q"}])


# ---------------------------------------------------------------- counting
def test_tokens_are_counted_by_the_server_with_the_template_and_tools():
    fake = Fake()
    assert client(fake).count_tokens([{"role": "user", "content": "q"}], [{"type": "function"}], Level.HIGH) == 10
    applied = next(body for path, body, _ in fake.seen if path == "/apply-template")
    assert applied["tools"] == [{"type": "function"}]
    assert applied["chat_template_kwargs"]["reasoning_effort"] == "high"
    assert client(fake).slot_tokens == 168_448


def test_a_picture_is_estimated_as_560_tokens_not_its_base64_text():
    picture = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 50_000}},
                                           {"type": "text", "text": "what is this?"}]}
    assert 560 < estimate_tokens([picture]) < 700


# ---------------------------------------------------------------- the scripted model
def test_the_scripted_model_plays_its_script_and_keeps_the_requests():
    model = ScriptedModel(["Hello.", call("read", path="a.txt"), {"calls": [call("read", path="b"), call("read", path="c")]}])
    assert model.complete([{"role": "user", "content": "hi"}]).text == "Hello."
    one = model.complete([{"role": "user", "content": "read a"}], level=Level.HIGH)
    assert one.tool_calls[0].input == {"path": "a.txt"} and one.finish == "tool_calls"
    assert [c.input["path"] for c in model.complete([]).tool_calls] == ["b", "c"]
    assert model.requests[1]["level"] == Level.HIGH
    with pytest.raises(AssertionError):
        model.complete([])


def test_wire_keeps_only_what_the_chat_api_knows():
    assert wire([{"role": "tool", "tool_call_id": "c", "content": "ok", "seconds": 2}]) == [
        {"role": "tool", "tool_call_id": "c", "content": "ok"}]


def test_time_to_first_token_is_measured_from_the_request_to_its_first_word(monkeypatch):
    from types import SimpleNamespace

    from harness.model import client as client_module
    ticks = iter([10.0, 12.5, 15.0])  # the request sent, its first thinking, the stream's end
    monkeypatch.setattr(client_module, "time", SimpleNamespace(monotonic=lambda: next(ticks), time=lambda: 0.0))
    fake = Fake(sse(chunk(prompt_progress={"total": 9, "cache": 0, "processed": 9}),  # progress is not a token
                    chunk({"reasoning_content": "Hmm."}), chunk({"content": "Hi."}),
                    chunk(finish="stop", timings={"prompt_n": 9, "prompt_ms": 2000})))
    reply = client(fake).complete([{"role": "user", "content": "hi"}])
    assert reply.usage.first_token_seconds == 2.5 and reply.usage.seconds == 5.0 and reply.usage.prompt_seconds == 2.0


def test_stop_ends_a_call_the_server_has_gone_silent_on():
    """A tunnel that takes the request and then sends nothing: Stop must end the call at once (it closes the
    connection) - not when a piece next arrives, which may be never."""
    import socket

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    held = []
    threading.Thread(target=lambda: held.append(server.accept()), daemon=True).start()
    stop = threading.Event()
    model = ModelClient(Endpoint(f"http://127.0.0.1:{server.getsockname()[1]}", "pw"), cancel=stop, retries=0)
    threading.Timer(0.5, stop.set).start()
    started = time.monotonic()
    with pytest.raises(Cancelled):
        model.complete([{"role": "user", "content": "q"}])
    assert time.monotonic() - started < 5 and model.sdk.is_closed()
    threading.Thread(target=lambda: held.append(server.accept()), daemon=True).start()
    stop.clear()
    threading.Timer(0.5, stop.set).start()
    with pytest.raises(Cancelled):  # the next call opens a fresh connection - and Stop ends it the same way
        model.complete([{"role": "user", "content": "q"}])
    server.close()


def test_a_reply_that_stops_without_its_end_is_not_a_finished_answer():
    """The model's program died: what stands between (the notebook's router) closes the stream as if it were done."""
    half = b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in (chunk({"content": "The three reasons are: first,"}),))
    with pytest.raises(ModelError, match="stopped in the middle of the answer"):
        client(Fake(half)).complete([{"role": "user", "content": "hi"}])
    told = half + b'data: {"error": {"code": 500, "message": "slot crashed", "type": "server_error"}}\n\n'
    with pytest.raises(ModelError, match="slot crashed"):
        client(Fake(told)).complete([{"role": "user", "content": "hi"}])
