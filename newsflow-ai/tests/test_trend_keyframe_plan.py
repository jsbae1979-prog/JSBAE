import copy
import pytest
from newsflow.trend.keyframe_plan import compile_keyframes, generate_directions, verified_model_capabilities


SCENE = {'duration_seconds': 10, 'visual': '작은 우산과 친구', 'movement': '친구에게 우산을 건넨다',
         'narration': '비가 오네요', 'caption': '비가 오네요'}
STORY = {'title': '우산', 'concept': '친구를 돕는다', 'visual_style': '3D',
         'duration_seconds': 20, 'scenes': [SCENE, SCENE]}
DIRECTIONS = {'scenes': [
    {'position': 0, 'connection': 'cut', 'set_id': 'park', 'environment': 'rain',
     'start_state': '우산을 든다', 'end_state': '친구가 우산을 잡는다'},
    {'position': 1, 'connection': 'continue', 'set_id': 'park', 'environment': 'rain',
     'start_state': '친구가 우산을 잡는다', 'end_state': '함께 걷는다'},
]}


def test_recurring_animal_reappears_from_its_portrait_after_paw_insert():
    from uuid import uuid4
    from newsflow.trend.story import Story, include_described_animals
    from newsflow.trend.keyframe_plan import KeyframeDirections, _check_shot_coverage
    from newsflow.trend.cast_reference_plan import build
    from newsflow.trend.scene_continuity import preserve_appearance

    source = copy.deepcopy(STORY)
    source['scenes'][0] = dict(SCENE, visual='너구리 — 회갈색 털, 눈을 가로지르는 검은 무늬 — 가 보인다')
    source['scenes'][1] = dict(SCENE, visual='너구리가 자갈 위로 걸어 나온다')
    original = Story.model_validate(source)
    animal_story = include_described_animals(original)
    assert original.cast is None
    assert include_described_animals(animal_story) is animal_story
    portrait = build(animal_story.model_dump(), uuid4().hex)['characters'][0]
    assert portrait['name'] == '너구리' and '눈을 가로지르는 검은 무늬' in portrait['prompt']
    dirs = KeyframeDirections.model_validate(DIRECTIONS)
    dirs.scenes[0].end_state = '너구리 앞발만 보인다'
    assert _check_shot_coverage(animal_story, dirs).scenes[1].requires_new_view
    dirs.scenes[0].end_state = '너구리 얼굴과 두 귀가 또렷하다'
    dirs.scenes[1].requires_new_view = False
    assert not _check_shot_coverage(animal_story, dirs).scenes[1].requires_new_view
    packet = preserve_appearance({'multi_shots':True,'multi_prompt':[{'prompt':'Walking.'}]},
        '',{'appearance_continuity':True},{},animal_story.model_dump(),animal_story.scenes[1].model_dump())
    assert '눈을 가로지르는 검은 무늬' in packet['multi_prompt'][0]['prompt']


@pytest.mark.parametrize(('link','setting','supported','expected'), [
    ('same_moment', '수리점 2층 창가', True, 'previous_frame'),
    (None, '수리점 2층 창가', True, 'previous_frame'),
    ('time_jump', '수리점 2층 창가', True, 'start'),
    ('new_place', '기차역', True, 'start'),
    ('same_moment', '수리점 2층 창가', False, 'start'),
])
def test_story_decides_whether_to_use_actual_last_frame(link, setting, supported, expected):
    from newsflow.trend.keyframe_plan import compile_keyframes_with_safe_cuts
    first = dict(SCENE, setting='수리점 2층 창가')
    second = dict(SCENE, setting=setting, location_link=link)
    directions = copy.deepcopy(DIRECTIONS)
    # Deliberately contradict the script to exercise both corrections.
    if expected == 'previous_frame' or not supported:
        directions['scenes'][1].update(connection='cut', set_id='wrong', environment='고층 빌딩',
                                       start_state='새 창가', cut_reason='클로즈업')
    plan = compile_keyframes_with_safe_cuts(dict(STORY,scenes=[first,second]),directions,
                                            continuation_supported=supported)
    result = plan['scenes'][1]
    assert result['image_role'] == expected
    assert result['previous_scene'] == (0 if expected == 'previous_frame' else None)
    if expected == 'previous_frame' or not supported:
        row = plan['directions']['scenes'][1]
        assert row['environment'] == 'rain' and row['start_state'] == DIRECTIONS['scenes'][0]['end_state']
    if link == 'same_moment' and supported:
        assert 'sightline' in result['motion_prompt'] and 'props' in result['motion_prompt']


