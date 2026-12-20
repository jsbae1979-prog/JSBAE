"""Local scheduling commands; normal CSRF/Origin checks apply to every POST."""
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, Response

from newsflow.autopilot.contracts import STAGE_LABELS
from newsflow.scheduler.service import RETRYABLE
from newsflow.scheduler.timing import ScheduleError

from .routes import go, page

router = APIRouter()


@router.get('/api/trend/thumbnails/{video_id}')
def trend_thumbnail(video_id: str):
    """Same-origin proxy for a public YouTube thumbnail, with a fixed upstream."""
    from newsflow.trend.thumbnails import fetch_thumbnail
    try:
        data = fetch_thumbnail(video_id)
    except ValueError:
        raise HTTPException(404, '썸네일을 불러오지 못했습니다.') from None
    return Response(data, media_type='image/jpeg', headers={'Cache-Control': 'private, max-age=3600',
                                                              'X-Content-Type-Options': 'nosniff'})


def trend_video_model(sessions):
    """Keep an explicit choice; otherwise use a registered supported model."""
    from newsflow.creation.catalog import news_video_default
    from newsflow.db.models import AppSetting
    from newsflow.video.ai.production import model_ready
    from newsflow.video.ai.settings import find_model, list_models
    model = news_video_default(sessions)
    if model_ready(find_model(sessions, model)):
        return model
    with sessions() as session:
        explicit_model = session.get(AppSetting, 'creation_news_video_model')
    if explicit_model is not None:
        return model
    return next((entry.path for entry in list_models(sessions) if model_ready(entry)), model)


@router.get('/api/trend/popular')
def trend_popular(request: Request, topic: str = ''):
    """Fetch public short-video candidates using the connected account."""
    from sqlalchemy import select
    from newsflow.db.models import PlatformAccount
    from newsflow.trend.youtube_metadata import YouTubeMetadata, public_metadata_transport
    if len(topic) > 120:
        raise HTTPException(422, '검색어를 확인하세요.')
    state = request.app.state
    if getattr(state, 'trend_youtube_access', None) is None:
        raise HTTPException(422, 'YouTube 채널을 연결해 주세요.')
    with state.sessions() as session:
        account = session.scalar(select(PlatformAccount).where(PlatformAccount.platform == 'youtube',
            PlatformAccount.status == 'connected', PlatformAccount.api_ready.is_(True)).order_by(PlatformAccount.id))
        account_id = account.id if account else None
    if not account_id:
        raise HTTPException(422, 'YouTube 채널을 연결해 주세요.')
    try:
        bundle, _ = state.youtube.access_for_upload(account_id, consent=True)
        lookup = YouTubeMetadata(public_metadata_transport, access_token=bundle.access_token.get_secret_value())
        videos = lookup.popular_candidates(topic, limit=50)
    except Exception:
        raise HTTPException(502, 'YouTube 검색을 완료하지 못했습니다. 연결과 사용량을 확인하세요.') from None
    quote = None
    if videos:
        try:
            from bat_distribution.trend_promotion_review import prepare
            quote = prepare(request.app, lookup.last_review_candidates)
        except Exception:
            # The free metadata result remains usable; no AI request was sent.
            quote = None
    return JSONResponse({'items': videos, 'days': 30, 'order': 'views_per_subscriber', 'shorts_verified': False,
                         'search_partial': lookup.last_search_partial, 'ai_promotion_quote': quote,
                         'candidate_count': getattr(lookup, 'last_candidate_count', 0)})


@router.post('/api/trend/promotion-review')
def trend_promotion_review(request: Request, request_id: str = Form(..., max_length=32),
                           quote_token: str = Form(..., max_length=64), consent: bool = Form(False)):
    try:
        from bat_distribution.trend_promotion_review import execute
        result = execute(request.app, request_id=request_id, quote_token=quote_token, consent=consent)
        excluded = [row['video_id'] for row in result['decisions']['items']
                    if row['category'] == 'promotional' and row['confidence'] == 'high']
        return JSONResponse({'excluded_video_ids': excluded, 'excluded_count': len(excluded)})
    except Exception:
        raise HTTPException(409, 'AI 광고 판별 결과를 확인하지 못했습니다. 기존 검색 결과를 유지합니다.') from None


