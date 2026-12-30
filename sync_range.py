"""Choose the dates for a run. GitHub can start scheduled jobs hours late."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

HISTORY_CRON = "32 13 * * *"


def choose_range(now: datetime, event: str, cron: str, configured: str,
                 requested_start: str = "", requested_end: str = "") -> tuple[str, str]:
    # A run that slips past midnight still belongs to the previous school day.
    last_day = now.date() - timedelta(days=1) if now.hour < 6 else now.date()
    if event == "schedule" and cron != HISTORY_CRON:
        # Re-read recent days so one delayed or dropped run repairs itself.
        start = (last_day - timedelta(days=2)).isoformat()
        return max(start, configured) if configured else start, last_day.isoformat()
    return requested_start or configured, requested_end or last_day.isoformat()


if __name__ == "__main__":
    env = {key: os.environ.get(key, "").strip() for key in
           ("EVENT_NAME", "SCHEDULE_CRON", "CONFIGURED_START_DATE", "REQUESTED_START_DATE", "REQUESTED_END_DATE")}
    first, last = choose_range(datetime.now(ZoneInfo("Asia/Kolkata")), env["EVENT_NAME"], env["SCHEDULE_CRON"],
                               env["CONFIGURED_START_DATE"], env["REQUESTED_START_DATE"], env["REQUESTED_END_DATE"])
    print(f"start_date={first}\nend_date={last}")
