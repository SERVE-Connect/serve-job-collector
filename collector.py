#!/usr/bin/env python3
"""SERVE daily job collector (v5).

Reads public ATS job boards listed in companies.json, keeps India jobs posted within
the last N days, checks each one is still open, estimates the experience asked for,
sorts them into sections (IT / Data / Security / ... / Non-IT) and cities, and writes:

  daily/today/        every file the chat reads (folder name never changes, so chats can use fixed links);
                      on the first run of a new IST day the previous today/ becomes daily/yesterday/:
    bulletin_pick.md        today's best 8-10 IT jobs for 0-5 years (give this to the chat)
    top_10.md, internship.md, city_*.md, domain_*.md, ranked_index.md
                            ready top-10 lists (overall, per city, per domain), ranked in code
                            (one job per company, already-sent excluded, fresh first)
    it_jobs_shortlist.md    all IT jobs for 0-5 years (fit yes / unknown)
    jobs_latest.md          every job, by section then city (the workflow reads its header to skip a run already done)
    jobs_latest.csv         same data as a table for Google Sheets / Excel (sort and filter)
    jobs_latest.json        same rows as JSON, read by serve-jobs.web.app
    remote_jobs.json        jobs from the remote boards in companies.json (kept apart from the India jobs)
  data/   working files only:
    sent_ids.txt            you add what you posted; lines are cleared after 7 days
    run_report.json         which boards worked
    seen.json               job IDs seen before

Standard library only. Run:  python collector.py [--days 7]
"""
import argparse
import csv
import email.utils
import html
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import xml.etree.ElementTree as ET
from urllib import error, parse, request

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
DAILY = os.path.join(ROOT, "daily")  # daily/today and daily/yesterday for chats, outside data/ so the Project folder never holds two versions
UA = "SERVE-Job-Collector/1.0 (nonprofit job awareness)"
NOW = datetime.now(timezone.utc)
TODAY = (NOW + timedelta(hours=5, minutes=30)).date()  # India date; a run at 18:30-24:00 UTC is already the next day in IST
PAUSE = 0.25  # seconds between calls, be polite
WD_PAUSE = 1.0   # Workday throttles by IP, so go slower: seconds between its calls
WD_GAP = 4.0     # seconds between two Workday companies
WD_RETRY = 20.0  # wait before retrying a Workday company that failed
WD_SLOW = (6.0, 45.0, 3)  # gap, retry wait and attempts for companies marked "slow" (the ones Workday often blocks)
WINDOW = 7


# ---------------------------------------------------------------- http
def http(url, body=None, tries=3, timeout=30):
    """Return (status, json). 404/410 -> (code, None). Other failures raise."""
    headers = {"User-Agent": UA, "Accept": "application/json", "Accept-Language": "en-US,en;q=0.9"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    last = "failed"
    for i in range(tries):
        try:
            req = request.Request(url, data=data, headers=headers)
            with request.urlopen(req, timeout=timeout) as r:
                text = r.read().decode("utf-8", "replace")
                try:
                    return r.status, json.loads(text)
                except ValueError:  # an HTML/empty page instead of JSON: usually blocked or throttled
                    last = "not JSON (HTTP %s, %s): %r" % (
                        r.status, r.headers.get("Content-Type", "?"), " ".join(text.split())[:70])
        except error.HTTPError as e:
            if e.code in (404, 410):
                return e.code, None
            last = "HTTP %s" % e.code
            if e.code == 429:
                raise RuntimeError("HTTP 429 (rate limited; retry later)")
            if e.code < 500 and e.code != 403:
                break
        except Exception as e:  # network, timeout, bad json
            last = str(e)[:120]
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(last)


# ---------------------------------------------------------------- places
INDIA_WORDS = [
    "pune", "pimpri", "hinjewadi", "hinjawadi", "mumbai", "navi mumbai", "thane",
    "powai", "airoli", "sambhajinagar", "aurangabad", "nashik", "nagpur", "kolhapur",
    "delhi", "noida", "gurgaon", "gurugram", "faridabad", "ghaziabad", "haryana",
    "hyderabad", "chennai", "kolkata", "ahmedabad", "gandhinagar", "bangalore",
    "bengaluru", "kochi", "coimbatore", "jaipur", "indore", "chandigarh", "mohali",
    "thiruvananthapuram", "trivandrum", "lucknow", "bhubaneswar", "vadodara", "surat",
    "mysuru", "mysore", "visakhapatnam", "bhopal", "patna",
]

# Order = the order jobs are listed in. Remote sits after the three priority cities.
CITY_GROUPS = [
    ("Pune", ("pune", "pimpri", "hinjewadi", "hinjawadi")),
    ("Mumbai", ("mumbai", "thane", "powai", "airoli")),
    ("Chhatrapati Sambhajinagar", ("sambhajinagar", "aurangabad")),
    ("Delhi NCR / Haryana", ("delhi", "noida", "gurgaon", "gurugram", "faridabad", "ghaziabad", "haryana")),
    ("Bangalore", ("bangalore", "bengaluru")),
    ("Chennai", ("chennai",)),
    ("Kolkata", ("kolkata",)),
    ("Hyderabad", ("hyderabad",)),
    ("Ahmedabad", ("ahmedabad", "gandhinagar")),
]
GROUP_ORDER = ["Pune", "Mumbai", "Chhatrapati Sambhajinagar", "Remote (India)",
               "Delhi NCR / Haryana", "Bangalore", "Chennai", "Kolkata", "Hyderabad",
               "Ahmedabad", "Other India"]


def is_india(loc):
    s = (loc or "").lower()
    if re.search(r"\bindia\b|\bind\b", s):
        return True
    return any(w in s for w in INDIA_WORDS)


def mode_of(loc, declared=""):
    """remote / hybrid / onsite / unspecified. Uses the employer's own field first."""
    d = (declared or "").strip().lower().replace("-", "")
    if d in ("remote", "hybrid", "onsite"):
        return d
    if d in ("flexible", "flex"):
        return "hybrid"
    s = (loc or "").lower()
    if "remote" in s or "virtual" in s:
        return "remote"
    return "unspecified"


def city_group(loc, mode):
    if mode == "remote":
        return "Remote (India)"
    s = (loc or "").lower()
    for name, words in CITY_GROUPS:
        if any(w in s for w in words):
            return name
    return "Other India"


def is_multi_city(loc):
    s = (loc or "").lower()
    return sum(w in s for w in INDIA_WORDS) >= 3


# ---------------------------------------------------------------- classify
DROP = re.compile(r"pooling|talent community|evergreen", re.I)
CLINICAL = re.compile(
    r"clinical|pharmacovigilance|drug safety|biostat|regulatory affairs|medical|\blab\b|"
    r"research associate", re.I)
NON_IT = re.compile(
    r"account executive|\bsales\b|marketing|recruit|talent acqui|human resources|\bhr\b|"
    r"accountant|accounting|legal|counsel|customer success|business development|"
    r"supply chain|procurement|content writer|mechanical|civil engineer|chemical|"
    r"manufacturing|field engineer|program manager|operations manager|product manager|"
    r"facility|data cent(er|re)|\bdceo\b|\bict design|hardware|\bdft\b|\basic\b|semiconductor|telecom operations|multi-?lingual|"
    r"lithograph|\bplc\b|\bcad\b|chassis|\bvlsi\b|\brtl\b|physical design|pick and place|wafer|\bfab\b|"
    r"analog|mixed[- ]signal|\bpcb\b|\bip design|soc design|silicon|foundry|metrology|"
    r"(gpu|asic|soc|rtl|design) verification|process engineer|"
    r"process control|memory subsystem|power delivery|\bfcrm\b|\bfcams\b|"
    r"active safety|braking|\bhbm\b|layout engineer|quality assurance administrator|"
    r"circuit|clock design|floor ?plan|logic design|\bnand\b|process integration|civil|architectural|interiors?\b|"
    r"electrical|milkrun|inbound logistic|"
    r"product management|compliance quality|financial crime|\bip integration|media ip|"
    r"signal integrity|power integrity|\bemc\b|product validation|(?<!site )reliability engineer|"
    r"\btax\b|finance|investigat|offboarding|training and quality|coordinator", re.I)
IT_YES = re.compile(
    r"software|developer|engineer|devops|\bsre\b|site reliability|data scien|data analy|"
    r"data engineer|analytics|machine learning|\bml\b|\bai\b|genai|cloud|security|cyber|"
    r"\bsoc\b|\bqa\b|quality assurance|\btest|sdet|automation|platform|backend|back-end|"
    r"frontend|front-end|full[- ]?stack|\bjava|python|\.net|golang|react|angular|node\.?js|"
    r"android|\bios\b|mobile|database|\bdba\b|network|sysadmin|system admin|infrastructure|"
    r"it support|technical support|application support|solutions? architect|programmer|"
    r"salesforce|\bsap\b|mainframe|\betl\b|business intelligence|penetration|vulnerab|"
    r"firmware|embedded|\bsdk\b|\bapi\b|systems? (development|engineer|admin)|"
    r"support engineer|programmer analyst|business analyst", re.I)
SEC = re.compile(r"security|cyber|\bsoc\b|penetration|vulnerab|threat|\biam\b|identity (and|&) access|appsec|infosec", re.I)
DATA_RE = re.compile(r"\bdata\b|analytic|machine learning|\bml\b|\bai\b|genai|business intelligence|\bbi\b|scientist|\betl\b", re.I)
CLOUD = re.compile(r"devops|\bsre\b|site reliability|cloud|infrastructure|network|systems? (admin|engineer|development)|sysadmin|kubernetes|platform engineer", re.I)
QA_RE = re.compile(r"\bqa\b|quality assurance|\btest|sdet|test automation|automation test|qa automation", re.I)
SUPPORT = re.compile(r"support|helpdesk|help desk|service desk", re.I)

SECTIONS = ["IT / Software", "Data / Analytics / AI", "Cybersecurity",
            "Cloud / DevOps / Infrastructure", "QA / Testing", "IT Support / Operations",
            "Clinical / Research", "Non-IT / Other"]
IT_SECTIONS = set(SECTIONS[:6])
SENIOR_SEC = "Senior IT roles (5+ yrs)"
DISPLAY = SECTIONS[:6] + [SENIOR_SEC] + SECTIONS[6:]


def dsec(j):
    """Section shown in the files: IT jobs asking 5+ years or with a senior title get their own section."""
    return SENIOR_SEC if j["section"] in IT_SECTIONS and j["fit_0_5"] == "no" else j["section"]

SENIOR = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|manager|director|vp|vice president|head|"
    r"architect|distinguished|avp)\b", re.I)


