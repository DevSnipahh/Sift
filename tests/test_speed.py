import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from app import State, create_app
from engine import Job, largest_variants

class Speed(unittest.TestCase):
    def test_sizes(self):
        names = ['photo-400x300.jpg', 'photo-1000x800.webp', 'photo-500x500.png',
                 'photo-640x480.png', 'photo-800x600.jpg','photo.jpg', 'other.jpg']
        self.assertEqual(largest_variants(names),['photo.jpg','photo-1000x800.webp','photo-640x480.png','other.jpg'])

    def test_live_settings(self):
        state=State('https://example.org/')
        job=state.job=Job(dict(max_pages=0,max_images=0,url=state.url,external_images=False),None)
        self.addCleanup(job.temp.cleanup)
        client=create_app(state).test_client()
        self.assertEqual(job.speed(),(5,0.12))
        def speed(workers,delay):
            return client.post('/api/action/speed',json={'workers':workers,'delay':delay},
                               base_url='http://127.0.0.1',headers={'X-FrameScout':'1'})
        self.assertEqual(speed(8,.1).status_code,200)
        self.assertEqual(job.speed(),(8,.1))
        self.assertEqual(speed(9,.1).status_code,400)
        self.assertEqual(speed(5,0).status_code,400)
        self.assertEqual(job.speed(),(8,.1))

    def test_grouped_query(self):
        job=Job(dict(max_pages=0,max_images=0,url='https://example.org/',external_images=False),None)
        self.addCleanup(job.temp.cleanup)
        db=job.connection()
        self.addCleanup(db.close)
        db.execute("CREATE INDEX IF NOT EXISTS family_idx ON photos(family,score DESC, width*height DESC,id)")
        db.executemany("INSERT INTO photos(url,family,score,ext,width,height,box) VALUES(?,?,?,?,?,100,'null')",
            [('a','first',30,'png',500),('b','first',80,'png',300),('c','second',10,'jpg',200),
             ('d','first',80,'png',800),('e','third',None,'jpg',500)])
        db.commit()
        data=job.photos(0,20,True,'','','')
        self.assertEqual(data['total'],3)
        self.assertEqual([x['url'] for x in data['items']],['d','c','e'])
        self.assertEqual(job.photos(0,20,True,'','','png')['total'],1)
        self.assertEqual(job.photos(0,20,False,'','','')['total'],5)
