#!/usr/bin/env python3
"""
Sleep System, Time-Window Engine

Manages the agent's sleep/wake state based on a configurable time window.
Agents don't need to run at 3am, this enforces scheduled downtime so
they don't burn tokens, hammer APIs, or spiral on tasks overnight.

Configuration (env vars or .env in this directory):
  AGENT_SLEEP_START   Hour to begin sleep window, 24h format (default: 23 = 11pm)
  AGENT_SLEEP_END     Hour to end sleep window   (default: 8  =  8am)
  AGENT_TIMEZONE      pytz timezone string        (default: UTC)
  SLEEP_GATE_STATE_DIR Directory for lock/log files (default: ~/.agent-curfew)

Telegram notifications (optional):
  TELEGRAM_BOT_TOKEN
  TELEGRAM_CHAT_ID
"""

import json
import os
from datetime import datetime
from pathlib import Path

import pytz
import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

# ── State paths ────────────────────────────────────────────────────────────────
_STATE_DIR    = Path(os.getenv("SLEEP_GATE_STATE_DIR",
                     str(Path.home() / ".agent-curfew")))
_STATE_DIR.mkdir(parents=True, exist_ok=True)

LOCK_FILE     = _STATE_DIR / ".agent_sleep.lock"
SKIP_FILE     = _STATE_DIR / ".agent_no_sleep_skip"
LOG_FILE      = _STATE_DIR / "sleep.log"

# ── Config ────────────────────────────────────────────────────────────────────
_tz_name         = os.getenv("AGENT_TIMEZONE", "UTC")
TIMEZONE         = pytz.timezone(_tz_name)
_SLEEP_START     = int(os.getenv("AGENT_SLEEP_START", "23"))   # 11pm
_SLEEP_END       = int(os.getenv("AGENT_SLEEP_END",   "8"))    #  8am
TELEGRAM_TOKEN   = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")


# ── Utilities ──────────────────────────────────────────────────────────────────

def log(msg: str):
    timestamp = datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")
    with open(LOG_FILE, "a") as f:
        f.write(f"[{timestamp}] {msg}\n")
    print(msg)


def is_sleeping() -> bool:
    return LOCK_FILE.exists()


def create_lock(reason: str = "scheduled"):
    LOCK_FILE.touch()
    log(f"Agent sleeping ({reason})")
    _notify(f"[agent-curfew] Agent entered sleep window. Requests blocked until {_SLEEP_END}:00.")


def remove_lock(reason: str = "scheduled"):
    if LOCK_FILE.exists():
        LOCK_FILE.unlink()
    log(f"Agent awake ({reason})")
    _notify(f"[agent-curfew] Agent left sleep window. Requests forwarding normally.")


def is_in_sleep_window(now: datetime | None = None,
                       start: int | None = None,
                       end: int | None = None) -> bool:
    """Returns True if the hour falls within the sleep window. `now`, `start`
    and `end` are injectable so the logic tests without a clock."""
    hour  = (now or datetime.now(TIMEZONE)).hour
    start = _SLEEP_START if start is None else start
    end   = _SLEEP_END if end is None else end
    if start > end:
        # Overnight window e.g. 23 → 8: spans midnight
        return hour >= start or hour < end
    # Same-day window e.g. 13 → 17
    return start <= hour < end


def is_skip_active(now: datetime | None = None) -> bool:
    """Returns True if a manual skip is set for today."""
    if not SKIP_FILE.exists():
        return False
    today = (now or datetime.now(TIMEZONE)).strftime("%Y-%m-%d")
    try:
        data = json.loads(SKIP_FILE.read_text())
        return data.get("date") == today
    except Exception:
        return False


def set_skip():
    """Skip today's sleep window enforcement."""
    today = datetime.now(TIMEZONE).strftime("%Y-%m-%d")
    SKIP_FILE.write_text(json.dumps({"date": today}))
    log("Sleep window skipped for today")


def _notify(text: str):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": text},
            timeout=5,
        )
    except Exception:
        pass
