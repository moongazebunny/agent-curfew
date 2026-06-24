#!/usr/bin/env python3
"""
Curfew Trigger, runs every minute via cron.

Checks if the current time falls within the sleep window and
creates/removes the lock file accordingly.

Install:
  * * * * * cd /path/to/agent-curfew && python3 trigger.py >> ~/.agent-curfew/sleep.log 2>&1
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from sleep_system import (
    create_lock, remove_lock,
    is_sleeping, is_in_sleep_window, is_skip_active, log,
)


def main():
    if is_skip_active():
        log("Manual skip active, sleep window enforcement disabled for today.")
        return

    in_window = is_in_sleep_window()

    if in_window and not is_sleeping():
        create_lock("entered sleep window")
    elif not in_window and is_sleeping():
        remove_lock("left sleep window")
    else:
        log(f"No change, sleeping={is_sleeping()}, in_window={in_window}")


if __name__ == "__main__":
    main()
