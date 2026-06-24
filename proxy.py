#!/usr/bin/env python3
"""
agent-curfew, Proxy Server

Sits between your OpenAI agent and api.openai.com.
During the configured sleep window, chat completion requests are intercepted
and a zero-token response is returned, nothing forwarded, no API cost.
Outside the window, all requests pass through transparently.

Point your agent at: http://localhost:8080/v1

Configuration (env vars or .env in this directory):
  AGENT_SLEEP_START      Start of sleep window, 24h hour (default: 23 = 11pm)
  AGENT_SLEEP_END        End of sleep window, 24h hour   (default: 8  =  8am)
  AGENT_TIMEZONE         pytz timezone (default: UTC)
  AGENT_WAKE_PHRASE      Secret phrase to immediately clear the sleep lock
  AGENT_SLEEP_MSG        Message returned when sleeping
  AGENT_NO_SLEEP_PHRASES Comma-separated phrases that bypass the gate
  OPENAI_UPSTREAM_URL    Upstream API base (default: https://api.openai.com)
  SLEEP_GATE_PORT        Port to listen on (default: 8080)
  SLEEP_GATE_STATE_DIR   Lock/log directory (default: ~/.agent-curfew)
"""

import json
import os
import time
import uuid
from pathlib import Path
from typing import AsyncIterator

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse

load_dotenv(Path(__file__).parent / ".env")

# ── State ─────────────────────────────────────────────────────────────────────
_STATE_DIR = Path(os.environ.get("SLEEP_GATE_STATE_DIR",
                  str(Path.home() / ".agent-curfew")))
_STATE_DIR.mkdir(parents=True, exist_ok=True)
LOCK_FILE  = _STATE_DIR / ".agent_sleep.lock"

# ── Config ────────────────────────────────────────────────────────────────────
_DEFAULT_NO_SLEEP = "override,skip curfew,emergency,urgent"
WAKE_PHRASE = os.environ.get("AGENT_WAKE_PHRASE", "").strip().lower()
SLEEP_MSG   = os.environ.get("AGENT_SLEEP_MSG",
              "Agent is outside its active hours. Try again later.").strip()
NO_SLEEP    = [
    p.strip().lower()
    for p in os.environ.get("AGENT_NO_SLEEP_PHRASES", _DEFAULT_NO_SLEEP).split(",")
    if p.strip()
]
UPSTREAM = os.environ.get("OPENAI_UPSTREAM_URL", "https://api.openai.com").rstrip("/")

app = FastAPI(title="agent-curfew", docs_url=None, redoc_url=None)

# Shared client, reused across requests for connection pooling and keep-alive
_client = httpx.AsyncClient(timeout=300)


@app.on_event("shutdown")
async def _shutdown():
    await _client.aclose()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _extract_last_user_text(body: dict) -> str:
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
    return ""


def _fake_completion(model: str, content: str, stream: bool) -> Response:
    """Return a well-formed OpenAI completion response with zero tokens."""
    cid = f"chatcmpl-curfew-{uuid.uuid4().hex[:8]}"
    ts  = int(time.time())

    if stream:
        def _iter():
            role_chunk = {
                "id": cid, "object": "chat.completion.chunk", "created": ts, "model": model,
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(role_chunk)}\n\n"
            content_chunk = {
                "id": cid, "object": "chat.completion.chunk", "created": ts, "model": model,
                "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(content_chunk)}\n\n"
            stop_chunk = {
                "id": cid, "object": "chat.completion.chunk", "created": ts, "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(stop_chunk)}\n\n"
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


async def _forward(request: Request, body_bytes: bytes) -> Response:
    path    = request.url.path
    query   = str(request.url.query)
    url     = f"{UPSTREAM}{path}" + (f"?{query}" if query else "")
    headers = {k: v for k, v in request.headers.items()
               if k.lower() not in ("host", "content-length")}
    is_stream = b'"stream":true' in body_bytes or b'"stream": true' in body_bytes

    if is_stream:
        async def _iter() -> AsyncIterator[bytes]:
            async with _client.stream(request.method, url,
                                      headers=headers, content=body_bytes) as r:
                async for chunk in r.aiter_bytes():
                    yield chunk
        return StreamingResponse(_iter(), media_type="text/event-stream")

    resp = await _client.request(request.method, url,
                                 headers=headers, content=body_bytes)
    return Response(content=resp.content, status_code=resp.status_code,
                    media_type=resp.headers.get("content-type", "application/json"))


# ── Gate ──────────────────────────────────────────────────────────────────────

@app.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Response:
    body_bytes = await request.body()
    try:
        body = json.loads(body_bytes)
    except Exception:
        body = {}

    model  = body.get("model", "gpt-4o")
    stream = body.get("stream", False)
    text   = _extract_last_user_text(body)
    low    = text.lower()

    # Wake phrase, clear lock and forward
    if WAKE_PHRASE and WAKE_PHRASE in low:
        if LOCK_FILE.exists():
            try:
                LOCK_FILE.unlink()
            except Exception:
                pass
        return await _forward(request, body_bytes)

    # Override phrases, pass through without clearing lock
    if any(p in low for p in NO_SLEEP):
        return await _forward(request, body_bytes)

    # Sleeping, return zero-token gate response
    if LOCK_FILE.exists():
        return _fake_completion(model, SLEEP_MSG, stream)

    # Awake, forward normally
    return await _forward(request, body_bytes)


@app.api_route("/{path:path}",
               methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
async def passthrough(request: Request, path: str) -> Response:
    body_bytes = await request.body()
    return await _forward(request, body_bytes)


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("SLEEP_GATE_PORT", "8080"))
    uvicorn.run("proxy:app", host="0.0.0.0", port=port, reload=False)
