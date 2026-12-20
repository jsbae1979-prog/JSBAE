import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from filelock import FileLock


class ImageSlotTest(unittest.TestCase):
    def test_busy_slot_never_claims_or_generates(self):
        from bat_distribution.scheduled_trend_video_authority import advance_trend_sequence
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            lockfile=root/'images.lock'
            lock=FileLock(str(lockfile))
            studio=SimpleNamespace(generation=SimpleNamespace(owner=SimpleNamespace(lock=lock)))
            state=SimpleNamespace(image_studio=studio,sessions=None,character=SimpleNamespace())
            ctx={'position':0,'images':{'scenes':[{'state':'pending'}]},'plan':{'scenes':[{'image_role':'start'}]},
                 'policy':{'image_selection':{}},'model':{}}
            access=SimpleNamespace(profile=root,app=SimpleNamespace(state=state),active=lambda:ctx,scope=lambda _:nullcontext(Mock()))
            def advance(*args, **kwargs):
                self.assertTrue(lock.is_locked)
                with lock.acquire(timeout=0):
                    return {'state':'image_ready'}
            with patch('newsflow.trend.scene_sequence.SceneSequence.advance',side_effect=advance) as invocation:
                with FileLock(str(lockfile)).acquire(timeout=0):
                    self.assertEqual(advance_trend_sequence(access,'test')['state'],'waiting_image_slot')
                    invocation.assert_not_called()
                self.assertEqual(advance_trend_sequence(access,'test')['state'],'image_ready')
                self.assertFalse(lock.is_locked)
