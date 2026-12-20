from threading import Event

import pytest

from newsflow.character.higgsfield_client import MODEL as SEEDANCE
from newsflow.character.studio_kling45 import K45
from newsflow.character.studio_projects import (
    Journal, NotDispatched, ResponseRejected, StudioError, StudioProjects, save,
)


def denied():
    pytest.fail("Should not dispatch")


def test_review_stop_automatically_collects_already_submitted_scene(tmp_path):
    from threading import Lock
    from types import SimpleNamespace
    from newsflow.character.studio_runtime import StudioRuntime
    received = {"request_id":"already-submitted"}
    project = {"status":"running", "scenes":[{"id":"s1","status":"review"},{
        "id":"s2","status":"submitted","attempt":1,"target":"s2-t1.mp4","receipt":received}],
        "ledger":{"s2-t1:video":{"status":"received","result":received}}}
    runtime = StudioRuntime.__new__(StudioRuntime)
    def stop(folder,p,journal):
        p.update(status="needs_review",message="핵심 행동 확인 필요")
    def poll(model,receipt,path):
        assert receipt==received
        path.write_bytes(b"fixture footage")
        return "completed"
    runtime.advance = stop
    runtime.film = SimpleNamespace(poll=poll)
    project["config"] = {"model":"fixture"}
    store = StudioProjects(tmp_path,runtime)
    lock=Lock()
    lock.acquire()
    try:
        store._run(tmp_path,project,lock)
        assert project["status"]=="needs_review" and project["message"]=="핵심 행동 확인 필요"
        assert project["scenes"][1]["status"]=="downloaded" and (tmp_path/"s2-t1.mp4").is_file()
        assert project["collection_notice"]=="접수된 영상 1개를 새로 받았습니다."
        assert len(project["ledger"])==1 and not lock.locked()
    finally:
        store.close()


def test_genre_and_dialogue_settings_survive_reopen_and_legacy_projects(tmp_path):
    from types import SimpleNamespace
    from pydantic import ValidationError
    from newsflow.character.studio_projects import Brief
    runtime = SimpleNamespace(settings=lambda brief: {})
    store = StudioProjects(tmp_path, runtime)
    try:
        simple = store.create({"synopsis":"하루 동안 배달 일을 맡은 토끼"})
        assert simple["genre"] == "auto" and simple["dialogue_enabled"] and simple["subtitles_enabled"]
        assert simple["expression_tone"] == "auto"
        assert simple["music_enabled"] and simple["music_source"] == "native"
        assert store.read(simple["id"])["brief"]["model"] == K45
        assert store.read(simple["id"])["brief"]["kling_mode"] == "draft"
        prepared = store.create({"synopsis":"바람에 날린 연을 뒤쫓는 토끼","genre":"adventure",
                                 "secondary_genre":"comedy","dialogue_enabled":False,"expression_tone":"playful",
                                 "subtitles_enabled":True,"audio_preference":"external","music_enabled":False,
                                 "music_source":"native"})
        key = prepared["id"]
        brief = store.read(key)["brief"]
        assert not brief["subtitles_enabled"] and brief["audio_preference"] == "auto" and not brief["music_enabled"]
        assert brief["music_source"] == "post"
        from newsflow.character.kling import K3, O3
        for model in ("auto",K45,SEEDANCE):
            expected = K45 if model=="auto" else model
            auto = Brief.model_validate({"synopsis":"일상","model":model,"dialogue_enabled":False})
            assert auto.music_source == "native" and auto.model == expected
            post = Brief.model_validate({"synopsis":"일상","model":model,"music_source":"post"})
            assert post.music_source == "post" and post.model == expected
        for model in (K3,O3):
            manual = Brief.model_validate({"synopsis":"일상","model":model})
            assert manual.music_source == "post" and manual.model == model
            with pytest.raises(ValidationError,match="Seedance"):
                Brief.model_validate({"synopsis":"일상","music_source":"native","model":model})
        with pytest.raises(ValidationError):
            Brief.model_validate({"synopsis":"일상","music_source":"unknown","model":SEEDANCE})
        with pytest.raises(ValidationError):
            Brief.model_validate({**brief,"secondary_genre":"adventure"})
        old = store.read(simple["id"])
        for name in ("genre","secondary_genre","dialogue_enabled","expression_tone","music_source","music_enabled"):
            old["brief"].pop(name)
        save(store.folder(simple["id"]),old)
        assert store.view(simple["id"])["dialogue_enabled"]
        assert store.view(simple["id"])["expression_tone"] == "auto"
        assert store.view(simple["id"])["music_source"] is None
        assert store.view(simple["id"])["music_enabled"] is None
    finally:
        store.close()
    reopened = StudioProjects(tmp_path,runtime)
    try:
        item = reopened.view(key)
        assert (item["genre"],item["secondary_genre"],item["dialogue_enabled"]) == ("adventure","comedy",False)
        assert not item["music_enabled"]
        assert item["expression_tone"] == "playful"
    finally:
        reopened.close()


