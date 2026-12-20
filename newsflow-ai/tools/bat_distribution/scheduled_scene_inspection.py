"""Per-scene visual checks within the active scheduled video operation."""
from copy import deepcopy
from hashlib import sha256
import json
import subprocess
from pathlib import Path

from newsflow.db.models import AppSetting, ScheduledRun
from newsflow.intelligence.provider import Options
from newsflow.scheduler.content_workflow import active_trend_run, amount
from newsflow.trend import keyframe_journal, scene_video_journal
from newsflow.trend.scene_inspection import InspectionRequired, Verdict, INSTRUCTION, OPENING_INSTRUCTION, evidence, request_key
from newsflow.trend.scene_inspection import (CONTINUATION_INSTRUCTION, motion_uncertain, inspections_fund_one_more, detail_is_funded)
from newsflow.trend.scene_inspection import DIRECTION_REVIEW_IDS, small_opening_detail
from newsflow.trend.scene_inspection import opening_schema, SPATIAL_INSTRUCTION
from newsflow.trend.opening_layout import inspection_attempt, landmark_revision, recover_opening, release_completed_images, shooting_view
from .character_authoring import _REQUEST
from .scheduled_trend_image_authority import trend_identity_reference


class RepairQueued(Exception):
    """The next scheduler tick will use the corrected image job."""


def repair_prompt(plan, position, correction, has_previous):
    scene = plan['story']['scenes'][position]
    direction = plan['directions']['scenes'][position]
    data = {k: direction.get(k) for k in ('start_state','environment','set_id','recurring_prop')}
    data.update(visual=scene['visual'], end_state=direction.get('end_state'), style=plan['story']['visual_style'],
                cast=plan['story'].get('cast', []), staging_correction=correction)
    if has_previous:
        data['previous_end'] = plan['directions']['scenes'][position-1]['end_state']
    # Prioritize the current moment and the correction if a large cast was supplied.
    cast = data.pop('cast')
    text = ('Create ONE opening still before the action. Show where the subject stands, what holds it '
            'and the clear route past solid obstacles. For a threshold crossing, compose the starting '
            'position so moving forward leads into the destination in end_state. Keep its identity and markings. '
            + ('The LAST reference is the preceding shot end: preserve positions and contact. ' if has_previous else '')
            + 'Other references establish appearance only. Use tools only as specified by the scene action. '
              'A handheld accessory in a portrait is optional. Scene data:\n' + json.dumps(data, ensure_ascii=False))
    if cast:
        from newsflow.trend.scene_continuity import identity_appearance
        profiles=[dict(person,appearance=identity_appearance(person.get('appearance'))) for person in cast]
        text += '\nCast: '+json.dumps(profiles,ensure_ascii=False)
    return text[:4000]


def previous_location(plan, position):
    if position == 0:
        return False
    directions = plan['directions']['scenes']
    return (directions[position]['set_id'] == directions[position-1]['set_id']
            and plan['story']['scenes'][position].get('location_link') not in ('time_jump','new_place'))


def fund_next_correction(prepared, video, images, videos, plan, position, *, direction_only=False):
    """Keep past quotes and the outstanding footage covered before transferring unused funds."""
    if (video['video_reserve_usd'] != videos['limit'] or prepared['video_reserve_usd'] != videos['limit']
            or video['image_reserve_usd'] != images['limit'] or prepared['image_reserve_usd'] != images['limit']):
        raise InspectionRequired('현재 작품의 견적 기록이 달라졌습니다.')
    img = 0 if direction_only else amount(prepared['scene_repair_image_usd'])
    inspections = 2 * amount(prepared['scene_inspection_unit_usd'])
    available = amount(videos['limit']) - img - inspections
    committed = 0
    rates = []
    for row, shot in zip(videos['scenes'],plan['scenes'],strict=True):
        for entry in [*row.get('attempts', []), row]:
            if entry.get('quote_usd'):
                price = amount(entry['quote_usd'])
                rates.append(price / shot['seconds'])
                committed += price
    seconds_left = sum(shot['seconds'] for shot in plan['scenes'][position:])
    if not rates or available < committed + max(rates)*seconds_left:
        raise InspectionRequired(f'{position+1}번 장면 교정에 필요한 추가 견적을 확인하세요.')
    videos['limit'] = video['video_reserve_usd'] = prepared['video_reserve_usd'] = str(available)
    images['limit'] = video['image_reserve_usd'] = prepared['image_reserve_usd'] = str(amount(images['limit']) + img)
    prepared['visual_review_reserve_usd'] = str(amount(prepared['visual_review_reserve_usd']) + inspections)


