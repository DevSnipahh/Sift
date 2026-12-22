"""Isolated API tests for multiple searches, restart and late host discovery."""
import sys
import time
import tempfile
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from PIL import Image

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import app
import crawler
import offsite

LOCAL="http://127.0.0.1"
A="https://a.example/"
B="https://b.example/"
CDN="https://pictures.example/"
def photo(color):
    data=BytesIO()
    Image.new("RGB",(120,90),color).save(data,"JPEG")
    return data.getvalue()

class Workspaces(unittest.TestCase):
    def setUp(self):
        self.dir=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.visits=[]
        def fetch(session,url,kind):
            self.visits.append((kind,url))
            if kind=="robots":
                return crawler._Reply(404)
            if kind=="page":
                html=('<p>hidden page content</p><img src="local.jpg"><img src="'+CDN+'extra.jpg">'
                      '<a href="/unused/">not followed by supplement</a>')
                return crawler._Reply(200,"text/html",html.encode())
            return crawler._Reply(200,"image/jpeg",photo("red" if url.startswith(A) else "blue"))
        self.enterContext(patch.object(crawler._Session,"request",fetch))
        self.enterContext(patch.object(crawler.socket,"getaddrinfo",side_effect=AssertionError("Offline only")))
        self.reload()
        self.addCleanup(lambda:self.lib.close())

    def reload(self):
        self.lib=app.Library(self.dir,app.State)
        if not self.lib.default:
            self.lib.new(A)
        self.client=app.create_app(library=self.lib).test_client()

    def call(self,path,body=None,expect=200):
        kw={"base_url":LOCAL,"headers":{"X-FrameScout":"1","Origin":LOCAL}}
        if body is None:
            res=self.client.get(path,**kw)
        elif isinstance(body,bytes):
            res=self.client.post(path,data=body,**kw)
        else:
            res=self.client.post(path,json=body,**kw)
        with res:
            self.assertEqual(res.status_code,expect,res.data[:300])
            return res.get_json() if res.is_json else res.data

    def test_storage_measures_each_workspace_without_reading_photos(self):
        first = self.lib.default
        second = self.lib.new(B)
        api = "/w/"+first.workspace+"/api/"
        prefs = self.call(api+"preferences")
        self.assertEqual(prefs["path"],str(self.lib.root))
        self.assertGreaterEqual(prefs["total"],prefs["free"])
        before = self.call(api+"storage",{})["sizes"]
        (first.root/"1.thumb").write_bytes(b"thumbnail")
        (second.root/"2.png").write_bytes(b"image")
        after = self.call(api+"storage",{})
        self.assertFalse(after["partial"])
        self.assertEqual(after["sizes"][first.workspace],before[first.workspace]+9)
        self.assertEqual(after["sizes"][second.workspace],before[second.workspace]+5)

    def test_concurrent_restart(self):
        one=self.lib.default
        api="/w/"+one.workspace+"/api/"
        self.assertIn(b'Sift',self.call(api[:-4]))
        self.call(api+"reference",photo("red"))
        self.call(api+"action/start",dict(url=A,max_pages=1,delay=.3))
        self.call(api+"action/pause",{})
        self.assertTrue(self.call(api+"status")["paused"])
        two=self.call("/api/workspaces",{})["id"]
        apib="/w/"+two+"/api/"
        self.call(apib+"reference",photo("blue"))
        self.call(apib+"action/start",dict(url=B,max_pages=1,delay=.1))
        self.lib.items[two].job.thread.join(6)
        self.assertEqual(self.call(apib+"status")["phase"],"found")
        self.assertTrue(self.call(api+"status")["paused"])
        self.assertEqual(len(self.call("/api/workspaces")["items"]),2)
        self.assertNotEqual(self.call(api+"preview"),self.call(apib+"preview"))
        self.lib.close()
        self.reload()
        self.assertTrue(self.call(api+"status")["resumable"])
        self.assertEqual(self.call(apib+"status")["photos"],1)
        self.call(api+"action/resume",{})
        self.lib.items[one.workspace].job.thread.join(6)
        self.assertEqual(self.call(api+"status")["phase"],"found")
        self.assertEqual(self.call(api+"status")["photos"],1)
        self.call(apib+"action/start",dict(url=A),409)
        self.call(apib+"action/clear",{})
        self.assertEqual(self.call(apib+"status")["phase"],"idle")
        self.assertEqual(self.call(api+"status")["photos"],1)
        self.call("/w/FrameScout-missing/api/status",expect=404)
        self.call(apib+"list/photos?key="+one.workspace,expect=404)

    def test_external_only(self):
        one=self.lib.default
        api="/w/"+one.workspace+"/api/"
        self.call(api+"action/start",dict(url=A,max_pages=1,delay=.1))
        job=one.job
        job.thread.join(6)
        self.assertEqual(job.data["photos"],1)
        self.visits.clear()
        with closing(job.connection()) as db:
            offsite.schedule(db)
        job.settings.update(max_pages=0,external_images=True)
        job.data.update(mapping_done=True,phase="suspended",limit_pages=0,external_images=True)
        self.lib.close()
        self.reload()
        self.call(api+"action/resume",{})
        self.lib.default.job.thread.join(6)
        self.assertEqual(self.call(api+"status")["phase"],"complete")
        self.assertEqual(self.call(api+"status")["photos"],2)
        self.assertEqual([x for k,x in self.visits if k=="image"],[CDN+"extra.jpg"])
        self.assertEqual([x for k,x in self.visits if k=="page"],[A])
        sitemap=self.call(api+"export/map")
        self.assertNotIn("hidden page content",str(sitemap))
        self.assertIn(CDN+"extra.jpg",sitemap["pages"][0]["images"])
        self.assertEqual(self.call(api+"list/photos?page="+A)["total"],2)

    def test_extension_pairing_and_safe_scope(self):
        state=self.lib.default
        route='/w/'+state.workspace+'/api/'
        self.call(route+'action/start',dict(url=A,max_pages=1,delay=.1))
        state.job.thread.join(6)
        code=self.call('/api/pair',{})['code']
        good={"Origin":"chrome-extension://"+"a"*32,"X-FrameScout-Pair":code}
        data=dict(id=state.workspace,page=A,images=[A+"selected.jpg",A+"local.jpg",
                 A+"selected.jpg",CDN+"third.jpg","https://127.0.0.1/a.jpg",A+"secret.jpg?token=private"])
        def send(body,headers):
            return self.client.post('/api/extension/import',base_url=LOCAL,json=body,headers=headers)
        self.assertEqual(send(data,{}).status_code,403)
        self.assertEqual(send(data,dict(good,Origin=A)).status_code,403)
        self.assertEqual(send(dict(data,page=B),good).status_code,400)
        self.visits.clear()
        self.assertEqual(send(data,good).get_json()['added'],1)
        self.assertEqual(send(data,good).get_json()['added'],0)
        self.assertFalse(self.visits)
        self.assertTrue(self.call(route+'status')['resumable'])
        self.assertEqual(self.call(route+'status')['image_remaining'],1)
        self.assertNotEqual(self.call('/api/pair',dict(reset=True))['code'],code)
        self.assertEqual(send(data,good).status_code,403)
        self.lib.close()
        self.reload()
        self.assertEqual(self.call(route+'status')['image_remaining'],1)
        self.assertEqual(send(data,good).status_code,403)

    def test_recover_only_unresolved_urls_from_selected_host(self):
        from workspaces import atomic
        state=self.lib.default
        route='/w/'+state.workspace+'/api/'
        self.call(route+'action/start',dict(url=A,max_pages=1,delay=.1,external=True))
        state.job.thread.join(6)
        with closing(state.job.connection()) as db,db:
            db.execute("INSERT INTO image_queue VALUES(?,?,2)",(CDN+'missing.jpg',A))
            db.execute("INSERT INTO image_queue VALUES(?,?,2)",(B+'excluded.jpg',A))
            db.execute("INSERT INTO image_queue VALUES(?,?,2)",(CDN+'copy.jpg',A))
            db.execute("INSERT INTO aliases VALUES(?,?)",(CDN+'copy.jpg',A+'local.jpg'))
        self.lib.close()
        atomic(state.root/'asset-recovery.json',dict(id=state.workspace,url=A,hosts=['pictures.example']))
        self.reload()
        snap=self.call(route+'status')
        self.assertEqual(snap['image_remaining'],1)
        self.assertTrue(snap['resumable'])
        with closing(self.lib.default.job.connection()) as db:
            self.assertEqual([u for u, in db.execute('select url from image_queue where state=0')],[CDN+'missing.jpg'])
        self.assertFalse((state.root/'asset-recovery.json').exists())

    def import_photo(self,state,page,link):
        auth={'Origin':'chrome-extension://'+'c'*32,'X-FrameScout-Pair':self.call('/api/pair',{})['code']}
        response=self.client.post('/api/extension/import',base_url=LOCAL,headers=auth,
            json={'id':state.workspace,'page':page,'images':[link]})
        self.assertEqual(response.status_code,200,response.data)
        return response.get_json()['added']

    def test_browser_preserves_unvisited_pages_after_reopen(self):
        state=self.lib.default
        route='/w/'+state.workspace+'/api/'
        self.call(route+'action/start',dict(url=A,max_pages=1,delay=.1))
        state.job.thread.join(6)
        state.job.settings.update(max_pages=0)
        page=A+'pending/'
        selected=A+'new.jpg'
        with closing(state.job.connection()) as db,db:
            db.execute("INSERT INTO page_queue(url,parent) VALUES(?,?)",(page,A))
        self.visits.clear()
        self.assertEqual(self.import_photo(state,page,selected),1)
        self.assertEqual(self.import_photo(state,page,selected),0)
        self.lib.close()
        self.reload()
        self.assertFalse(self.visits)
        state=self.lib.default
        with closing(state.job.connection()) as db:
            self.assertEqual(db.execute("SELECT state FROM page_queue WHERE url=?",(page,)).fetchone()[0],0)
        self.call(route+'action/resume',{})
        state.job.thread.join(6)
        self.assertEqual(self.call(route+'status')['phase'],'complete')
        self.assertIn(('page',page),self.visits)
        self.assertIn(('page',A+'unused/'),self.visits)
        self.assertEqual(self.visits.count(('image',selected)),1)
        source=next(x for x in self.call(route+'export/map')['pages'] if x['url']==page)
        self.assertIn(selected,source['images'])
        self.assertIn(page+'local.jpg',source['images'])

    def test_import_after_completed_review_downloads_new_images(self):
        state=self.lib.default
        route='/w/'+state.workspace+'/api/'
        self.call(route+'reference',photo('blue'))
        self.call(route+'action/start',dict(url=A,max_pages=1,delay=.1))
        state.job.thread.join(6)
        self.call(route+'action/review',{})
        state.job.thread.join(6)
        self.assertTrue(state.reviewing)
        self.visits.clear()
        self.assertEqual(self.import_photo(state,A,A+'after.jpg'),1)
        self.lib.close()
        self.reload()
        self.assertFalse(self.lib.default.reviewing)
        self.call(route+'action/resume',{})
        self.lib.default.job.thread.join(6)
        self.assertEqual(self.call(route+'status')['phase'],'complete')
        self.assertEqual([u for k,u in self.visits if k=='image'],[A+'after.jpg'])

    def test_imported_archive_prioritizes_unseen_images_without_discarding_sizes(self):
        from engine import _Checkpoint
        state=self.lib.default
        route='/w/'+state.workspace+'/api/'
        self.call(route+'action/start',dict(url=A,max_pages=1,delay=.1))
        state.job.thread.join(6)
        links=['local-420x350.jpg','new-50x50.jpg','new.jpg','next-30x30.jpg','next-400x400.jpg']
        with closing(state.job.connection()) as db,db:
            db.execute("INSERT INTO progress VALUES('imported',1)")
            db.executemany("INSERT INTO image_queue VALUES(?,?,0)",[(A+name,A) for name in links])
            queue=[u for u,p in _Checkpoint(db).pending_images()]
            self.assertEqual(queue[:2],[A+'new.jpg',A+'next-400x400.jpg'])
            self.assertCountEqual(queue,[A+name for name in links])

    def test_explicit_retarget_preserves_original(self):
        state=self.lib.default
        route='/w/'+state.workspace+'/api/'
        self.call(route+'reference',photo('blue'))
        self.call(route+'crop',dict(box=[15,15,85,85]))
        target=self.call(route+'action/retarget',dict(url=B))['id']
        copy='/w/'+target+'/api/'
        self.assertEqual(self.call(copy+'info')['url'],B)
        self.assertEqual(self.call(copy+'info')['crop'],[15,15,85,85])
        self.assertEqual(self.call(copy+'preview'),self.call(route+'preview'))
        self.assertEqual(self.call(route+'info')['url'],A)
        self.assertFalse(self.visits)