@router.post('/api/schedules/character-shorts')
def save_character_shorts(request: Request, local_time: str = Form(..., max_length=5),
                          character_id: str = Form('', max_length=48),
                          platforms: Annotated[list[str] | None, Form()] = None, consent: bool = Form(False),
                          kind: str = Form('daily', max_length=10), once_date: str = Form('', max_length=10),
                          auto_character: Annotated[bool, Form()] = False):
    from newsflow.character.kling import DEFAULTS, snapshot
    from newsflow.character.registry import CharacterRegistry
    from newsflow.character.schema import CharacterError
    from newsflow.character.topics import TopicStore
    from newsflow.creation.catalog import read_defaults
    from newsflow.scheduler.character_reservation import freeze_character, next_topic
    from newsflow.scheduler.content_workflow import WorkflowError
    from newsflow.video.ai.settings import read_settings
    state = request.app.state
    if not consent or getattr(state.scheduler, 'content_factory', None) is None:
        raise HTTPException(422, '자동 제작 설정을 확인하세요.')
    if not platforms or any(p not in {'instagram','youtube','tiktok'} for p in platforms):
        raise HTTPException(422, '게시 초안 플랫폼을 선택하세요.')
    video = read_settings(state.sessions)
    if video.provider != 'higgsfield' or not video.approved or video.currency != 'USD' or video.job_limit <= 0:
        raise HTTPException(422, '영상 공급사와 작업당 한도를 확인하세요.')
    try:
        registry = CharacterRegistry(state.config.data_dir,state.image_studio)
        image_selection = None
        if auto_character:
            frozen = None
            image_selection = read_defaults(state.sessions,'image')
            owner = state.image_studio.generation.owner
            if not owner.ready.account_scope() or not owner.ready.standing_limit() or not owner.ready(image_selection)['modelVerified']:
                raise WorkflowError('OpenAI 이미지 모델 연결과 작업 한도를 확인하세요.')
        else:
            frozen = freeze_character(registry,character_id)
            next_topic(TopicStore(state.config.data_dir),state.character,character_id)
        from newsflow.db.models import AppSetting
        with state.sessions() as session:
            has_saved = session.get(AppSetting,'creation_character_defaults') is not None
        saved = read_defaults(state.sessions,'character') if has_saved else None
        chosen = ({**DEFAULTS,'video_model':saved['video_model'],'script_model':saved['script_model']}
                  if saved is not None else dict(DEFAULTS))
        settings = snapshot(chosen)
        identifier = state.scheduler.save_character_shorts(local_time=local_time,platforms=platforms,
            limit=str(video.job_limit),character=frozen,settings=settings,authorized=True,
            kind=kind,once_date=once_date or None,automatic_duration=True,
            automatic_character=auto_character,image_selection=image_selection)
        state.scheduler.change(identifier,1,'enable')
    except (WorkflowError, CharacterError, ValueError, ScheduleError) as exc:
        raise HTTPException(422,str(exc)) from None
    return JSONResponse({'id':identifier,'status':'active','published':False})


@router.post('/api/schedules/news-shorts')
def save_news_shorts(request: Request, local_time: str = Form(..., max_length=5),
                     platforms: Annotated[list[str] | None, Form()] = None, consent: bool = Form(False)):
    """Reserve daily generation and local review drafts, without starting provider work."""
    from newsflow.creation.catalog import news_video_default
    from newsflow.easy_setup import preview_preferences
    from newsflow.intelligence.settings import read_studio_settings
    from newsflow.video.ai.production import model_ready
    from newsflow.video.ai.settings import find_model, read_settings
    from newsflow.video.elevenlabs_tts import settings as voice_settings
    state = request.app.state
    if not consent or getattr(state.scheduler, 'content_factory', None) is None:
        raise HTTPException(422, '자동 제작 범위와 공급사 설정을 확인하세요.')
    if not platforms or any(p not in {'instagram', 'youtube', 'tiktok'} for p in platforms):
        raise HTTPException(422, '검토 초안을 만들 플랫폼을 선택하세요.')
    analysis, video = read_studio_settings(state.sessions), read_settings(state.sessions)
    model, voice = news_video_default(state.sessions), preview_preferences(state.sessions)[0]
    tts = voice_settings(state.sessions)
    if analysis['provider'] not in {'openai', 'claude_api'}:
        raise HTTPException(422, '설정에서 뉴스 분석 API를 선택하세요.')
    if video.provider != 'higgsfield' or not video.approved or video.currency != 'USD' or video.job_limit <= 0 or not model_ready(find_model(state.sessions, model)):
        raise HTTPException(422, '영상 공급사와 모델, 작업당 한도를 확인하세요.')
    if voice != 'elevenlabs' or not tts['enabled'] or not tts['voice_id']:
        raise HTTPException(422, 'ElevenLabs 음성 설정을 확인하세요.')
    try:
        identifier = state.scheduler.save_news_shorts(name='AI 뉴스 쇼츠', kind='daily', local_time=local_time,
            weekdays=[], once_date=None, platforms=platforms, limit=str(video.job_limit),
            analysis_provider=analysis['provider'], analysis_model=analysis['model'],
            video_model=model, voice=voice, authorized=True)
        state.scheduler.change(identifier, 1, 'enable')
    except ScheduleError as exc:
        raise HTTPException(422, str(exc)) from None
    return JSONResponse({'id': identifier, 'status': 'active', 'published': False})


