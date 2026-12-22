"""Rate-limit and recovery tests. Every response is from a local fixture."""
import json
import sys
import tempfile
import threading
import time
import unittest
from collections import defaultdict, deque
from email.utils import formatdate
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
QA = Path(tempfile.gettempdir())
sys.path.insert(0, str(ROOT))

import crawler as c
from engine import Job


SITE = "https://gallery.example/"
IMAGE = SITE+"photo.jpg"
from io import BytesIO
from PIL import Image
buf=BytesIO()
Image.new("RGB",(96,96),"navy").save(buf,"JPEG")
PHOTO = c._Reply(200,"image/jpeg",buf.getvalue())


class Backoff(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(dir=QA)))
        self.enterContext(patch.object(c, "_HOSTS", {}))
        self.enterContext(patch.object(c._Session, "request", self.request))
        self.enterContext(patch.object(c.socket, "getaddrinfo", side_effect=AssertionError("Offline only")))
        self.jobs = []
        self.routes = defaultdict(deque)
        self.calls = []
        self.addCleanup(self.close)

    def close(self):
        for job in self.jobs:
            job.control.stop()
            if job.thread:
                job.thread.join(timeout=3)
                self.assertFalse(job.active())

    def request(self, url, kind):
        self.calls.append((time.monotonic(),url,kind))
        if self.routes[url]:
            reply = self.routes[url].popleft()
            if isinstance(reply,Exception):
                raise reply
            return reply
        if kind == "robots":
            return c._Reply(404)
        if kind == "page":
            return c._Reply(200,"text/html",b'<img src="/photo.jpg">')
        return PHOTO

    def job(self, url=SITE, key="saved", external=False):
        settings = dict(url=url,max_pages=0,max_images=0,workers=4,delay=.001,
                        use_extra_parser=False,external_images=external,auto_backoff=True)
        job = Job(settings,None,self.directory/key)
        self.jobs.append(job)
        return job

    def wait_cooldown(self, job):
        deadline = time.monotonic()+5
        while time.monotonic()<deadline and job.active():
            status = job.snapshot()
            if status["cooling_down"]:
                return status
            time.sleep(.005)
        self.fail(f"No cooldown: {job.snapshot()}")

    def finish(self, job, expected="complete"):
        job.thread.join(timeout=5)
        self.assertFalse(job.active(),job.snapshot())
        status = job.snapshot()
        self.assertEqual(status["phase"],expected,status)
        return status

    def test_score_threshold_and_extension(self):
        for score in (89.99,90,98):
            with patch("engine.match_values",return_value=(score,"fixture","null")):
                job=self.job(key="score"+str(score))
                job.start()
                snap=self.finish(job,"found" if score>=90 else "complete")
                self.assertEqual(snap["found"],score>=90)
                if snap["found"]:
                    job.data["extended"]=True
                    job.start(resume=True)
                    self.assertTrue(self.finish(job)["extended"])

    def test_date_seconds_invalid_and_capped_fallback(self):
        now = 1760000000
        self.assertEqual(c._retry_delay("17", now, 1),17)
        self.assertEqual(c._retry_delay(formatdate(now+300,usegmt=True),now,1),300)
        self.assertEqual(c._retry_delay("86400",now,12),86400)
        self.assertGreaterEqual(c._retry_delay("1",now,3),60)
        for value in ("0", "yesterday", None, "", "-10", formatdate(now-100,usegmt=True)):
            self.assertTrue(60 <= c._retry_delay(value, now, 1) <= 72)
        self.assertTrue(120 <= c._retry_delay("",now,2) <= 144)
        self.assertEqual(c._retry_delay("",now,100),3600)

    def test_429_wait_then_finish_same_attempt(self):
        self.routes[IMAGE].append(c._Reply(429,retry_after="1"))
        job=self.job()
        job.start()
        status=self.wait_cooldown(job)
        self.assertEqual(status["phase"],"scanning")
        self.assertTrue(status["running"])
        self.assertEqual(status["retry_host"],"gallery.example")
        self.assertEqual(status["retry_status"],429)
        self.assertEqual(status["retry_count"],1)
        self.assertGreater(status["retry_seconds"],0)
        self.assertEqual(status["image_remaining"],1)
        self.assertIsNone(status["eta_seconds"])
        job.control.pause()
        time.sleep(1.09)
        self.assertTrue(job.snapshot()["paused"])
        self.assertEqual(sum(u==IMAGE for _,u,_ in self.calls),1)
        job.control.resume()
        done=self.finish(job)
        stamps = [stamp for stamp,url,kind in self.calls if url==IMAGE]
        self.assertEqual(len(stamps),2)
        self.assertGreaterEqual(stamps[1]-stamps[0],1)
        self.assertEqual(done["requests"],1)
        self.assertEqual(done["photos"],1)
        self.assertEqual(done["image_done"],1)
        self.assertEqual(done["skipped"],0)
        self.assertEqual(done["retry_at"],0)
        self.assertFalse(done["cooling_down"])

    def test_timeout_retry_and_denied_file(self):
        other=SITE+'forbidden.jpg'
        self.routes[SITE].append(c._Reply(200,"text/html",b'<img src="/photo.jpg"><img src="/forbidden.jpg">'))
        self.routes[IMAGE].append(TimeoutError("read timed out"))
        self.routes[other].append(c._Reply(403))
        job=self.job()
        job.start()
        done=self.finish(job)
        self.assertEqual(done["photos"],1)
        self.assertEqual(done["image_done"],2)
        self.assertEqual(sum(u==IMAGE for _,u,_ in self.calls),2)
        self.assertEqual(sum(u==other for _,u,_ in self.calls),1)

    def test_account_for_mapped_redirect_and_missing_pages(self):
        self.routes[SITE].append(c._Reply(200,"text/html",b'<a href="alias"></a><a href="gone"></a>'))
        self.routes[SITE+"alias"].append(c._Reply(301,location=SITE))
        self.routes[SITE+"gone"].append(c._Reply(404))
        job=self.job()
        job.start()
        saved=self.finish(job)
        self.assertEqual((saved["pages"],saved["discovered"],saved["attempts"]),(1,3,3))
        self.assertEqual(sum(u==SITE for _,u,k in self.calls),1)
        self.assertEqual((saved["page_redirects"],saved["page_failed"]),(1,1))
        again=self.job()
        again.restore(saved,[])
        self.assertEqual(again.page_details(0,30,"redirects")["items"][0]["destination"],SITE)
        self.assertEqual(again.page_details(0,30,"failed")["items"][0]["detail"],"HTTP 404")
        self.assertEqual(again.page_details(0,30,"pending")["total"],0)

    def test_resume_www_homepage_does_not_inflate_discovered_count(self):
        canonical="https://www.gallery.example/"
        self.routes[SITE].append(c._Reply(301,location=canonical))
        self.routes[canonical].append(c._Reply(200,"text/html",b'<img src="/photo.jpg">'))
        job=self.job()
        job.start()
        saved=self.finish(job)
        again=self.job()
        again.restore(saved,[])
        recorded=[]
        report=again.report
        def watch(kind,msg):
            if kind=="discovered":
                recorded.append(int(msg))
            report(kind,msg)
        again.report=watch
        again.start(resume=True)
        self.assertEqual(self.finish(again)["discovered"],1)
        self.assertEqual(recorded,[1])

    def test_advertised_media_collection_and_scope(self):
        root=SITE+"wp-json/"
        endpoint=root+"wp/v2/media?media_type=image&per_page=100&page="
        self.routes[SITE].append(c._Reply(200,"text/html",
            b'<link rel="https://api.w.org/" href="/wp-json/"><img src="/photo.jpg">'))
        self.routes[root].append(c._Reply(200,"application/json",
            b'{"routes":{"/wp/v2/media":{"methods":["GET"]}}}'))
        for n in (1,2):
            entry={"source_url":SITE+"photo.jpg","link":SITE+"document/",
                "media_details":{"sizes":{"thumb":{"source_url":SITE+str(n)+".webp"},
                "other":{"source_url":"https://other.example/no.jpg"}}}}
            self.routes[endpoint+str(n)+"&_fields=source_url,link,media_details"].append(
                c._Reply(200,"application/json",json.dumps([entry]).encode(),collection_pages="2"))
        job=self.job()
        job.settings["use_sitemap"]=True
        job.start()
        done=self.finish(job)
        self.assertEqual(done["requests"],3)
        self.assertCountEqual([u for _,u,k in self.calls if k=="image"],[IMAGE,SITE+"1.webp",SITE+"2.webp"])
        self.assertFalse(any("other.example" in u for _,u,k in self.calls))

    def test_no_follow_for_media_api_if_disallowed(self):
        for text in (b'<meta name="robots" content="noimageindex">',b'<meta name="robots" content="nofollow">'):
            doc=c._Discovery(SITE,c._Reply(200,"text/html",text+b'<link rel="https://api.w.org/" href="/wp-json/">'))
            self.assertEqual(list(c.public_media(None,SITE,doc,None)),[])

    def test_persistent_disconnect_is_only_retried_once(self):
        self.routes[IMAGE].extend([ConnectionResetError(),c._TransientDownload("Download timed out.")])
        job=self.job()
        job.start()
        done=self.finish(job)
        self.assertEqual(done["photos"],0)
        self.assertEqual(done["image_done"],1)
        self.assertEqual(sum(u==IMAGE for _,u,_ in self.calls),2)

    def test_cancel_during_503_and_restart_respects_deadline(self):
        self.routes[IMAGE].append(c._Reply(503))
        job=self.job()
        job.start()
        wait=self.wait_cooldown(job)
        self.assertGreaterEqual(wait["retry_seconds"],59)
        job.control.pause()
        job.control.stop()
        saved=self.finish(job,"stopped")
        self.assertEqual(saved["image_done"],0)
        self.assertEqual(saved["image_remaining"],1)
        self.assertEqual(saved["retry_status"],503)
        self.assertEqual(saved["retry_at"],wait["retry_at"])

        c._HOSTS.clear()
        self.calls.clear()
        other=self.job()
        other.restore(json.loads(json.dumps(saved)),saved["log"])
        other.start(resume=True)
        resumed=self.wait_cooldown(other)
        time.sleep(.18)
        self.assertEqual(self.calls,[])
        self.assertEqual(resumed["retry_at"],saved["retry_at"])
        other.control.stop()
        self.finish(other,"stopped")

    def test_two_jobs_share_a_server_wait_but_different_hosts_work(self):
        self.routes[SITE+"robots.txt"].append(c._Reply(429,retry_after="60"))
        first=self.job()
        first.start()
        until=self.wait_cooldown(first)["retry_at"]
        second=self.job("https://www.gallery.example/","second")
        second.start()
        self.assertEqual(self.wait_cooldown(second)["retry_at"],until)
        independent=self.job("https://other.example/","third")
        independent.start()
        self.assertEqual(self.finish(independent)["photos"],1)
        self.assertEqual([u for _,u,_ in self.calls if "gallery.example" in u],[SITE+"robots.txt"])
        for job in (first,second):
            job.control.stop()
            self.finish(job,"stopped")

    def test_one_recovery_request_and_escalation_per_round(self):
        with patch.object(c,"time") as clock:
            clock.time.return_value=1000
            clock.monotonic.return_value=50
            pace=c._HostPace()
            _,first=pace.reserve(0)
            _,other=pace.reserve(0)
            pace.received(first,c._Reply(503))
            pace.received(other,c._Reply(503))
            self.assertEqual(pace.count,1)
            self.assertGreaterEqual(pace.reserve(0)[0],60)
            clock.time.return_value=1080
            clock.monotonic.return_value=130
            delay,probe=pace.reserve(0)
            self.assertEqual(delay,0)
            self.assertGreater(pace.reserve(0)[0],0)
            pace.received(probe,c._Reply(503))
            self.assertEqual(pace.count,2)
            self.assertGreaterEqual(pace.reserve(0)[0],120)
            clock.time.return_value=1300
            clock.monotonic.return_value=350
            _,retry=pace.reserve(0)
            pace.received(retry,c._Reply(200))
            self.assertEqual(pace.retry_at,0)
            self.assertGreaterEqual(pace.reserve(0)[0],2)

    def test_asset_host_robots_unavailable_content_denials_still_apply(self):
        cdn = "https://assets.example/"
        for code in (400,403):
            with self.subTest(status=code):
                self.calls.clear()
                self.routes[SITE].append(c._Reply(200,"text/html",(
                   f'<img src="{cdn}public.jpg"><img src="{cdn}private.jpg">').encode()))
                self.routes[cdn+"robots.txt"].append(c._Reply(code))
                self.routes[cdn+"private.jpg"].append(c._Reply(403))
                job = self.job(key=str(code), external=True)
                job.start()
                done=self.finish(job)
                self.assertEqual(done["photos"],1)
                self.assertEqual(done["skipped"],1)
                self.assertEqual(sum(u==cdn+"robots.txt" for _,u,_ in self.calls),1)
                self.assertEqual(sum(u==cdn+"private.jpg" for _,u,_ in self.calls),1)
                self.assertEqual(sum("assets.example" in m and "robots.txt" in m for m in done["log"]),1)
                self.assertTrue(any("HTTP 403" in m and "private.jpg" in m for m in done["log"]))

    def test_origin_robots_403_still_denies_site(self):
        self.routes[SITE+"robots.txt"].append(c._Reply(403))
        job=self.job(external=True)
        job.start()
        failed=self.finish(job,"failed")
        self.assertIn("gallery.example",failed["error"])
        self.assertIn("HTTP 403",failed["error"])
        self.assertEqual([u for _,u,_ in self.calls],[SITE+"robots.txt"])

    def test_cross_host_policy_enforces_disallow_on_original_origin(self):
        cdn="https://assets.example/"
        redirect="https://policy.example/static/asset-rules.txt"
        self.routes[SITE].append(c._Reply(200,"text/html",(
                f'<img src="{cdn}deny.jpg"><img src="{cdn}allow.jpg">').encode()))
        self.routes[cdn+"robots.txt"].append(c._Reply(302,location=redirect))
        self.routes[redirect].append(c._Reply(200,"text/plain",b"User-agent: *\nDisallow: /deny.jpg"))
        job=self.job(external=True)
        job.start()
        status=self.finish(job)
        self.assertEqual(status["photos"],1)
        self.assertEqual(status["skipped"],1)
        self.assertFalse(any(u==cdn+"deny.jpg" for _,u,_ in self.calls))
        self.assertEqual(sum(k=="robots" and u==redirect for _,u,k in self.calls),1)
        self.assertFalse(any(k=="page" and u!=SITE for _,u,k in self.calls))

    def test_www_policy_uses_https_only_and_rejects_loops(self):
        secure="https://www.gallery.example/robots.txt"
        insecure="http://www.gallery.example/robots.txt"
        self.routes[SITE+"robots.txt"].append(c._Reply(301,location=insecure))
        self.routes[secure].append(c._Reply(200,"text/plain",b"User-agent: *\nAllow: /"))
        job=self.job()
        job.start()
        self.assertEqual(self.finish(job)["photos"],1)
        self.assertIn(secure,[u for _,u,_ in self.calls])
        self.assertNotIn(insecure,[u for _,u,_ in self.calls])
        self.calls.clear()
        self.routes[SITE+"robots.txt"].append(c._Reply(301,location=insecure))
        self.routes[secure].append(c._Reply(302,location=SITE+"robots.txt"))
        looping=self.job(key="loop")
        looping.start()
        self.assertIn("loop",self.finish(looping,"failed")["error"])
        self.assertEqual(len(self.calls),2)

    def test_redirect_hop_limit_and_page_destination(self):
        for count in (5,6):
            with self.subTest(hops=count):
                self.calls.clear()
                urls = [SITE+"robots.txt"]+[f"https://rules{i}.example/robots.txt" for i in range(count)]
                for src,dest in zip(urls,urls[1:]):
                    self.routes[src].append(c._Reply(302,location=dest))
                if count==5:
                    self.routes[urls[-1]].append(c._Reply(200,"text/plain",b"User-agent: *\nAllow: /"))
                job=self.job(key=str(count))
                job.start()
                self.finish(job,"complete" if count==5 else "failed")
                self.assertEqual(sum(k=="robots" for _,u,k in self.calls),6)
        self.calls.clear()
        dest="https://else.example/gallery/"
        self.routes[SITE].append(c._Reply(302,location=dest))
        job=self.job(key="other-page")
        job.start()
        self.assertEqual(dest,self.finish(job,"complete")["url"])
        self.assertTrue(any(u==dest for _,u,_ in self.calls))

    def test_parallel_unreachable_policy_has_one_message(self):
        cdn="https://assets.example/"
        self.routes[SITE].append(c._Reply(200,"text/html","".join(
            f'<img src="{cdn}photo{i}.jpg">' for i in range(10)).encode()))
        self.routes[cdn+"robots.txt"].append(c._Reply(500))
        job=self.job(external=True)
        job.start()
        done=self.finish(job)
        self.assertEqual(done["skipped"],10)
        self.assertEqual(done["image_done"],10)
        self.assertEqual(sum(u.startswith(cdn) for _,u,_ in self.calls),1)
        logs=[m for m in done["log"] if "Cannot check robots.txt" in m]
        self.assertEqual(len(logs),1)
        self.assertEqual(logs[0].count("Cannot check robots.txt"),1)
        self.assertIn("assets.example",logs[0])

    def test_asset_policy_denies_private_or_plain_http_redirects(self):
        for i,link in enumerate(("http://rules.example/policy", "https://127.0.0.1/robots.txt")):
            self.routes[SITE+"robots.txt"].append(c._Reply(302,location=link))
            job=self.job(key=f"denied{i}")
            job.start()
            self.finish(job,"failed")
            self.assertFalse(any(u==link for _,u,_ in self.calls))


if __name__=="__main__":
    unittest.main()