def section_of(title):
    t = title or ""
    if CLINICAL.search(t):
        return "Clinical / Research"
    if NON_IT.search(t):
        return "Non-IT / Other"
    if SEC.search(t):
        return "Cybersecurity"
    if DATA_RE.search(t):
        return "Data / Analytics / AI"
    if CLOUD.search(t):
        return "Cloud / DevOps / Infrastructure"
    if QA_RE.search(t):
        return "QA / Testing"
    if SUPPORT.search(t) and IT_YES.search(t):
        return "IT Support / Operations"
    if IT_YES.search(t):
        return "IT / Software"
    return "Non-IT / Other"


# ---------------------------------------------------------------- dates, experience
def to_dt(v):
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v / 1000, timezone.utc)
    s = str(v).strip()
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%d %b %Y", "%m/%d/%y", "%m/%d/%Y", "%a %b %d %H:%M:%S UTC %Y"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def age_days(dt):
    if dt is None:
        return None
    return max(0, (TODAY - dt.date()).days)  # calendar days, so "yesterday" is always 1


def wd_posted_age(text):
    """Workday 'Posted 3 Days Ago' -> 3. Unknown -> None."""
    t = (text or "").lower()
    if "today" in t:
        return 0
    if "yesterday" in t:
        return 1
    m = re.search(r"(\d+)\+?\s*day", t)
    return int(m.group(1)) if m else None


def clean(text):
    t = html.unescape(text or "")
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def parse_exp(text):
    """Return (largest 'N years' figure or None, short hint). Lower bound of ranges."""
    t = clean(text)
    best, hint = None, ""
    for m in re.finditer(
        r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*(\d{1,2})\s*\+?\s*)?(?:years?|yrs?)\b",
        t, re.I,
    ):
        lo = int(m.group(1))
        if lo > 15:
            continue
        hi = int(m.group(2)) if m.group(2) else None
        plus = "+" in m.group(0) or "plus" in m.group(0).lower()
        if lo >= 5 and (plus or (hi and hi > 5)):
            lo += 0.5  # "5+" or "5-8" means more than 5 years, so not for 0-5
        if best is None or lo > best:
            best = lo
            start = max(0, m.start() - 25)
            if start:  # begin at a word boundary, not mid-word
                start = t.find(" ", start) + 1 or start
            hint = t[start: m.end() + 45].strip()
    return best, hint


def fit(title, est):
    if SENIOR.search(title or ""):
        return "no"
    if est is None:
        return "unknown"
    return "yes" if est <= 4 else "no"  # "5+ years" and "5 to 8 years" both mean 5 or more


EXP_RE = re.compile(r"(\d{1,2})\s*(\+|plus)?\s*(?:(?:-|–|to)\s*(\d{1,2})\s*(\+)?\s*)?(?:years?|yrs?)\b", re.I)


def exp_label(hint):
    """'3-5 years of experience' -> '3-5 yrs'; '4+ years' -> '4+ yrs'. Empty if no figure."""
    m = EXP_RE.search(hint or "")
    if not m:
        return ""
    lo, hi = m.group(1), m.group(3)
    if hi:
        return "%s-%s yrs" % (lo, hi)
    return "%s%s yrs" % (lo, "+" if (m.group(2) or m.group(4)) else "")


DEGREES = [("Diploma", r"diploma"),
           ("Bachelor", r"bachelor|b\.?\s?tech|\bb\.?e\b|b\.?\s?sc\b|\bbca\b|\bb\.?com\b|graduat|\bdegree\b"),
           ("Master", r"master|m\.?\s?tech|\bmba\b|\bmca\b|m\.?\s?sc\b"),
           ("PhD", r"ph\.?\s?d|doctorate")]


def parse_qual(text):
    """Lowest degree level named in the text (Diploma < Bachelor < Master < PhD), else ''."""
    t = clean(text).lower()
    for name, rx in DEGREES:
        if re.search(rx, t):
            return name
    return ""


SALARY_RE = re.compile(
    r"((?:₹|rs\.?|inr)\s?[\d,.]+(?:\s?(?:-|–|to)\s?(?:₹|rs\.?|inr)?\s?[\d,.]+)?\s?(?:lpa|lakhs?|lacs?|k|per (?:year|month|annum)|a year|/yr)?"
    r"|[\d.]+(?:\s?(?:-|–|to)\s?[\d.]+)?\s?(?:lpa|lakhs?|lacs?)"
    r"|\$\s?[\d,]+(?:\.\d+)?k?\s?(?:-|–|to)\s?\$?\s?[\d,]+(?:\.\d+)?k?)", re.I)


def parse_salary(text):
    """A salary only when the text states one near a pay word. Never guessed."""
    t = clean(text)
    for m in re.finditer(r"salary|compensation|pay range|pay rate|ctc|lpa|per annum|remuneration", t, re.I):
        w = t[max(0, m.start() - 20): m.end() + 140]
        sm = SALARY_RE.search(w)
        if sm and re.search(r"\d{2}", sm.group(0)):
            return sm.group(0).strip(" .,;:")[:60]
    return ""


DESC_LIMIT = 2000


