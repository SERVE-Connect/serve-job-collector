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

    def test_unreadable_or_removed_job_is_not_published(self):
        def blocked(url):
            raise RuntimeError("HTTP 403")
        for fetch in (blocked, lambda url: "<html>This job is no longer available</html>"):
            collector.http_text = fetch
            self.assertFalse(collector.verify_successfactors(collector.cand(apply_url="u")))

    def test_tech_only_keeps_technology_and_research_titles(self):
        for title in ("AI Engineer", "Research Scientist", "T&T_ET&P_Manager_SAP IBP", "VLSI Design Engineer", "Robotics Trainee"):
            self.assertTrue(collector.is_tech(title), title)
        for title in ("Sales Officer", "Executive - HR", "Civil Engineer", "Purchase - IT Procurement", "Manager, Network Strategy"):
            self.assertFalse(collector.is_tech(title), title)
        self.assertEqual(self.listing(TABLE.replace("Engineer &amp; Lead", "Sales Officer"), tech_only=True), [])

    def test_places_are_tidied(self):
        self.assertEqual(collector.tidy_place("Pune, Pune, Maharashtra, 9006, India"), "Pune, Maharashtra, India")
        self.assertEqual(collector.tidy_place("Chennai, Chennai-MRV-AD, India"), "Chennai, India")


if __name__ == "__main__":
    unittest.main()