from collections import OrderedDict
from secrets import token_urlsafe
from threading import Lock
from time import monotonic

_trend_reviews = OrderedDict()
_trend_review_lock = Lock()


def _review_trend_start(binding, preview, token):
    """Issue a ten-minute, single-use approval for these exact inputs."""
    with _trend_review_lock:
        now = monotonic()
        while _trend_reviews and next(iter(_trend_reviews.values()))[0] <= now:
            _trend_reviews.popitem(last=False)
        if preview:
            if len(_trend_reviews) >= 256:
                _trend_reviews.popitem(last=False)
            token = token_urlsafe(32)
            _trend_reviews[token] = (now + 600, binding)
            return token
        saved = _trend_reviews.pop(token, None)
        if not saved or saved[1] != binding:
            raise HTTPException(409, '제작 설정이 바뀌었거나 견적이 만료됐습니다. 비용을 다시 확인하세요.')


@router.get('/api/trend/art-styles')
def trend_art_styles(request: Request, run_id: str = ''):
    from newsflow.trend.storage import ART_STYLES, completed_style_source
    data = {'styles': [{'id': k, 'label': v[0]} for k, v in ART_STYLES.items()]}
    if run_id:
        try:
            with request.app.state.sessions() as session:
                _, result = completed_style_source(session, run_id)
            data['current'] = result['story']['visual_style']
            data['current_id'] = next((key for key, (_, prompt) in ART_STYLES.items() if prompt == data['current']), '')
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    return JSONResponse(data, headers={'Cache-Control': 'no-store'})


