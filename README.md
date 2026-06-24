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
trigger.py  (cron, every minute), creates/removes lock based on time window
```

## Quick start

```bash
git clone https://github.com/yourname/agent-curfew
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

Start the proxy:

```bash
uvicorn proxy:app --host 0.0.0.0 --port 8080
```

Point your agent at the proxy, **one line change**:

```python
from openai import OpenAI

client = OpenAI(
    api_key=os.environ["OPENAI_API_KEY"],
    base_url="http://localhost:8080/v1",  # ← add this
)
```

Add the cron job:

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
| `AGENT_NO_SLEEP_PHRASES` | `override,skip curfew,emergency,urgent` | Phrases that bypass the gate for one message |
| `OPENAI_UPSTREAM_URL` | `https://api.openai.com` | Real API base, swap for Azure, local LLM, etc. |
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

Only `POST /v1/chat/completions` triggers the gate. All other endpoints (`/v1/models`, `/v1/embeddings`, etc.) pass through regardless, the gate targets generation cost, not API access.

## Known limitations

- Single-process proxy, concurrent requests queue rather than parallelize
- Sleep window is hour-granularity (no minute-level precision)
- Lock file is local, distributed/multi-node setups need shared storage
