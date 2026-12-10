"""Offline tests (no network, no DB, no Gemini).

  python -m unittest discover -s pipeline/tests -t .
"""
from __future__ import annotations

import os
import unittest

os.environ["MONGODB_URI"] = ""  # never touch a real DB from tests

from bs4 import BeautifulSoup  # noqa: E402

from pipeline.common import filters  # noqa: E402
from pipeline.common.extract import find_emails, job_postings_from_jsonld  # noqa: E402
from pipeline.common.models import JobPosting, canonical_url  # noqa: E402
from pipeline.scrapers.careerjunction import CareerJunctionScraper  # noqa: E402
from pipeline.scrapers.careers24 import Careers24Scraper  # noqa: E402
from pipeline.scrapers.pnet import PnetScraper  # noqa: E402
from pipeline.scrapers.career_pages import CareerPageDiscovery, CareerPageScraper  # noqa: E402

# Minimal fixtures mirroring the live markup observed on 2026-12-08
CJ_HTML = """
<div class="module job-result"><div class="module-content">
 <div class="job-result-logo-title"><div class="job-result-title">
  <h2><a href="/junior-mid-software-developer-c%23net-job-2647338.aspx" jobid="2647338">Junior-Mid Software Developer (C#.Net)</a></h2>
  <h3><a href="/companies/22742/datafin">Datafin</a></h3></div></div>
 <ul class="job-overview"><li class="salary">R Undisclosed</li><li class="position">Permanent Junior position</li>
  <li class="location"><a href="/jobs/centurion">Centurion</a></li><li class="updated-time">Posted 04 Dec 2026</li></ul>
</div></div>"""

PNET_HTML = """
<article data-at="job-item"><a data-at="job-item-title" href="https://www.pnet.co.za/jobs--Junior-Software-Developer-Johannesburg-North-Network-IT--4307428-inline.html">Junior Software Developer</a>
<span data-at="job-item-company-name">Network IT</span><span data-at="job-item-location">Johannesburg North</span>
<span data-at="job-item-timeago">2 days ago</span></article>"""

C24_HTML = """
<div class="job-card" data-control="job-card" data-id="1"><div class="row">
 <div class="col-12 job-card-head"><a data-control="vacancy-title" href="/jobs/adverts/1-graduate-developer-gauteng/?jobindex=1"><h2>Graduate Developer</h2></a></div>
 <div class="col-6 job-card-left"><ul><li>Gauteng <span class="badge">Remote</span></li><li>Job Type: Permanent</li>
  <li>Posted: 24 Nov 2026<br/><span>47 Days left</span></li></ul></div>
 <div class="col-6 job-card-right"><span><a href="/now-hiring/x/"><img alt="Acme (PTY) LTD" src="x"/></a></span></div>
</div></div>"""

LD_HTML = """<script type="application/ld+json">{"@context":"http://schema.org","@type":"JobPosting",
"title":"IT Intern","description":"&lt;p&gt;Send CVs to jobs@acme.co.za&lt;/p&gt;","datePosted":"2026-11-24",
"hiringOrganization":{"@type":"Organization","name":"Acme"},
"jobLocation":{"@type":"Place","address":{"addressLocality":"Midrand","addressRegion":"Gauteng"}}}</script>"""


class FilterTests(unittest.TestCase):
    def test_seniority(self):
        self.assertTrue(filters.is_junior("Junior-Mid Software Developer (C#.Net)"))
        self.assertTrue(filters.is_junior("IT Graduate Programme 2027"))
        self.assertTrue(filters.is_junior("Software Development Intern"))
        self.assertFalse(filters.is_junior("Senior Software Developer"))
        self.assertFalse(filters.is_junior("Internal Auditor"))  # 'intern' must be a whole word
        self.assertFalse(filters.is_junior("Junior Team Lead"))

    def test_role(self):
        self.assertTrue(filters.is_relevant_role("Junior Cloud Engineer"))
        self.assertFalse(filters.is_relevant_role("Junior Nutritionist"))

    def test_regions(self):
        self.assertEqual(filters.match_region("Centurion"), "gauteng")
        self.assertEqual(filters.match_region("16 Berkeley Avenue, Bryanston, 2191"), "gauteng")
        self.assertEqual(filters.match_region("Westville, Durban"), "durban")
        self.assertEqual(filters.match_region("Gqeberha"), "port-elizabeth")
        self.assertEqual(filters.match_region("East London"), "east-london")
        self.assertIsNone(filters.match_region("Cape Town"))

    def test_accept(self):
        self.assertTrue(filters.accept("Junior Developer", "Sandton")[0])
        self.assertEqual(filters.accept("Junior Developer", "Cape Town")[1], "location")
        self.assertEqual(filters.accept("Junior Developer", "Cape Town (Remote)")[1], "remote")