def schedule_repair(sessions, ctx, position, phase, receipt, verdict, *, direction_only=False, image_detail=None):
    run, plan = ctx['run_id'], ctx['plan']
    with sessions.begin() as session:
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        vr = session.get(AppSetting, scene_video_journal._key(run))
        ir = session.get(AppSetting, keyframe_journal._key(run))
        videos, images = json.loads(vr.value), json.loads(ir.value)
        if not videos['plan_hash'] == images['plan_hash'] == keyframe_journal._plan_hash(plan):
            raise InspectionRequired('장면 계획이 변경됐습니다.')
        row, image = videos['scenes'][position], images['scenes'][position]
        attempt = inspection_attempt(image)
        if phase == 'opening' and image_detail and image == ctx['images']['scenes'][position] and image.get('sha256') == receipt['sha256']:
            from newsflow.trend.opening_layout import queue_still_detail
            if queue_still_detail(session,run,ctx['policy'],ctx['prepared'],plan,ir,images,videos,position):
                return
        if (phase == 'opening' and direction_only and verdict.result == 'repair'
                and attempt in DIRECTION_REVIEW_IDS[1:-1] and image == ctx['images']['scenes'][position]
                and row['state'] == 'pending' and not row.get('provider_request_id') and not row.get('attempts')
                and all(v['state'] == 'pending' and not v.get('provider_request_id') for v in videos['scenes'][position+1:])):
            # A new director note on a usable frame needs only another inspection.
            # Bind it to the saved judgement. Never use an unconfirmed request as credit.
            notes = (verdict.correction or '').strip()
            prior = (image.get('staging_correction') or '').strip()
            review_id = request_key(run,'opening',position,attempt)
            saved = session.get(AppSetting, 'trend.check:'+review_id)
            audit = json.loads(saved.value) if saved else {}
            refinement = image.get('direction_refinement') or {}
            used_notes = [prior, refinement.get('previous', '')]
            receipts = [('opening', i) for i in DIRECTION_REVIEW_IDS[:DIRECTION_REVIEW_IDS.index(attempt)+1]]
            if (notes and ' '.join(notes.split()) not in {' '.join(s.split()) for s in used_notes}
                    and audit.get('file') == receipt['sha256'] and audit.get('plan') == images['plan_hash']
                    and audit.get('verdict') == verdict.model_dump()
                    and inspections_fund_one_more(session, run, position, receipts,
                                                  amount(ctx['prepared']['scene_inspection_unit_usd']), ctx['policy'])):
                image['direction_refinement'] = (dict(refinement,second_review=review_id,second_note=prior)
                                                 if refinement else {'previous':prior,'review':review_id})
                image['staging_correction'] = notes
                ir.value = json.dumps(images,ensure_ascii=False)
                return
        if (image.get('staging_correction') or image.get('repair_prompt') or image.get('recheck_cast_prop')
                or any(v['state'] != 'pending' for v in videos['scenes'][position+1:])
                or (phase == 'result' and (row['state'] != 'downloaded' or row['sha256'] != receipt['sha256']))
                or (phase == 'opening' and row['state'] not in ('pending','quoted'))):
            reason = '자동 수정 3회 후 재검토' if attempt in (3,DIRECTION_REVIEW_IDS[-1]) else '재검토'
            raise InspectionRequired(f"{position+1}번 장면 {reason} · {verdict.observation}")
        if any(item.get('staging_correction') or item.get('repair_prompt') or item.get('recheck_cast_prop')
               for item in images['scenes']):
            job = session.get(ScheduledRun,run)
            options = deepcopy(job.options)
            flow = options['content_workflow']
            artifacts = flow['artifacts']
            if (job.status != 'running' or flow['state'] != 'ready' or artifacts['video'] != ctx['video_artifact']
                    or artifacts['prepare_video'] != ctx['prepared'] or artifacts['video']['image_first_run_id'] != run):
                raise InspectionRequired('교정할 작품의 실행 상태가 변경됐습니다.')
            try:
                fund_next_correction(artifacts['prepare_video'], artifacts['video'],images,videos,plan,position,direction_only=direction_only)
            except InspectionRequired as exc:
                if not release_completed_images(session,run,ctx.get('policy',{}),artifacts['prepare_video'],artifacts['video'],images,videos):
                    raise InspectionRequired(f'{exc} {verdict.observation}') from exc
                fund_next_correction(artifacts['prepare_video'],artifacts['video'],images,videos,plan,position,direction_only=direction_only)
            job.options = options
            job.revision += 1
        if phase == 'result':
            scene_video_journal.prepare_retake(row,position)
        if direction_only:
            image['staging_correction'] = verdict.correction
        else:
            original = dict(image)
            image.clear()
            if original.get('opening_layout'):
                image['opening_layout'] = original['opening_layout']
            if original.get('layout_edits'):
                image['layout_edits'] = original['layout_edits']
            image.update(position=position, image_role='start', state='pending', original=original,
                         staging_correction=verdict.correction or verdict.observation,
                         repair_prompt=repair_prompt(plan,position,verdict.correction or verdict.observation,
                                                     previous_location(plan,position)),
                         reserve=ctx['prepared']['scene_repair_image_usd'])
        ir.value, vr.value = json.dumps(images,ensure_ascii=False), json.dumps(videos,ensure_ascii=False)


