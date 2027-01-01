#!/usr/bin/env python3
"""Read-only, bounded validation of existing employer ATS adapters.

This diagnostic never calls collector.run(), writes companies.json, or writes job data.
It lists a small sample and verifies each vacancy through the existing adapter.
"""
import argparse
import json
import os
import re
from urllib import error, request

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


def _safe_excerpt(page, limit=600):
    """Return a small, redacted excerpt around the first relevant markup marker."""
    markers = ("jobCardList", "jobCardTitle", "jobCard", "<title", "access denied")
    lower = page.lower()
    positions = [lower.find(marker.lower()) for marker in markers]
    positions = [p for p in positions if p >= 0]
    start = max(0, (min(positions) if positions else 0) - 180)
    excerpt = page[start:start + limit]
    excerpt = re.sub(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}", "[redacted-email]", excerpt, flags=re.I)
    excerpt = re.sub(r"(?i)(csrf|token|authorization|session)(\\s*[:=]\\s*|\\s*\\\">)[^&\\s<>\\\"]+", r"\\1=[redacted]", excerpt)
    excerpt = re.sub(r"(?i)(<input[^>]+(?:value|name)=)[\\\"'][^\\\"']*[\\\"']", r"\\1\\"[redacted]\\"", excerpt)
    return re.sub(r"\\s+", " ", excerpt).strip()


def diagnose_wipro_response(board):
    """Inspect the live search response without changing or bypassing the ATS request."""
    url = "%s/search/?%s" % (board["url"], collector.parse.urlencode(
        {"q": "", "locationsearch": board.get("location_search", ""),
         "sortColumn": "referencedate", "sortDirection": "desc", "startrow": 0}))
    result = {
        "requested_url": url, "final_url": "", "http_status": None,
        "content_type": "", "response_bytes": 0, "marker_counts": {},
        "diagnostic_outcome": "not-tested", "excerpt": "",
    }
    req = request.Request(url, headers={
        "User-Agent": collector.UA,
        "Accept": "application/rss+xml, application/xml, text/xml, text/html, */*",
    })
    try:
        with request.urlopen(req, timeout=30) as response:
            page = response.read().decode("utf-8", "replace")
            result.update({
                "final_url": response.geturl(),
                "http_status": response.getcode(),
                "content_type": response.headers.get("Content-Type", ""),
                "response_bytes": len(page.encode("utf-8")),
            })
    except error.HTTPError as exc:
        page = exc.read(200000).decode("utf-8", "replace")
        result.update({
            "final_url": exc.geturl(), "http_status": exc.code,
            "content_type": exc.headers.get("Content-Type", ""),
            "response_bytes": len(page.encode("utf-8")),
            "diagnostic_outcome": "http-error",
        })
    except Exception as exc:
        result["diagnostic_outcome"] = "request-error"
        result["request_error"] = str(exc)[:180]
        return result

    markers = ("jobCardList", "jobCard", "jobCardTitle", "Refine your search",
               "Access Denied", "captcha", "challenge")
    result["marker_counts"] = {marker: len(re.findall(re.escape(marker), page, re.I)) for marker in markers}
    result["excerpt"] = _safe_excerpt(page)
    if result["diagnostic_outcome"] != "http-error":
        if result["http_status"] != 200:
            result["diagnostic_outcome"] = "unexpected-http-status"
        elif result["marker_counts"]["jobCardTitle"] or result["marker_counts"]["jobCard"]:
            result["diagnostic_outcome"] = "job-card-markup-present"
        elif result["marker_counts"]["Access Denied"] or result["marker_counts"]["captcha"] or result["marker_counts"]["challenge"]:
            result["diagnostic_outcome"] = "access-challenge-or-block-page"
        else:
            result["diagnostic_outcome"] = "expected-job-markup-not-present"
    return result


def assess(source, company, board, list_fn, verify_fn, limit):
    result = {
        "source": source, "employer": company, "platform": source,
        "status": "not-tested", "listed_count": 0, "sample_limit": limit,
        "verified_count": 0, "jobs": [], "error": "",
    }
    if source == "successfactors" and company == "Wipro":
        result["live_response_diagnostic"] = diagnose_wipro_response(board)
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
        "# Adapter validation", "",
        "**Read-only diagnostic.** No production registration or collector run was performed.",
        "", "| Employer | Platform | Listed | Verified open | Outcome |",
        "|---|---|---:|---:|---|",
    ]
    for item in report["results"]:
        lines.append("| {employer} | {platform} | {listed_count} | {verified_count} | {status} |".format(**item))
        if item["error"]:
            lines.extend(["", "- **{0}:** {1}".format(item["employer"], item["error"])])
        diagnostic = item.get("live_response_diagnostic")
        if diagnostic:
            lines.extend(["", "### Wipro live response", "",
                          "- HTTP: {0}; content type: {1}; bytes: {2}".format(
                              diagnostic.get("http_status"), diagnostic.get("content_type"),
                              diagnostic.get("response_bytes")),
                          "- Diagnostic outcome: " + diagnostic.get("diagnostic_outcome", "unknown"),
                          "- Markers: " + json.dumps(diagnostic.get("marker_counts", {}), sort_keys=True)])
            if diagnostic.get("request_error"):
                lines.append("- Request error: " + diagnostic["request_error"])
        for job in item["jobs"]:
            lines.append("- {employer}: **{title}** · {location} · posted {posting_date} · verified open: {verified_open} · URL: {application_url_status}".format(**job))
            if job["verification_error"]:
                lines.append("  - Verification note: " + job["verification_error"])
    markdown = "\\n".join(lines) + "\\n"
    with open(args.out + ".md", "w", encoding="utf-8") as f:
        f.write(markdown)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(markdown)
    print(markdown)


if __name__ == "__main__":
    main()