class ParserTests(unittest.TestCase):
    def test_careerjunction(self):
        jobs = CareerJunctionScraper(session=object()).parse_listing(CJ_HTML)  # type: ignore[arg-type]
        self.assertEqual(len(jobs), 1)
        j = jobs[0]
        self.assertEqual(j.company, "Datafin")
        self.assertEqual(j.location, "Centurion")
        self.assertTrue(j.url.startswith("https://www.careerjunction.co.za/junior-mid"))
        self.assertEqual(j.posted, "04 Dec 2026")

    def test_pnet(self):
        jobs = PnetScraper(session=object()).parse_listing(PNET_HTML)  # type: ignore[arg-type]
        self.assertEqual((jobs[0].title, jobs[0].company, jobs[0].location),
                         ("Junior Software Developer", "Network IT", "Johannesburg North"))

    def test_careers24(self):
        jobs = Careers24Scraper(session=object()).parse_listing(C24_HTML)  # type: ignore[arg-type]
        j = jobs[0]
        self.assertEqual((j.title, j.company, j.posted, j.employment_type),
                         ("Graduate Developer", "Acme (PTY) LTD", "24 Nov 2026", "Permanent"))
        self.assertTrue(j.is_remote)

    def test_jsonld_and_email(self):
        d = job_postings_from_jsonld(BeautifulSoup(LD_HTML, "html.parser"))[0]
        self.assertEqual(d["title"], "IT Intern")
        self.assertEqual(d["location"], "Midrand, Gauteng")
        self.assertEqual(d["emails"], ["jobs@acme.co.za"])

    def test_career_page_jsonld(self):
        jobs = CareerPageScraper(session=object()).parse_page(LD_HTML, "https://acme.co.za/careers")  # type: ignore[arg-type]
        self.assertEqual(jobs[0].recipient_email, "jobs@acme.co.za")

    def test_career_page_detection(self):
        self.assertTrue(CareerPageDiscovery.looks_like_career_page("https://acme.co.za/careers/graduates"))
        self.assertTrue(CareerPageDiscovery.looks_like_career_page("https://boards.greenhouse.io/acme"))
        self.assertFalse(CareerPageDiscovery.looks_like_career_page("https://www.pnet.co.za/jobs/x"))
        self.assertFalse(CareerPageDiscovery.looks_like_career_page("https://acme.co.za/about"))

    def test_emails_filtered(self):
        self.assertEqual(find_emails("noreply@x.com hr@acme.co.za logo@2x.png"), ["hr@acme.co.za"])


class ModelTests(unittest.TestCase):
    def test_dedupe_ignores_tracking_params(self):
        a = JobPosting(source="c24", title="t", url="https://www.careers24.com/jobs/adverts/1-x/?jobindex=1")
        b = JobPosting(source="c24", title="t", url="https://www.careers24.com/jobs/adverts/1-x/?jobindex=7")
        self.assertEqual(a.job_id, b.job_id)
        self.assertEqual(canonical_url(a.url), "https://www.careers24.com/jobs/adverts/1-x")

    def test_roundtrip(self):
        j = JobPosting(source="pnet", title="Junior Dev", url="https://x/1", company="Acme")
        msg = j.to_message()
        self.assertEqual(msg["job_id"], j.job_id)
        self.assertEqual(JobPosting.from_message(msg).company, "Acme")


class ProfileTests(unittest.TestCase):
    def test_reads_server_js_without_modifying_it(self):
        from pipeline.config.profile import SERVER_JS, build_profile

        if not SERVER_JS.exists():
            self.skipTest("server.js not present")
        before = SERVER_JS.stat().st_mtime
        p = build_profile()
        self.assertIn("SERERO IMMANUEL MOKWENA", p["masterCv"])
        self.assertEqual(len(p["tracks"]), 4)
        self.assertTrue(all(t["filename"].endswith(".docx") for t in p["tracks"]))
        self.assertEqual(before, SERVER_JS.stat().st_mtime)


if __name__ == "__main__":
    unittest.main()
