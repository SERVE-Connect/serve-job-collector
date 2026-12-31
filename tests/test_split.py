import os, sys, tempfile, unittest
from datetime import timedelta
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import collector

CFG = {"window_days": 7, "workday": [{"name": n, "slow": n in "BD"} for n in "ABCD"]}


class Split(unittest.TestCase):
    def setUp(self):
        self.saved = (collector.DATA, collector.ADAPTERS["workday"], collector.time.sleep)
        collector.DATA = tempfile.mkdtemp()
        collector.time.sleep = lambda s: None
        self.broken = set()

        def listing(b):
            if b["name"] in self.broken:
                raise RuntimeError("HTTP 429")
            return [collector.cand(company=b["name"], title="Software Engineer", id=b["name"] + "1", location="Pune",
                                   posted_dt=collector.NOW - timedelta(days=1), apply_url="https://x/" + b["name"],
                                   source="workday", token="")]

        def verify(c):
            c["status"] = "open"
            return True

        collector.ADAPTERS["workday"] = (listing, verify)

    def tearDown(self):
        collector.DATA, collector.ADAPTERS["workday"], collector.time.sleep = self.saved

    def companies(self, part):
        return sorted(j["company"] for j in collector.run(CFG, part)[0])

    def test_each_run_keeps_the_other_half(self):
        self.assertEqual(self.companies(1), ["A", "C"])
        self.assertEqual(self.companies(2), ["A", "B", "C", "D"])
        self.assertEqual(self.companies(1), ["A", "B", "C", "D"])

    def test_failed_board_is_dropped_as_before(self):
        self.companies(None)
        self.broken = {"A"}
        self.assertEqual(self.companies(1), ["B", "C", "D"])
        self.assertEqual(self.companies(2), ["B", "C", "D"])

    def test_slow_boards_get_longer_waits_and_a_third_try(self):
        waits, self.broken = [], {"A", "B"}
        collector.time.sleep = waits.append
        collector.run({"workday": [{"name": "A"}]}, 1)
        self.assertEqual((waits.count(20.0), waits.count(45.0)), (1, 0))
        waits.clear()
        collector.run({"workday": [{"name": "B", "slow": True}]}, 2)
        self.assertEqual((waits.count(20.0), waits.count(45.0), waits.count(6.0)), (0, 2, 1))

    def test_cached_jobs_age_out(self):
        old = (collector.TODAY - timedelta(days=8)).isoformat()
        edge = (collector.TODAY - timedelta(days=7)).isoformat()
        rows = collector.carried([{"posted": old}, {"posted": edge}])
        self.assertEqual([r["age_days"] for r in rows], [7])


if __name__ == "__main__":
    unittest.main()