@router.post('/api/schedules/trend-shorts')
def save_trend_shorts(request: Request, topic: str = Form(..., min_length=1, max_length=120),
                      local_time: str = Form(..., max_length=5),
                      platforms: Annotated[list[str] | None, Form()] = None, consent: bool = Form(False),
                      run_once: Annotated[bool, Form()] = False, reference_video_id: str = Form('', max_length=11),
                      narration_enabled: bool = Form(True), preview_only: Annotated[bool, Form()] = False,
                      review_token: Annotated[str, Form(max_length=128)] = '',
                      art_style: Annotated[str, Form(max_length=32)] = '',
                      restyle_source: Annotated[str, Form(max_length=32)] = '',
                      auto_narrator: Annotated[bool, Form()] = False):
    """Save a daily reservation or a single near-term run; no provider call here."""
    from sqlalchemy import select
    from newsflow.db.models import PlatformAccount
    from newsflow.easy_setup import preview_preferences
    from newsflow.intelligence.settings import read_studio_settings
    from newsflow.video.ai.production import model_ready
    from newsflow.video.ai.settings import find_model, read_settings
    from newsflow.video.elevenlabs_tts import settings as voice_settings
    from newsflow.creation.catalog import read_defaults as read_creation_defaults
    from newsflow.creation.feed_readiness import FeedReadiness
    from newsflow.character.kling import DEFAULTS as CHARACTER_DEFAULTS, K3, snapshot as video_snapshot
    from newsflow.video_models.catalog import CATALOG
    state = request.app.state
    from newsflow.trend.storage import ART_STYLES, completed_style_source
    if art_style and art_style not in ART_STYLES:
        raise HTTPException(422, '사용할 그림체를 선택하세요.')
    original = None
    if restyle_source:
        if not run_once:
            raise HTTPException(422, '재생성은 한 번 실행으로 요청하세요.')
        try:
            with state.sessions() as session:
                original, result = completed_style_source(session, restyle_source)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        topic = result['story']['title']
        reference_video_id = original.get('reference_video_id', '')
        narration_enabled = result.get('narration_enabled', True)
        platforms = original['platforms']
    if preview_only and not run_once:
        raise HTTPException(422, '이번 제작에 대한 견적을 요청하세요.')
    if (not consent and not (run_once and preview_only)) or getattr(state.scheduler, 'content_factory', None) is None or not topic.strip():
        raise HTTPException(422, '자동 제작 설정과 주제를 확인하세요.')
    if not platforms or any(p not in {'instagram', 'youtube', 'tiktok'} for p in platforms):
        raise HTTPException(422, '게시 초안 플랫폼을 선택하세요.')
    if getattr(state, 'trend_youtube_access', None) is None:
        raise HTTPException(422, '유튜브 연결을 확인하세요.')
    with state.sessions() as session:
        query = select(PlatformAccount).where(PlatformAccount.platform == 'youtube',
            PlatformAccount.status == 'connected', PlatformAccount.api_ready.is_(True))
        if original:
            query = query.where(PlatformAccount.id == original['youtube_account_id'])
        account = session.scalar(query.order_by(PlatformAccount.id))
        account_id = account.id if account else None
    if not account_id:
        raise HTTPException(422, '유튜브 계정을 먼저 연결하세요.')
    analysis, video = read_studio_settings(state.sessions), read_settings(state.sessions)
    model, voice = trend_video_model(state.sessions), preview_preferences(state.sessions)[0]
    tts = voice_settings(state.sessions)
    chosen_voice = tts['voice_id'] if narration_enabled else None
    choices = {}
    if original and original.get('narrator_choices'):
        chosen_voice = result.get('narration_voice_id') or chosen_voice
    elif auto_narrator and narration_enabled and not original:
        from newsflow.trend.narrator import voice_choices
        catalog = getattr(state, 'eleven_voice_catalog', None)
        choices = voice_choices(catalog.cached()['voices'], chosen_voice) if catalog else {}
    if original and not original.get('narrator_choices') and narration_enabled and original.get('narration_voice_id') not in (None, tts['voice_id']):
        raise HTTPException(422, '원본 내레이션 목소리를 선택한 뒤 재생성하세요.')
    if analysis['provider'] not in {'openai', 'claude_api'}:
        raise HTTPException(422, '스토리 생성 API를 확인하세요.')
    if video.provider != 'higgsfield' or not video.approved or video.currency != 'USD' or video.job_limit <= 0 or not model_ready(find_model(state.sessions, model)):
        raise HTTPException(422, '영상 공급사와 모델, 작업당 한도를 확인하세요.')
    if narration_enabled and (voice != 'elevenlabs' or not tts['enabled'] or not tts['voice_id']):
        raise HTTPException(422, 'ElevenLabs 음성 설정을 확인하세요.')
    if getattr(state, 'trend_image_video_access', None) is None:
        raise HTTPException(422, '장면 이미지 기반 영상 연결을 확인하세요.')
    try:
        image_selection = {**read_creation_defaults(state.sessions, 'image'), 'size': '864x1536'}
        readiness = FeedReadiness(state)
        if not readiness(image_selection)['generationEnabled'] or not readiness.standing_limit():
            raise ValueError('OpenAI 이미지 모델 연결과 작업 한도를 확인하세요.')
        image_model = CATALOG.model(K3)
        if (not image_model or not image_model['enabled'] or not image_model['reference_image']
                or not image_model['audio']['native']):
            raise ValueError('장면 소리를 지원하는 이미지 기반 영상 모델을 확인하세요.')
        image_video_settings = video_snapshot({**CHARACTER_DEFAULTS, 'video_model': K3,
            'native_resolution': image_model['default_resolution'], 'clip_seconds': 5,
            'duration': 30, 'sound': 'on'}, precise=True)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from None
    kind, once_date = 'daily', None
    if run_once:
        from newsflow.character.kling import as_generation
        from newsflow.video_models.catalog import estimate as estimate_video
        settings = as_generation(image_video_settings)
        seconds = result['story']['duration_seconds'] if original else None
        minimum = estimate_video(settings, seconds or 15)['minimum']
        maximum = estimate_video(settings, seconds or 60)['maximum']
        if not minimum or not maximum:
            raise HTTPException(422, '선택한 영상 모델의 예상 단가를 확인할 수 없습니다.')
        from decimal import Decimal
        from newsflow.trend.seedance_extend import PREVIEW_RATE_720P
        # Until the shot plan is reviewed, show the higher of the two published rates.
        maximum = str(max(Decimal(maximum),PREVIEW_RATE_720P * (seconds or 60)))
        summary = dict(reference=reference_video_id, narration=narration_enabled,
                       model=image_model['label']+' · 연속 동작은 Seedance 2.5 영상 연장',
                       minimum=minimum, maximum=maximum, limit=str(video.job_limit), analysis=analysis['model'],
                       image=image_selection['model'], quality=image_selection['quality'],
                       art_style=art_style, restyle_source=restyle_source, seconds=seconds, auto_narrator=auto_narrator)
        binding = (summary, topic.strip(), tuple(platforms), account_id, model, image_selection.copy(),
                   image_video_settings.copy(), analysis['provider'], chosen_voice, choices)
        token = _review_trend_start(binding, preview_only, review_token)
        if preview_only:
            return JSONResponse({**summary, 'review_token': token}, headers={'Cache-Control': 'no-store'})
        from datetime import timedelta
        from newsflow.scheduler.timing import KST
        start = (state.scheduler.clock().astimezone(KST) + timedelta(minutes=1)).replace(second=0, microsecond=0)
        kind, local_time, once_date = 'once', start.strftime('%H:%M'), start.date().isoformat()
    try:
        identifier = state.scheduler.save_trend_shorts(name='트렌드 쇼츠 · ' + topic.strip()[:60], kind=kind,
            local_time=local_time, weekdays=[], once_date=once_date, topic=topic.strip(), platforms=platforms,
            limit=str(video.job_limit), analysis_provider=analysis['provider'], analysis_model=analysis['model'],
            video_model=model, voice=voice if narration_enabled else 'offline-silence', youtube_account_id=account_id, authorized=True,
            reference_video_id=reference_video_id, reference_analysis_enabled=True, reference_audio_enabled=True,
            image_first_enabled=True, image_selection=image_selection, image_first_video_settings=image_video_settings,
            audio_first_enabled=True, creative_candidates_enabled=True, independent_review_enabled=True,
            narration_enabled=narration_enabled, narration_voice_id=chosen_voice, narrator_choices=choices,
            allow_video_extension=True, direct=run_once, art_style=art_style, restyle_source=restyle_source)
        state.scheduler.change(identifier, 1, 'enable')
    except ScheduleError as exc:
        raise HTTPException(422, str(exc)) from None
    return JSONResponse({'id': identifier, 'status': 'active', 'published': False})