def test_cost_bounds_known_failures_and_no_replay_after_timeout(tmp_path):
    project = {"approval":{"max_cost_usd":"1"},"ledger":{}}
    journal = Journal(tmp_path, project)
    def fail_before():
        raise NotDispatched("local")
    with pytest.raises(NotDispatched):
        journal.paid("voice",".8",fail_before)
    assert journal.paid("voice",".8",lambda:("receipt",".1")) == "receipt"
    assert journal.paid("voice",".8",denied) == "receipt"
    with pytest.raises(StudioError,match="승인액"):
        journal.paid("too-much",".21",denied)
    def malformed():
        raise ResponseRejected("bad response")
    with pytest.raises(ResponseRejected):
        journal.paid("qc",".1",malformed)
    with pytest.raises(StudioError,match="승인액"):
        journal.paid("qc",".11",denied)
    def unknown():
        raise TimeoutError
    with pytest.raises(TimeoutError):
        journal.paid("clip",".1",unknown)
    with pytest.raises(StudioError,match="접수"):
        journal.paid("clip",".1",denied)


def test_concurrent_start_reopen_and_isolation(tmp_path):
    begun, release = Event(), Event()
    class Runtime:
        def settings(self, brief):
            return {}
        def recoverable(self, project):
            return False
        def advance(self, folder, project, journal):
            assert project["brief"]["music_source"] == "native"
            begun.set()
            assert release.wait(15)
            project.update(status="complete",stage="complete")
            return False
    store = StudioProjects(tmp_path,Runtime())
    options = dict(consent=True,external_references=True,max_cost_usd="1")
    try:
        p = store.create({"synopsis":"봄 소풍","model":SEEDANCE,"music_source":"native"})
        assert p["music_source"] == "native"
        key = p["id"]
        with pytest.raises(StudioError):
            store.command(key,"start",{})
        store.command(key,"start",options)
        assert begun.wait(10)
        with pytest.raises(StudioError):
            store.command(key,"start",options)
        assert store.view(key)["status"] == "running"
        release.set()
        store._futures[key].result(15)
        assert store.view(key)["status"] == "complete"
        p = store.read(key)
        p.update(status="running",stage="video")
        save(store.folder(key),p)
        corrupt = store.create({"synopsis":"다른 작품"})
        (store.folder(corrupt["id"])/"project.json").write_bytes(b"{")
        assert {row["status"] for row in store.listing()} == {"paused","needs_confirmation"}
    finally:
        release.set()
        store.close()
    reopened = StudioProjects(tmp_path,Runtime())
    try:
        assert reopened.view(key)["music_source"] == "native"
        reopened.command(key,"resume",options)
        reopened._futures[key].result(15)
        assert reopened.view(key)["status"] == "complete"
    finally:
        reopened.close()


def test_revision_preserves_independent_cuts_and_rechecks_existing_descendants():
    from newsflow.character.studio_runtime import StudioRuntime
    scenes = [{"id":"a","transition":"cut"},{"id":"b","transition":"continue"},
              {"id":"c","transition":"cut"}]
    rows = [{"id":s["id"],"status":"approved","attempt":1,"seconds":3,"clip":s["id"]+".mp4"}
            for s in scenes]
    project = {"plan":{"scenes":scenes},"scenes":rows,"history":[],"generation":1,"output":"final-1.mp4"}
    StudioRuntime.invalidate(None,project,"a")
    assert rows[0]["status"] == "planned" and rows[0]["attempt"] == 2
    assert [r["status"] for r in rows[1:]] == ["awaiting_parent","approved"]
    assert rows[1]["clip"] == "b.mp4" and rows[1]["attempt"] == 1
    assert project["prior_outputs"] == ["final-1.mp4"] and project["generation"] == 2


def test_reshoot_requires_supported_material_defect():
    from newsflow.character.studio_runtime import confirmed_reshoot
    times = [i / 3 for i in range(9)]
    defect = {"pass": False, "material_contradiction": True, "evidence_frames": [4, 5]}
    assert confirmed_reshoot([], defect, times)
    assert not confirmed_reshoot([], {**defect, "evidence_frames": [3, 4]}, times)
    assert not confirmed_reshoot([], {**defect, "material_contradiction": False}, times)
    assert not confirmed_reshoot([], {"pass": False, "issues": ["미확인"]}, times)
    assert not confirmed_reshoot([], defect, [])
    assert not confirmed_reshoot(["no_observed_motion"], {}, [])
    assert confirmed_reshoot(["black_last_frame"], {}, [])



