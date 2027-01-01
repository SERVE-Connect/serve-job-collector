#!/usr/bin/env python3
"""Read-only, bounded validation of existing employer ATS adapters.

This diagnostic never calls collector.run(), writes companies.json, or writes job data.
It lists a small sample and verifies each vacancy through the existing adapter.
"""
import argparse
import json
import os
import re

import collector

ROOT = os.path.dirname(os.path.abspath(__file__))


def load_config():
    with open(os.path.join(ROOT, "companies.json"), encoding="utf-8") as f:
        return json.load(f)


def sources(config):
    workday = next((b for b in config.get("workday", []) if b.get("name") == "Accenture"), None)
    if not workday:
        raise RuntimeError("Accenture Workday configuration not found in companies.json")
    # Wipro is intentionally a temporary test configuration, not a production registration.
    wipro = {
        "name": "Wipro",
        "url": "https://careers.wipro.com",
        "location_search": "India",
        "max_pages": 1,
    }
    workday = dict(workday, searches=["Pune", "India"], max_pages=1)
    return {
        "workday": ("Accenture", workday, collector.list_workday, collector.verify_workday),
        "successfactors": ("Wipro", wipro, collector.list_successfactors, collector.verify_successfactors),
    }


def iso(dt):
    return dt.date().isoformat() if dt else ""


def assess(source, company, board, list_fn, verify_fn, limit):
    result = {
        "source": source, "employer": company, "platform": source,
        "status": "not-tested", "listed_count": 0, "sample_limit": limit,
        "verified_count": 0, "jobs": [], "error": "",
    }
    try:
        candidates = list_fn(board)
        result["listed_count"] = len(candidates)
        result["status"] = "listed-no-results" if not candidates else "listed"
        for candidate in candidates[:limit]:
            row = {
                "title": candidate.get("title", ""),
                "employer": candidate.get("company", company),
                "job_id": candidate.get("id", ""),
                "location": candidate.get("location", ""),
                "posting_date": iso(candidate.get("posted_dt")),
                "job_detail_url": candidate.get("apply_url", ""),
                "application_url": "",
                "application_url_status": "not-established",
                "verified_open": False,
                "verification_error": "",
            }
            try:
                row["verified_open"] = bool(verify_fn(candidate))
                if row["verified_open"]:
                    result["verified_count"] += 1
                    # Current adapters expose one URL field, usually the job detail page.
                    # Never claim it is a direct application form without separate evidence.
                    row["application_url_status"] = "job-detail-url-only"
                else:
                    row["verification_error"] = "Adapter did not verify the vacancy as open."
            except Exception as exc:
                row["verification_error"] = str(exc)[:180]
            result["jobs"].append(row)
        if result["verified_count"]:
            result["status"] = "verified-sample"
        elif candidates:
            result["status"] = "listed-but-not-verified"
    except Exception as exc:
        message = str(exc)
        if re.search(r"\\b429\\b|rate.?limit", message, re.I):
            result["status"] = "rate-limited"
        elif re.search(r"\\b403\\b|forbidden|access denied", message, re.I):
            result["status"] = "access-blocked"
        else:
            result["status"] = "adapter-error"
        result["error"] = message[:240]
    return result


def run_validation(selected="both", limit=3):
    config = load_config()
    all_sources = sources(config)
    keys = ("workday", "successfactors") if selected == "both" else (selected,)
    return [assess(key, *all_sources[key], limit) for key in keys]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", choices=("both", "workday", "successfactors"), default="both")
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--out", default="adapter_validation_report")
    args = parser.parse_args()
    if not 1 <= args.limit <= 5:
        parser.error("--limit must be between 1 and 5")
    report = {
        "mode": "read-only adapter validation",
        "production_registration": False,
        "collector_run_called": False,
        "results": run_validation(args.source, args.limit),
    }
    with open(args.out + ".json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    lines = [
        "# Adapter validation",
        "",
        "**Read-only diagnostic.** No production registration or collector run was performed.",
        "",
        "| Employer | Platform | Listed | Verified open | Outcome |",
        "|---|---|---:|---:|---|",
    ]
    for item in report["results"]:
        lines.append("| {employer} | {platform} | {listed_count} | {verified_count} | {status} |".format(**item))
        if item["error"]:
            lines.append("")
            lines.append("- **{0}:** {1}".format(item["employer"], item["error"]))
        for job in item["jobs"]:
            lines.append("- {employer}: **{title}** · {location} · posted {posting_date} · verified open: {verified_open} · URL: {application_url_status}".format(
                **job))
            if job["verification_error"]:
                lines.append("  - Verification note: " + job["verification_error"])
    markdown = "\n".join(lines) + "\n"
    with open(args.out + ".md", "w", encoding="utf-8") as f:
        f.write(markdown)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(markdown)
    print(markdown)


if __name__ == "__main__":
    main()
