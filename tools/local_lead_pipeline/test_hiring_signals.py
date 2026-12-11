import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import hiring_signals as hs

PAGE = '''<article id="a"><a href="/jobsearch/jobposting/123;jsessionid=x"><span class="noctitle"> accounts payable clerk
</span><ul><li class="date">December 03, 2026 </li><li class="business">Acme &amp; Sons</li>
<li class="location"><span class="wb-inv">Location</span> Ottawa (ON)</li><li class="salary">Salary $37.00 hourly</li></ul></a></article>
<article id="b">no job link</article>'''


class HiringSignals(unittest.TestCase):
    def test_parse(self):
        jobs = hs.parse(PAGE)
        self.assertEqual(list(jobs), ["123"])
        self.assertEqual(jobs["123"]["employer"], "Acme & Sons")
        self.assertEqual(jobs["123"]["title"], "accounts payable clerk")
        self.assertEqual(jobs["123"]["location"], "Ottawa (ON)")
        self.assertTrue(jobs["123"]["weak_signal"])

    def test_weak_signal(self):
        self.assertFalse(hs.weak_signal("$40,000.00 to $60,000.00 annually"))
        self.assertFalse(hs.weak_signal("$22.00 to $26.00 hourly"))


if __name__ == "__main__":
    unittest.main()
