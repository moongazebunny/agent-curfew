#!/usr/bin/env python3
"""
agent-curfew, Proxy Server

Sits between your OpenAI agent and api.openai.com.
During the configured sleep window, generation requests are intercepted
and a zero-token response is returned, nothing forwarded, no API cost.
Outside the window, all requests pass through transparently.

Point your agent at: http://localhost:8080/v1

Configuration (env vars or .env in this directory):
  AGENT_SLEEP_START      Start of sleep window, 24h hour (default: 23 = 11pm)
  AGENT_SLEEP_END        End of sleep window, 24h hour   (default: 8  =  8am)
  AGENT_TIMEZONE         pytz timezone (default: UTC)
  AGENT_WAKE_PHRASE      Secret phrase to immediately clear the sleep lock
  AGENT_SLEEP_MSG        Message returned when sleeping
  AGENT_NO_SLEEP_PHRASES Comma-separated phrases that bypass the gate (default: none)
  OPENAI_UPSTREAM_URL    Upstream API base (default: https://api.openai.com)
  SLEEP_GATE_HOST        Interface to bind (default: 127.0.0.1)
  SLEEP_GATE_PORT        Port to listen on (default: 8080)
  SLEEP_GATE_STATE_DIR   Lock/log directory (default: ~/.agent-curfew)
"""

import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse

load_dotenv(Path(__file__).parent / ".env")

from sleep_system import is_in_sleep_window, is_skip_active  # noqa: E402

# ── State ─────────────────────────────────────────────────────────────────────
_STATE_DIR = Path(os.environ.get("SLEEP_GATE_STATE_DIR",
                  str(Path.home() / ".agent-curfew")))
_STATE_DIR.mkdir(parents=True, exist_ok=True)
LOCK_FILE  = _STATE_DIR / ".agent_sleep.lock"

# ── Config ────────────────────────────────────────────────────────────────────
# Bypass phrases default to NONE. A phrase travels in cleartext through the
# model's own context, so anyone (or anything) that can write a user message
# can say it. Opt in via AGENT_NO_SLEEP_PHRASES and treat each phrase as a
# password.
WAKE_PHRASE = os.environ.get("AGENT_WAKE_PHRASE", "").strip().lower()
SLEEP_MSG   = os.environ.get("AGENT_SLEEP_MSG",
              "Agent is outside its active hours. Try again later.").strip()
NO_SLEEP    = [
    p.strip().lower()
    for p in os.environ.get("AGENT_NO_SLEEP_PHRASES", "").split(",")
    if p.strip()
]
UPSTREAM = os.environ.get("OPENAI_UPSTREAM_URL", "https://api.openai.com").rstrip("/")

def _keep_header(name: str) -> bool:
    """Upstream response headers worth passing back to the client on
    non-stream responses (rate-limit state, request ids for support)."""
    low = name.lower()
    return (low in ("x-request-id", "retry-after")
            or low.startswith(("x-ratelimit-", "openai-")))


@asynccontextmanager
async def _lifespan(app: FastAPI):
    yield
    await _client.aclose()


app = FastAPI(title="agent-curfew", docs_url=None, redoc_url=None,
              lifespan=_lifespan)

# Shared client, reused across requests for connection pooling and keep-alive
_client = httpx.AsyncClient(timeout=300)


# ── Gate decision ─────────────────────────────────────────────────────────────

def gate_is_closed() -> bool:
    """The curfew is active if the lock file exists (manual or cron control)
    OR the current time is inside the configured window. The proxy enforces
    the window itself so it works standalone; the cron trigger stays useful
    for notifications and for the lock as an override channel."""
    if LOCK_FILE.exists():
        return True
    return is_in_sleep_window() and not is_skip_active()


# ── Text extraction (for wake/bypass phrases) ─────────────────────────────────

def extract_last_user_text(body: dict) -> str:
    """Pull the newest user-authored text out of a chat-completions,
    legacy-completions, or responses-API request body."""
    # chat/completions
    for msg in reversed(body.get("messages", [])):
        if msg.get("role") == "user":
            content = msg.get("content", "")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return " ".join(
                    p.get("text", "") for p in content
                    if isinstance(p, dict) and p.get("type") == "text"
                )
    # responses API: "input" is a string or a list of messages/items
    inp = body.get("input")
    if isinstance(inp, str):
        return inp
    if isinstance(inp, list):
        for item in reversed(inp):
            if isinstance(item, dict) and item.get("role") == "user":
                content = item.get("content", "")
                if isinstance(content, str):
                    return content
                if isinstance(content, list):
                    return " ".join(
                        p.get("text", "") for p in content
                        if isinstance(p, dict) and p.get("type") in ("input_text", "text")
                    )
    # legacy completions: "prompt" is a string or list of strings
    prompt = body.get("prompt")
    if isinstance(prompt, str):
        return prompt
    if isinstance(prompt, list) and prompt and isinstance(prompt[-1], str):
        return prompt[-1]
    return ""


# ── Zero-token response builders ──────────────────────────────────────────────