def archive_rejected(folder, run, position, row):
    if row['state'] not in ('pending','quoted') or not row.get('attempts'):
        return
    old = row['attempts'][-1]
    if old.get('state') != 'downloaded':
        return
    from newsflow.trend.continuity_frame import _digest
    name = f'trend-{run}-scene-{position:03}.mp4'
    if old['filename'] != name:
        raise InspectionRequired('이전 장면 파일 기록을 확인하세요.')
    path = folder/name
    target = folder/f'rejected-{position:03}-{old["sha256"]}.mp4'
    if path.is_symlink() or target.is_symlink() or path.is_junction() or target.is_junction():
        raise InspectionRequired('이전 장면 파일 경로를 확인하세요.')
    if target.is_file() and _digest(target) == old['sha256'] and not path.exists():
        return
    if target.exists() or not path.is_file() or _digest(path) != old['sha256']:
        raise InspectionRequired('이전 장면 원본을 확인하세요.')
    path.rename(target)


def inspector(access, ctx, folder):
    app, run, plan = access.app, ctx['run_id'], ctx['plan']
    prepared = ctx['prepared']
    unit = amount(prepared['scene_inspection_unit_usd'])
    if not 0 < unit*(2*len(plan['scenes'])+2) <= amount(prepared['visual_review_reserve_usd']):
        raise InspectionRequired('장면 검사 비용 기록을 확인하세요.')

    def inspect(phase, position, receipt, previous, *, uncertainty=None):
        access.active()
        image = ctx['images']['scenes'][position]
        attempt = inspection_attempt(image)
        request = request_key(run,phase,position,attempt)
        key = 'trend.check:'+request
        binding = {'plan':keyframe_journal._plan_hash(plan), 'file':receipt['sha256'],
                   'prior':previous['sha256'] if previous else None}
        opening_review = phase=='opening' and prepared.get('shooting_preflight') is True
        continuation = bool(opening_review and previous and position==ctx.get('position') and ctx.get('extension_settings'))
        spatial = opening_review and prepared.get('spatial_preflight') is True
        schema = opening_schema(spatial=spatial,continuation=continuation) if opening_review else Verdict
        instruction = CONTINUATION_INSTRUCTION if continuation else OPENING_INSTRUCTION if opening_review else INSTRUCTION
        if opening_review:
            if spatial:
                instruction += SPATIAL_INSTRUCTION
                binding['spatial_preflight'] = True
            from newsflow.trend.scene_video_journal import payload_hash
            binding['shooting_settings'] = payload_hash(ctx['preview_settings'])
            if continuation:
                binding['extension_settings'] = payload_hash(ctx['extension_settings'])
        stage = {'opening':'동선·마지막 구도' if spatial else '시작 이미지', 'result':'촬영 결과','detail':'동작 구간 추가 검수'}[phase]
        label = f'{position+1}번 장면 {stage}'
        if phase == 'opening' and attempt:
            count = DIRECTION_REVIEW_IDS.index(attempt) if attempt in DIRECTION_REVIEW_IDS else attempt
            label += f' · 자동 수정 {count}/3회 재검수'
        if phase == 'detail' and (not uncertainty or prepared.get('motion_detail_enabled') is not True):
            raise InspectionRequired(label+' · 최초 검사 기록이 필요합니다.')
        with app.state.sessions() as session:
            if opening_review and image.get('editorial_crop'):
                from newsflow.trend.editorial_opening import approved
                if approved(session,run,position,image,receipt['sha256'],binding['plan'],binding['prior']):
                    ctx['inspected_frame']=receipt['sha256']
                    ctx['extend_clip_sha256']=None
                    return
                raise InspectionRequired(label+' · 저장한 편집 구도와 촬영 입력이 다릅니다.')
            stored = session.get(AppSetting,key)
            record = json.loads(stored.value) if stored else None
            if phase == 'detail' and record is None and not detail_is_funded(
                    session,run,position,attempt,unit,ctx['policy']):
                raise InspectionRequired(f'{label} · {uncertainty} · 남은 검사 비용을 확인하세요.')
        if record is None:
            from newsflow.scheduler.content_runner import _set_status
            _set_status(app.state.sessions, run, 'running', f'장면 검수 · {label} 확인 중 ({position+1}/{len(plan["scenes"])})')
            try:
                references = trend_identity_reference(app, run, position, appearance_only=True) or []
                if isinstance(references,bytes):
                    references = [references]
                opening = None
                if phase in ('result','detail'):
                    with app.state.sessions() as session:
                        opened = session.get(AppSetting,'trend.check:'+request_key(run,'opening',position,attempt))
                        if not opened:
                            raise InspectionRequired(label+' · 시작 이미지 검사 기록을 확인하세요.')
                        source = json.loads(opened.value)
                    if image.get('editorial_crop'):
                        from newsflow.trend.editorial_opening import approved
                        with app.state.sessions() as session:
                            approved_crop=approved(session,run,position,image,image.get('sha256'),binding['plan'],binding['prior'])
                    else:
                        approved_crop=False
                    if not approved_crop and source.get('verdict',{}).get('result') != 'pass':
                        raise InspectionRequired(label+' · 시작 이미지가 확정되지 않았습니다.')
                    if image.get('state') == 'success':
                        path = app.state.image_studio.asset(image['asset'])
                        opening = path.read_bytes()
                    elif previous:
                        from newsflow.trend.scene_inspection import last_image
                        opening = last_image(previous, app.state.video.engine.ffmpeg, folder)
                    if not opening or sha256(opening).hexdigest() != (image['sha256'] if approved_crop else source['file']):
                        raise InspectionRequired(label+' · 시작 이미지가 변경됐습니다.')
                directed = shooting_view(plan,ctx['images']['scenes'])
                shot = directed['scenes'][position]
                board = evidence(phase=phase, receipt=receipt, prior=previous, references=references, seconds=shot['seconds'],
                                 beat=shot.get('timed_beat'), ffmpeg=app.state.video.engine.ffmpeg, folder=folder, opening=opening,
                                 inspect_handoff=opening_review and shot.get('connection')=='continue',
                                 detail_reason=((image.get('direction_refinement') or {}).get('still_detail') if opening_review else uncertainty))
                payload = {'phase':phase,'scene_number':position+1,'direction':directed['directions']['scenes'][position],
                           'story_scene':directed['story']['scenes'][position], 'timed_beat':shot.get('timed_beat'),
                           'previous_end':directed['scenes'][position-1]['end_state'] if previous else None,
                           'image_sha256':sha256(board).hexdigest()}
                if phase in ('result','detail'):
                    if image.get('editorial_crop') and approved_crop:
                        payload['editor_reviewed_staging']=image['staging_correction']
                    from newsflow.trend.identity_selection import _mentions
                    from newsflow.trend.scene_continuity import identity_appearance
                    payload['cast_identity'] = {m['name']:identity_appearance(m['appearance'])
                        for m in directed['story'].get('cast') or [] if _mentions(m['name'],payload['story_scene']['visual'])}
                if image.get('opening_layout'):
                    payload['approved_shooting_layout'] = {
                        'blocking': image['opening_layout'],
                        'scope': 'Update incidental lateral staging to the actual opening. This applies to the remaining same-place shots. Keep physical route, identities, props, hand use, spoken words and story outcome. Reject a conflict affecting action or meaning.',
                    }
                if opening_review:
                    if image.get('direction_refinement'):
                        history = image['direction_refinement']
                        if history.get('still_detail'):
                            payload['opening_detail'] = {'finding':history['still_detail'], 'evidence':'Four labelled panels are crops of the same opening image. Count actors and props in FULL OPENING only. Examine the held object at native detail in LEFT/RIGHT DETAIL. Confirm or reject the actual detail from visible pixels.'}
                        payload['direction_revision'] = {
                            'previous_notes': [note for note in (history['previous'],history.get('second_note')) if note],
                            'current_note': image['staging_correction']}
                    if position==0 and attempt==2 and not image.get('recheck_cast_prop'):
                        payload['blocking_revision_source']=[
                            {'visual':s['visual'],'movement':s['movement']} for s in plan['story']['scenes']]
                    next_pos = position+1
                    next_scene = None
                    if next_pos < len(plan['scenes']):
                        following = directed['story']['scenes'][next_pos]
                        next_scene = {'start':directed['directions']['scenes'][next_pos]['start_state'],
                                      'visual':following['visual'],'location_link':following.get('location_link'),
                                      'connection':plan['scenes'][next_pos]['connection']}
                        if (following.get('location_link') in ('new_place','time_jump')
                                and next_scene['connection']=='cut'):
                            next_scene={'connection':'cut','location_link':following['location_link'],
                                        'handoff':'Independent cut. The next shot establishes its own setting and objects. '
                                                  'Assess only the current shot ending against its own script.'}
                    measured = (plan.get('audio_timing') or {}).get('scenes') or []
                    payload.update(shooting_settings=ctx['preview_settings'],next_scene=next_scene,
                                   clip_seconds=shot['seconds'],
                                   edited_seconds=measured[position]['render_seconds'] if measured else shot['seconds'])
                if continuation:
                    payload['extension_settings'] = ctx['extension_settings']
                    payload['preceding_movement'] = directed['story']['scenes'][position-1]['movement']
                if uncertainty:
                    payload['first_review_uncertainty'] = uncertainty
            except InspectionRequired:
                raise
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                raise InspectionRequired(label+' · 참조 이미지 또는 영상 표본을 준비하지 못했습니다.') from exc
            with app.state.sessions.begin() as session:
                session.connection().exec_driver_sql('BEGIN IMMEDIATE')
                if session.get(AppSetting,key):
                    raise InspectionRequired(label+' · 기존 검사 접수 기록을 확인하세요.')
                if phase != 'opening' or attempt:
                    from newsflow.trend.scene_inspection import check_corrective_call_limit
                    check_corrective_call_limit(session,run,position,phase)
                session.add(AppSetting(key=key,value=json.dumps(binding)))
            policy = ctx['policy']
            scope = {'opening_review':opening_review,'continuation_review':continuation,'spatial_preflight':spatial,'owner':app.state.character._character_authoring_connection, 'action':'trend_scene_inspection',
                     'model':policy['analysis_model'], 'request_id':request, 'payload':deepcopy(payload),
                     'limit':str(unit), 'visual_image_sha256':payload['image_sha256']}
            run_token = active_trend_run.set(run)
            token = _REQUEST.set(scope)
            try:
                result = app.state.character_authoring.generate(instruction,payload,schema,
                    Options(model=policy['analysis_model'],max_tokens=prepared['visual_review_output_tokens'],timeout=120),
                    provider=policy['analysis_provider'],request_id=request,consent=True,image_bytes=board,
                    kind='script',max_reserved_usd=str(unit))
                review = schema.model_validate(result)
                verdict = review.decision() if opening_review else review
                record = dict(binding,verdict=verdict.model_dump())
                if opening_review:
                    record['opening_review'] = review.model_dump()
                with app.state.sessions.begin() as session:
                    session.get(AppSetting,key).value=json.dumps(record,ensure_ascii=False)
            except Exception as exc:
                failure = getattr(app.state.character_authoring,'last_failure',None)
                description = '검사 응답을 확인하지 못했습니다. 기존 요청 기록을 보존했습니다.'
                if isinstance(failure,dict) and failure.get('response_received') is True:
                    from pydantic import ValidationError
                    candidate=getattr(app.state.character_authoring,'last_candidate',None)
                    fields=[]
                    if isinstance(candidate,dict):
                        try:
                            schema.model_validate(candidate)
                        except ValidationError as error:
                            fields=[{'field':str(e['loc'][0]),'reason':e['type']} for e in error.errors(include_input=False)
                                    if e['loc'] and e['loc'][0] in schema.model_fields][:8]
                    diagnostic={'response_received':True,'validation':fields}
                    with app.state.sessions.begin() as session:
                        item=session.get(AppSetting,key)
                        if item and json.loads(item.value)==binding:
                            item.value=json.dumps(dict(binding,response_diagnostic=diagnostic),ensure_ascii=False)
                    if fields:
                        description='검수 응답의 '+', '.join(dict.fromkeys(v['field'] for v in fields))+' 항목을 읽지 못했습니다. 보관한 영상을 확인할 수 있습니다.'
                if isinstance(failure,dict) and failure.get('dispatched') is False:
                    description = ('검사 요청 전 비용 또는 사용 권한을 확인해 주세요.' if failure.get('stage')=='budget'
                                   else '검사 요청 전 분석 모델과 이미지 입력 설정을 확인해 주세요.')
                    # Remove only a pre-dispatch claim with no provider reservation so a later
                    # user-initiated resume can run after the configuration has been corrected.
                    from sqlalchemy import select
                    from newsflow.db.models import APIRequestReservation
                    with app.state.sessions.begin() as session:
                        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
                        pending = session.get(AppSetting,key)
                        paid = session.scalar(select(APIRequestReservation.id).where(APIRequestReservation.request_id==request))
                        if pending and json.loads(pending.value)==binding and paid is None:
                            session.delete(pending)
                raise InspectionRequired(label+' · '+description) from exc
            finally:
                _REQUEST.reset(token)
                active_trend_run.reset(run_token)
        if phase=='result' and not record.get('verdict') and all(record.get(k)==value for k,value in binding.items()):
            from newsflow.trend.editorial_motion import reviewed
            with app.state.sessions() as session:
                if reviewed(session,run,position,attempt,record):
                    return
        if any(record.get(k) != value for k,value in binding.items()) or not record.get('verdict'):
            raise InspectionRequired(label+' · 기존 검사 결과를 확인해 주세요.')
        verdict = Verdict.model_validate(record['verdict'])
        if phase in ('result','detail') and record['verdict']['result']!='pass':
            from newsflow.trend.editorial_motion import reviewed
            with app.state.sessions() as session:
                if reviewed(session,run,position,attempt,record):
                    return
        try:
            assessed = schema.model_validate(record.get('opening_review')) if opening_review else None
        except ValueError as exc:
            raise InspectionRequired(label+' · 저장된 촬영 전 세부 검사를 확인하세요.') from exc
        if assessed and assessed.decision() != verdict:
            raise InspectionRequired(label+' · 저장된 촬영 판단과 세부 검사가 다릅니다.')
        if phase=='result' and prepared.get('motion_detail_enabled') is True and motion_uncertain(record['verdict']):
            return inspect('detail',position,receipt,previous,uncertainty=verdict.observation)
        if verdict.result == 'insufficient':
            if phase == 'detail':
                from newsflow.trend.opening_layout import funded_result_repair
                with app.state.sessions.begin() as session:
                    session.connection().exec_driver_sql('BEGIN IMMEDIATE')
                    job=session.get(ScheduledRun,run)
                    adapted=bool(job and funded_result_repair(session,job,ctx['policy'],from_detail=True))
                    if adapted:
                        job.revision+=1
                if adapted:
                    raise RepairQueued
                raise InspectionRequired(f'{label} · {verdict.observation} · 기존 영상을 보관했습니다.')
        if verdict.result != 'pass':
            if spatial and not verdict.correction:
                raise InspectionRequired(f'{label} · {verdict.observation} · 촬영 전 수정 지시가 필요합니다.')
            if opening_review and position==0 and attempt==2 and not image.get('recheck_cast_prop') and assessed.blocking_proposal:
                with app.state.sessions.begin() as session:
                    session.connection().exec_driver_sql('BEGIN IMMEDIATE')
                    job=session.get(ScheduledRun,run)
                    try:
                        adapted=landmark_revision(session,job,ctx['policy'],from_saved_review=True)
                    except ValueError:
                        adapted=False
                    if adapted:
                        job.revision+=1
                if adapted:
                    raise RepairQueued
            if opening_review and position == 0 and attempt == 1:
                with app.state.sessions.begin() as session:
                    session.connection().exec_driver_sql('BEGIN IMMEDIATE')
                    job = session.get(ScheduledRun,run)
                    adapted = job.status == 'running' and recover_opening(session,job,ctx['policy'])
                    if adapted:
                        job.revision += 1
                if adapted:
                    raise RepairQueued
            schedule_repair(app.state.sessions,ctx,position,'result' if phase=='detail' else phase,receipt,verdict,
                            direction_only=bool(assessed and assessed.direction_only()),
                            image_detail=(assessed.subject_and_props.evidence if small_opening_detail(assessed) else None))
            raise RepairQueued()
        if opening_review and verdict.result == 'pass':
            ctx['inspected_frame'] = receipt['sha256']
            ctx['extend_clip_sha256'] = (previous['sha256'] if continuation and assessed.motion_link=='same_unfinished_action' else None)
    return inspect


