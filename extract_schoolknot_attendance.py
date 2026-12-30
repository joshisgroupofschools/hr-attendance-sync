"""Read a complete date range of raw SchoolKnot staff attendance records.

The script authenticates through the regular SchoolKnot login page and only
replays the observed staff-attendance read request. It never submits a
SchoolKnot write action. Identifiable rows are written only to a temporary
snapshot file that send_snapshot.py posts to the private importer. This repository
and its logs are public, so stdout never contains staff data or counts.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

BASE = "https://schoolknot.com"
LOGIN_URL = f"{BASE}/management_login.php"
ATTENDANCE_API = "https://analytics.schoolknot.com/staff_attendance/get_staff_attendance"
STAFF_API_HOST = "analytics.schoolknot.com"
STAFF_TIMING_API = "https://schoolknot.com/api_new/admin_dashboard/get_employee_timming.php"


def _parse_day(value: str, label: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise SystemExit(f"{label} must use YYYY-MM-DD.") from None


def _date_ranges(start: date, end: date):
    cursor = start
    while cursor <= end:
        month_end = date(cursor.year, cursor.month, 28) + timedelta(days=4)
        month_end = month_end - timedelta(days=month_end.day)
        chunk_end = min(end, month_end)
        yield cursor, chunk_end
        cursor = chunk_end + timedelta(days=1)


def _main() -> int:
    username = os.environ.get("SCHOOLKNOT_USERNAME", "")
    password = os.environ.get("SCHOOLKNOT_PASSWORD", "")
    start_text = os.environ.get("HR_ATTENDANCE_START_DATE", "").strip()
    if not username or not password:
        raise SystemExit("SchoolKnot sign-in is not configured in GitHub Secrets.")
    if not start_text:
        raise SystemExit("Set HR_ATTENDANCE_START_DATE after confirming the academic-year start date.")
    start = _parse_day(start_text, "HR_ATTENDANCE_START_DATE")
    end = _parse_day(
        os.environ.get("HR_ATTENDANCE_END_DATE")
        or datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat(),
        "HR_ATTENDANCE_END_DATE",
    )
    if end < start:
        raise SystemExit("Attendance end date is earlier than start date.")
    if (end - start).days > 400:
        raise SystemExit("Refusing a date range over 400 days; review the configured academic year.")

    attendance_request: dict = {}
    run_dates: list[dict] = []
    month_records: dict[str, list[dict]] = {}
    staff_records: dict[str, dict] = {}
    staff_timing_sources: dict[str, dict] = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context()
        page = context.new_page()
        page.set_default_timeout(20_000)
        page.on("request", lambda request: _capture_attendance_request(request, attendance_request))
        page.on("response", lambda response: _capture_staff_records(response, staff_records, staff_timing_sources))
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30_000)
        page.locator('input[name="username"]').fill(username)
        page.locator('input[name="password"]').fill(password)
        page.locator("form").filter(has=page.locator('input[name="username"]')).evaluate(
            "form => form.requestSubmit()"
        )
        try:
            page.wait_for_url("**/admin-dashboard-ang/**", timeout=20_000)
        except Exception:
            page.wait_for_load_state("domcontentloaded", timeout=10_000)
        if "management_login" in page.url.casefold() and page.locator('input[name="password"]').count():
            raise SystemExit("SchoolKnot sign-in failed; check account access or security prompts.")

        attendance_url = os.environ.get("SCHOOLKNOT_ATTENDANCE_URL", "").strip()
        if attendance_url.startswith("/"):
            attendance_url = BASE + attendance_url
        parsed = urlparse(attendance_url)
        if parsed.scheme != "https" or parsed.netloc != "schoolknot.com" or "#/" not in attendance_url:
            raise SystemExit("Set SCHOOLKNOT_ATTENDANCE_URL to the signed-in staff attendance screen.")
        page.evaluate("route => { window.location.hash = route; }", "#/" + attendance_url.split("#/", 1)[1])
        for _ in range(40):
            page.wait_for_timeout(500)
            if attendance_request.get("body"):
                break
        if not attendance_request.get("body"):
            raise SystemExit("SchoolKnot attendance screen did not issue the expected read request.")

        source_body = attendance_request["body"]
        source_type = attendance_request["content_type"]
        source_headers = {
            key: value for key, value in attendance_request["headers"].items()
            if key.casefold() in {"accept", "authorization", "content-type", "origin", "referer", "x-requested-with"}
        }

        for chunk_start, chunk_end in _date_ranges(start, end):
            chunk_rows: list[dict] = []
            for day in _days(chunk_start, chunk_end):
                response = _request_day(page, source_body, source_type, source_headers, day.isoformat())
                if not response.ok:
                    raise SystemExit(f"SchoolKnot returned HTTP {response.status} for {day.isoformat()}.")
                try:
                    payload = response.json()
                except Exception:
                    raise SystemExit(f"SchoolKnot returned an unreadable response for {day.isoformat()}.") from None
                if not isinstance(payload, dict) or str(payload.get("date", "")) != day.isoformat():
                    raise SystemExit(f"SchoolKnot did not confirm the requested date {day.isoformat()}.")
                rows = payload.get("data")
                if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                    raise SystemExit(f"SchoolKnot returned an invalid attendance list for {day.isoformat()}.")
                staff_ids = [str(row.get("reg_id", "")).strip() for row in rows]
                if len(staff_ids) != len(set(staff_ids)) or any(not staff_id for staff_id in staff_ids):
                    raise SystemExit(f"SchoolKnot returned duplicate or missing staff IDs for {day.isoformat()}.")
                for row in rows:
                    chunk_rows.append({"attendance_date": day.isoformat(), "raw": row})
                run_dates.append({
                    "attendance_date": day.isoformat(),
                    "row_count": len(rows),
                    "unique_staff_ids": len(set(staff_ids)),
                    "response_status": payload.get("status"),
                    "response_date_matches": True,
                })
                time.sleep(0.1)
            month_key = chunk_start.strftime("%Y-%m")
            month_records[month_key] = chunk_rows

        # The two read-only roster routes expose the source staff schedule,
        # employment dates and biometric ID. Values are allowlisted in memory;
        # unrelated SchoolKnot profile and payroll fields are discarded.
        for route in ("#/5/manage-employees", "#/5/manage-teachers"):
            page.evaluate("route => { window.location.hash = route; }", route)
            kind = "employee" if route.endswith("employees") else "teacher"
            for _ in range(40):
                page.wait_for_timeout(500)
                if any(item["source_kind"] == kind for item in staff_records.values()):
                    break
            else:
                raise SystemExit(f"SchoolKnot did not return the {kind} list; refusing a partial roster.")
        page.wait_for_timeout(1_000)
        attendance_staff_ids = {
            str((row.get("raw") or {}).get("reg_id") or "").strip()
            for rows in month_records.values()
            for row in rows
            if str((row.get("raw") or {}).get("reg_id") or "").strip()
        }
        # Staff who have left can remain in older attendance; many unmatched
        # people means the roster is incomplete.
        unmatched = attendance_staff_ids - set(staff_records)
        if len(unmatched) > max(5, len(staff_records) // 5):
            raise SystemExit("SchoolKnot staff roster is incomplete compared with attendance.")

        # The employee list can omit shift times. SchoolKnot's read-only staff
        # profile calls this endpoint to populate Shift Timings.
        timing_count = 0
        shape_keys, shape_days, shape_varies = set(), set(), False
        for staff_id, source in staff_timing_sources.items():
            employee_id = source.get("employee_id")
            school_id = source.get("school_id")
            if not employee_id or not school_id:
                continue
            response = page.request.post(
                STAFF_TIMING_API,
                data=json.dumps({"employee_id": employee_id, "school_id": school_id, "shif_timing": 1}),
                headers={"Content-Type": "application/json", "Accept": "application/json, text/plain, */*",
                         "Origin": BASE, "Referer": BASE + "/admin-dashboard-ang/", "X-Requested-With": "XMLHttpRequest"},
                timeout=30_000,
            )
            if not response.ok:
                continue
            try:
                timing_payload = response.json()
            except Exception:
                continue
            details = timing_payload.get("weekDetails", []) if isinstance(timing_payload, dict) else []
            if not isinstance(details, list):
                continue
            # A staff profile's timing endpoint returns its applicable weekly
            # schedule in weekDetails. Keep only the two verified raw fields.
            rows = [item for item in details if isinstance(item, dict)]
            shape_keys.update(key for item in rows for key in item if re.fullmatch(r"[A-Za-z_]{1,30}", key))
            shape_days.update(f"{key}={value}" for item in rows for key, value in item.items()
                              if "day" in key.casefold() and re.fullmatch(r"[A-Za-z]{2,9}|[0-7]", str(value)))
            shape_varies = shape_varies or len({(item.get("login_time"), item.get("logout_time")) for item in rows
                                                if item.get("login_time") and item.get("logout_time")}) > 1
            valid = next((item for item in details if isinstance(item, dict) and
                          str(item.get("login_time") or "").strip() and
                          str(item.get("logout_time") or "").strip()), None)
            if not valid:
                continue
            staff_records[staff_id]["source_login_time"] = str(valid["login_time"]).strip()
            staff_records[staff_id]["source_logout_time"] = str(valid["logout_time"]).strip()
            timing_count += 1
            time.sleep(0.05)

        if not timing_count and not any(item["source_login_time"] for item in staff_records.values()):
            raise SystemExit("SchoolKnot staff profiles returned no usable shift timing records.")

        print("Timing fields:", sorted(shape_keys), sorted(shape_days), "differs by day:", shape_varies)
        browser.close()

    output_dir = Path("output")
    output_dir.mkdir(exist_ok=True)
    snapshot_path = output_dir / "attendance_snapshot.json"
    snapshot_path.write_text(json.dumps({
        "schema_version": 1,
        "source": "schoolknot_staff_attendance",
        "school_scope": "single_school",
        "from_date": start.isoformat(),
        "to_date": end.isoformat(),
        "date_checks": run_dates,
        "monthly_records": month_records,
        "staff_records": list(staff_records.values()),
    }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Extracted and verified {start.isoformat()} to {end.isoformat()}.")
    return 0


def _days(start: date, end: date):
    cursor = start
    while cursor <= end:
        yield cursor
        cursor += timedelta(days=1)


def _capture_attendance_request(request, output: dict) -> None:
    parts = urlparse(request.url)
    if parts.netloc == "analytics.schoolknot.com" and parts.path.endswith("/staff_attendance/get_staff_attendance"):
        if request.post_data:
            output.update(body=request.post_data, headers=request.headers, content_type=request.headers.get("content-type", ""))


def _capture_staff_records(response, output: dict[str, dict], timing_sources: dict[str, dict] | None = None) -> None:
    """Capture only staff fields required for attendance and eligibility."""
    parts = urlparse(response.url)
    if parts.netloc != STAFF_API_HOST or parts.path.casefold() not in {
        "/staff/get_employees", "/staff/get_teachers"
    } or "json" not in response.headers.get("content-type", "").casefold():
        return
    try:
        payload = response.json()
    except Exception:
        return
    if not isinstance(payload, dict):
        return
    is_employee = parts.path.casefold().endswith("get_employees")
    kind = "employee" if is_employee else "teacher"
    id_field = "emp_reg_id" if is_employee else "teacher_reg_id"
    source_rows = payload.get("employees" if is_employee else "teachers", [])
    if not isinstance(source_rows, list):
        return
    for row in source_rows:
        if not isinstance(row, dict):
            continue
        staff_id = str(row.get(id_field) or "").strip()
        if not staff_id:
            continue
        name = row.get("full_name") or " ".join(
            str(row.get(key) or "").strip()
            for key in ("first_name", "middle_name", "last_name")
            if str(row.get(key) or "").strip()
        )
        record = {
            "staff_id": staff_id,
            "name": str(name or "").strip(),
            "biometric_id": str(row.get("biometric_id") or "").strip(),
            "source_login_time": str(row.get("login_time") or "").strip(),
            "source_logout_time": str(row.get("logout_time") or "").strip(),
            "schedule_id": str(row.get("schedule_id") or "").strip(),
            "employment_status": str(row.get("status") or "").strip(),
            "date_of_joining": str(row.get("date_of_joining") or row.get("doj") or "").strip(),
            "last_working_date": str(row.get("last_working_date") or "").strip(),
            "source_kind": kind,
        }
        output[staff_id] = record
        if timing_sources is not None:
            timing_sources[staff_id] = {
                "employee_id": str(row.get("employee_id") or row.get("teacher_id") or row.get("id") or "").strip(),
                "school_id": str(row.get("school_id") or "").strip(),
            }


def _request_day(page, body: str, content_type: str, headers: dict, requested_date: str):
    if "application/json" in content_type.casefold():
        payload = json.loads(body)
        payload["date"] = requested_date
        return page.request.post(ATTENDANCE_API, data=json.dumps(payload), headers=headers, timeout=30_000)
    if "application/x-www-form-urlencoded" in content_type.casefold():
        payload = dict(parse_qsl(body))
        payload["date"] = requested_date
        return page.request.post(ATTENDANCE_API, data=urlencode(payload), headers=headers, timeout=30_000)
    raise SystemExit("SchoolKnot attendance request format changed; refusing to import.")


if __name__ == "__main__":
    try:
        raise SystemExit(_main())
    except Exception as exc:  # Playwright errors can include request headers and cookies.
        raise SystemExit(f"Extraction stopped: {type(exc).__name__}.") from None