def test_keyframes_bind_scene_start_and_previous_clip_without_captions():
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True)
    assert plan['scenes'][0]['previous_scene'] is None
    assert plan['scenes'][1]['previous_scene'] == 0
    assert '비가 오네요' not in plan['scenes'][0]['image_prompt']
    assert SCENE['movement'] in plan['scenes'][0]['motion_prompt']
    assert SCENE['visual'] in plan['scenes'][0]['motion_prompt']
    assert DIRECTIONS['scenes'][0]['end_state'] in plan['scenes'][0]['motion_prompt']
    assert '비가 오네요' not in plan['scenes'][0]['motion_prompt']
    assert plan['sha256'] == compile_keyframes(STORY, DIRECTIONS, continuation_supported=True)['sha256']


def test_recurring_prop_reuses_only_an_established_earlier_still():
    from newsflow.trend.generated_visual_review import review_payload
    settings = dict(continuation_supported=True)
    directions = copy.deepcopy(DIRECTIONS)
    end = directions['scenes'][1]
    end.update(connection='cut', cut_reason='반대편 구도')
    before = compile_keyframes(STORY, directions, **settings)
    end['recurring_prop'] = None
    assert compile_keyframes(STORY, directions, **settings) == before
    end['recurring_prop'] = {'source_position': 0, 'appearance': '손바닥 크기의 물방울 무늬 우산'}
    plan = compile_keyframes(STORY, directions, **settings)
    assert plan['scenes'][0] == before['scenes'][0]
    assert plan['scenes'][1]['prop_source_position'] == 0
    assert end['recurring_prop']['appearance'] in plan['scenes'][1]['image_prompt']
    assert review_payload(plan, b'frames')['shot_boundaries'][1]['recurring_prop']['source_scene'] == 1
    end['recurring_prop']['source_position'] = 1
    assert 'prop_source_position' not in compile_keyframes(STORY, directions, **settings)['scenes'][1]


def test_opening_and_ending_address_different_visible_beats():
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True)
    opening, ending = plan['scenes']
    assert 'initiating clue' in opening['image_prompt']
    assert 'deciding action' in ending['motion_prompt']
    assert 'deciding action' not in opening['motion_prompt']
    assert '함께 걷는다' in ending['motion_prompt']
    assert [row['seconds'] for row in plan['scenes']] == [10, 10]


def test_continuation_requires_matching_state_and_provider_support():
    with pytest.raises(ValueError, match='지원하지'):
        compile_keyframes(STORY, DIRECTIONS, continuation_supported=False)
    with pytest.raises(ValueError, match='장면 길이'):
        compile_keyframes(STORY, DIRECTIONS, continuation_supported=True, model_durations=(4, 5))
    assert compile_keyframes(STORY, DIRECTIONS, continuation_supported=True, model_durations=(5, 10))
    changed = copy.deepcopy(DIRECTIONS)
    changed['scenes'][1]['start_state'] = '다른 자세'
    with pytest.raises(ValueError, match='일치하지'):
        compile_keyframes(STORY, changed, continuation_supported=True)


def test_invalid_continuation_becomes_a_cut_without_changing_scene_contents():
    from newsflow.trend.keyframe_plan import compile_keyframes_with_safe_cuts
    changed = copy.deepcopy(DIRECTIONS)
    changed['scenes'][1]['start_state'] = '다른 자세'
    plan = compile_keyframes_with_safe_cuts(STORY, changed, continuation_supported=True)
    assert plan['scenes'][1]['connection'] == 'cut'
    assert plan['directions']['scenes'][1]['start_state'] == '다른 자세'
    assert SCENE['movement'] in plan['scenes'][1]['motion_prompt']
    assert compile_keyframes_with_safe_cuts(STORY, DIRECTIONS, continuation_supported=True)['scenes'][1]['connection'] == 'continue'
    assert compile_keyframes_with_safe_cuts(STORY, DIRECTIONS, continuation_supported=False)['scenes'][1]['connection'] == 'cut'
    changed['scenes'][1]['position'] = 0
    with pytest.raises(ValueError):
        compile_keyframes_with_safe_cuts(STORY, changed, continuation_supported=True)
    changed = copy.deepcopy(DIRECTIONS)
    changed['scenes'][1].update(connection='cut', cut_reason='')
    with pytest.raises(ValueError, match='전환'):
        compile_keyframes(STORY, changed, continuation_supported=True)


