import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import probe


class StructuredJobPostingTests(unittest.TestCase):
    def analyse(self, job):
        html = '<script type="application/ld+json">' + json.dumps({"@graph": [job]}) + '</script>'
        return probe.analyse_page(html, "https://careers.example/jobs/")

    def test_extracts_employer_identifier_and_absolute_job_url(self):
        result = self.analyse({
            "@type": "JobPosting", "title": "Software Engineer",
            "identifier": {"propertyID": "req", "value": "REQ-42"},
            "hiringOrganization": {"@type": "Organization", "name": "Example Ltd"},
            "url": "/job/42", "datePosted": "2026-12-30"
        })
        job = result["jobposting_samples"][0]
        self.assertEqual(job["company"], "Example Ltd")
        self.assertEqual(job["id"], "REQ-42")
        self.assertEqual(job["apply_url"], "https://careers.example/job/42")

    def test_missing_url_is_not_misrepresented_as_apply_url(self):
        result = self.analyse({"@type": "JobPosting", "title": "Analyst"})
        job = result["jobposting_samples"][0]
        self.assertEqual(job["apply_url"], "")
        self.assertEqual(job["job_url"], "")

    def test_successfactors_detected_as_platform_adapter(self):
        result = probe.analyse_page(
            '<script src="https://jobs2web.com/client.js"></script>',
            "https://careers.example/"
        )
        self.assertIn("successfactors", result["ats"])
        self.assertIn("successfactors", result["supported_adapters"])
        self.assertEqual(result["adapter_status"], "existing-adapter")


if __name__ == "__main__":
    unittest.main()
