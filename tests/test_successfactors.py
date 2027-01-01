import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import collector

TABLE = '''<tr class="data-row"><td><a href="/job/Pune-Engineer/11/" class="jobTitle-link">Engineer &amp; Lead</a>
<span class="jobLocation">
  Pune, IN
</span><span class="jobDate">Dec 30, 2026
</span></td></tr>'''
TILE = '''<li class="job-tile job-id-22"><a class="jobTitle-link x" href="https://c.example/job/Surat-Associate/22/">
 Associate </a><div id="job-22-desktop-section-location-value">Surat, Gujarat</div>
<div id="job-22-desktop-section-date-value">30 Dec 2026
</div></li>'''

MODERN_LIST = '''<ul>
<li><div><a href="https://careers.wipro.com/job/CYBER-SECURITY-ANALYST-L3/220878-en_US">CYBER SECURITY ANALYST L3</a></div>
<div>Multiple Locations</div><div><div><span></span><span>220878</span></div>
<div><span></span><span>Mumbai, Mumbai Airoli</span></div><div><span></span><span>Maharashtra</span></div>
<div><span></span><span>India</span></div></div></li>
<li><div><a href="/job/DEVELOPER-L2/221016-en_US">DEVELOPER L2</a></div>
<div>IND-27, IND, </div><div><div><span></span><span>221016</span></div>
<div><span></span><span>Mumbai Airoli</span></div><div><span></span><span>Maharashtra</span></div>
<div><span></span><span>India</span></div><div><span></span><span>Digital Experience</span></div></div></li>
</ul>'''
CURRENT_WIPRO_CARDS = '''<ul data-testid="jobCardList">
<li data-testid="jobCard"><a class="jobCardTitle" href="https://careers.wipro.com/job/CYBER-SECURITY-ANALYST-L3/220878-en_US">CYBER SECURITY ANALYST L3</a>
<div data-testid="jobCardLocation">Multiple Locations</div><div data-testid="jobCardFooter">
<span>220878</span><span>Mumbai, Mumbai Airoli</span><span>Maharashtra</span><span>India</span></div></li>
<li data-testid="jobCard"><a class="jobCardTitle" href="/job/DEVELOPER-L2/221016-en_US">DEVELOPER L2</a>
<div data-testid="jobCardLocation">IND-27, IND, </div><div data-testid="jobCardFooter">
<span>221016</span><span>Mumbai Airoli</span><span>Maharashtra</span><span>India</span><span>Digital Experience</span></div></li>
</ul>'''

MODERN_NAVIGATION_LINKS = '''<ul>
<li><a href="/search/?q=&locationsearch=India&locale=ar_SA">العَرَبِيَّة (السعودية)</a></li>
<li><a href="/search/?q=&locationsearch=India&locale=de_DE">Deutsch (Deutschland)</a></li>
<li><a href="/search/?q=&locationsearch=India&locale=en_US">English (United States)</a></li>
<li><a href="/job/CYBER-SECURITY-ANALYST-L3/220878-en_US">CYBER SECURITY ANALYST L3</a>
<span>220878</span><span>Mumbai, Mumbai Airoli</span><span>Maharashtra</span><span>India</span></li>
</ul>'''

MODERN_JOB = '''<h1><span>Job Title:</span><span>BMC Helix ITSM- Senior Developer</span></h1>
<div><span>Posting Start Date:</span><span>12/30/26</span></div>
<h2>Job Description</h2><div><p>Develop and customize BMC Helix solutions.</p></div>
<h2>Responsibilities</h2><ul><li>Build integrations.</li></ul>
<h2>Technical Skills</h2><ul><li>Python and REST APIs.</li></ul>
<h2>Get Job Alerts</h2>'''

JOB = '''<meta itemprop="datePosted" content="Wed Dec 30 02:00:00 UTC 2026">
<span class="jobdescription"><div><p>Sell <span>things</span>.</p></div></span><p>footer</p>'''


class SuccessFactors(unittest.TestCase):
    def setUp(self):
        self.saved = (collector.http_text, collector.time.sleep)
        collector.time.sleep = lambda s: None

    def tearDown(self):
        collector.http_text, collector.time.sleep = self.saved

    def listing(self, page, **board):
        collector.http_text = lambda url: page
        return collector.list_successfactors(dict({"name": "X", "url": "https://c.example"}, **board))

    def test_table_and_tile_layouts(self):
        a, = self.listing(TABLE)
        self.assertEqual((a["title"], a["location"], a["id"], a["apply_url"], a["posted_dt"].date().isoformat()),
                         ("Engineer & Lead", "Pune, India", "11", "https://c.example/job/Pune-Engineer/11/", "2026-12-30"))
        b, = self.listing(TILE, india_only=True)
        self.assertEqual((b["title"], b["location"], b["posted_dt"].date().isoformat()),
                         ("Associate", "Surat, Gujarat, India", "2026-12-30"))

    def test_page_without_jobs_is_a_failed_board(self):
        with self.assertRaises(RuntimeError):
            self.listing("<html>Access denied</html>")

    def test_job_page(self):
        collector.http_text = lambda url: JOB
        c = collector.cand(apply_url="https://c.example/job/x/1/")
        self.assertTrue(collector.verify_successfactors(c))
        self.assertEqual((c["text"], c["posted_dt"].date().isoformat()), ("Sell things .", "2026-12-30"))


    def test_modern_xweb_search_markup(self):
        rows = collector.sf_rows(MODERN_LIST)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][1], "CYBER SECURITY ANALYST L3")
        self.assertEqual(rows[0][2]["location"], "Mumbai, Mumbai Airoli, Maharashtra, India")
        self.assertEqual(rows[1][0], "/job/DEVELOPER-L2/221016-en_US")
        self.assertEqual(rows[1][2]["req_id"], "221016")

    def test_current_wipro_xweb_job_cards(self):
        rows = collector.sf_rows(CURRENT_WIPRO_CARDS)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][1], "CYBER SECURITY ANALYST L3")
        self.assertEqual(rows[0][2], {"location": "Mumbai, Mumbai Airoli, Maharashtra, India", "req_id": "220878"})
        self.assertEqual(rows[1][1], "DEVELOPER L2")
        self.assertEqual(rows[1][2]["req_id"], "221016")
        self.assertEqual(rows[1][2]["location"], "Mumbai Airoli, Maharashtra, India")

    def test_navigation_and_language_links_are_not_jobs(self):
        rows = collector.sf_rows(MODERN_NAVIGATION_LINKS)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], "CYBER SECURITY ANALYST L3")
        self.assertEqual(rows[0][2]["req_id"], "220878")

    def test_non_job_links_are_rejected_even_when_nested_in_legacy_rows(self):
        page = '''<tr class="data-row"><td><a class="jobTitle-link" href="/search/?locale=en_US">English (United States)</a></td></tr>'''
        self.assertEqual(collector.sf_rows(page), [])

    def test_modern_job_page_date_and_description(self):
        collector.http_text = lambda url: MODERN_JOB
        c = collector.cand(apply_url="https://careers.wipro.com/job/x/1/")
        self.assertTrue(collector.verify_successfactors(c))
        self.assertEqual(c["posted_dt"].date().isoformat(), "2026-12-30")
        self.assertIn("Develop and customize", c["text"])

    def test_unreadable_or_removed_job_is_not_published(self):
        def blocked(url):
            raise RuntimeError("HTTP 403")
        for fetch in (blocked, lambda url: "<html>This job is no longer available</html>"):
            collector.http_text = fetch
            self.assertFalse(collector.verify_successfactors(collector.cand(apply_url="u")))


if __name__ == "__main__":
    unittest.main()