def test_destination_frame_only_when_video_model_supports_it():
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True, end_frame_supported=True)
    assert plan['scenes'][0]['image_role'] == 'start'
    assert plan['scenes'][1]['image_role'] == 'destination'
    assert DIRECTIONS['scenes'][1]['end_state'] in plan['scenes'][1]['image_prompt']
    assert 'final destination frame' in plan['scenes'][1]['image_prompt']
    with pytest.raises(ValueError):
        compile_keyframes(STORY, DIRECTIONS, continuation_supported=False, end_frame_supported=True)


def test_model_capabilities_never_infer_an_end_frame_from_name():
    model = {'enabled': True, 'reference_image': True, 'aspect_ratios': ['9:16'],
             'continuation_param': 'first_frame_url', 'id': 'example-end-frame',
             'duration': {'options': [5, 10], 'default': 5}}
    capabilities = verified_model_capabilities(model)
    assert capabilities == {'continuation_supported': True, 'end_frame_supported': False,
                            'model_durations': (5, 10)}
    assert compile_keyframes(STORY, DIRECTIONS, **capabilities)
    with pytest.raises(ValueError):
        verified_model_capabilities({**model, 'reference_image': False})


def test_scene_video_payload_reuses_existing_kling_adapter_without_network(tmp_path):
    import hashlib
    import importlib.util
    from types import SimpleNamespace
    from PIL import Image
    if importlib.util.find_spec('newsflow.character.kling') is None:
        pytest.skip('운영판 Kling 어댑터가 필요합니다')
    from newsflow.character.kling import DEFAULTS, K3, KlingClient
    from newsflow.video_models.catalog import CATALOG
    from newsflow.trend.scene_video import scene_payload, prepare_scene
    model = CATALOG.model(K3)
    if not model or not model.get('enabled'):
        pytest.skip('Kling 이미지 모델이 등록되지 않았습니다')
    settings = {**DEFAULTS, 'video_model': K3, 'native_resolution': model['default_resolution'],
                'clip_seconds': 10, 'duration': 20, 'sound': 'off'}
    client = KlingClient(lambda: '', settings, precise=True,
                         requester=lambda *args: pytest.fail('network request not allowed'))
    plan = compile_keyframes(STORY, DIRECTIONS, **verified_model_capabilities(model))
    payload = scene_payload(plan, 1, model=model, client=client, reference_url='https://example.com/frame.png')
    assert payload['image_url'] == 'https://example.com/frame.png'
    assert payload['duration'] == 10
    assert '감탄사' not in payload['prompt']
    audible = KlingClient(lambda: '', {**settings, 'sound': 'on'}, precise=True,
                          requester=lambda *args: pytest.fail('network request not allowed'))
    voiced = scene_payload(plan, 1, model=model, client=audible, reference_url='https://example.com/frame.png')
    assert '감탄사' in voiced['prompt'] and '한숨' in voiced['prompt']
    assert DIRECTIONS['scenes'][1]['end_state'] in payload['prompt']
    image = tmp_path / 'frame.png'
    Image.new('RGB', (180, 320), 'red').save(image)
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    uploads = []
    def upload(path, sha):
        uploads.append((path, sha))
        return 'https://example.com/frame.png'
    result = prepare_scene(plan, 0, model=model, client=client, studio=SimpleNamespace(asset=lambda _: image),
        upload_scoped=upload, image_receipt={'asset': 'studio-'+digest+'.png', 'sha256': digest})
    assert uploads == [(image, digest)] and result['payload']['image_url'].endswith('/frame.png')
    assert result['frame_sha256'] == digest and result['source'] == 'scene_image'
    with pytest.raises(ValueError):
        prepare_scene(plan, 0, model={**model, 'id': 'wrong'}, client=client,
            studio=SimpleNamespace(asset=lambda _: image), upload_scoped=upload,
            image_receipt={'asset': 'studio-'+digest+'.png', 'sha256': digest})
    assert len(uploads) == 1
    with pytest.raises(ValueError, match='영상 모델'):
        scene_payload(plan, 1, model={**model, 'id': 'wrong'}, client=client,
                      reference_url='https://example.com/frame.png')


