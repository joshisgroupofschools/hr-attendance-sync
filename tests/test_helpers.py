import unittest
from datetime import date, datetime

from extract_schoolknot_attendance import _capture_staff_records, _date_ranges, _days, _parse_day
from send_snapshot import audience_for
from sync_range import choose_range


class ExtractorHelperTests(unittest.TestCase):
    def test_date_parser_accepts_iso_date(self):
        self.assertEqual(_parse_day("2026-12-01", "start"), date(2026, 12, 1))

    def test_date_parser_rejects_non_iso_date(self):
        with self.assertRaises(SystemExit):
            _parse_day("01-12-2026", "start")

    def test_days_include_both_endpoints(self):
        self.assertEqual(
            list(_days(date(2026, 12, 1), date(2026, 12, 3))),
            [date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)],
        )

    def test_ranges_split_at_month_boundaries_without_gaps(self):
        self.assertEqual(
            list(_date_ranges(date(2026, 11, 29), date(2026, 12, 2))),
            [
                (date(2026, 11, 29), date(2026, 11, 30)),
                (date(2026, 12, 1), date(2026, 12, 2)),
            ],
        )

    def test_staff_capture_keeps_only_attendance_roster_fields(self):
        class Response:
            url = "https://analytics.schoolknot.com/staff/get_employees"
            headers = {"content-type": "application/json"}

            @staticmethod
            def json():
                return {"employees": [{
                    "emp_reg_id": "TEST-001", "full_name": "Test Staff", "biometric_id": "BIO-1",
                    "login_time": "08:00", "logout_time": "16:00", "schedule_id": "SHIFT-1",
                    "status": "Active", "date_of_joining": "2025-06-01", "last_working_date": "",
                    "bank_account": "sensitive-and-not-allowed",
                }]}

        captured = {}
        timing_sources = {}
        _capture_staff_records(Response(), captured, timing_sources)
        record = captured["TEST-001"]
        self.assertEqual(record["source_login_time"], "08:00")
        self.assertEqual(record["source_logout_time"], "16:00")
        self.assertNotIn("bank_account", record)
        self.assertEqual(timing_sources["TEST-001"], {"employee_id": "", "school_id": ""})

    def test_staff_capture_keeps_profile_lookup_keys_separate_from_saved_roster(self):
        class Response:
            url = "https://analytics.schoolknot.com/staff/get_employees"
            headers = {"content-type": "application/json"}

            @staticmethod
            def json():
                return {"employees": [{"emp_reg_id": "TEST-002", "employee_id": "internal-2",
                    "school_id": "school-1", "full_name": "Test Staff", "bank_account": "private"}]}

        captured, timing_sources = {}, {}
        _capture_staff_records(Response(), captured, timing_sources)
        self.assertEqual(timing_sources["TEST-002"], {"employee_id": "internal-2", "school_id": "school-1"})
        self.assertNotIn("employee_id", captured["TEST-002"])
        self.assertNotIn("school_id", captured["TEST-002"])
        self.assertNotIn("bank_account", captured["TEST-002"])

    def test_profile_lookup_falls_back_to_source_record_id(self):
        class Response:
            url = "https://analytics.schoolknot.com/staff/get_employees"
            headers = {"content-type": "application/json"}

            @staticmethod
            def json():
                return {"employees": [{"emp_reg_id": "TEST-003", "id": "internal-3", "school_id": "school-1"}]}

        captured, timing_sources = {}, {}
        _capture_staff_records(Response(), captured, timing_sources)
        self.assertEqual(timing_sources["TEST-003"], {"employee_id": "internal-3", "school_id": "school-1"})

    def test_late_evening_run_still_syncs_the_school_day(self):
        cron = "35 0,4,6,8,10,14,16,18,20,22 * * *"
        self.assertEqual(choose_range(datetime(2026, 12, 22, 2, 49), "schedule", cron, "2026-12-01"),
                         ("2026-12-19", "2026-12-21"))
        self.assertEqual(choose_range(datetime(2026, 12, 2, 13, 0), "schedule", cron, "2026-12-01"),
                         ("2026-12-01", "2026-12-02"))

    def test_history_and_manual_ranges(self):
        now = datetime(2026, 12, 30, 19, 2)
        self.assertEqual(choose_range(now, "schedule", "32 13 * * *", "2026-12-01"), ("2026-12-01", "2026-12-30"))
        self.assertEqual(choose_range(now, "workflow_dispatch", "", "2026-12-01", "2026-12-18"),
                         ("2026-12-18", "2026-12-30"))

    def test_token_audience_is_bound_to_the_payload(self):
        self.assertNotEqual(audience_for("a"), audience_for("b"))


if __name__ == "__main__":
    unittest.main()
