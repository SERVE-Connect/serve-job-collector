import os
import sys
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import validate_adapters


def candidate(title="Engineer"):
    return {
        "title": title, "company": "Example", "id": "42", "location": "Pune, India",
        "posted_dt": datetime(2026, 12, 30, tzinfo=timezone.utc),
        "apply_url": "https://careers.example/job/42/", "source": "workday",
    }


class AdapterValidationTests(unittest.TestCase):
    def test_successful_validation_keeps_job_detail_distinct_from_apply_url(self):
        c = candidate()
        result = validate_adapters.assess(
            "workday", "Example", {}, lambda board: [c], lambda row: True, 3
        )
        self.assertEqual(result["status"], "verified-sample")
        self.assertEqual(result["verified_count"], 1)
        job = result["jobs"][0]
        self.assertEqual(job["job_detail_url"], "https://careers.example/job/42/")
        self.assertEqual(job["application_url"], "")
        self.assertEqual(job["application_url_status"], "job-detail-url-only")
        self.assertTrue(job["verified_open"])

    def test_adapter_failure_is_reported_without_aborting_other_sources(self):
        def broken(board):
            raise RuntimeError("unexpected parser failure")
        result = validate_adapters.assess("successfactors", "Wipro", {}, broken, lambda row: False, 2)
        self.assertEqual(result["status"], "adapter-error")
        self.assertIn("unexpected parser failure", result["error"])

    def test_failed_vacancy_verification_is_not_counted_as_open(self):
        result = validate_adapters.assess(
            "workday", "Example", {}, lambda board: [candidate()], lambda row: False, 1
        )
        self.assertEqual(result["status"], "listed-but-not-verified")
        self.assertEqual(result["verified_count"], 0)
        self.assertFalse(result["jobs"][0]["verified_open"])


    def test_rate_limit_is_reported_as_a_distinct_outcome(self):
        def limited(board):
            raise RuntimeError("HTTP 429 (rate limited; retry later)")
        result = validate_adapters.assess("workday", "Accenture", {}, limited, lambda row: False, 1)
        self.assertEqual(result["status"], "rate-limited")

    def test_sample_limit_is_enforced_by_assessor(self):
        rows = [candidate(str(i)) for i in range(5)]
        result = validate_adapters.assess("workday", "Example", {}, lambda board: rows, lambda row: True, 2)
        self.assertEqual(len(result["jobs"]), 2)
        self.assertEqual(result["listed_count"], 5)


if __name__ == "__main__":
    unittest.main()
