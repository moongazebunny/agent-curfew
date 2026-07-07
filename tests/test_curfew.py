"""Tests for the pure decision logic and the zero-token response shapes.

No clock, no network: time is injected, responses are built and parsed
in-process. The proxy's forwarding path is deliberately untested here
(it is exercised by pointing the proxy at a local echo server by hand).
"""

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sleep_system
from proxy import (
    extract_last_user_text,
    fake_chat_completion,
    fake_completion,
    fake_response_api,
    _keep_header,
)


def _at(hour):
    return datetime(2026, 1, 5, hour, 30)


# ── Window logic ──────────────────────────────────────────────────────────────

def test_overnight_window_spans_midnight():
    for hour, expected in ((23, True), (0, True), (3, True), (7, True),
                           (8, False), (12, False), (22, False)):
        assert sleep_system.is_in_sleep_window(_at(hour), 23, 8) is expected, hour


def test_same_day_window():
    for hour, expected in ((12, False), (13, True), (16, True), (17, False)):
        assert sleep_system.is_in_sleep_window(_at(hour), 13, 17) is expected, hour


def test_boundaries_start_inclusive_end_exclusive():
    assert sleep_system.is_in_sleep_window(_at(23), 23, 8) is True
    assert sleep_system.is_in_sleep_window(_at(8), 23, 8) is False


def test_skip_active_only_for_matching_date(tmp_path, monkeypatch):
    skip = tmp_path / "skip"
    monkeypatch.setattr(sleep_system, "SKIP_FILE", skip)
    assert sleep_system.is_skip_active(_at(3)) is False
    skip.write_text(json.dumps({"date": "2026-01-05"}))
    assert sleep_system.is_skip_active(datetime(2026, 1, 5, 3)) is True
    assert sleep_system.is_skip_active(datetime(2026, 1, 6, 3)) is False


def test_skip_file_corrupt_fails_safe(tmp_path, monkeypatch):
    skip = tmp_path / "skip"
    skip.write_text("not json")
    monkeypatch.setattr(sleep_system, "SKIP_FILE", skip)
    assert sleep_system.is_skip_active(_at(3)) is False


# ── Text extraction across the three request shapes ───────────────────────────

def test_extract_chat_completions():
    body = {"messages": [{"role": "system", "content": "s"},
                         {"role": "user", "content": "hello"},
                         {"role": "assistant", "content": "hi"},
                         {"role": "user", "content": [
                             {"type": "text", "text": "latest"}]}]}
    assert extract_last_user_text(body) == "latest"


def test_extract_responses_api_string_and_list():
    assert extract_last_user_text({"input": "plain"}) == "plain"
    body = {"input": [{"role": "user", "content": [
        {"type": "input_text", "text": "typed"}]}]}
    assert extract_last_user_text(body) == "typed"


def test_extract_legacy_prompt():
    assert extract_last_user_text({"prompt": "p"}) == "p"
    assert extract_last_user_text({"prompt": ["a", "b"]}) == "b"


def test_extract_empty_body():
    assert extract_last_user_text({}) == ""


# ── Zero-token response shapes ────────────────────────────────────────────────

def _sse_events(resp):
    # StreamingResponse wraps sync generators into an async iterator
    async def _drain():
        return [c async for c in resp.body_iterator]
    chunks = asyncio.run(_drain())
    return "".join(c if isinstance(c, str) else c.decode() for c in chunks)


def test_fake_chat_completion_shape():
    resp = fake_chat_completion("gpt-4o", "sleeping", stream=False)
    body = json.loads(resp.body)
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["content"] == "sleeping"
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["usage"] == {"prompt_tokens": 0, "completion_tokens": 0,
                             "total_tokens": 0}


def test_fake_chat_completion_stream_ends_with_done():
    text = _sse_events(fake_chat_completion("gpt-4o", "z", stream=True))
    assert text.rstrip().endswith("data: [DONE]")
    assert '"finish_reason": "stop"' in text


def test_fake_completion_shape():
    body = json.loads(fake_completion("gpt-3.5-turbo-instruct", "s", False).body)
    assert body["object"] == "text_completion"
    assert body["choices"][0]["text"] == "s"
    assert body["usage"]["total_tokens"] == 0


def test_fake_completion_stream_ends_with_done():
    text = _sse_events(fake_completion("m", "z", stream=True))
    assert text.rstrip().endswith("data: [DONE]")


def test_fake_response_api_shape():
    body = json.loads(fake_response_api("gpt-4o", "s", False).body)
    assert body["object"] == "response"
    assert body["status"] == "completed"
    assert body["output"][0]["content"][0]["text"] == "s"
    assert body["usage"] == {"input_tokens": 0, "output_tokens": 0,
                             "total_tokens": 0}


def test_fake_response_api_stream_event_order():
    text = _sse_events(fake_response_api("gpt-4o", "z", stream=True))
    created = text.index("event: response.created")
    delta = text.index("event: response.output_text.delta")
    done = text.index("event: response.completed")
    assert created < delta < done


# ── Header allowlist ──────────────────────────────────────────────────────────

def test_header_allowlist():
    assert _keep_header("x-ratelimit-remaining-tokens")
    assert _keep_header("X-Request-Id")
    assert _keep_header("openai-processing-ms")
    assert _keep_header("retry-after")
    assert not _keep_header("set-cookie")
    assert not _keep_header("authorization")