@router.post('/api/schedules/news-images')
def save_news_images(request: Request, kind: str = Form('daily'), local_time: str = Form(..., max_length=5),
                     weekdays: Annotated[list[int] | None, Form()] = None, once_date: str = Form('', max_length=10),
                     platforms: Annotated[list[str] | None, Form()] = None, consent: bool = Form(False)):
    """Save one explicit recurring TOP-3 image reservation, with no AI call."""
    from newsflow.creation.feed_readiness import read_image_budget
    from newsflow.intelligence.api_settings import read_api_settings
    from newsflow.intelligence.settings import read_studio_settings
    state = request.app.state
    if consent is not True or getattr(state.scheduler, 'content_factory', None) is None:
        raise HTTPException(422, '자동 제작 범위와 공급사 설정을 확인하세요.')
    if not platforms or any(p not in {'instagram','youtube','tiktok'} for p in platforms):
        raise HTTPException(422, '로컬 검토 초안을 만들 플랫폼을 선택하세요.')
    settings = read_studio_settings(state.sessions)
    if settings['provider'] not in {'openai', 'claude_api'}:
        raise HTTPException(422, '설정에서 뉴스 분석 API를 선택하세요.')
    image_budget = read_image_budget(state.sessions)
    if image_budget is not None:
        cap = image_budget.get('limit') if image_budget.get('approved') else None
    else:
        saved = read_api_settings(state.sessions, 'openai')
        cap = str(saved.request_limit_usd) if saved.approved and saved.request_limit_usd > 0 else None
    if not cap:
        raise HTTPException(422, '설정에서 작업당 한도를 먼저 확인하세요.')
    try:
        identifier = state.scheduler.save_news_images(name='뉴스 TOP 3 이미지',kind=kind,
            local_time=local_time,weekdays=weekdays or [],once_date=once_date or None,
            platforms=platforms, limit=cap, analysis_provider=settings['provider'],
            analysis_model=settings['model'], image_selection=state.top_three_feeds.defaults(), authorized=True)
        state.scheduler.change(identifier, 1, 'enable')
    except ScheduleError as exc:
        raise HTTPException(422, str(exc)) from None
    return JSONResponse({'id':identifier, 'status':'active', 'published':False})


