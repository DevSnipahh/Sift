"""Workspace deletion regression tests. All data is created under work/."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import app
from engine import Job

HOST='http://127.0.0.1'
HEADERS={'Origin':HOST,'X-FrameScout':'1'}


class DeleteWorkspace(unittest.TestCase):
    def setUp(self):
        self.dir=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lib=app.Library(self.dir/'store',app.State)
        self.current=self.lib.new('https://one.invalid/')
        self.client=app.create_app(library=self.lib).test_client()

    def scan(self,state):
        state.job=Job(dict(url=state.url,external_images=False,max_images=0,max_pages=0),
                      None,root=state.root)
        state.job.data.update(phase='suspended')
        (state.root/'fixture.thumb').write_bytes(b'local stub')
        self.lib.save(state)
        return state

    def path(self,state):
        return f'/w/{state.workspace}/api/delete'

    def delete(self,state,status=200,**fields):
        r=self.client.post(self.path(state),base_url=HOST,headers=HEADERS,
                           json=dict(confirm=state.workspace,**fields))
        self.assertEqual(status,r.status_code,r.get_json())
        return r.get_json()

    def test_inactive_search_while_another_runs(self):
        old=self.scan(self.current)
        newer=self.scan(self.lib.new('https://two.invalid/'))
        with patch.object(newer.job,'active',return_value=True):
            result=self.delete(old,url=old.url,has_job=True,photos=0)
        self.assertEqual(result['deleted'],old.workspace)
        self.assertEqual(result['fallback'],newer.workspace)
        self.assertEqual(result['warning'],'')
        self.assertFalse(old.root.exists())
        self.assertTrue((newer.root/'fixture.thumb').is_file())
        self.assertIs(self.lib.default,newer)
        self.assertNotIn(old.workspace,self.lib.items)
        self.delete(old,404)
        self.assertEqual(list(app.Library(self.lib.root,app.State).items),[newer.workspace])

    def test_selected_draft_uses_most_recent_other_search(self):
        middle=self.lib.new('https://two.invalid/')
        last=self.lib.new()
        self.assertEqual(self.delete(last)['fallback'],middle.workspace)
        self.assertIs(self.lib.default,middle)
        self.assertTrue(self.current.root.is_dir())
        self.assertEqual(self.client.get('/',base_url=HOST).location,'/w/'+middle.workspace+'/')

    def test_last_workspace_replaced_only_with_fresh_draft(self):
        state=self.scan(self.current)
        result=self.delete(state)
        self.assertFalse(state.root.exists())
        new=self.lib.default
        self.assertEqual(result['fallback'],new.workspace)
        self.assertNotEqual(new.workspace,state.workspace)
        self.assertEqual(new.url,'')
        self.assertIsNone(new.image)
        self.assertIsNone(new.job)
        self.assertEqual(len(self.lib.items),1)
        restored=app.Library(self.lib.root,app.State)
        self.assertEqual(restored.default.workspace,new.workspace)

    def test_running_including_in_memory_pause_is_locked(self):
        state=self.scan(self.current)
        with patch.object(state.job,'active',return_value=True):
            self.delete(state,409)
            state.job.control.pause()
            self.delete(state,409)
        self.assertTrue(state.root.is_dir())
        self.assertIs(self.lib.default,state)

    def test_explicit_target_local_origin_and_confirmation(self):
        a=self.current
        b=self.lib.new()
        for body in [{}, {'confirm':b.workspace}, {'confirm':'../'+a.workspace}, True]:
            r=self.client.post(self.path(a),json=body,headers=HEADERS,base_url=HOST)
            self.assertEqual(r.status_code,400)
        for headers in [{},dict(HEADERS,Origin='https://unrelated.invalid')]:
            r=self.client.post(self.path(a),json={'confirm':a.workspace},headers=headers,base_url=HOST)
            self.assertEqual(r.status_code,403)
        self.assertEqual(self.client.get(self.path(a),base_url=HOST).status_code,405)
        self.assertEqual(self.client.post('/api/delete',json={'confirm':b.workspace},
                                          headers=HEADERS,base_url=HOST).status_code,404)
        self.assertTrue(a.root.is_dir() and b.root.is_dir())

    def test_changed_search_requires_new_confirmation(self):
        state=self.scan(self.current)
        self.delete(state,409,url='https://old.invalid/')
        self.delete(state,409,photos=9)
        self.delete(state,409,has_job=False)
        self.assertTrue((state.root/'fixture.thumb').is_file())

    def test_directory_mismatch_cannot_remove_other_files(self):
        other=self.lib.new()
        target=self.current
        original=target.root
        with patch.object(target,'root',other.root):
            self.delete(target,400)
        outside=self.dir/target.workspace
        outside.mkdir()
        (outside/'workspace.json').write_text('{}')
        with patch.object(target,'root',outside):
            self.delete(target,400)
        self.assertTrue(other.root.is_dir() and original.is_dir() and outside.is_dir())

    def test_rename_or_replacement_failure_retains_original(self):
        state=self.scan(self.current)
        with patch.object(Path,'rename',side_effect=PermissionError('locked file')):
            self.delete(state,400)
        with patch.object(self.lib,'new',side_effect=OSError('not enough space')):
            self.delete(state,400)
        self.assertIs(self.lib.default,state)
        self.assertTrue((state.root/'fixture.thumb').is_file())
        self.assertEqual(len(self.lib.items),1)

    def test_cleanup_warning_on_locked_files(self):
        state=self.scan(self.current)
        with patch('workspaces.shutil.rmtree',side_effect=PermissionError('locked')):
            with self.assertLogs(level='ERROR'):
                result=self.delete(state)
        self.assertIn('could not be deleted',result['warning'])
        self.assertFalse(state.root.exists())
        self.assertEqual(len(list(self.lib.root.glob('.deleting-*'))),1)
        self.assertNotIn(state.workspace,app.Library(self.lib.root,app.State).items)


if __name__=='__main__':
    unittest.main()
