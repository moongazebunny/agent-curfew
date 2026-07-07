# agent-curfew

**Zero-token downtime enforcement for OpenAI agents.**

Your agent doesn't know when to stop. Left unchecked it'll run at 3am, burn through your API budget on low-priority tasks, and spiral on work that could wait until morning. `agent-curfew` enforces a sleep window at the proxy level, during off-hours, requests are intercepted and returned immediately with zero API cost. No code changes to your agent required.

## How it works

```
Your Agent
    │
    │  OPENAI_BASE_URL=http://localhost:8080/v1
    ▼
 proxy.py  ◄─── lock file present? → return zero-token response
    │                no lock?       → forward to OpenAI
    ▼
api.openai.com
    ▲
trigger.py  (cron, optional), manages the lock + sends Telegram notifications
             the proxy also enforces the window itself, cron is not required
```

## Quick start

```bash
git clone https://github.com/freeze1999/agent-curfew
cd agent-curfew
pip install -r requirements.txt
```

Create a `.env` file:

```env
AGENT_SLEEP_START=23        # 11pm, start blocking
AGENT_SLEEP_END=8           # 8am , stop blocking
AGENT_TIMEZONE=America/New_York
AGENT_WAKE_PHRASE=override-abc123   # secret phrase to bypass gate
```

Start the proxy (binds to localhost by default; set `SLEEP_GATE_HOST` only if
you understand you are exposing an unauthenticated forwarding proxy to that
network):

```bash
python3 proxy.py
```

Point your agent at the proxy, **one line change**:

```python
from openai import OpenAI

client = OpenAI(
    api_key=os.environ["OPENAI_API_KEY"],
    base_url="http://localhost:8080/v1",  # ← add this
)
```

Optionally add the cron job (for Telegram notifications and lock-file
control; the proxy enforces the window on its own either way):

```cron
* * * * * cd /path/to/agent-curfew && python3 trigger.py >> ~/.agent-curfew/sleep.log 2>&1
```

Done. Your agent now goes dark at 11pm and comes back at 8am.

## Works with any OpenAI-compatible agent

```python
# OpenAI Agents SDK
from agents import Agent, Runner
client = OpenAI(base_url="http://localhost:8080/v1")

# LangChain
from langchain_openai import ChatOpenAI
llm = ChatOpenAI(openai_api_base="http://localhost:8080/v1")

# LlamaIndex, AutoGen, CrewAI, etc.
#: anything that accepts a base_url or api_base override
```

## Configuration

| Env var | Default | Description |
|---------|---------|-------------|
| `AGENT_SLEEP_START` | `23` | Hour to begin blocking (24h format) |
| `AGENT_SLEEP_END` | `8` | Hour to stop blocking |
| `AGENT_TIMEZONE` | `UTC` | pytz timezone string |
| `AGENT_WAKE_PHRASE` | _(off)_ | Phrase in a message that immediately clears the lock |
| `AGENT_SLEEP_MSG` | see below | Response returned during sleep window |
| `AGENT_NO_SLEEP_PHRASES` | _(off)_ | Opt-in phrases that bypass the gate for one message |
| `OPENAI_UPSTREAM_URL` | `https://api.openai.com` | Real API base, swap for Azure, local LLM, etc. |
| `SLEEP_GATE_HOST` | `127.0.0.1` | Interface to bind. Anything wider exposes an open forwarding proxy |
| `SLEEP_GATE_PORT` | `8080` | Proxy listen port |
| `SLEEP_GATE_STATE_DIR` | `~/.agent-curfew` | Directory for lock and log files |
| `TELEGRAM_BOT_TOKEN` | _(off)_ | Optional, notify when agent enters/leaves sleep window |
| `TELEGRAM_CHAT_ID` | _(off)_ | Telegram chat to send notifications to |

Default sleep message:
```
Agent is outside its active hours. Try again later.
```

## Manual control

```bash
# Immediate sleep: block all requests now
touch ~/.agent-curfew/.agent_sleep.lock

# Immediate wake: unblock now
rm ~/.agent-curfew/.agent_sleep.lock

# Skip today's window entirely
echo "{\"date\":\"$(date +%Y-%m-%d)\"}" > ~/.agent-curfew/.agent_no_sleep_skip

# Watch the log
tail -f ~/.agent-curfew/sleep.log
```

## What gets blocked

`POST /v1/chat/completions`, `POST /v1/responses`, and `POST /v1/completions`
trigger the gate. All other endpoints (`/v1/models`, `/v1/embeddings`, etc.)
pass through regardless, the gate targets generation cost, not API access.

## A word on bypass phrases

`AGENT_WAKE_PHRASE` and `AGENT_NO_SLEEP_PHRASES` are matched inside the
message text, which means they are passwords sent in cleartext through the
model's own context. Anyone, or anything, that can write a user message can
say them, including a prompt-injected agent talking to itself. They ship
disabled. If you enable one, choose a long unusual phrase and treat it like a
credential.

## Status

What this is: a zero-token curfew for OpenAI-compatible generation traffic,
enforced at a local proxy.

What this is NOT: an authentication layer (bind it to localhost), a gate on
non-generation endpoints (models, embeddings, files all pass through), or a
guarantee against a determined caller who controls the environment. The
window logic and response shapes are unit-tested; the forwarding path is
exercised manually against a local echo upstream.

## Known limitations

- Single-process proxy, concurrent requests queue rather than parallelize
- Sleep window is hour-granularity (no minute-level precision)
- Lock file is local, distributed/multi-node setups need shared storage