def require_reviewed_clips(session, run, flow):
    """Verify both decisions against the exact sequence entering the composer."""
    artifacts = flow['artifacts']
    plan_hash = (artifacts.get('narration_audio') or artifacts['scene_directions'])['plan_hash']
    images = json.loads(session.get(AppSetting,keyframe_journal._key(run)).value)
    videos = json.loads(session.get(AppSetting,scene_video_journal._key(run)).value)
    if not images['plan_hash'] == videos['plan_hash'] == plan_hash or not 2 <= len(videos['scenes']) <= 8:
        raise InspectionRequired('최종 합성할 장면 계획을 확인하세요.')
    prior = None
    for pos,(image,clip) in enumerate(zip(images['scenes'],videos['scenes'],strict=True)):
        attempt = inspection_attempt(image)
        if clip['state'] != 'downloaded' or clip['position'] != pos or image['position'] != pos:
            raise InspectionRequired(f'{pos+1}번 장면 영상이 준비되지 않았습니다.')
        opening = image.get('sha256') if image['state']=='success' else (clip.get('frame_receipt') or {}).get('sha256')
        for phase,digest in [('opening',opening),('result',clip.get('sha256'))]:
            row = session.get(AppSetting,'trend.check:'+request_key(run,phase,pos,attempt))
            data = json.loads(row.value) if row else {}
            def matches(entry):
                return bool(digest and entry.get('file') == digest and entry.get('prior') == prior and entry.get('plan') == plan_hash)
            if phase=='opening' and image.get('editorial_crop') and not clip.get('extension_source_sha256'):
                from newsflow.trend.editorial_opening import approved
                if approved(session,run,pos,image,digest,plan_hash,prior):
                    continue
            if phase=='result' and matches(data) and (not data.get('verdict') or data['verdict'].get('result') in ('repair','insufficient')):
                from newsflow.trend.editorial_motion import reviewed
                if reviewed(session,run,pos,attempt,data):
                    continue
            if (phase == 'result' and matches(data) and motion_uncertain(data.get('verdict',{}))
                    and artifacts.get('prepare_video',{}).get('motion_detail_enabled') is True):
                second = session.get(AppSetting,'trend.check:'+request_key(run,'detail',pos,attempt))
                data = json.loads(second.value) if second else {}
                if matches(data) and motion_uncertain(data.get('verdict',{})):
                    from newsflow.trend.editorial_motion import reviewed
                    if reviewed(session,run,pos,attempt,data):
                        continue
            if phase == 'opening' and artifacts.get('prepare_video',{}).get('shooting_preflight'):
                try:
                    spatial = artifacts['prepare_video'].get('spatial_preflight') is True
                    if spatial and data.get('spatial_preflight') is not True:
                        raise ValueError
                    continuation = 'extension_settings' in data
                    schema = opening_schema(spatial=spatial,continuation=continuation)
                    review = schema.model_validate(data.get('opening_review'))
                    extended = clip.get('extension_source_sha256')
                    if continuation and review.motion_link=='same_unfinished_action':
                        from newsflow.trend.seedance_extend import MODEL
                        if not prior or extended!=prior or clip.get('effective_model')!=MODEL:
                            raise ValueError
                    elif extended or clip.get('effective_model'):
                        raise ValueError
                    fingerprint = data.get('shooting_settings','')
                    if len(fingerprint)!=64 or any(c not in '0123456789abcdef' for c in fingerprint) or review.decision().model_dump()!=data['verdict']:
                        raise ValueError
                except (KeyError, TypeError, ValueError) as exc:
                    raise InspectionRequired(f'{pos+1}번 장면의 촬영 전 검사 기록을 확인하세요.') from exc
            if not matches(data) or data.get('verdict',{}).get('result') != 'pass':
                raise InspectionRequired(f'{pos+1}번 장면의 검사 결과와 합성 원본이 일치하지 않습니다.')
        prior = clip['sha256']