def fake_chat_completion(model: str, content: str, stream: bool) -> Response:
    """Well-formed chat-completions response with zero usage."""
    cid = f"chatcmpl-curfew-{uuid.uuid4().hex[:8]}"
    ts  = int(time.time())

    if stream:
        def _iter():
            for delta, finish in (({"role": "assistant", "content": ""}, None),
                                  ({"content": content}, None),
                                  ({}, "stop")):
                chunk = {
                    "id": cid, "object": "chat.completion.chunk", "created": ts,
                    "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                }
                yield f"data: {json.dumps(chunk)}\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(_iter(), media_type="text/event-stream")

    body = {
        "id": cid, "object": "chat.completion", "created": ts, "model": model,
        "choices": [{"index": 0,
                     "message": {"role": "assistant", "content": content},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
    return Response(content=json.dumps(body), media_type="application/json")


def fake_completion(model: str, content: str, stream: bool) -> Response:
    """Well-formed legacy text-completions response with zero usage."""
    cid = f"cmpl-curfew-{uuid.uuid4().hex[:8]}"
    ts  = int(time.time())

    def _choice(text, finish):
        return {"text": text, "index": 0, "logprobs": None, "finish_reason": finish}

    if stream:
        def _iter():
            head = {"id": cid, "object": "text_completion", "created": ts,
                    "model": model, "choices": [_choice(content, None)]}
            tail = {"id": cid, "object": "text_completion", "created": ts,
                    "model": model, "choices": [_choice("", "stop")]}
            yield f"data: {json.dumps(head)}\n\n"
            yield f"data: {json.dumps(tail)}\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(_iter(), media_type="text/event-stream")

    body = {"id": cid, "object": "text_completion", "created": ts, "model": model,
            "choices": [_choice(content, "stop")],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}
    return Response(content=json.dumps(body), media_type="application/json")


def fake_response_api(model: str, content: str, stream: bool) -> Response:
    """Well-formed Responses-API response with zero usage."""
    rid = f"resp_curfew{uuid.uuid4().hex[:12]}"
    mid = f"msg_curfew{uuid.uuid4().hex[:12]}"
    ts  = int(time.time())

    message = {"type": "message", "id": mid, "status": "completed",
               "role": "assistant",
               "content": [{"type": "output_text", "text": content,
                            "annotations": []}]}
    full = {"id": rid, "object": "response", "created_at": ts,
            "status": "completed", "model": model, "output": [message],
            "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}}

    if stream:
        def _iter():
            yield ("event: response.created\n"
                   f"data: {json.dumps({'type': 'response.created', 'response': {**full, 'status': 'in_progress', 'output': []}})}\n\n")
            delta = {"type": "response.output_text.delta", "item_id": mid,
                     "output_index": 0, "content_index": 0, "delta": content}
            yield f"event: response.output_text.delta\ndata: {json.dumps(delta)}\n\n"
            yield ("event: response.completed\n"
                   f"data: {json.dumps({'type': 'response.completed', 'response': full})}\n\n")
        return StreamingResponse(_iter(), media_type="text/event-stream")

    return Response(content=json.dumps(full), media_type="application/json")


# ── Forwarding ────────────────────────────────────────────────────────────────

async def _forward(request: Request, body_bytes: bytes,
                   stream: bool | None = None) -> Response:
    path    = request.url.path
    query   = str(request.url.query)
    url     = f"{UPSTREAM}{path}" + (f"?{query}" if query else "")
    headers = {k: v for k, v in request.headers.items()
               if k.lower() not in ("host", "content-length")}
    if stream is None:
        # Unparsed passthrough bodies: sniff. Only used where we never parsed
        # the JSON; gated routes pass the parsed flag down instead.
        stream = b'"stream":true' in body_bytes or b'"stream": true' in body_bytes

    if stream:
        async def _iter() -> AsyncIterator[bytes]:
            async with _client.stream(request.method, url,
                                      headers=headers, content=body_bytes) as r:
                async for chunk in r.aiter_bytes():
                    yield chunk
        return StreamingResponse(_iter(), media_type="text/event-stream")

    resp = await _client.request(request.method, url,
                                 headers=headers, content=body_bytes)
    fwd_headers = {k: v for k, v in resp.headers.items() if _keep_header(k)}
    return Response(content=resp.content, status_code=resp.status_code,
                    media_type=resp.headers.get("content-type", "application/json"),
                    headers=fwd_headers)


# ── Gated routes ──────────────────────────────────────────────────────────────

async def _gated(request: Request, faker) -> Response:
    body_bytes = await request.body()
    try:
        body = json.loads(body_bytes)
    except Exception:
        body = {}

    model  = body.get("model", "unknown")
    stream = bool(body.get("stream", False))
    low    = extract_last_user_text(body).lower()

    # Wake phrase, clear lock and forward
    if WAKE_PHRASE and WAKE_PHRASE in low:
        if LOCK_FILE.exists():
            try:
                LOCK_FILE.unlink()
            except Exception:
                pass
        return await _forward(request, body_bytes, stream)

    # Override phrases, pass through without clearing lock
    if NO_SLEEP and any(p in low for p in NO_SLEEP):
        return await _forward(request, body_bytes, stream)

    if gate_is_closed():
        return faker(model, SLEEP_MSG, stream)

    return await _forward(request, body_bytes, stream)


@app.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Response:
    return await _gated(request, fake_chat_completion)


@app.post("/v1/completions")
async def completions(request: Request) -> Response:
    return await _gated(request, fake_completion)


@app.post("/v1/responses")
async def responses(request: Request) -> Response:
    return await _gated(request, fake_response_api)


@app.api_route("/{path:path}",
               methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
async def passthrough(request: Request, path: str) -> Response:
    body_bytes = await request.body()
    return await _forward(request, body_bytes)


if __name__ == "__main__":
    import uvicorn
    host = os.environ.get("SLEEP_GATE_HOST", "127.0.0.1")
    port = int(os.environ.get("SLEEP_GATE_PORT", "8080"))
    uvicorn.run("proxy:app", host=host, port=port, reload=False)