def test_each_scene_has_a_durable_non_replayable_image_request():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from newsflow.db.models import Base
    from newsflow.trend.keyframe_journal import KeyframeJournal
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    journal = KeyframeJournal(sessionmaker(engine, expire_on_commit=False))
    identifier = 'a' * 32
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True)
    selection = {'provider': 'openai', 'model': 'fake'}
    journal.create(identifier, plan, reserves=['0.1', '0'], limit='1', selection=selection, authorized=True)
    first = journal.transition(identifier, 0, expected='pending', state='claimed')
    journal.transition(identifier, 0, expected='claimed', state='prepared', fields={'draft_id': 10})
    journal.transition(identifier, 0, expected='prepared', state='requesting')
    journal.transition(identifier, 0, expected='requesting', state='unknown')
    with pytest.raises(ValueError, match='결과'):
        journal.transition(identifier, 0, expected='pending', state='claimed')
    with pytest.raises(ValueError, match='마지막 프레임'):
        journal.transition(identifier, 1, expected='pending', state='claimed')
    assert first['request_id']
    assert journal.create(identifier, plan, reserves=['0.1', '0'], limit='1', selection=selection, authorized=True)['scenes'][0]['state'] == 'unknown'
    with pytest.raises(ValueError):
        journal.create('b' * 32, plan, reserves=['0.7', '0.7'], limit='1', selection=selection, authorized=True)


def test_direction_generation_requires_scope_and_sends_original_story_once():
    class Author:
        calls = []
        def generate(self, instruction, payload, schema, options, **kwargs):
            self.calls.append((payload, kwargs))
            return DIRECTIONS
    author = Author()
    kwargs = dict(story=STORY, provider='openai', model='fake', request_id='a'*32, limit='1')
    with pytest.raises(ValueError):
        generate_directions(author, **kwargs, authorized=False)
    assert not author.calls
    result = generate_directions(author, **kwargs, authorized=True)
    assert result.scenes[1].connection == 'continue'
    assert len(author.calls) == 1 and author.calls[0][0]['story']['title'] == '우산'


def test_scene_plan_is_bound_to_saved_story_and_cannot_replace_it():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from newsflow.db.models import Base, ContentDraft
    from newsflow.trend.storage import TrendStorage
    from newsflow.trend.render_bridge import compile_render
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    store = TrendStorage(sessions, 'openai')
    draft_id = store.save_story(STORY, compile_render(STORY, (10,)),
        references=[{'video_id': 'KR3t_vMePn8'}], request_id='a'*32)['draft_id']
    store.save_directions(draft_id, DIRECTIONS, request_id='b'*32)
    store.save_directions(draft_id, DIRECTIONS, request_id='b'*32)
    changed = copy.deepcopy(DIRECTIONS)
    changed['scenes'][0]['end_state'] = '변경된 응답'
    with pytest.raises(ValueError, match='응답'):
        store.save_directions(draft_id, changed, request_id='b'*32)
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True)
    receipt = store.save_scene_plan(draft_id, plan, request_id='b'*32)
    assert store.save_scene_plan(draft_id, plan, request_id='b'*32) == receipt
    assert store.load_scene_plan(draft_id, request_id='b'*32, expected_hash=receipt['plan_hash']) == plan
    with pytest.raises(ValueError):
        store.load_scene_plan(draft_id, request_id='b'*32, expected_hash='f'*64)
    with sessions.begin() as session:
        draft = session.get(ContentDraft, draft_id)
        draft.content = {**draft.content, 'title': 'edited'}
    with pytest.raises(ValueError, match='스토리'):
        store.load_scene_plan(draft_id, request_id='b'*32, expected_hash=receipt['plan_hash'])