def describe(text, limit=DESC_LIMIT):
    """The job text for the website's details page: paragraphs and bullets kept as lines, no tags, cut at a word."""
    t = html.unescape(text or "")
    t = re.sub(r"(?i)<br\s*/?>|</(?:p|div|h[1-6]|ul|ol|tr)>", "\n", t)
    t = re.sub(r"(?i)<li[^>]*>", "\n• ", t)
    t = re.sub(r"<[^>]+>", " ", t)
    lines = [re.sub(r"[ \t\xa0]+", " ", ln).strip() for ln in t.split("\n")]
    t = re.sub(r"\n{2,}", "\n", "\n".join(lines)).strip()
    if len(t) > limit:
        cut = t.rfind(" ", 0, limit)
        t = t[: cut if cut > limit // 2 else limit].rstrip() + "…"
    return t


REQ_HEAD = re.compile(
    r"(?:basic qualifications|minimum qualifications|preferred qualifications|qualifications|requirements|"
    r"what you(?:'|’)ll need|what you will need|what we(?:'|’)re looking for|must[- ]have|"
    r"you (?:have|bring)|about you|key skills|skills)\s*:?\s*", re.I)


def parse_requirements(text, limit=300):
    """Raw requirements text (about 300 characters) for the chat to summarise. Empty if none found."""
    t = clean(text)
    # A heading starts a sentence or bullet. "...leadership skills and coordinating..." is prose, not a heading.
    m = next((x for x in REQ_HEAD.finditer(t)
              if not t[:x.start()].rstrip() or t[:x.start()].rstrip()[-1] in ".:;!?)·•*-–—|"), None)
    seg = t[m.end(): m.end() + limit] if m else ""
    seg = re.split(r"\b(?:benefits|what we offer|perks|why join|about us|equal opportunity)\b", seg, 1, flags=re.I)[0]
    seg = re.sub(r"^[\s•·\-–*:]+", "", seg)
    if len(seg) >= limit - 5:
        cut = seg.rfind(" ")
        seg = seg[: cut if cut > 120 else limit]
    return seg.strip()


def cand(**kw):
    c = {"company": "", "title": "", "id": "", "req_id": "", "location": "",
         "posted_dt": None, "apply_url": "", "source": "", "text": "",
         "token": "", "status": "unchecked", "mode": "", "salary": "", "desc": ""}
    c.update(kw)
    return c


# ---------------------------------------------------------------- adapters
# Each source: list_<src>(board) -> [cand];  verify_<src>(cand) -> bool (open?)
def list_greenhouse(b):
    st, d = http("https://boards-api.greenhouse.io/v1/boards/%s/jobs" % b["token"])
    if st == 404:
        raise RuntimeError("board not found (404), check the token")
    out = []
    for j in (d or {}).get("jobs", []):
        out.append(cand(
            company=b["name"], title=j.get("title", ""), id=str(j.get("id", "")),
            location=(j.get("location") or {}).get("name", ""),
            posted_dt=to_dt(j.get("first_published")),
            apply_url=j.get("absolute_url", ""), source="greenhouse", token=b["token"]))
    return out


def verify_greenhouse(c):
    st, d = http("https://boards-api.greenhouse.io/v1/boards/%s/jobs/%s?pay_transparency=true" % (c["token"], c["id"]))
    if st != 200 or not d:
        return False
    for r in d.get("pay_input_ranges") or []:
        lo, hi = r.get("min_cents"), r.get("max_cents")
        if lo and hi:
            c["salary"] = "%s %s-%s" % (r.get("currency_type", ""), "{:,}".format(lo // 100), "{:,}".format(hi // 100))
            break
    c["req_id"] = str(d.get("requisition_id") or "")
    if DROP.search(c["req_id"] + " " + c["title"]):
        return False
    c["text"] = d.get("content", "")
    c["status"] = "open (ATS verified)"
    return True


def lever_salary(j):
    r = j.get("salaryRange") or {}
    if r.get("min") and r.get("max"):
        return "%s %s-%s%s" % (r.get("currency", ""), "{:,}".format(int(r["min"])), "{:,}".format(int(r["max"])),
                               " per " + r["interval"] if r.get("interval") else "")
    return ""


def list_lever(b):
    st, d = http("https://api.lever.co/v0/postings/%s?mode=json" % b["token"])
    if st == 404:
        raise RuntimeError("board not found (404), check the token")
    out = []
    for j in d or []:
        cat = j.get("categories") or {}
        locs = [cat.get("location", "")] + list(cat.get("allLocations") or [])
        loc = ", ".join(sorted({x for x in locs if x}))
        out.append(cand(
            company=b["name"], title=j.get("text", ""), id=j.get("id", ""),
            location=loc, posted_dt=to_dt(j.get("createdAt")), mode=j.get("workplaceType", ""),
            apply_url=j.get("hostedUrl", ""), source="lever", token=b["token"],
            text=j.get("descriptionPlain", ""), salary=lever_salary(j)))
    return out


def verify_lever(c):
    st, d = http("https://api.lever.co/v0/postings/%s/%s" % (c["token"], c["id"]))
    if st != 200 or not d:
        return False
    extra = " ".join(clean(x.get("content", "")) for x in d.get("lists", []))
    c["text"] = (d.get("descriptionPlain", "") + " " + extra).strip() or c["text"]
    c["status"] = "open (ATS verified)"
    return True


def list_workday(b):
    base = "https://%s/wday/cxs/%s/%s" % (b["host"], b["tenant"], b["site"])
    apply_base = b.get("apply_base") or "https://%s/%s" % (b["host"], b["site"])
    searches = b.get("searches") or [b.get("search", "")]
    out, seen = [], set()
    for text in searches:  # Workday has no date filter and no date sort, so search several keywords
        offset = 0
        for _ in range(int(b.get("max_pages", 6))):
            st, d = http(base + "/jobs", {"appliedFacets": {}, "limit": 20, "offset": offset,
                                         "searchText": text})
            if st == 404:
                raise RuntimeError("Workday site not found (404), check host/tenant/site")
            posts = (d or {}).get("jobPostings", [])
            if not posts:
                break
            for p in posts:
                path = p.get("externalPath", "")
                if not path or path in seen:
                    continue
                seen.add(path)
                a = wd_posted_age(p.get("postedOn", ""))
                out.append(cand(
                    company=b["name"], title=p.get("title", ""), id=path.rsplit("_", 1)[-1],
                    location=p.get("locationsText", ""),
                    posted_dt=(NOW - timedelta(days=a)) if a is not None else None,
                    apply_url=apply_base + path, source="workday", token=base + path))
            offset += 20
            time.sleep(WD_PAUSE)
    return out


def verify_workday(c):
    st, d = http(c["token"])
    info = (d or {}).get("jobPostingInfo") if d else None
    if st != 200 or not info or info.get("canApply") is False:
        return False
    sd = to_dt(info.get("startDate"))
    if sd:
        c["posted_dt"] = sd
    c["req_id"] = str(info.get("jobReqId") or "")
    c["mode"] = info.get("remoteType", "") or ""
    extra = " ".join([info.get("location", "")] + list(info.get("additionalLocations") or []) +
                     [(info.get("country") or {}).get("descriptor", "")])
    if not is_india(c["location"]) and is_india(extra):
        c["location"] = extra.strip()
    c["text"] = info.get("jobDescription", "")
    c["desc"] = c["text"]
    c["status"] = "open (ATS verified)"
    return True


def list_amazon(b):
    seen, out = set(), []
    for q in b["queries"]:
        offset = 0
        for _ in range(int(b.get("max_pages", 3))):
            url = "https://www.amazon.jobs/en/search.json?" + parse.urlencode({
                "base_query": q, "loc_query": "India", "country": "IND",
                "sort": "recent", "result_limit": 50, "offset": offset})
            _, d = http(url)
            jobs = (d or {}).get("jobs", [])
            if not jobs:
                break
            oldest = None
            for j in jobs:
                dt = to_dt(j.get("posted_date"))
                oldest = dt if (oldest is None or (dt and dt < oldest)) else oldest
                jid = str(j.get("id_icims", ""))
                if jid in seen:
                    continue
                seen.add(jid)
                out.append(cand(
                    company="Amazon", title=j.get("title", ""), id=jid,
                    location=(j.get("city") or j.get("normalized_location") or "") + ", India",
                    posted_dt=dt, apply_url="https://www.amazon.jobs" + j.get("job_path", ""),
                    source="amazon", text=j.get("basic_qualifications", "") or "",
                    desc="\n".join(x for x in (j.get("description"), j.get("basic_qualifications"),
                                               j.get("preferred_qualifications")) if x)))
            if oldest and age_days(oldest) > WINDOW:
                break
            offset += 50
            time.sleep(PAUSE)
    return out


def verify_amazon(c):  # listed in Amazon's own live search = open
    c["status"] = "open (listed in employer's live search)"
    return True


def list_smartrecruiters(b):
    out, offset = [], 0
    for _ in range(int(b.get("max_pages", 5))):
        _, d = http("https://api.smartrecruiters.com/v1/companies/%s/postings?country=in&limit=100&offset=%d"
                    % (b["company"], offset))
        content = (d or {}).get("content", [])
        if not content:
            break
        for j in content:
            loc = j.get("location") or {}
            out.append(cand(
                company=b["name"], title=j.get("name", ""), id=str(j.get("id", "")),
                location=", ".join(x for x in (loc.get("city"), loc.get("region"), "India") if x),
                mode="remote" if loc.get("remote") else ("hybrid" if loc.get("hybrid") else ""),
                posted_dt=to_dt(j.get("releasedDate")),
                apply_url="https://jobs.smartrecruiters.com/%s/%s" % (b["company"], j.get("id", "")),
                source="smartrecruiters", token=b["company"]))
        offset += 100
        time.sleep(PAUSE)
    return out


def verify_smartrecruiters(c):
    st, d = http("https://api.smartrecruiters.com/v1/companies/%s/postings/%s" % (c["token"], c["id"]))
    if st != 200 or not d:
        return False
    sections = ((d.get("jobAd") or {}).get("sections") or {})
    c["text"] = " ".join(clean((v or {}).get("text", "")) for v in sections.values())
    c["desc"] = "\n".join((sections.get(k) or {}).get("text", "") for k in ("jobDescription", "qualifications", "additionalInformation"))
    c["status"] = "open (ATS verified)"
    return True


def list_ashby(b):
    st, d = http("https://api.ashbyhq.com/posting-api/job-board/%s" % b["token"])
    if st == 404:
        raise RuntimeError("board not found (404), check the token")
    out = []
    for j in (d or {}).get("jobs", []):
        if j.get("isListed") is False:
            continue
        out.append(cand(
            company=b["name"], title=j.get("title", ""), id=str(j.get("id", "")),
            location=j.get("location", ""),
            mode=j.get("workplaceType", "") or ("remote" if j.get("isRemote") else ""),
            posted_dt=to_dt(j.get("publishedAt")), apply_url=j.get("jobUrl", ""),
            source="ashby", token=b["token"], text=j.get("descriptionPlain", "")))
    return out


def verify_ashby(c):
    c["status"] = "open (listed on ATS board)"
    return True


# SAP SuccessFactors career sites: no public API, so the search and job pages are read as HTML.
# Only /search/ and /job/ pages are fetched; their robots.txt disallows /services/ (the RSS feed).
class _Element(HTMLParser):
    """Inner HTML of the first element carrying the given class."""

    def __init__(self, cls):
        super().__init__(convert_charrefs=False)
        self.cls, self.tag, self.depth, self.parts = cls, None, 0, []

    def handle_starttag(self, tag, attrs):
        if self.depth:
            self.parts.append(self.get_starttag_text())
            self.depth += tag == self.tag
        elif self.tag is None and self.cls in (dict(attrs).get("class") or "").split():
            self.tag, self.depth = tag, 1

    def handle_startendtag(self, tag, attrs):
        if self.depth:
            self.parts.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if self.depth:
            self.depth -= tag == self.tag
            if self.depth:
                self.parts.append("</%s>" % tag)

    def handle_data(self, data):
        if self.depth:
            self.parts.append(data)

    def handle_entityref(self, name):
        self.handle_data("&%s;" % name)

    def handle_charref(self, name):
        self.handle_data("&#%s;" % name)


def _sf_is_job_href(href):
    """Accept only SuccessFactors vacancy detail paths, never search/navigation URLs."""
    path = parse.urlparse(html.unescape(href or "")).path
    return bool(re.search(r"/job/[^/?#]+/[0-9]+(?:-[A-Za-z0-9_-]+)?/?$", path, re.I))


class _SFModernRows(HTMLParser):
    """Parser for SAP SuccessFactors' newer xweb jobs-search list markup."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.row = None
        self.li_depth = 0
        self.anchor_depth = 0
        self.anchor_text = []
        self.span_depth = 0
        self.span_text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "li":
            if self.row is None:
                self.row = {"href": "", "title": "", "spans": []}
                self.li_depth = 1
            else:
                self.li_depth += 1
        elif self.row is not None and tag == "a" and not self.row["href"]:
            self.row["href"] = attrs.get("href", "")
            self.anchor_depth = 1
            self.anchor_text = []
        elif self.row is not None and tag == "span":
            self.span_depth += 1
            if self.span_depth == 1:
                self.span_text = []

    def handle_endtag(self, tag):
        if self.row is None:
            return
        if tag == "a" and self.anchor_depth:
            self.anchor_depth = 0
            self.row["title"] = clean("".join(self.anchor_text))
        elif tag == "span" and self.span_depth:
            self.span_depth -= 1
            if self.span_depth == 0:
                value = clean("".join(self.span_text))
                if value:
                    self.row["spans"].append(value)
        elif tag == "li":
            self.li_depth -= 1
            if self.li_depth == 0:
                if self.row["href"] and self.row["title"]:
                    spans = self.row["spans"]
                    # The first span is the requisition ID. The following spans
                    # are city, state and country; any category follows country.
                    location_parts = spans[1:]
                    country_index = next(
                        (i for i, value in enumerate(location_parts)
                         if value.lower() in ("india", "united states", "united kingdom",
                                               "philippines", "canada", "australia",
                                               "germany", "france", "ireland", "singapore")),
                        None,
                    )
                    if country_index is not None:
                        location_parts = location_parts[:country_index + 1]
                    else:
                        location_parts = []
                    req_id = spans[0] if spans and re.fullmatch(r"[0-9]+", spans[0]) else ""
                    fields = {"location": ", ".join(location_parts), "req_id": req_id}
                    if _sf_is_job_href(self.row["href"]):
                        self.rows.append((self.row["href"], self.row["title"], fields, ""))
                self.row = None

    def handle_data(self, data):
        if self.row is None:
            return
        if self.anchor_depth:
            self.anchor_text.append(data)
        if self.span_depth:
            self.span_text.append(data)


class _SFJobCardRows(HTMLParser):
    """Parse current SAP xweb job cards using explicit data-testid hooks."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.stack, self.card = [], [], None
        self.capture, self.capture_parts = None, []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.stack.append((tag, attrs))
        if tag == "li" and attrs.get("data-testid") == "jobCard" and self.card is None:
            self.card = {"href": "", "title": "", "location": "", "footer": []}
        if self.card is None:
            return
        classes = (attrs.get("class") or "").split()
        in_footer = any(a.get("data-testid") == "jobCardFooter" for _, a in self.stack)
        if tag == "a" and "jobCardTitle" in classes:
            self.card["href"] = attrs.get("href", "")
            self.capture, self.capture_parts = ("title", tag, len(self.stack)), []
        elif attrs.get("data-testid") == "jobCardLocation":
            self.capture, self.capture_parts = ("location", tag, len(self.stack)), []
        elif tag == "span" and in_footer:
            self.capture, self.capture_parts = ("footer", tag, len(self.stack)), []

    def handle_data(self, data):
        if self.capture:
            self.capture_parts.append(data)

    def handle_endtag(self, tag):
        if self.capture and self.capture[1] == tag and self.capture[2] == len(self.stack):
            kind, value = self.capture[0], clean("".join(self.capture_parts))
            if value and self.card is not None:
                if kind in ("title", "location"):
                    self.card[kind] = value
                elif kind == "footer":
                    self.card["footer"].append(value)
            self.capture, self.capture_parts = None, []
        if tag == "li" and self.card is not None:
            href, title = self.card["href"], self.card["title"]
            if href and title and _sf_is_job_href(href):
                footer = self.card["footer"]
                req_id = next((v for v in footer if re.fullmatch(r"[0-9]+", v)), "")
                parts = footer[footer.index(req_id) + 1:] if req_id in footer else []
                country = next((i for i, v in enumerate(parts) if v.lower() in (
                    "india", "united states", "united kingdom", "philippines", "canada",
                    "australia", "germany", "france", "ireland", "singapore")), None)
                if country is not None:
                    parts = parts[:country + 1]
                else:
                    parts = [self.card["location"]] if self.card["location"] else []
                self.rows.append((href, title, {"location": ", ".join(parts), "req_id": req_id}, ""))
            self.card = None
        if self.stack:
            self.stack.pop()

def sf_rows(page):
    """[(path, title, location parts by field, date text)] from legacy or modern SF search markup."""
    current = _SFJobCardRows()
    current.feed(page)
    if current.rows:
        return current.rows
    out = []
    for row in re.split(r'(?=<tr class="data-row|<li class="job-tile )', page)[1:]:
        link = next((a for a in re.findall(r"<a\b[^>]*>.*?</a>", row, re.S) if "jobTitle-link" in a), "")
        href = re.search(r'href="([^"]+)"', link)
        if not href or not _sf_is_job_href(href.group(1)):
            continue
        fields = {k: clean(v) for k, v in re.findall(
            r'id="job-\d+-desktop-section-(\w+)-value"[^>]*>(.*?)</div>', row, re.S)}
        loc = re.search(r'class="jobLocation">(.*?)<', row, re.S)
        if loc:
            fields.setdefault("location", clean(loc.group(1)))
        date = re.search(r'class="jobDate[^"]*">(.*?)<', row, re.S)
        out.append((html.unescape(href.group(1)), clean(link), fields,
                    fields.get("date") or (clean(date.group(1)) if date else "")))
    if out:
        return out
    modern = _SFModernRows()
    modern.feed(page)
    return modern.rows


def list_successfactors(b):
    out, seen, start = [], set(), 0
    for _ in range(int(b.get("max_pages", 4))):
        url = "%s/search/?%s" % (b["url"], parse.urlencode(
            {"q": "", "locationsearch": b.get("location_search", ""), "sortColumn": "referencedate",
             "sortDirection": "desc", "startrow": start}))
        page = http_text(url)
        rows = sf_rows(page)
        if not rows and not start:  # a blocked or redesigned page must show as a failed board, not as "no jobs"
            raise RuntimeError("no job rows found on the search page")
        new = [r for r in rows if r[0] not in seen]
        if not new:
            break
        dates = []
        for path, title, fields, date in new:
            seen.add(path)
            loc = ", ".join(fields[k] for k in b.get("location_fields", ["location"]) if fields.get(k))
            loc = re.sub(r",\s*IN\b(?!-)", ", India", loc)
            if b.get("india_only") and not re.search(r"\bindia\b", loc, re.I):
                loc = (loc + ", India").lstrip(", ")
            posted = to_dt(date)
            dates.append(posted)
            out.append(cand(
                company=b["name"], title=title,
                id=fields.get("req_id") or re.search(r"/([0-9]+)(?:-[A-Za-z0-9_-]+)?/?$", parse.urlparse(path).path).group(1),
                req_id=fields.get("req_id") or "",
                location=loc, posted_dt=posted,
                apply_url=parse.urljoin(b["url"] + "/", path), source="successfactors", token=""))
        if all(d and age_days(d) > WINDOW for d in dates):  # newest first: the rest is older still
            break
        start += len(rows)
        time.sleep(PAUSE)
    return out


def verify_successfactors(c):
    try:
        page = http_text(c["apply_url"])
    except RuntimeError:  # never publish one we could not open: some of these have no date until read
        return False
    body = _Element("jobdescription")
    body.feed(page)
    posted = re.search(r'itemprop="datePosted" content="([^"]+)"', page)
    if posted:
        dt = to_dt(posted.group(1))
    else:
        # Newer SuccessFactors job pages expose "Posting Start Date" as visible
        # label/value fields instead of Schema.org datePosted metadata.
        visible_date = re.search(
            r'Posting Start Date:\s*</span>\s*<span[^>]*>(.*?)</span>', page, re.S | re.I
        )
        dt = to_dt(clean(visible_date.group(1))) if visible_date else c.get("posted_dt")
    description = "".join(body.parts)
    if not description:
        # New xweb job-detail template has no .jobdescription wrapper.
        modern_description = re.search(
            r'<h2[^>]*>\s*Job Description\s*</h2>(.*?)<h2[^>]*>\s*Get Job Alerts\s*</h2>',
            page, re.S | re.I,
        )
        description = modern_description.group(1) if modern_description else ""
    if not description or not dt:  # removed job, or no date to prove it is recent
        return False
    c["posted_dt"] = dt
    c["desc"] = description
    c["text"] = clean(c["desc"])
    c["status"] = "open (ATS verified)"
    return True


ADAPTERS = {
    "greenhouse": (list_greenhouse, verify_greenhouse),
    "lever": (list_lever, verify_lever),
    "workday": (list_workday, verify_workday),
    "amazon": (list_amazon, verify_amazon),
    "smartrecruiters": (list_smartrecruiters, verify_smartrecruiters),
    "ashby": (list_ashby, verify_ashby),
    "successfactors": (list_successfactors, verify_successfactors),
}


# ---------------------------------------------------------------- remote boards (RSS feeds)
# Remote job boards are kept apart from the India ATS jobs: they are not checked on an employer page,
# the apply link is the board's own page, and they never enter the bulletin picks or ranked lists.
# They go to daily/today/remote_jobs.json, which serve-jobs.web.app shows with a "remote board" label.
def http_text(url, tries=3, timeout=30):
    last = "failed"
    for i in range(tries):
        try:
            req = request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml, text/xml, text/html, */*"})
            with request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except error.HTTPError as e:
            last = "HTTP %s" % e.code
            if e.code == 429:
                raise RuntimeError("HTTP 429 (rate limited; retry later)")
            if e.code < 500 and e.code != 403:
                break
        except Exception as e:
            last = str(e)[:120]
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(last)


def _child(item, *names):
    """Text of the first child whose tag (namespace ignored) is one of names. '' if none."""
    for c in item:
        if c.tag.split("}")[-1] in names and (c.text or "").strip():
            return c.text.strip()
    return ""


def parse_remote_items(xml_text, board):
    """RSS/Atom text -> (rows, undated_count). Only what the feed states is filled; nothing is guessed."""
    root = ET.fromstring(xml_text.lstrip("\ufeff"))
    rows, undated = [], 0
    for it in [e for e in root.iter() if e.tag.split("}")[-1] in ("item", "entry")]:
        title = clean(_child(it, "title"))
        link = _child(it, "link")
        if not link:
            for c in it:
                if c.tag.split("}")[-1] == "link" and c.attrib.get("href"):
                    link = c.attrib["href"]
                    break
        link = link or _child(it, "guid")
        raw_date = _child(it, "pubDate", "published", "updated", "date")
        dt = None
        if raw_date:
            try:
                dt = email.utils.parsedate_to_datetime(raw_date)
            except (TypeError, ValueError):
                dt = to_dt(raw_date)
            if dt is not None and dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        company = ""
        if board.get("title_has_company") and ": " in title:
            company, title = [x.strip() for x in title.split(": ", 1)]
        if not company:
            company = clean(re.sub(r"\S+@\S+|[()]", "", _child(it, "company", "creator", "author")))
        text = _child(it, "encoded", "description", "summary", "content")
        if not title or not link.startswith("http"):
            continue
        if dt is None:
            undated += 1
            continue
        est, hint = parse_exp(text)
        rows.append({
            "title": title, "company": company, "location": clean(_child(it, "region", "location", "country")),
            "posted": dt.date().isoformat(), "age_days": age_days(dt),
            "exp_label": exp_label(hint), "qualification": parse_qual(text),
            "salary": parse_salary(text), "requirements": parse_requirements(text),
            "apply_url": link, "id": _child(it, "guid") or link, "board": board["name"], "board_key": board["key"],
            "source": "remote-board", "status": "listed on the board's feed, not checked on an employer page",
        })
    return rows, undated


def collect_remote(cfg):
    jobs, report = [], {}
    for b in cfg.get("remote_boards", []):
        key = "remote:%s" % b["name"]
        try:
            rows, undated = parse_remote_items(http_text(b["feed"]), b)
            fresh = [r for r in rows if r["age_days"] is not None and r["age_days"] <= WINDOW and not DROP.search(r["title"])]
            report[key] = {"ok": True, "listed": len(rows) + undated, "kept": len(fresh), "undated_skipped": undated,
                           "without_company": sum(1 for r in fresh if not r["company"])}
            jobs.extend(fresh)
        except Exception as e:
            report[key] = {"ok": False, "error": str(e)[:200]}
        time.sleep(PAUSE)
    seen, out = set(), []
    for j in jobs:
        if j["apply_url"] not in seen:
            seen.add(j["apply_url"])
            out.append(j)
    return out, report


def write_remote(jobs, meta):
    out = {"generated_utc": meta["generated_utc"], "window_days": meta["window_days"],
           "job_count": len(jobs), "jobs": jobs}
    os.makedirs(outdir(), exist_ok=True)
    with open(os.path.join(outdir(), "remote_jobs.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------- main
def board_list(cfg):
    for src in ("greenhouse", "lever", "workday", "smartrecruiters", "ashby", "successfactors"):
        for b in cfg.get(src, []):
            yield src, b
    if cfg.get("amazon"):
        yield "amazon", dict(cfg["amazon"], name="Amazon")


def due(cfg, part):
    """Names of the Workday companies this run reads. 2 takes those marked "slow", 1 the rest, None all."""
    return {b["name"] for b in cfg.get("workday", []) if part is None or bool(b.get("slow")) == (part == 2)}


def load_cache():
    """{company: [jobs]} from each Workday company's last successful read."""
    try:
        with open(os.path.join(DATA, "workday_cache.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_cache(cache):
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, "workday_cache.json"), "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=0, sort_keys=True)


def carried(rows):
    """Cached jobs with their age recounted; those now outside the window are dropped."""
    out = []
    for j in rows:
        if j["posted"]:
            j = dict(j, age_days=(TODAY - datetime.fromisoformat(j["posted"]).date()).days)
            if j["age_days"] > WINDOW:
                continue
        out.append(j)
    return out


def run(cfg, part=None):
    global WINDOW
    WINDOW = int(cfg.get("window_days", WINDOW))
    report, pool = {}, []
    mine = due(cfg, part)
    for src, b in board_list(cfg):
        if src == "workday" and b["name"] not in mine:
            continue
        key = "%s:%s" % (src, b.get("name"))
        gap, retry, attempts = WD_SLOW if b.get("slow") else (WD_GAP, WD_RETRY, 2)
        for attempt in range(1, attempts + 1):
            try:
                found = ADAPTERS[src][0](b)
                report[key] = {"ok": True, "listed": len(found)}
                pool.extend(found)
                break
            except Exception as e:
                report[key] = {"ok": False, "error": str(e)[:200]}
                if src != "workday" or attempt == attempts:
                    break
                time.sleep(retry)  # Workday often recovers after a short wait
        time.sleep(gap if src == "workday" else PAUSE)

    # cheap filters first, so we only verify what could be published
    short = []
    for c in pool:
        a = age_days(c["posted_dt"])
        if a is not None and a > WINDOW:
            continue
        if DROP.search(c["title"]):
            continue
        if not is_india(c["location"]) and not re.search(r"\d+\s+locations?", c["location"], re.I):
            continue
        short.append(c)

    jobs = []
    for c in short:
        try:
            if not ADAPTERS[c["source"]][1](c):
                continue
        except Exception as e:
            c["status"] = "unchecked (%s)" % str(e)[:60]
        if not is_india(c["location"]):
            continue
        a = age_days(c["posted_dt"])
        if a is not None and a > WINDOW:  # real date from detail can differ from list
            continue
        est, hint = parse_exp(c["text"])
        salary = c["salary"] or parse_salary(c["text"])
        mode = mode_of(c["location"], c["mode"])
        group = city_group(c["location"], mode)
        jobs.append({
            "company": c["company"], "title": c["title"], "id": c["id"], "req_id": c["req_id"],
            "section": section_of(c["title"]),
            "location": c["location"], "work_mode": mode, "multi_city": is_multi_city(c["location"]),
            "city_group": group, "geo_rank": GROUP_ORDER.index(group) + 1,
            "posted": c["posted_dt"].date().isoformat() if c["posted_dt"] else "",
            "age_days": a, "exp_years_est": est, "exp_hint": hint, "exp_label": exp_label(hint),
            "qualification": parse_qual(c["text"]), "salary": salary,
            "requirements": parse_requirements(c["text"]),
            "description": describe(c.get("desc") or c["text"]),
            "fit_0_5": fit(c["title"], est), "status": c["status"],
            "apply_url": c["apply_url"], "source": c["source"],
        })
        time.sleep(WD_PAUSE if c["source"] == "workday" else PAUSE)

    # Workday: remember what was read now, and keep the other half's jobs from their last read
    old, cache = load_cache(), {}
    for b in cfg.get("workday", []):
        name = b["name"]
        if name in mine:
            if report["workday:%s" % name]["ok"]:
                cache[name] = [j for j in jobs if j["source"] == "workday" and j["company"] == name]
        elif name in old:
            cache[name] = carried(old[name])
            jobs.extend(cache[name])
    save_cache(cache)
    return jobs, report


def collapse(jobs):
    """Same company + same title (e.g. 17 identical openings) -> one row."""
    groups = {}
    for j in jobs:
        groups.setdefault((j["company"], j["title"].strip().lower()), []).append(j)
    out = []
    for g in groups.values():
        g.sort(key=lambda j: (j["geo_rank"], j["age_days"] if j["age_days"] is not None else 99))
        best = dict(g[0])
        best["copies"] = len(g)
        best["also_in"] = sorted({j["location"] for j in g[1:] if j["location"] != best["location"]})
        out.append(best)
    return out


def add_history(jobs):
    path = os.path.join(DATA, "seen.json")
    try:
        with open(path) as f:
            seen = json.load(f)
    except Exception:
        seen = {}
    today = NOW.date().isoformat()
    for j in jobs:
        k = "%s|%s" % (j["company"], j["id"])
        j["first_seen"] = seen.setdefault(k, today)
        j["new_today"] = j["first_seen"] == today
    cutoff = (NOW - timedelta(days=8)).date().isoformat()
    seen = {k: v for k, v in seen.items() if v >= cutoff}
    with open(path, "w") as f:
        json.dump(seen, f, indent=0, sort_keys=True)


FIT_ORDER = {"yes": 0, "unknown": 1, "no": 2}

# ---------------------------------------------------------------- picking the best jobs
TARGET, MINIMUM = 10, 8
LOC_PTS = {"Pune": 25, "Mumbai": 24, "Chhatrapati Sambhajinagar": 24, "Remote (India)": 20,
           "Delhi NCR / Haryana": 14, "Chennai": 13, "Kolkata": 12, "Hyderabad": 12,
           "Ahmedabad": 12, "Bangalore": 11, "Other India": 8}
# internships, apprenticeships and similar early-career programmes, matched on the title only
INTERN_RE = re.compile(r"\bintern(ship)?s?\b|apprentice|\btrainee|\bco-?op\b|working student|\bfellowship", re.I)

WEAK = re.compile(r"hardware|firmware|embedded|telecom|applied scientist|research scientist|"
                  r"ml data|data operations|operations associate", re.I)
ENTRY = re.compile(r"\b(associate|junior|jr|graduate|trainee|analyst|i|ii|1|2)\b", re.I)
SENT = os.path.join(DATA, "sent_ids.txt")
SENT_HEAD = ["# One line per bulletin: the date, then the job IDs you posted. Example:",
             "# 2026-10-15 10579652 R-293119 5261571007",
             "# Lines older than 7 days are removed automatically by the daily run."]


def score(j):
    """0-100. Fit 30, location 25, freshness 15, role 15, verification 10, completeness 5."""
    est = j["exp_years_est"]
    f = 15 if est is None else 30 if est <= 2 else 24 if est <= 3 else 16 if est <= 4 else 10
    if j.get("fit_0_5") == "no":  # senior title or 5+ years: the audience is 0-5 years
        f = 6
    loc = LOC_PTS.get(j["city_group"], 8)
    fresh = max(0, 15 - 3 * (j["age_days"] or 0))
    ver = 10 if "ATS verified" in j["status"] else 6 if "live search" in j["status"] else 3
    t = j["title"]
    rel = 4 if WEAK.search(t) else 15 if ENTRY.search(t) else 10
    comp = (2 if j["apply_url"] else 0) + (2 if est is not None else 0) + (1 if j["work_mode"] != "unspecified" else 0)
    return f + loc + fresh + ver + rel + comp


SENT_DATE_FORMATS = ("%Y-%m-%d", "%y-%m-%d", "%Y/%m/%d")


def _sent_date(token):
    for fmt in SENT_DATE_FORMATS:
        try:
            return datetime.strptime(token, fmt).date()
        except ValueError:
            pass
    return None


def parse_sent(lines, today):
    """Turn the lines of sent_ids.txt into (set of IDs sent in the last 7 days, lines to keep).
    A date like 26-10-29 is read as 2026-10-29; IDs may be separated by spaces or commas; a line with no readable
    date counts as sent today, so it can never sit in the file unnoticed. Kept lines are rewritten as 'YYYY-MM-DD id id'."""
    ids, keep = set(), []
    for ln in lines:
        if not ln.strip() or ln.lstrip().startswith("#"):
            keep.append(ln)  # comment or blank
            continue
        parts = ln.replace(",", " ").split()
        day = _sent_date(parts[0])
        tokens = parts[1:] if day else parts
        day = day or today
        if (today - day).days <= 7:
            keep.append(" ".join([day.isoformat()] + tokens) if tokens else "")
            ids.update(tokens)
    return ids, [k for k in keep if k is not None]


# The site (serve-jobs.web.app) records the jobs an admin shared in a bulletin in one public Firestore document.
# Each run copies them into sent_ids.txt, so the file stays the record of what went out.
SITE_REGISTER_URL = ("https://firestore.googleapis.com/v1/projects/serve-jobs/databases/"
                     "ai-studio-87983eb3-10dc-4cfb-999f-091a361740fe/documents/bulletinSent/ids")


def parse_site_register(doc):
    """The REST document as {job id: 'YYYY-MM-DD'}; anything unreadable gives {}."""
    try:
        data = json.loads(doc["fields"]["data"]["stringValue"])
    except (TypeError, KeyError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v)}


def fetch_site_register():
    with request.urlopen(SITE_REGISTER_URL, timeout=15) as r:
        return parse_site_register(json.loads(r.read().decode("utf-8")))


def site_sent_lines(register, existing):
    """Dated sent_ids.txt lines for the registered IDs that are not in the file yet."""
    by_day = {}
    for job_id, day in register.items():
        if job_id not in existing:
            by_day.setdefault(day, []).append(job_id)
    return [f"{day} {' '.join(sorted(ids))}" for day, ids in sorted(by_day.items())]


def load_sent():
    """Read data/sent_ids.txt, add what the site registered, drop lines older than 7 days, return the set of IDs."""
    try:
        with open(SENT) as f:
            lines = f.read().splitlines()
    except OSError:
        lines = list(SENT_HEAD)
    today = NOW.date()
    ids, keep = parse_sent(lines, today)
    try:
        new = site_sent_lines(fetch_site_register(), existing=ids)
        if new:
            ids, keep = parse_sent(keep + new, today)
    except Exception as e:  # offline, or the site has no register yet: the file alone is enough
        print(f"  (site register not read: {e})", file=sys.stderr)
    os.makedirs(DATA, exist_ok=True)
    with open(SENT, "w") as f:
        f.write("\n".join(keep) + "\n")
    return ids


def eligible(jobs, lo, hi):
    return sorted((j for j in jobs if j["section"] in IT_SECTIONS and j["fit_0_5"] in ("yes", "unknown")
                   and not j["already_sent"] and j["age_days"] is not None and lo <= j["age_days"] <= hi),
                  key=lambda j: -j["score"])


def choose(jobs):
    """Best fresh jobs for the bulletin.
    1. Today + yesterday, best job per company.
    2. Still under MINIMUM: a 2nd job from a company, for at most 2 companies.
    3. Still under MINIMUM: same two steps on days 2-7 (fallback window).
    Returns the picks, each tagged with tier ('fresh' / 'fallback') and extra ('' / 'second job')."""
    picks, companies, doubled = [], set(), set()

    def firsts(pool, tier):
        for j in pool:
            if len(picks) >= TARGET:
                return
            if j["company"] not in companies:
                companies.add(j["company"])
                picks.append(dict(j, tier=tier, extra=""))

    def seconds(pool, tier):
        for j in pool:
            if len(picks) >= MINIMUM or len(doubled) >= 2:
                return
            if j["company"] in companies and j["company"] not in doubled and \
               not any(p["id"] == j["id"] and p["company"] == j["company"] for p in picks):
                doubled.add(j["company"])
                picks.append(dict(j, tier=tier, extra="second job"))

    fresh, older = eligible(jobs, 0, 1), eligible(jobs, 2, WINDOW)
    firsts(fresh, "fresh")
    if len(picks) < MINIMUM:
        seconds(fresh, "fresh")
    if len(picks) < MINIMUM:
        firsts([j for j in older], "fallback")
    if len(picks) < MINIMUM:
        seconds(older, "fallback")
    return picks


def pick_list(jobs):
    """Same rules as choose(), for any pool: not already sent, today + yesterday first, one job per
    company, a 2nd job from a company only when under MINIMUM (max 2 companies), 7-day fallback only
    when still under MINIMUM. The result is shown best score first."""
    pool = sorted((j for j in jobs if not j["already_sent"] and j["age_days"] is not None
                   and 0 <= j["age_days"] <= WINDOW), key=lambda j: (-j["score"], j["age_days"]))
    picks, companies, doubled = [], set(), set()

    def firsts(sub, tier):
        for j in sub:
            if len(picks) >= TARGET:
                return
            if j["company"] not in companies:
                companies.add(j["company"])
                picks.append(dict(j, tier=tier, extra=""))

    def seconds(sub, tier):
        for j in sub:
            if len(picks) >= MINIMUM or len(doubled) >= 2:
                return
            if j["company"] in companies and j["company"] not in doubled and \
               not any(p["id"] == j["id"] and p["company"] == j["company"] for p in picks):
                doubled.add(j["company"])
                picks.append(dict(j, tier=tier, extra="second job"))

    fresh = [j for j in pool if j["age_days"] <= 1]
    older = [j for j in pool if j["age_days"] >= 2]
    firsts(fresh, "fresh")
    if len(picks) < MINIMUM:
        seconds(fresh, "fresh")
    if len(picks) < MINIMUM:
        firsts(older, "fallback")
    if len(picks) < MINIMUM:
        seconds(older, "fallback")
    return sorted(picks, key=lambda p: (-p["score"], p["age_days"]))


# domains without their own section: matched by words in the title and requirements, Non-IT / Clinical only
KEYWORD_DOMAINS = {
    "Pharma": r"pharma|drug|biotech|pharmacovigilance|regulatory affairs|medical affairs|clinical",
    "Logistics": r"logistic|supply chain|warehouse|freight|transport|inventory|procurement|fleet|last mile|shipping",
    "Hospitality": r"hospitality|hotel|restaurant|guest|front office|housekeeping|food and beverage|culinary|chef",
    "Healthcare": r"healthcare|health care|hospital|nurs|patient|medical|clinic",
    "Banking & Finance": r"\bbank|financ|account(ant|ing)|audit|\bloan|lending|treasury|securities|derivatives|credit|payroll|\btax",
    "Customer Support": r"customer (support|service|success)|support (analyst|associate|specialist)|technical support|helpdesk|service desk",
    "HR & Recruitment": r"\bhr\b|human resources|recruit|talent acquisition|people operations",
    "Sales & Marketing": r"\bsales\b|marketing|business development|account executive",
}


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def ranked_lists(jobs):
    """{file name: (title, picks)}: top 10 overall, per city, per domain. Built here in code so the
    chat only formats a ready list. Overall and domain lists are for 0-5 years (not fit 'no');
    city lists and the Senior IT list include senior roles."""
    out = {}
    out["top_10.md"] = ("Top jobs, all cities and domains (0-5 years)",
                        pick_list([j for j in jobs if j["fit_0_5"] != "no"]))
    for g in GROUP_ORDER:
        pool = [j for j in jobs if j["city_group"] == g or
                any(city_group(loc, "unspecified") == g for loc in j.get("also_in") or [])]
        out["city_%s.md" % slug(g)] = ("Jobs in %s (all domains, all experience levels)" % g, pick_list(pool))
    for sec in DISPLAY:
        pool = [j for j in jobs if dsec(j) == sec and (sec == SENIOR_SEC or j["fit_0_5"] != "no")]
        out["domain_%s.md" % slug(sec)] = ("%s jobs%s" % (sec, "" if sec == SENIOR_SEC else " (0-5 years)"),
                                          pick_list(pool))
    for name, rx in KEYWORD_DOMAINS.items():
        r = re.compile(rx, re.I)
        pool = [j for j in jobs if j["section"] in ("Non-IT / Other", "Clinical / Research")
                and j["fit_0_5"] != "no" and r.search("%s %s" % (j["title"], j.get("requirements") or ""))]
        out["domain_%s.md" % slug(name)] = ("%s jobs (0-5 years, matched by keyword)" % name, pick_list(pool))
    out["internship.md"] = ("Internships, apprenticeships and trainee roles (all domains, matched by title)",
                            pick_list([j for j in jobs if j["fit_0_5"] != "no" and INTERN_RE.search(j["title"])]))
    return out


def ranked_markdown(title, picks, meta):
    fresh = sum(1 for p in picks if p["tier"] == "fresh")
    out = ["# SERVE ranked list: %s, collected %s UTC" % (title, meta["generated_utc"]),
           "%d jobs, best score first: %d from today/yesterday, %d from the 7-day fallback. "
           "One job per company (a 2nd job only when short, max 2 companies). Already-sent jobs are excluded. "
           "Use them in this order, do not re-rank." % (len(picks), fresh, len(picks) - fresh), ""]
    if not picks:
        out += ["No qualifying jobs in this list today.", ""]
    for n, p in enumerate(picks, 1):
        loc = p["location"] + (" [multi-city]" if p["multi_city"] else "")
        more = " | Also hiring in: %s" % "; ".join(p["also_in"][:6]) if p.get("also_in") else ""
        out += ["%d. **%s | %s**" % (n, p["title"], p["company"]),
                "   - %s | Work mode: %s%s | Section: %s" % (loc, p["work_mode"], more, dsec(p)),
                "   - Posted: %s (%s days ago) | %s | Score %s%s" % (
                    p["posted"], p["age_days"], "fresh" if p["tier"] == "fresh" else "fallback",
                    p["score"], " | " + p["extra"] if p["extra"] else ""),
                "   - Fit: %s%s" % (p["fit_0_5"], " | " + p["exp_hint"] if p["exp_hint"] else "")]
        out += details(p, "   - ")
        out += ["   - ID: %s | %s" % (p["id"], p["status"]), "   - Apply: " + p["apply_url"], ""]
    return out


def outdir():
    """The folder for the chat files: daily/today/ (a fixed name, so skills can carry fixed links)."""
    return os.path.join(DAILY, "today")


def rotate():
    """First run of a new IST day: daily/today becomes daily/yesterday. A later run the same day leaves it alone."""
    t, y = os.path.join(DAILY, "today"), os.path.join(DAILY, "yesterday")
    try:
        head = open(os.path.join(t, "jobs_latest.md"), encoding="utf-8").read(300)
        m = re.search(r"collected (\d{4}-\d\d-\d\d \d\d:\d\d) UTC", head)
        last = (datetime.strptime(m.group(1), "%Y-%m-%d %H:%M") + timedelta(hours=5, minutes=30)).date()
    except (OSError, AttributeError, ValueError):
        return
    if last < TODAY:
        shutil.rmtree(y, ignore_errors=True)
        os.rename(t, y)


def write_ranked(jobs, meta):
    out = outdir()
    os.makedirs(out, exist_ok=True)
    for fn in os.listdir(out):  # drop lists from an earlier run on the same day
        if re.match(r"(top_10|internship|city_.+|domain_.+)\.md$", fn):
            os.remove(os.path.join(out, fn))
    lists = ranked_lists(jobs)
    index = ["# SERVE ranked lists, collected %s UTC" % meta["generated_utc"],
             "Each file below is a ready top-10 list. Commands read one file only.", "",
             "| File | List | Jobs |", "|---|---|---|"]
    for fn, (title, picks) in lists.items():
        with open(os.path.join(out, fn), "w", encoding="utf-8") as f:
            f.write("\n".join(ranked_markdown(title, picks, meta)))
        index.append("| %s | %s | %d |" % (fn, title, len(picks)))
    with open(os.path.join(out, "ranked_index.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(index) + "\n")
    return lists


CSV_COLUMNS = ["score_rank", "score", "section", "city_group", "geo_rank", "posted", "age_days",
               "title", "company", "location", "work_mode", "multi_city", "fit_0_5", "exp_years_est",
               "exp_hint", "exp_label", "qualification", "salary", "requirements", "bulletin_pick", "new_today", "already_sent", "id", "req_id", "status",
               "apply_url", "source"]


JSON_EXTRA = ("description",)  # in jobs_latest.json only (the website's details page); not in the CSV or the lists


def chip_fields(j):
    """Extra fields for the website's filter chips (same rules as the ranked lists above)."""
    cities = [j["city_group"]] + [city_group(loc, "unspecified") for loc in j.get("also_in") or []]
    domains = []
    if j["section"] in ("Non-IT / Other", "Clinical / Research"):
        text = "%s %s" % (j["title"], j.get("requirements") or "")
        domains = [n for n, rx in KEYWORD_DOMAINS.items() if re.search(rx, text, re.I)]
    return {"cities": list(dict.fromkeys(cities)), "domains": domains,
            "internship": bool(INTERN_RE.search(j["title"]))}


def write_json(jobs, picks, meta):
    """Same rows as the CSV, for serve-jobs.web.app (its sync reads this file from the repo)."""
    picked = {(p["company"], str(p["id"])): n for n, p in enumerate(picks, 1)}
    ranked = sorted(jobs, key=lambda j: -j["score"])
    rank = {(j["company"], str(j["id"])): n for n, j in enumerate(ranked, 1)}
    rows = []
    for j in jobs:
        k = (j["company"], str(j["id"]))
        row = dict(j, section=dsec(j), score_rank=rank[k], bulletin_pick=picked.get(k, ""))
        r = {c: (row.get(c) if row.get(c) is not None else "") for c in CSV_COLUMNS}
        r.update(chip_fields(j))
        r.update({c: row.get(c) or "" for c in JSON_EXTRA})
        rows.append(r)
    out = {"generated_utc": meta["generated_utc"], "window_days": meta["window_days"],
           "job_count": len(rows), "jobs": rows}
    with open(os.path.join(outdir(), "jobs_latest.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


def write_csv(jobs, picks):
    """One row per job. utf-8-sig so Excel opens it correctly; Google Sheets reads it too."""
    picked = {(p["company"], str(p["id"])): n for n, p in enumerate(picks, 1)}
    ranked = sorted(jobs, key=lambda j: -j["score"])
    rank = {(j["company"], str(j["id"])): n for n, j in enumerate(ranked, 1)}
    with open(os.path.join(outdir(), "jobs_latest.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(CSV_COLUMNS)
        for j in jobs:
            k = (j["company"], str(j["id"]))
            row = dict(j, section=dsec(j), score_rank=rank[k], bulletin_pick=picked.get(k, ""))
            w.writerow([row.get(c, "") if row.get(c) is not None else "" for c in CSV_COLUMNS])


def details(j, pre):
    """Experience label, qualification, salary and requirements lines. Only the ones that exist."""
    line = " | ".join(x for x in (
        "Experience: " + j["exp_label"] if j.get("exp_label") else "",
        "Qualification: " + j["qualification"] if j.get("qualification") else "",
        "Salary: " + j["salary"] if j.get("salary") else "") if x)
    out = [pre + line] if line else []
    if j.get("requirements"):
        out.append(pre + "Requirements: " + j["requirements"])
    return out


def pick_markdown(picks, meta):
    fresh = sum(1 for p in picks if p["tier"] == "fresh")
    out = ["# SERVE bulletin picks, %s UTC" % meta["generated_utc"],
           "%d jobs: %d from today/yesterday, %d from the 7-day fallback. One job per company; "
           "a second job only when short (max 2 companies). Already-sent jobs are skipped."
           % (len(picks), fresh, len(picks) - fresh), ""]
    for n, p in enumerate(picks, 1):
        out += ["%d. **%s | %s**" % (n, p["title"], p["company"]),
                "   - %s | Work mode: %s | Posted: %s (%s days ago) | %s"
                % (p["location"], p["work_mode"], p["posted"], p["age_days"],
                   "fresh" if p["tier"] == "fresh" else "fallback (older than yesterday)"),
                "   - Fit: %s%s | Score %s%s" % (
                    p["fit_0_5"], " | " + p["exp_hint"] if p["exp_hint"] else "", p["score"],
                    " | " + p["extra"] if p["extra"] else ""),
                "   - ID: %s | %s" % (p["id"], p["status"])]
        out += details(p, "   - ")
        out += ["   - Apply: " + p["apply_url"], ""]
    out += ["After you post, paste this line into data/sent_ids.txt:", "",
            "```", "%s %s" % (TODAY.isoformat(), " ".join(str(p["id"]) for p in picks)), "```", ""]
    return out


def render(rows, tag=""):
    """Markdown grouped by section, then city."""
    out = []
    for sec in DISPLAY:
        in_sec = [j for j in rows if dsec(j) == sec]
        if not in_sec:
            continue
        out += ["## %s%s (%d)" % (tag, sec, len(in_sec)), ""]
        for grp in GROUP_ORDER:
            in_grp = [j for j in in_sec if j["city_group"] == grp]
            if not in_grp:
                continue
            out += ["### %s (%d)" % (grp, len(in_grp)), ""]
            for j in in_grp:
                loc = j["location"] + (" [multi-city]" if j["multi_city"] else "")
                more = " | Also hiring in: %s" % "; ".join(j["also_in"][:6]) if j.get("also_in") else ""
                out += [
                    "**%s | %s**" % (j["title"], j["company"]),
                    "- Location: %s | Work mode: %s%s" % (loc, j["work_mode"], more),
                    "- Posted: %s (%s days ago) | New today: %s"
                    % (j["posted"] or "unknown", j["age_days"] if j["age_days"] is not None else "?",
                       "yes" if j["new_today"] else "no") + (" | ALREADY SENT" if j.get("already_sent") else ""),
                    "- Fit: %s%s | Score: %s" % (j["fit_0_5"], " | " + j["exp_hint"] if j["exp_hint"] else "", j["score"])]
                out += details(j, "- ")
                out += [
                    "- ID: %s%s | Status: %s" % (j["id"], " / " + j["req_id"] if j["req_id"] else "", j["status"]),
                    "- Apply: " + j["apply_url"], ""]
    return out


def write_summary(meta, report, jobs):
    """Shown on the GitHub run page (Actions -> the run -> Summary)."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    kept = {}
    for j in jobs:
        kept[j["company"]] = kept.get(j["company"], 0) + 1
    L = ["## SERVE job collector run", "",
         "- Time: %s UTC | Window: %d days" % (meta["generated_utc"], meta["window_days"]),
         "- Boards read: %d OK, %d failed" % (meta["boards_ok"], len(meta["boards_failed"])),
         "- Jobs published: **%d** (IT: %d) | Bulletin picks: **%d**" % (meta["job_count"], meta["it_job_count"], meta.get("picked", 0)), "",
         "| Section | Jobs | Pune | Mumbai | Sambhajinagar | Remote |", "|---|---|---|---|---|---|"]
    for sec in DISPLAY:
        r = [j for j in jobs if dsec(j) == sec]
        cnt = lambda g: sum(1 for j in r if j["city_group"] == g)
        L.append("| %s | %d | %d | %d | %d | %d |" % (sec, len(r), cnt("Pune"), cnt("Mumbai"),
                 cnt("Chhatrapati Sambhajinagar"), cnt("Remote (India)")))
    L += ["", "| Board | Listed | Published | Status |", "|---|---|---|---|"]
    for k, v in report.items():
        name = k.split(":", 1)[1]
        L.append("| %s | %s | %d | %s |" % (k, v.get("listed", "-"), v.get("kept", kept.get(name, 0)),
                 "OK" if v["ok"] else "FAILED: " + v["error"]))
    text = "\n".join(L)
    print(text)
    if path:
        with open(path, "a") as f:
            f.write(text + "\n")


def prune_old():
    """Keep daily/ to today and yesterday only (this also clears the old dated folders and links.md),
    and remove chat files an older version left in data/."""
    if os.path.isdir(DAILY):
        for d in os.listdir(DAILY):
            p = os.path.join(DAILY, d)
            if d in ("today", "yesterday") and os.path.isdir(p):
                continue
            shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
    for fn in os.listdir(DATA):
        if fn in ("bulletin_pick.md", "it_jobs_shortlist.md", "jobs_latest.md", "jobs_latest.csv", "jobs_latest.json", "ranked_index.md") or \
           re.match(r"(top_10|internship|city_.+|domain_.+)\.md$", fn):
            os.remove(os.path.join(DATA, fn))


def write_outputs(jobs, report):
    os.makedirs(DATA, exist_ok=True)
    rotate()
    os.makedirs(outdir(), exist_ok=True)
    jobs = collapse(jobs)
    add_history(jobs)
    sent = load_sent()
    for j in jobs:
        j["already_sent"] = str(j["id"]) in sent or str(j["req_id"]) in sent
        j["score"] = score(j)
    jobs.sort(key=lambda j: (DISPLAY.index(dsec(j)), j["geo_rank"], -j["score"]))
    ok = [k for k, v in report.items() if v["ok"]]
    bad = {k: v["error"] for k, v in report.items() if not v["ok"]}
    it = [j for j in jobs if j["section"] in IT_SECTIONS]
    meta = {"generated_utc": NOW.strftime("%Y-%m-%d %H:%M"), "window_days": WINDOW,
            "boards_ok": len(ok), "boards_failed": bad, "job_count": len(jobs),
            "it_job_count": len(it)}
    with open(os.path.join(DATA, "run_report.json"), "w") as f:
        json.dump(report, f, indent=1)

    legend = ["Cities are listed in this order: Pune, Mumbai, Chhatrapati Sambhajinagar, Remote (India), "
              "Delhi NCR / Haryana, Bangalore, Chennai, Kolkata, Hyderabad, Ahmedabad, Other India.",
              "Work mode comes from the employer's own listing (remote / hybrid / onsite / unspecified). "
              "[multi-city] means the job is open in 3 or more cities.",
              "fit_0_5: yes = asks under 5 years, unknown = no years found, no = senior or 5+ years (listed under Senior IT roles).", ""]
    head = ["# SERVE jobs, collected %s UTC" % meta["generated_utc"],
            "Window: last %d days. Boards read OK: %d. Boards failed: %d. Jobs: %d (IT: %d)."
            % (WINDOW, len(ok), len(bad), len(jobs), len(it))]
    if bad:
        head.append("Failed boards: " + "; ".join("%s (%s)" % (k, v) for k, v in bad.items()))
    head.append("")
    with open(os.path.join(outdir(), "jobs_latest.md"), "w") as f:
        f.write("\n".join(head + legend + render(jobs)))

    # short file for chats: only IT jobs a 0-5 year candidate can apply to
    short = [j for j in it if j["fit_0_5"] in ("yes", "unknown") and not j["already_sent"]]
    shead = head[:1] + ["Shortlist: IT sections only, fit_0_5 = yes or unknown. "
                        "Jobs: %d. Full list: jobs_latest.md" % len(short), ""]
    with open(os.path.join(outdir(), "it_jobs_shortlist.md"), "w") as f:
        f.write("\n".join(shead + legend + render(short)))
    picks = choose(jobs)
    with open(os.path.join(outdir(), "bulletin_pick.md"), "w") as f:
        f.write("\n".join(pick_markdown(picks, meta)))
    write_csv(jobs, picks)
    write_json(jobs, picks, meta)
    write_ranked(jobs, meta)
    prune_old()
    meta["picked"] = len(picks)
    write_summary(meta, report, jobs)
    return meta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int)
    ap.add_argument("--config", default=os.path.join(ROOT, "companies.json"))
    ap.add_argument("--part", type=int, choices=(1, 2), help="1: Workday companies not marked slow, 2: the slow ones")
    a = ap.parse_args()
    with open(a.config) as f:
        cfg = json.load(f)
    if a.days:
        cfg["window_days"] = a.days
    jobs, report = run(cfg, a.part)
    ats_ok = any(v["ok"] for v in report.values())
    remote_jobs, remote_report = collect_remote(cfg)
    report.update(remote_report)
    meta = write_outputs(jobs, report)
    write_remote(remote_jobs, meta)
    if not ats_ok:  # no company board worked: fail the run so GitHub emails you
        sys.exit("No board could be read. Check run_report.json")


if __name__ == "__main__":
    main()
