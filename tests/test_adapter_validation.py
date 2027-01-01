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
        result = validate_adapters.assess("successfactors", "Example", {}, broken, lambda row: False, 2)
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

    def test_wipro_response_diagnostic_counts_markup_and_sanitises_excerpt(self):
        class Headers(dict):
            pass
        class Response:
            headers = Headers({"Content-Type": "text/html; charset=utf-8"})
            def read(self):
                return b'<ul data-testid="jobCardList"><li data-testid="jobCard"><a class="jobCardTitle">Engineer</a> user@example.com</li></ul>'
            def geturl(self):
                return "https://careers.wipro.com/search/"
            def getcode(self):
                return 200
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
        with patch.object(validate_adapters.request, "urlopen", return_value=Response()):
            result = validate_adapters.diagnose_wipro_response({"url": "https://careers.wipro.com", "location_search": "India"})
        self.assertEqual(result["diagnostic_outcome"], "job-card-markup-present")
        self.assertEqual(result["http_status"], 200)
        self.assertGreater(result["marker_counts"]["jobCardTitle"], 0)
        self.assertNotIn("user@example.com", result["excerpt"])
        self.assertIn("[redacted-email]", result["excerpt"])

    def test_wipro_response_diagnostic_classifies_http_error(self):
        class Headers(dict):
            pass
        exc = validate_adapters.error.HTTPError(
            "https://careers.wipro.com/search/", 403, "Forbidden",
            Headers({"Content-Type": "text/html"}), None
        )
        exc.read = lambda amount=None: b"<html>Access Denied</html>"
        with patch.object(validate_adapters.request, "urlopen", side_effect=exc):
            result = validate_adapters.diagnose_wipro_response({"url": "https://careers.wipro.com", "location_search": "India"})
        self.assertEqual(result["diagnostic_outcome"], "http-error")
        self.assertEqual(result["http_status"], 403)
        self.assertIn("Access Denied", result["excerpt"])


if __name__ == "__main__":
    unittest.main()