def test_authorized_trend_adapter_saves_scene_plan_using_existing_story():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from newsflow.db.models import Base
    from newsflow.trend.adapter import TrendShortsAdapter
    from newsflow.trend.storage import TrendStorage
    from newsflow.trend.render_bridge import compile_render
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    store = TrendStorage(sessionmaker(engine, expire_on_commit=False), 'openai')
    draft_id = store.save_story(STORY, compile_render(STORY, (10,)),
        references=[{'video_id': 'KR3t_vMePn8'}], request_id='a'*32)['draft_id']
    class Author:
        def generate(self, instruction, payload, schema, options, **kwargs):
            assert payload['story']['title'] == STORY['title']
            return DIRECTIONS
    class Video:
        def keyframe_model(self):
            return {'id': 'fake/image-video', 'enabled': True, 'reference_image': True, 'aspect_ratios': ['9:16'],
                    'continuation_param': 'first_frame_url', 'duration': {'options': [10], 'default': 10}}
    adapter = TrendShortsAdapter(policy={'image_first_enabled': True, 'authorized': True,
        'analysis_provider': 'openai', 'analysis_model': 'fake', 'image_first_video_model': 'fake/image-video'}, discovery=None,
        author=Author(), author_quote=lambda *_: '0.1', storage=store, video=Video())
    context = {'artifacts': {'script': {'draft_id': draft_id}}, 'limit': '20', 'reserved': '1'}
    assert adapter.quote('scene_directions', context) == '0.1'
    receipt = adapter.execute('scene_directions', context, 'b'*32)
    plan = store.load_scene_plan(draft_id, request_id='b'*32, expected_hash=receipt['plan_hash'])
    assert plan['scenes'][1]['previous_scene'] == 0
    adapter.policy['image_first_enabled'] = False
    with pytest.raises(ValueError, match='설정'):
        adapter.execute('scene_directions', context, 'c'*32)


def test_executor_reuses_image_adapter_and_never_resubmits_unknown():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from newsflow.db.models import Base
    from newsflow.trend.keyframe_journal import KeyframeJournal
    from newsflow.trend.keyframe_executor import KeyframeExecutor
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    journal = KeyframeJournal(sessionmaker(engine, expire_on_commit=False))
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True)
    selection = {'provider': 'openai', 'model': 'fake'}
    journal.create('a'*32, plan, reserves=['0.1', '0'], limit='1', selection=selection, authorized=True)
    class Images:
        calls = 0
        def create_draft(self, prompt, config, *, request_id): return 5
        def execute(self, draft, *, request_id):
            self.calls += 1
            raise TimeoutError()
    images = Images()
    executor = KeyframeExecutor(journal, images)
    with pytest.raises(ValueError, match='확인하지 못했습니다'):
        executor.generate('a'*32, plan, 0, selection=selection, authorized=True)
    with pytest.raises(ValueError):
        executor.generate('a'*32, plan, 0, selection=selection, authorized=True)
    assert images.calls == 1
    with pytest.raises(ValueError, match='일치하지'):
        executor.generate('a'*32, plan, 1, selection={'provider': 'other'}, authorized=True)
    assert images.calls == 1
    with pytest.raises(ValueError, match='마지막 프레임'):
        executor.generate('a'*32, plan, 1, selection=selection, authorized=True)
    assert images.calls == 1


def test_scene_inputs_use_generated_image_then_verified_previous_frame(tmp_path):
    import hashlib
    import subprocess
    from pathlib import Path
    from types import SimpleNamespace
    from PIL import Image
    from newsflow.trend.scene_inputs import start_frame
    ffmpeg = Path('C:/NewsFlowAI/tools/ffmpeg.exe')
    if not ffmpeg.is_file():
        pytest.skip('FFmpeg unavailable')
    frame = tmp_path / 'generated.png'
    Image.new('RGB', (180, 320), 'red').save(frame)
    digest = hashlib.sha256(frame.read_bytes()).hexdigest()
    studio = SimpleNamespace(asset=lambda name: frame)
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True)
    first = start_frame(plan, 0, studio=studio,
        image_receipt={'asset': 'studio-'+digest+'.png', 'sha256': digest})
    assert first['path'] == frame and first['source'] == 'scene_image'
    clip = tmp_path / 'scene.mp4'
    subprocess.run([str(ffmpeg), '-v', 'error', '-f', 'lavfi', '-i',
        'testsrc2=size=180x320:rate=10', '-t', '1.5', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
        '-y', str(clip)], check=True, capture_output=True)
    clip_hash = hashlib.sha256(clip.read_bytes()).hexdigest()
    second = start_frame(plan, 1, studio=studio,
        previous_clip={'position': 0, 'path': clip, 'sha256': clip_hash}, output_dir=tmp_path, ffmpeg=ffmpeg)
    assert second['source'] == 'previous_clip' and second['clip_sha256'] == clip_hash
    assert second['path'].is_file() and second['path'] != frame
    destination_dir = tmp_path / 'destination'
    destination_dir.mkdir()
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True, end_frame_supported=True)
    second = start_frame(plan, 1, studio=studio,
        image_receipt={'asset': 'studio-'+digest+'.png', 'sha256': digest},
        previous_clip={'position': 0, 'path': clip, 'sha256': clip_hash}, output_dir=destination_dir, ffmpeg=ffmpeg)
    assert second['end_path'] == frame and second['end_sha256'] == digest