@router.post('/api/schedules/runs/{run_id}/hide-history')
def hide_run_history(request: Request, run_id: str, revision: int = Form(..., ge=1)):
    import re
    if not re.fullmatch(r'[a-f0-9]{32}',run_id): raise HTTPException(404,'예약 실행을 찾지 못했습니다.')
    try: request.app.state.scheduler.hide_run_history(run_id,revision)
    except ScheduleError as exc: raise HTTPException(409,str(exc)) from None
    return JSONResponse({'hidden':True})


@router.post('/api/schedules/runs/{run_id}/recover-character-script')
def recover_character_script(request: Request, run_id: str):
    from newsflow.character.topics import TopicStore
    from newsflow.character.schema import CharacterError
    from newsflow.scheduler.content_workflow import WorkflowError
    import re
    if not re.fullmatch(r'[a-f0-9]{32}',run_id): raise HTTPException(404,'예약 실행을 찾지 못했습니다.')
    try:
        state=request.app.state
        state.scheduler.recover_character_script(run_id,state.character,TopicStore(state.config.data_dir))
    except (WorkflowError,CharacterError,ValueError,OSError):
        raise HTTPException(409,'저장된 대본을 자동으로 이어갈 수 없습니다. 실행 기록을 확인하세요.') from None
    return JSONResponse({'status':'running','providerRetransmitted':False})


@router.get('/schedules', response_class=HTMLResponse)
def schedules(request: Request, edit: str = '', saved: bool = False) -> HTMLResponse:
    context = request.app.state.scheduler.view()
    selected = next((s for s in context['schedules'] if s.id == edit), None)
    if edit and selected is None:
        raise HTTPException(404, '예약을 찾을 수 없습니다.')
    response = page(request, 'schedules.html', active='autopilot', editing=selected, saved=saved,
                    days=['월', '화', '수', '목', '금', '토', '일'], stage_labels=STAGE_LABELS,
                    retryable=RETRYABLE, **context)
    response.headers['Cache-Control'] = 'no-store'
    return response


@router.post('/schedules')
def save(request: Request, name: str = Form(max_length=80), kind: str = Form(max_length=10),
         local_time: str = Form(max_length=5), weekdays: Annotated[list[int] | None, Form()] = None,
         once_date: str = Form('', max_length=10), source: str = Form('sample', max_length=10),
         duration: int = Form(30), platform: str = Form('youtube', max_length=10),
         voice: str = Form('offline-silence', max_length=30), schedule_id: str = Form('', max_length=32),
         revision: int = Form(0, ge=0)) -> RedirectResponse:
    try:
        request.app.state.scheduler.save(name=name, kind=kind, local_time=local_time, weekdays=weekdays or [],
            once_date=once_date or None, source=source, duration=duration, platform=platform, voice=voice,
            schedule_id=schedule_id or None, revision=revision)
    except ScheduleError as exc:
        raise HTTPException(422, str(exc)) from None
    return go('/schedules?saved=true')


@router.post('/schedules/{schedule_id}/state')
def state(request: Request, schedule_id: str, action: str = Form(max_length=10),
          revision: int = Form(ge=1), consent: bool = Form(False)) -> RedirectResponse:
    if action == 'enable' and not consent:
        raise HTTPException(422, '예약 실행 안내를 확인하고 동의해 주세요.')
    try:
        request.app.state.scheduler.change(schedule_id, revision, action)
    except ScheduleError as exc:
        raise HTTPException(409, str(exc)) from None
    return go('/schedules')


