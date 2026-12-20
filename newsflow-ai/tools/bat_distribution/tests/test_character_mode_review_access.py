"""The Windows controller must bind each revised review to the saved mode."""
from types import SimpleNamespace

from PIL import Image
import pytest

from bat_distribution.character_studio_access import Access
from newsflow.character import studio_script_audit as audit
from newsflow.character import studio_image_review as still
from newsflow.character.studio_director import review_instruction, SceneReview
from newsflow.intelligence.provider import Options
from test_character_mode_review import story


@pytest.mark.parametrize('mode',['auto','storyboard'])
def test_saved_mode_controls_all_three_reviews(mode,tmp_path):
    p = story(mode)
    wrong = 'storyboard' if mode=='auto' else 'auto'
    path = tmp_path/'frame.png'
    Image.new('RGB',(270,480),'tan').save(path)
    images = SimpleNamespace(_board=lambda *a:('푸른 나무',[]),images=SimpleNamespace(asset=lambda _:path))
    used = []
    def sending(project,key,*,consume):
        assert project is p and consume and key not in used
        used.append(key)
        return {'bound_usd':'.86'}
    access = SimpleNamespace(project=lambda:p, sending=sending,
        projects=SimpleNamespace(runtime=SimpleNamespace(images=lambda project:images)),
        app=SimpleNamespace(state=SimpleNamespace(sessions=None)))

    def check(key, instruction, schema, tokens, payload, image=None, timeout=180):
        opts = Options(model=p['config']['director'],max_tokens=tokens,timeout=timeout)
        return Access.authorizes(access,instruction,schema,opts,'claude_api',p['id']+':'+key,
                                 'analysis',payload,image,'.86')

    data = audit.document(p)
    assert not check(audit.KEY,audit._instruction(wrong),audit.Audit,audit.TOKENS,data)
    assert not check(audit.KEY,audit._instruction(mode),audit.Audit,audit.TOKENS,dict(data,key_events=[]))
    assert check(audit.KEY,audit._instruction(mode),audit.Audit,audit.TOKENS,data)
    source = 's1-t1:start'
    p.update(cast_assets={},ledger={source:dict(status='received',result='a',draft_id=1)})
    data,sheet,_,_ = still.review_input(p,images,source)
    key = still.inspection_key(p,source)
    assert not check(key,still.DIRECTION,still.StillVerdict,still.TOKENS,data,sheet,120)
    assert check(key,still._inspection_direction(data),still.StillVerdict,still.TOKENS,data,sheet,120)
    p['scenes'][0]['status']='downloaded'
    key = 's1-t1:qc'
    data = {'production_mode':mode}
    assert not check(key,review_instruction(wrong),SceneReview,2000,data,sheet)
    assert not check(key,review_instruction(mode),SceneReview,2000,{'production_mode':wrong},sheet)
    assert check(key,review_instruction(mode),SceneReview,2000,data,sheet)
    assert used == [audit.KEY,'still:'+source,key]