def test_video_quote_is_bound_to_payload_and_unknown_never_retried():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from newsflow.db.models import Base, AppSetting
    from newsflow.trend.scene_video_journal import SceneVideoJournal
    from newsflow.trend.scene_video import submit_scene
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    journal = SceneVideoJournal(sessions)
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True)
    identifier, model = 'c'*32, 'kling/video-model'
    payload = {'prompt': 'private prompt', 'image_url': 'https://example.com/signed?token=private', 'duration': 10}
    with pytest.raises(ValueError):
        journal.create(identifier, plan, model=model, remaining_limit='2', authorized=False)
    journal.create(identifier, plan, model=model, remaining_limit='2', authorized=True)
    journal.quote(identifier, plan, 0, model=model, payload=payload, quote_usd='1.25')
    with pytest.raises(ValueError, match='한도'):
        journal.quote(identifier, plan, 1, model=model, payload=payload, quote_usd='1')
    calls = []
    def timeout(request, key):
        calls.append((request, key))
        raise TimeoutError
    with pytest.raises(ValueError, match='견적'):
        submit_scene(journal, identifier, plan, 0, model=model, payload={**payload, 'duration': 5}, submit_scoped=timeout)
    assert not calls
    with pytest.raises(ValueError, match='재전송'):
        submit_scene(journal, identifier, plan, 0, model=model, payload=payload, submit_scoped=timeout)
    with pytest.raises(ValueError, match='이미 요청'):
        submit_scene(journal, identifier, plan, 0, model=model, payload=payload, submit_scoped=timeout)
    assert len(calls) == 1
    with sessions() as session:
        record = session.get(AppSetting, 'trend.videos:' + identifier).value
        assert 'private' not in record and 'example.com' not in record
        assert 'unknown' in record and '1.25' in record


def test_expired_video_quote_never_calls_provider():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from newsflow.db.models import Base
    from newsflow.trend.scene_video_journal import SceneVideoJournal
    from newsflow.trend.scene_video import submit_scene
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    now = [1000]
    journal = SceneVideoJournal(sessionmaker(engine), clock=lambda: now[0])
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True)
    journal.create('d'*32, plan, model='kling/video-model', remaining_limit='2', authorized=True)
    journal.quote('d'*32, plan, 0, model='kling/video-model', payload={'duration': 10}, quote_usd='1')
    now[0] += 901
    calls = []
    with pytest.raises(ValueError, match='견적'):
        submit_scene(journal, 'd'*32, plan, 0, model='kling/video-model', payload={'duration': 10},
                     submit_scoped=lambda *args: calls.append(args))
    assert not calls
    renewed = journal.quote('d'*32, plan, 0, model='kling/video-model', payload={'duration': 10}, quote_usd='1.1')
    assert renewed['quote_history'][0]['quote_usd'] == '1'
    result = submit_scene(journal, 'd'*32, plan, 0, model='kling/video-model', payload={'duration': 10},
                          submit_scoped=lambda *args: {'request_id': 'provider-123'})
    assert result['state'] == 'submitted'


def test_video_submit_saves_provider_identifier_once():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from newsflow.db.models import Base
    from newsflow.trend.scene_video_journal import SceneVideoJournal
    from newsflow.trend.scene_video import submit_scene
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    journal = SceneVideoJournal(sessionmaker(engine))
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True)
    journal.create('e'*32, plan, model='kling/video-model', remaining_limit='2', authorized=True)
    journal.quote('e'*32, plan, 0, model='kling/video-model', payload={'duration': 10}, quote_usd='1')
    calls = []
    def submit(payload, key):
        calls.append(key)
        return {'request_id': 'provider-123', 'status_url': 'private-not-persisted'}
    result = submit_scene(journal, 'e'*32, plan, 0, model='kling/video-model',
                          payload={'duration': 10}, submit_scoped=submit)
    assert result['state'] == 'submitted' and result['provider_request_id'] == 'provider-123'
    with pytest.raises(ValueError):
        submit_scene(journal, 'e'*32, plan, 0, model='kling/video-model',
                     payload={'duration': 10}, submit_scoped=submit)
    assert len(calls) == 1