@router.post('/schedules/runs/{run_id}/{action}')
def command(request: Request, run_id: str, action: str, revision: int = Form(ge=1),
            premise: str = Form('', max_length=250), cast_terms: str = Form('',max_length=185),
            consent: bool = Form(False), reuse_draft: bool = Form(False), layout: bool = Form(False),
            note: str = Form('',max_length=140), edits: str = Form('',max_length=1000), retake: bool = Form(False)) -> RedirectResponse:
    if action not in {'retry', 'cancel'}:
        raise HTTPException(404, '지원하지 않는 작업입니다.')
    try:
        if retake:
            if action!='retry' or not consent or layout or reuse_draft or note or edits or premise or cast_terms:
                raise HTTPException(422,'확인된 장면만 교정할지 확인하세요.')
            request.app.state.scheduler.retry(run_id,revision,opening_layout_only=True,retake_only=True)
            return JSONResponse({'resumed':True})
        if layout:
            if action != 'retry' or not consent or premise or cast_terms or reuse_draft:
                raise HTTPException(422,'첫 이미지로 장면을 재검사할지 확인하세요.')
            if bool(note) != bool(edits):
                raise HTTPException(422,'기준이 될 소품 위치와 수정할 표현을 함께 입력하세요.')
            request.app.state.scheduler.retry(run_id,revision,opening_layout_only=True,landmark={'note':note,'edits':edits} if note else None)
            return JSONResponse({'resumed':True})
        if reuse_draft:
            if action != 'retry' or not consent or premise or cast_terms:
                raise HTTPException(422, '기존 대본으로 재개할지 확인하세요.')
            request.app.state.scheduler.retry(run_id, revision)
            return JSONResponse({'resumed': True})
        if premise or cast_terms:
            if action != 'retry' or not consent:
                raise HTTPException(422, '수정한 주제와 기존 총 한도를 확인하세요.')
            from newsflow.trend.editorial_recovery import EditorialBrief
            brief = EditorialBrief(premise=premise, cast_terms=[word.strip() for word in cast_terms.split(',')])
            request.app.state.scheduler.retry(run_id, revision, editorial_brief=brief.model_dump())
            if 'application/json' in request.headers.get('accept', ''):
                return JSONResponse({'resumed': True})
            return go('/studio/create/trend')
        getattr(request.app.state.scheduler, action)(run_id, revision)
    except ScheduleError as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError:
        raise HTTPException(422, '수정할 주제와 등장인물을 확인하세요.') from None
    return go('/schedules')


@router.get('/api/trend/runs/{run_id}/remaining-scenes')
def review_remaining_scenes(request: Request, run_id: str, edit_story: bool = False,
                           inspect_clip: bool = False, review_media: bool = False, crop_side: str = 'left'):
    if inspect_clip or review_media:
        from newsflow.db.models import ScheduledRun
        from newsflow.trend.editorial_motion import candidate,local_clip
        from fastapi.responses import FileResponse
        with request.app.state.sessions() as session:
            job=session.get(ScheduledRun,run_id)
            clip=candidate(session,job)
            if not clip:
                from newsflow.trend import editorial_opening
                opening=editorial_opening.candidate(session,job)
                if opening:
                    from fastapi.responses import Response
                    if crop_side not in ('left','right'):
                        raise HTTPException(422,'구도를 확인하세요.')
                    if review_media:
                        raw=editorial_opening.crop(request.app.state.image_studio,opening,crop_side)
                        return Response(raw,media_type='image/png',headers={'Cache-Control':'private, no-store'})
                    return page(request,'trend_review_opening.html',run_id=run_id,item=opening,side=crop_side)
            if not clip:
                raise HTTPException(409,'검토할 영상이 변경되었습니다.')
            try:
                path=local_clip(request.app.state.config.data_dir,run_id,clip)
            except ValueError as exc:
                raise HTTPException(409,str(exc)) from None
            if review_media:
                return FileResponse(path,media_type='video/mp4',headers={'Cache-Control':'private, no-store'})
            return page(request,'trend_review_motion.html',run_id=run_id,clip=clip)
    if edit_story:
        from newsflow.db.models import ScheduledRun
        from newsflow.scheduler.content_workflow import stages_for
        with request.app.state.sessions() as session:
            row = session.get(ScheduledRun, run_id)
            flow = (row.options.get('content_workflow') or {}) if row else {}
            if (not row or row.status != 'failed' or flow.get('mode') != 'trend_shorts'
                    or flow.get('state') != 'authoring_failed' or stages_for(flow)[flow['stage']] != 'candidate_review'):
                raise HTTPException(409, '대본 검사가 중단된 작업을 선택하세요.')
            return page(request, 'trend_recover_story.html', run_id=run_id, revision=row.revision,
                        limit=flow['limit'], reference=row.options['content_authorization']['topic'])
    try:
        review = request.app.state.scheduler.review_failed_scene(run_id)
    except ScheduleError:
        review = None
    from newsflow.db.models import ScheduledRun
    from newsflow.scheduler.content_workflow import stages_for
    from uuid import UUID, uuid5
    editorial = None
    with request.app.state.sessions() as session:
        row = session.get(ScheduledRun, run_id)
        flow = (row.options.get('content_workflow') or {}) if row else {}
        if row and row.status == 'interrupted' and flow.get('mode') == 'trend_shorts':
            from newsflow.trend.opening_layout import funded_result_repair, recover_opening, landmark_revision
            from newsflow.db.models import ProductionSchedule
            from newsflow.scheduler.content_workflow import validate_authorization
            policy = validate_authorization(session.get(ProductionSchedule,row.schedule_id),row)
            layout = recover_opening(session,row,policy,preview=True)
            if layout:
                editorial = {'id':row.id,'revision':row.revision,'layout':layout, 'limit':flow['limit']}
            elif landmark_revision(session,row,policy):
                editorial = {'id':row.id,'revision':row.revision,'landmark':True,'limit':flow['limit']}
            else:
                from newsflow.trend.editorial_motion import candidate
                from newsflow.trend import editorial_opening
                clip_review=candidate(session,row) or editorial_opening.candidate(session,row)
                retake=({'position':clip_review['position'],'review_url':clip_review['review_url'],
                         'detail':'저장된 영상에서 동작이 보이는지 직접 확인할 수 있습니다.'}
                        if clip_review else funded_result_repair(session,row,policy,preview=True))
                if retake:
                    editorial={'id':row.id,'revision':row.revision,'retake':retake,'limit':flow['limit']}
        if (row and row.status == 'failed' and flow.get('mode') == 'trend_shorts'
                and flow.get('state') == 'authoring_failed' and stages_for(flow)[flow['stage']] == 'candidate_review'
                and not session.get(ScheduledRun, uuid5(UUID(row.id), 'new-original-story-v1').hex)):
            editorial = {'id': row.id, 'revision': row.revision, 'limit': flow['limit'],
                         'can_reuse': bool(flow.get('editorial_brief'))}
    return JSONResponse({'review': review, 'editorial': editorial}, headers={'Cache-Control': 'no-store'})