@pytest.mark.parametrize("technical,evidence,enabled,expected", [
    (["duration"], [], 1, "review"),
    (["no_observed_motion"], [], 1, "review"),
    ([], [4, 5], 1, "planned"),
    ([], [4, 5], 0, "review"),
])
def test_downloaded_clip_reshoot_decision(tmp_path, monkeypatch, technical, evidence, enabled, expected):
    from types import SimpleNamespace
    from newsflow.character.compose import digest
    from newsflow.character.studio_runtime import StudioRuntime
    clip = tmp_path / "s1-t1.mp4"
    clip.write_bytes(b"mock downloaded clip")
    row = dict(id="S1", status="downloaded", clip=clip.name, sha256=digest(clip), seconds=5,
               attempt=1, caption="동작")
    plan_scene = dict(id="S1", transition="cut", characters=[])
    project = dict(id="fixture", status="running", config=dict(model="test", director="test"),
                   brief={"auto_reshoots":enabled},
                   plan={"scenes":[plan_scene]}, scenes=[row], history=[])
    quality = dict(issues=technical, first_frame=clip, middle_frame=clip, last_frame=clip,
                   action_times=list(range(9)), action_frames=[clip]*9)
    runtime = StudioRuntime.__new__(StudioRuntime)
    runtime.authoring = None
    runtime.film = SimpleNamespace(inspect=lambda *a, **k: quality)
    monkeypatch.setattr("newsflow.character.studio_director.review_quote", lambda *a: {"estimated_max_usd":".01"})
    calls = []
    def paid(key, bound, dispatch):
        calls.append(key)
        return {"pass":False, "material_contradiction":bool(evidence), "evidence_frames":evidence,
                "issues":["장면 검토"], "correction":"Review action."}
    runtime._scene(tmp_path,project,SimpleNamespace(paid=paid),None,0,plan_scene,row,None)
    assert row["status"] == expected
    assert calls == ([] if technical == ["duration"] else ["s1-t1:qc"])
    assert row["attempt"] == (2 if expected == "planned" else 1)
    if expected == "review":
        assert project["status"] == "needs_review" and row["clip"] == clip.name


def test_random_character_kind_is_drawn_once_and_persisted(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from newsflow.character import studio_projects
    draws = []
    def choose(options):
        draws.append(options)
        return "plant"
    monkeypatch.setattr(studio_projects.secrets, "choice", choose)
    store = StudioProjects(tmp_path, SimpleNamespace(settings=lambda brief: {}))
    try:
        project = store.create({"synopsis":"정원의 친구", "casting_mode":"random"})
        assert project["casting_mode"] == "random" and project["new_character_kind"] == "plant"
        assert store.read(project["id"])["brief"]["new_character_kind"] == "plant"
        assert store.listing()[0]["new_character_kind"] == "plant"
        assert store.create({"synopsis":"기본 작품"})["new_character_kind"] == "auto"
        assert len(draws) == 1 and set(draws[0]) == {"human","animal","plant"}
    finally:
        store.close()

@pytest.mark.parametrize("passed",[True,False])
def test_saved_visual_recheck_cannot_reshoot_or_spend_twice(tmp_path,monkeypatch,passed):
    from types import SimpleNamespace
    from newsflow.character.compose import digest
    from newsflow.character.studio_runtime import StudioRuntime
    from newsflow.character.studio_visual_recheck import candidate, matches_clip
    clip=tmp_path/"s1-t1.mp4"
    clip.write_bytes(b"saved native audio and video")
    sha=digest(clip)
    scene=dict(id="S1",transition="cut",characters=[])
    old={"pass":False,"issues":["기존 저해상도 검수"],"correction":"First review."}
    row=dict(id="S1",attempt=1,status="review",seconds=5,clip=clip.name,sha256=sha,review=old,
             audio_mode="native",speech_review={"status":"pass"},speech_checked_sha256=sha)
    original=dict(status="received",result=old,bound_usd=".03",actual_usd=".02")
    p=dict(id="f"*32,status="needs_review",plan={"scenes":[scene]},config={"director":"test","model":"test"},
           scenes=[row],ledger={"s1-t1:qc":original})
    index,rid=candidate(p)
    assert index==0 and sha in rid and matches_clip(tmp_path,row)
    row.update(status="downloaded",visual_recheck=rid)
    quality=dict(issues=[],action_times=list(range(9)),action_frames=[clip]*9,first_frame=clip,middle_frame=clip,last_frame=clip)
    runtime=StudioRuntime.__new__(StudioRuntime)
    runtime.authoring=None
    runtime.film=SimpleNamespace(inspect=lambda *a,**kw:quality)
    monkeypatch.setattr("newsflow.character.studio_director.review_quote",lambda *a:{"estimated_max_usd":".03"})
    calls=[]
    def paid(key,bound,fn):
        calls.append(key)
        return {"pass":passed,"issues":[] if passed else ["행동 미확인"],"correction":"Review.",
                "visual_evidence_version":2,"material_contradiction":not passed,"evidence_frames":[1,2,3]}
    runtime._scene(tmp_path,p,SimpleNamespace(paid=paid),None,0,scene,row,None)
    assert calls==[rid] and row["attempt"]==1 and row["clip"]==clip.name and p["ledger"]["s1-t1:qc"]==original
    assert row["status"]==("approved" if passed else "review") and candidate(p) is None
    clip.write_bytes(b"changed")
    assert not matches_clip(tmp_path,row)