def test_observe_scene_downloads_once_and_reuses_verified_clip(tmp_path):
    import hashlib
    import subprocess
    from pathlib import Path
    from types import SimpleNamespace
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from newsflow.db.models import Base
    from newsflow.trend.scene_video_journal import SceneVideoJournal
    from newsflow.trend.scene_video import submit_scene, observe_scene
    ffmpeg, ffprobe = Path('C:/NewsFlowAI/tools/ffmpeg.exe'), Path('C:/NewsFlowAI/tools/ffprobe.exe')
    if not ffmpeg.is_file() or not ffprobe.is_file():
        pytest.skip('FFmpeg unavailable')
    source = tmp_path / 'source.mp4'
    subprocess.run([str(ffmpeg), '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=180x320:rate=5',
                    '-t', '10', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-y', str(source)],
                   check=True, capture_output=True)
    raw = source.read_bytes()
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    journal = SceneVideoJournal(sessionmaker(engine))
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True)
    key, model = 'f'*32, 'kling/video-model'
    journal.create(key, plan, model=model, remaining_limit='2', authorized=True)
    journal.quote(key, plan, 0, model=model, payload={'duration': 10}, quote_usd='1')
    submit_scene(journal, key, plan, 0, model=model, payload={'duration': 10},
                 submit_scoped=lambda *_: {'request_id': 'provider-123'})
    calls = []
    def fetch(status, target):
        calls.append('download')
        with target.open('xb') as out:
            out.write(raw)
        return SimpleNamespace(path=target, bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    check = lambda handle: SimpleNamespace(state='completed')
    result = observe_scene(journal, key, plan, 0, model=model, output_dir=tmp_path,
                           check_scoped=check, fetch_scoped=fetch, ffprobe=ffprobe)
    assert result['state'] == 'downloaded' and result['sha256'] == hashlib.sha256(raw).hexdigest()
    again = observe_scene(journal, key, plan, 0, model=model, output_dir=tmp_path,
                          check_scoped=check, fetch_scoped=fetch, ffprobe=ffprobe)
    assert again == result and calls == ['download']
    result['path'].write_bytes(b'changed')
    with pytest.raises(ValueError, match='확인'):
        observe_scene(journal, key, plan, 0, model=model, output_dir=tmp_path,
                      check_scoped=check, fetch_scoped=fetch, ffprobe=ffprobe)


def test_observe_running_and_failed_never_downloads_or_resubmits(tmp_path):
    from types import SimpleNamespace
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from newsflow.db.models import Base
    from newsflow.trend.scene_video_journal import SceneVideoJournal
    from newsflow.trend.scene_video import submit_scene, observe_scene
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    journal = SceneVideoJournal(sessionmaker(engine))
    plan = compile_keyframes(STORY, DIRECTIONS, continuation_supported=True)
    key, model = 'a'*32, 'kling/video-model'
    journal.create(key, plan, model=model, remaining_limit='2', authorized=True)
    journal.quote(key, plan, 0, model=model, payload={'duration': 10}, quote_usd='1')
    submit_scene(journal, key, plan, 0, model=model, payload={'duration': 10},
                 submit_scoped=lambda *_: {'request_id': 'provider-123'})
    calls = []
    check = lambda _: SimpleNamespace(state='in_progress')
    result = observe_scene(journal, key, plan, 0, model=model, output_dir=tmp_path,
                           check_scoped=check, fetch_scoped=lambda *_: calls.append(1))
    assert result['state'] == 'running' and not calls
    check = lambda _: SimpleNamespace(state='failed')
    result = observe_scene(journal, key, plan, 0, model=model, output_dir=tmp_path,
                           check_scoped=check, fetch_scoped=lambda *_: calls.append(1))
    assert result['state'] == 'failed' and not calls
    with pytest.raises(ValueError):
        submit_scene(journal, key, plan, 0, model=model, payload={'duration': 10},
                     submit_scoped=lambda *_: calls.append(1))
    assert not calls


def test_full_sequence_reuses_image_and_previous_video_frame(tmp_path):
    import hashlib
    import importlib.util
    import subprocess
    from pathlib import Path
    from types import SimpleNamespace
    from PIL import Image
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from newsflow.db.models import Base
    from newsflow.trend.keyframe_journal import KeyframeJournal
    from newsflow.trend.keyframe_executor import KeyframeExecutor
    from newsflow.trend.scene_video_journal import SceneVideoJournal
    from newsflow.trend.scene_sequence import SceneSequence
    if importlib.util.find_spec('newsflow.character.kling') is None:
        pytest.skip('운영판 Kling 어댑터가 필요합니다')
    from newsflow.character.kling import DEFAULTS, K3, KlingClient
    from newsflow.video_models.catalog import CATALOG
    ffmpeg, ffprobe = Path('C:/NewsFlowAI/tools/ffmpeg.exe'), Path('C:/NewsFlowAI/tools/ffprobe.exe')
    model = CATALOG.model(K3)
    if not ffmpeg.is_file() or not ffprobe.is_file() or not model:
        pytest.skip('모델 또는 FFmpeg unavailable')
    clip = tmp_path / 'fake-source.mp4'
    subprocess.run([str(ffmpeg), '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=180x320:rate=5',
        '-t', '10', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-y', str(clip)], check=True, capture_output=True)
    raw = clip.read_bytes()
    picture = tmp_path / 'image.png'
    Image.new('RGB', (180, 320), 'red').save(picture)
    sha = hashlib.sha256(picture.read_bytes()).hexdigest()
    class Images:
        calls = 0
        def create_draft(self, *args, **kwargs): return 7
        def execute(self, *args, **kwargs):
            self.calls += 1
            return {'state': 'success', 'asset': 'studio-'+sha+'.png', 'sha256': sha, 'run_id': 9}
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    images_journal, video_journal = KeyframeJournal(sessions), SceneVideoJournal(sessions)
    image_adapter = Images()
    plan = compile_keyframes(STORY, DIRECTIONS, **verified_model_capabilities(model))
    selection = {'provider': 'openai', 'model': 'fake'}
    identifier = 'b'*32
    images_journal.create(identifier, plan, reserves=['0.1', '0'], limit='1', selection=selection, authorized=True)
    video_journal.create(identifier, plan, model=K3, remaining_limit='2', authorized=True)
    settings = {**DEFAULTS, 'video_model': K3, 'native_resolution': model['default_resolution'],
                'clip_seconds': 10, 'duration': 20, 'sound': 'off'}
    client = KlingClient(lambda: '', settings, precise=True, requester=lambda *_: pytest.fail('network'))
    submissions, uploads, quotes = [], [], []
    def upload(path, digest):
        uploads.append(digest)
        return 'https://example.com/frame.png'
    def quote(payload):
        quotes.append(1)
        if len(quotes) == 2:
            raise ValueError('temporary quote failure')
        return '0.25'
    def submit(payload, key):
        submissions.append(key)
        return {'request_id': 'request-'+str(len(submissions)).zfill(8)}
    def fetch(status, target):
        with target.open('xb') as output: output.write(raw)
        return SimpleNamespace(path=target, bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    sequence = SceneSequence(images=KeyframeExecutor(images_journal, image_adapter), image_journal=images_journal,
        video_journal=video_journal, studio=SimpleNamespace(asset=lambda _: picture), model=model,
        video_client=client, upload_scoped=upload, quote_scoped=quote, submit_scoped=submit,
        check_scoped=lambda _: SimpleNamespace(state='completed'), fetch_scoped=fetch,
        output_dir=tmp_path, ffmpeg=ffmpeg, ffprobe=ffprobe)
    args = dict(image_selection=selection, authorized=True)
    assert sequence.advance(identifier, plan, **args)['state'] == 'image_ready'
    assert sequence.advance(identifier, plan, **args)['state'] == 'submitted'
    assert sequence.advance(identifier, plan, **args)['state'] == 'downloaded'
    with pytest.raises(ValueError, match='temporary quote'):
        sequence.advance(identifier, plan, **args)
    assert sequence.advance(identifier, plan, **args)['state'] == 'submitted'
    assert sequence.advance(identifier, plan, **args)['state'] == 'downloaded'
    completed = sequence.advance(identifier, plan, **args)
    assert completed['state'] == 'scenes_complete'
    assert [clip['position'] for clip in completed['clips']] == [0, 1]
    assert all(clip['path'].is_file() for clip in completed['clips'])
    assert image_adapter.calls == 1 and len(submissions) == 2
    assert len(set(submissions)) == 2 and len(uploads) == 3