@router.post('/api/trend/runs/{run_id}/remaining-scenes')
def resume_remaining_scenes(request: Request, run_id: str, revision: int = Form(ge=1),
                            binding: str = Form(min_length=64, max_length=64), consent: bool = Form(False),
                            motion_reviewer: str = Form(''), seen_seconds: float = Form(0,ge=0,le=30),
                            review_note: str = Form('',max_length=300), crop_side: str=Form('')):
    if motion_reviewer:
        from newsflow.db.models import ScheduledRun,ProductionSchedule
        from newsflow.scheduler.content_workflow import validate_authorization
        from newsflow.trend.editorial_motion import candidate,local_clip,confirm
        with request.app.state.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            job=session.get(ScheduledRun,run_id)
            if crop_side:
                from newsflow.trend import editorial_opening
                item=editorial_opening.candidate(session,job)
                if not consent or not item or item['revision']!=revision or item['sha256']!=binding or crop_side not in ('left','right'):
                    raise HTTPException(409,'검토할 시작 화면 또는 동의가 변경되었습니다.')
                try:
                    validate_authorization(session.get(ProductionSchedule,job.schedule_id),job)
                    editorial_opening.confirm(session,job,item,request.app.state.image_studio,motion_reviewer,review_note,crop_side)
                except ValueError as exc:
                    raise HTTPException(422,str(exc)) from None
                return go('/studio/create/trend')
            clip=candidate(session,job)
            if not consent or not clip or clip['revision']!=revision or clip['sha256']!=binding:
                raise HTTPException(409,'검토할 영상 또는 동의 상태가 변경되었습니다.')
            try:
                validate_authorization(session.get(ProductionSchedule,job.schedule_id),job)
                local_clip(request.app.state.config.data_dir,run_id,clip)
                confirm(session,job,clip,motion_reviewer,seen_seconds,review_note)
            except ValueError as exc:
                raise HTTPException(422,str(exc)) from None
        return go('/studio/create/trend')
    if not consent:
        raise HTTPException(422, '남은 장면의 제작 비용을 확인하세요.')
    try:
        request.app.state.scheduler.review_failed_scene(run_id, revision=revision, consent=True, binding=binding)
    except ScheduleError as exc:
        raise HTTPException(409, str(exc)) from None
    return JSONResponse({'resumed': True})
