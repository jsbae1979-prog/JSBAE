"""Replan incidental blocking from a corrected opening, before any footage is ordered."""
from copy import deepcopy
from decimal import Decimal
import json
import re
from uuid import UUID, uuid5

from newsflow.creation.image_pricing import usage_cost
from newsflow.db.models import AppSetting, IntelligenceRun
from newsflow.scheduler.content_workflow import amount, stages_for
from .scene_inspection import request_key


def blocking(image):
    if image.get('recheck_cast_prop'):
        return None  # The retained first correction concerned the portrait, not the shot.
    note = image.get('opening_layout')
    if not note:
        return image.get('staging_correction')
    # The old rejected instruction remains in the first image's history.
    correction = image.get('staging_correction') if not image.get('layout_first') else None
    return note + (' / ' + correction if correction else '')


def still_prompt(image, planned):
    original = revise_text(image.get('repair_prompt') or planned,image.get('layout_edits',[]))
    note = image.get('opening_layout')
    return original if not note else 'Match established blocking: ' + note + '\n' + original


def inspection_attempt(image):
    refinement = image.get('direction_refinement')
    if refinement:
        from .scene_inspection import DIRECTION_REVIEW_IDS
        return DIRECTION_REVIEW_IDS[3 if refinement.get('second_review') else 2]
    if image.get('prop_prompt_corrected'):
        return 3
    if image.get('recheck_cast_prop'):
        return 2
    if image.get('layout_first') and image.get('layout_edits'):
        return 3
    return 2 if image.get('layout_first') else int(bool(image.get('staging_correction') or image.get('repair_prompt')))


def revise_text(value, edits):
    if not edits or not isinstance(value,str):
        return value
    mapping = dict(edits)
    pattern = '|'.join(re.escape(old) for old in sorted(mapping,key=len,reverse=True))
    return re.sub(pattern,lambda match:mapping[match[0]],value)


def shooting_view(plan, images):
    """Only the provider-facing view changes. The original signed plan remains intact."""
    if not any(image.get('layout_edits') for image in images):
        return plan
    view = deepcopy(plan)
    for i,image in enumerate(images):
        edits=image.get('layout_edits')
        if not edits:
            continue
        for row in (view['story']['scenes'][i],view['scenes'][i],view['directions']['scenes'][i]):
            for key,value in row.items():
                if key not in {'dialogue','caption','narration','set_id','location_link','image_role','connection'}:
                    if isinstance(value,str):
                        row[key]=revise_text(value,edits)
                    elif key=='timed_beat' and isinstance(value,dict):
                        row[key]={k:revise_text(v,edits) for k,v in value.items()}
    return view


def landmark_revision(session,job,policy, *, edits=None,note=None,from_saved_review=False):
    """Apply at most one landmark edit from the preceding review or the studio."""
    flow=(job.options or {}).get('content_workflow',{})
    if (job.status!=('running' if from_saved_review else 'interrupted') or flow.get('mode')!='trend_shorts' or flow.get('state')!='ready'
            or stages_for(flow)[flow['stage']]!='wait_video' or amount(flow['reserved'])>amount(policy['limit'])):
        return False
    art=flow['artifacts']
    if not art['prepare_video'].get('opening_layout_replanned') or art['video']['image_first_run_id']!=job.id:
        return False
    ir=session.get(AppSetting,'trend.keyframes:'+job.id)
    vr=session.get(AppSetting,'trend.videos:'+job.id)
    images,videos=json.loads(ir.value),json.loads(vr.value)
    first=images['scenes'][0]
    if (not first.get('layout_first') or first.get('layout_edits')
            or any(s['state']!='pending' or s.get('provider_request_id') or s.get('attempts') for s in videos['scenes'])
            or any(s['state']!='pending' for s in images['scenes'][1:])):
        return False
    receipt=session.get(AppSetting,'trend.check:'+request_key(job.id,'opening',0,2))
    record=json.loads(receipt.value) if receipt else {}
    source=art.get('narration_audio') or art['scene_directions']
    if (record.get('verdict',{}).get('result')!='repair' or record.get('file')!=first['sha256']
            or not record.get('plan')==images['plan_hash']==videos['plan_hash']==source['plan_hash']):
        return False
    if from_saved_review:
        from .scene_inspection import BlockingProposal
        saved = (record.get('opening_review') or {}).get('blocking_proposal')
        if not saved:
            return False
        proposal = BlockingProposal.model_validate(saved)
        note = proposal.landmark
        edits = '\n'.join(edit.original+' => '+edit.replacement for edit in proposal.edits)
    if edits is None:
        return {'limit':policy['limit'],'detail':record['verdict']['observation']}
    from .keyframe_journal import _plan_hash
    plan=json.loads(session.get(AppSetting,'trend.keyplan:'+source['request_id']).value)['plan']
    if _plan_hash(plan)!=source['plan_hash']:
        return False
    pairs=[tuple(x.split('=>',1)) for x in edits.splitlines() if x.strip()]
    if not 1<=len(pairs)<=10 or any(len(pair)!=2 for pair in pairs):
        raise ValueError('원래 표현과 새 표현을 한 줄씩 원래 표현 => 새 표현 형식으로 입력하세요.')
    pairs=[(a.strip(),b.strip()) for a,b in pairs]
    visuals=' '.join(s['visual']+' '+s['movement'] for s in plan['story']['scenes'])
    speech=' '.join((s.get('narration') or '')+' '+(s.get('caption') or '')+' '+
                    ' '.join(re.findall('[“"‘「]([^”"’」]+)[”"’」]',s['movement'])) for s in plan['story']['scenes'])
    if (not note or len(note)>140 or len(set(a for a,_ in pairs))!=len(pairs) or
            any(not 1<=len(a)<=45 or not 1<=len(b)<=65 or a not in visuals or a in speech or a==b
                or not re.search(r'왼|오른|좌측|우측|left|right',a,re.I)
                or not re.fullmatch(r'[\w ·,가-힣-]+',b) for a,b in pairs)):
        raise ValueError('대사에 없는 시각적 좌우 표현만 바꿀 수 있습니다.')
    # Match explicit phrases at every cut, including a walk into an adjacent set.
    for index,entry in enumerate(images['scenes']):
        scene=plan['story']['scenes'][index]
        if entry.get('opening_layout') or any(a in scene['visual']+scene['movement'] for a,_ in pairs):
            entry.update(opening_layout=note.strip(),layout_edits=pairs)
    images['landmark_revision']={'source':first['sha256'],'prior_observation':record['verdict']['observation'],
                                 'origin':'visual_review' if from_saved_review else 'studio'}
    ir.value=json.dumps(images,ensure_ascii=False)
    options=deepcopy(job.options)
    options['content_workflow']['artifacts']['prepare_video']['landmark_revision']=True
    job.options=options
    return True


def assign_blocking(rows, plan, observation):
    # Lateral position is always relative to a subject or landmark, never inferred
    # from screen coordinates. The next independent check decides feasibility.
    note = '첫 이미지의 상대 위치를 유지. ' + observation
    for position, entry in enumerate(rows):
        direction = plan['directions']['scenes'][position]
        if position and (direction['set_id'] != plan['directions']['scenes'][0]['set_id']
                         or plan['story']['scenes'][position].get('location_link') in ('time_jump','new_place')):
            break
        entry['opening_layout'] = note
    rows[0]['layout_first'] = True


def image_receipts(session, run, position, entries, policy):
    """Only release excess cover for this run's finished, independently identified outputs."""
    from newsflow.creation.catalog import snapshot
    selected = snapshot('image', policy['image_selection'])
    observations = []
    for entry, suffix in entries:
        expected = uuid5(UUID(run), f'image:{position}'+suffix).hex
        if entry.get('state') != 'success' or entry.get('request_id') != expected:
            return []
        generation = session.get(IntelligenceRun, entry['run_id'])
        if (not generation or generation.status != 'success' or generation.provider != 'openai'
                or generation.options.get('execution') != selected or not generation.finished_at
                or generation.options.get('draft_id') != entry.get('draft_id')
                or not re.fullmatch('[a-f0-9]{64}',generation.result.get('sha256',''))
                or entry['asset'] != 'studio-'+entry['sha256']+'.png'):
            return []
        cost = usage_cost(generation.result.get('usage'), reference=True)
        if cost is None or amount(cost) <= 0:
            return []
        observations.append((expected, amount(entry['reserve']), amount(cost)))
    return observations


def measured_images(session, run, first, policy):
    return image_receipts(session,run,0,((first['original'],''),(first,':correction')),policy)


def release_completed_images(session,run,policy,prep,video,images,videos):
    if not policy.get('image_selection'):
        return Decimal(0)
    if (not amount(images['limit'])==amount(prep['image_reserve_usd'])==amount(video['image_reserve_usd'])
            or not amount(videos['limit'])==amount(prep['video_reserve_usd'])==amount(video['video_reserve_usd'])):
        return Decimal(0)
    ledger=images.setdefault('layout_costs',{})
    receipts=[]
    for pos,entry in enumerate(images['scenes']):
        if entry.get('state')=='success' and not entry.get('original') and entry.get('request_id') not in ledger:
            receipts.extend(image_receipts(session,run,pos,[(entry,'')],policy))
    credit=sum((max(Decimal(0),cap-max(cost*2,Decimal('0.01'))) for _,cap,cost in receipts),Decimal(0))
    if not credit or credit>=amount(images['limit']):
        return Decimal(0)
    images['limit']=prep['image_reserve_usd']=video['image_reserve_usd']=str(amount(images['limit'])-credit)
    videos['limit']=prep['video_reserve_usd']=video['video_reserve_usd']=str(amount(videos['limit'])+credit)
    ledger.update({rid:{'prior_cover':str(cap),'usage_usd':str(cost)} for rid,cap,cost in receipts})
    return credit


def funded_result_repair(session,job,policy,*,preview=False,from_detail=False):
    if job.status!=('running' if from_detail else 'interrupted'):
        return False
    options=deepcopy(job.options)
    flow=options.get('content_workflow',{})
    if (flow.get('mode')!='trend_shorts' or flow.get('state')!='ready'
            or stages_for(flow)[flow['stage']]!='wait_video' or amount(flow['reserved'])>amount(policy['limit'])):
        return False
    art=flow['artifacts']
    prep,video=art['prepare_video'],art['video']
    if not prep.get('shooting_preflight') or video['image_first_run_id']!=job.id:
        return False
    ir=session.get(AppSetting,'trend.keyframes:'+job.id)
    vr=session.get(AppSetting,'trend.videos:'+job.id)
    if not ir or not vr:
        return False
    images,videos=json.loads(ir.value),json.loads(vr.value)
    clips=videos['scenes']
    pos=next((i for i,s in enumerate(clips) if s['state']!='downloaded'),len(clips))-1
    if pos<0 or any(s['state']!='pending' or s.get('attempts') or s.get('provider_request_id') for s in clips[pos+1:]):
        return False
    clip=clips[pos]
    image=images['scenes'][pos]
    if inspection_attempt(image)!=0 or not clip.get('provider_request_id') or not clip.get('sha256'):
        return False
    source=art.get('narration_audio') or art['scene_directions']
    rec=session.get(AppSetting,'trend.check:'+request_key(job.id,'result',pos,0))
    audit=json.loads(rec.value) if rec else {}
    if (audit.get('verdict',{}).get('result')!='repair' or audit.get('file')!=clip['sha256']
            or audit.get('prior')!=(clips[pos-1]['sha256'] if pos else None)
            or not audit.get('plan')==source['plan_hash']==videos['plan_hash']==images['plan_hash']):
        return False
    rec=session.get(AppSetting,'trend.keyplan:'+source['request_id'])
    if not rec:
        return False
    plan=json.loads(rec.value)['plan']
    from .keyframe_journal import _plan_hash
    if _plan_hash(plan)!=source['plan_hash']:
        return False
    from .scene_inspection import detail_is_funded, motion_uncertain
    if (prep.get('motion_detail_enabled') is True and motion_uncertain(audit['verdict'])
            and not session.get(AppSetting,'trend.check:'+request_key(job.id,'detail',pos,0))
            and detail_is_funded(session,job.id,pos,0,amount(prep['scene_inspection_unit_usd']),policy)):
        # The existing clip is reviewed first. A retake or exposure of uncertain calls is not implied.
        return {'limit':policy['limit'],'position':pos+1,'detail':'기존 영상에서 동작을 확대해 확인합니다. 추가 촬영 전 실제 움직임을 다시 검수합니다.'} if preview else True
    detail_row=session.get(AppSetting,'trend.check:'+request_key(job.id,'detail',pos,0))
    detail=json.loads(detail_row.value) if detail_row else {}
    opening_row=session.get(AppSetting,'trend.check:'+request_key(job.id,'opening',pos,0))
    opened=json.loads(opening_row.value) if opening_row else {}
    same_file = (detail.get('file')==audit['file'] and detail.get('plan')==audit['plan']
                 and detail.get('prior')==audit.get('prior'))
    note=(detail.get('verdict') or {}).get('correction','').strip()
    retake_motion = bool(prep.get('motion_detail_enabled') and same_file and note
                         and detail.get('verdict',{}).get('result') in ('repair','insufficient')
                         and opened.get('verdict',{}).get('result')=='pass'
                         and opened.get('plan')==audit['plan'] and opened.get('file')==image.get('sha256')
                         and image.get('state')=='success' and not clip.get('attempts'))
    if from_detail and not retake_motion:
        return False
    released=release_completed_images(session,job.id,policy,prep,video,images,videos)
    if not released and not retake_motion:
        return False
    reservations=[(amount(x['quote_usd']),shot['seconds']) for c,shot in zip(clips,plan['scenes'],strict=True)
                  for x in [*c.get('attempts',[]),c] if x.get('quote_usd')]
    if not reservations:
        return False
    needed=(sum(x for x,_ in reservations)+max(x/n for x,n in reservations)*
            sum(s['seconds'] for s in plan['scenes'][pos:])+(0 if retake_motion else amount(prep['scene_repair_image_usd']))+
            2*amount(prep['scene_inspection_unit_usd']))
    if needed>amount(videos['limit']):
        return False
    if preview:
        return {'limit':policy['limit'],'position':pos+1,'detail':(
            '검수한 시작 이미지와 인물 외형은 유지하고 이 장면의 동작만 다시 촬영합니다. '+note
            if retake_motion else audit['verdict']['observation'])}
    if retake_motion:
        review_cost=2*amount(prep['scene_inspection_unit_usd'])
        videos['limit']=video['video_reserve_usd']=prep['video_reserve_usd']=str(amount(videos['limit'])-review_cost)
        prep['visual_review_reserve_usd']=str(amount(prep['visual_review_reserve_usd'])+review_cost)
        image['staging_correction']='Keep the approved opening, actor and clothing. '+note
        image['motion_retake_source']=request_key(job.id,'detail',pos,0)
        from .scene_video_journal import prepare_retake
        prepare_retake(clip,pos)
    ir.value=json.dumps(images,ensure_ascii=False)
    vr.value=json.dumps(videos,ensure_ascii=False)
    job.options=options
    return True


def ambiguous_cast_prop(plan, audit):
    """A portrait's alternative accessory cannot establish a requirement for the scene."""
    part = (audit.get('opening_review') or {}).get('subject_and_props') or {}
    if part.get('status') != 'revise':
        return False
    story, direction = plan['story']['scenes'][0], plan['directions']['scenes'][0]
    shot = ' '.join(str(item or '') for item in (story.get('visual'), story.get('movement'),
        direction.get('start_state'), direction.get('end_state'), direction.get('recurring_prop'),
        direction.get('environment'))).casefold()
    evidence = str(part.get('evidence', '')).casefold()
    for member in plan['story'].get('cast') or []:
        if not member.get('name') or member['name'].casefold() not in shot:
            continue
        for pair in re.findall(r'([가-힣a-z]{2,})\s+(?:또는|혹은|or)\s+([가-힣a-z]{2,})',
                               member.get('appearance','').casefold()):
            if any(word in evidence for word in pair) and not any(word in shot for word in pair):
                return True
    return False


def prepare_prop_recheck(first, audit):
    """Choose an existing opening. Independently inspect its exact hash before filming."""
    checks = [v for name,v in audit['opening_review'].items() if name != 'subject_and_props'
              and isinstance(v,dict) and 'status' in v]
    if checks and all(v['status'] == 'ready' for v in checks):
        # The initial photograph was rejected solely for the incidental portrait
        # accessory. Reinstating it avoids filming an unnecessary correction.
        corrected = dict(first)
        first.clear()
        first.update(corrected['original'], superseded_opening=corrected)
    first['recheck_cast_prop'] = True


def correct_cast_prompt(session, job, options, policy, images_row, images, videos, preview):
    """One fresh inspection of genuinely changed settings. Reuse every image and audit."""
    from sqlalchemy import select
    from newsflow.db.models import APIRequestReservation
    from newsflow.intelligence.api_settings import APIBudgetService
    from .keyframe_journal import _plan_hash
    from .scene_continuity import identity_appearance

    first = images['scenes'][0]
    art = options['content_workflow']['artifacts']
    prep = art['prepare_video']
    if (not prep.get('recheck_cast_prop') or not first.get('recheck_cast_prop') or first.get('prop_prompt_corrected')
            or any(v['state']!='pending' or v.get('provider_request_id') or v.get('quote_usd') or v.get('attempts')
                   for v in videos['scenes']) or any(s['state']!='pending' for s in images['scenes'][1:])):
        return False
    source = art.get('narration_audio') or art['scene_directions']
    saved = session.get(AppSetting,'trend.keyplan:'+source['request_id'])
    plan = json.loads(saved.value)['plan'] if saved else {}
    if (not plan or not _plan_hash(plan)==source['plan_hash']==images['plan_hash']==videos['plan_hash']
            or len(plan['scenes'])<2 or plan['scenes'][1]['connection']!='cut'
            or plan['story']['scenes'][1].get('location_link') not in ('new_place','time_jump')):
        return False
    recorded = session.get(AppSetting,'trend.check:'+request_key(job.id,'opening',0,2))
    record=json.loads(recorded.value) if recorded else {}
    checks=record.get('opening_review') or {}
    if (record.get('file')!=first.get('sha256') or record.get('plan')!=source['plan_hash']
            or record.get('verdict',{}).get('result')!='repair'
            or any(checks.get(k,{}).get('status')!='ready' for k in ('physical_start','action_and_timing','route'))):
        return False
    script = plan['story']['scenes'][0]
    correction=checks.get('correction') or ''
    if not any(person['name'] in script['visual'] and any(
            part.strip() in correction and part.strip() not in identity_appearance(person['appearance'])
            for part in person['appearance'].split(',') if part.strip())
            for person in plan['story'].get('cast') or []):
        return False
    unit=amount(prep['scene_inspection_unit_usd'])
    spent=0
    for attempt in range(3):
        rid=request_key(job.id,'opening',0,attempt)
        charge=session.scalar(select(APIRequestReservation).where(APIRequestReservation.request_id==rid))
        if (not charge or charge.status!='success' or not charge.finished_at or charge.test_only
                or charge.kind!='script' or charge.provider!=policy['analysis_provider']
                or charge.model!=policy['analysis_model'] or charge.estimated_usd is None
                or not isinstance(charge.usage,dict) or any(type(charge.usage.get(k)) is not int or charge.usage[k]<0
                                                          for k in ('prompt_tokens','completion_tokens','search_calls'))
                or APIBudgetService._cost(charge.usage,charge.prices)!=amount(charge.estimated_usd)
                or APIBudgetService._cost(charge.bounds,charge.prices)!=amount(charge.reserved_usd)
                or amount(charge.reserved_usd)>unit):
            return False
        spent+=amount(charge.estimated_usd)
    if (spent + 2*unit > 3*unit or session.get(AppSetting,'trend.check:'+request_key(job.id,'opening',0,3))):
        return False
    if preview:
        return {'limit':str(policy['limit']),'observation':'저장된 검사에서 확인한 촬영 지시 충돌을 수정했습니다. 기존 첫 이미지를 유지하고 수정한 촬영 지시로 검사를 이어갑니다.'}
    first['prop_prompt_corrected']=True
    prep['prop_prompt_corrected']=True
    images_row.value=json.dumps(images,ensure_ascii=False)
    job.options=options
    return True


def queue_still_detail(session, run, policy, prep, plan, images_row, images, videos, position, *, preview=False):
    """One independent second look at the actual small prop on an already corrected still."""
    from .scene_inspection import opening_schema, small_opening_detail, inspections_fund_one_more
    from .keyframe_journal import _plan_hash
    frame = images['scenes'][position]
    if (not prep.get('shooting_preflight') or frame.get('state') != 'success' or inspection_attempt(frame) != 1
            or not frame.get('sha256') or not frame.get('original') or plan['scenes'][position]['connection'] == 'continue'
            or images['plan_hash'] != videos['plan_hash'] or _plan_hash(plan) != images['plan_hash']
            or any(c['state'] != 'downloaded' for c in videos['scenes'][:position])
            or any(c['state'] != 'pending' or c.get('provider_request_id') or c.get('attempts') for c in videos['scenes'][position:])):
        return False
    rid = request_key(run,'opening',position,1)
    stored = session.get(AppSetting,'trend.check:'+rid)
    if not stored:
        return False
    audit = json.loads(stored.value)
    if audit.get('file') != frame['sha256'] or audit.get('plan') != images['plan_hash']:
        return False
    try:
        assessment = opening_schema(spatial=prep.get('spatial_preflight') is True,continuation=False).model_validate(audit['opening_review'])
    except (KeyError,ValueError):
        return False
    if (not small_opening_detail(assessment) or assessment.decision().model_dump() != audit.get('verdict')
            or not inspections_fund_one_more(session,run,position,[('opening',0),('opening',1)],amount(prep['scene_inspection_unit_usd']),policy)):
        return False
    if preview:
        return {'limit':str(policy['limit']),'video':videos['limit'],'observation':f'{position+1}번 시작 이미지의 소품을 원본 확대 화면으로 확인합니다.'}
    frame['direction_refinement'] = {'previous':frame.get('staging_correction',''),'review':rid,
                                     'still_detail':assessment.subject_and_props.evidence}
    images_row.value = json.dumps(images,ensure_ascii=False)
    return True


def recover_opening(session, job, policy, *, preview=False):
    """Called in the same transaction as resumption. No network or new image request."""
    options = deepcopy(job.options)
    flow = options['content_workflow']
    if (flow.get('mode') != 'trend_shorts' or flow.get('state') != 'ready'
            or stages_for(flow)[flow['stage']] != 'wait_video' or amount(flow['reserved']) > amount(policy['limit'])):
        return False
    art = flow['artifacts']
    prep, video = art['prepare_video'], art['video']
    if not prep.get('shooting_preflight') or video.get('image_first_run_id') != job.id:
        return False
    images_row = session.get(AppSetting, 'trend.keyframes:'+job.id)
    videos_row = session.get(AppSetting, 'trend.videos:'+job.id)
    if not images_row or not videos_row:
        return False
    images, videos = json.loads(images_row.value), json.loads(videos_row.value)
    rows = images['scenes']
    if getattr(job, 'status', None) == 'interrupted':
        pending = next((i for i,v in enumerate(videos['scenes']) if v['state'] != 'downloaded'), None)
        if pending is not None and rows[pending].get('original') and inspection_attempt(rows[pending]) == 1:
            source = art.get('narration_audio') or art.get('scene_directions') or {}
            row = session.get(AppSetting,'trend.keyplan:'+str(source.get('request_id')))
            record = json.loads(row.value) if row else {}
            if (record.get('plan') and record.get('draft_id') == art['script']['draft_id']
                    and source.get('plan_hash') == images['plan_hash']):
                detail = queue_still_detail(session,job.id,policy,prep,record['plan'],images_row,images,videos,pending,preview=preview)
                if detail:
                    return detail
    first = rows[0]
    if first.get('recheck_cast_prop'):
        return correct_cast_prompt(session,job,options,policy,images_row,images,videos,preview)
    if (first.get('layout_first') or first.get('recheck_cast_prop') or not first.get('original') or not first.get('repair_prompt')
            or any(s['state']!='pending' or s.get('attempts') or s.get('quote_usd') or s.get('provider_request_id')
                   for s in videos['scenes']) or any(s['state'] != 'pending' for s in rows[1:])):
        return False
    from .keyframe_journal import _plan_hash
    source = art.get('narration_audio') or art['scene_directions']
    record = session.get(AppSetting,'trend.keyplan:'+source['request_id'])
    plan_record = json.loads(record.value) if record else {}
    plan = plan_record.get('plan', {})
    if (plan_record.get('draft_id') != art['script']['draft_id'] or not plan or
            not _plan_hash(plan) == source['plan_hash'] == images['plan_hash'] == videos['plan_hash']):
        return False
    audits = []
    for attempt, entry in enumerate((first['original'], first)):
        row = session.get(AppSetting, 'trend.check:'+request_key(job.id,'opening',0,attempt))
        audit = json.loads(row.value) if row else {}
        if (audit.get('plan') != source['plan_hash'] or audit.get('file') != entry.get('sha256')
                or audit.get('verdict',{}).get('result') != 'repair'):
            return False
        audits.append(audit)
    evidence = audits[-1]['opening_review']['subject_and_props']['evidence'].split('.')[0].strip()
    cast_only = all(ambiguous_cast_prop(plan,audit) for audit in audits)
    if not cast_only and not re.search(r'왼쪽|오른쪽|좌측|우측|\bleft\b|\bright\b',evidence,re.I):
        return False
    receipts = measured_images(session,job.id,first,policy)
    if len(receipts)!=2 or first['original']['run_id']==first['run_id']:
        return False
    if (not amount(images['limit']) == amount(prep['image_reserve_usd']) == amount(video['image_reserve_usd'])
            or not amount(videos['limit']) == amount(prep['video_reserve_usd']) == amount(video['video_reserve_usd'])):
        return False
    credit = sum((cap-max(cost*2,Decimal('0.01')) for _,cap,cost in receipts),Decimal(0))
    checks = 2*amount(prep['scene_inspection_unit_usd'])
    if credit <= checks or amount(images['limit'])-credit < sum(amount(s['reserve']) for s in rows[1:]):
        return False
    if preview:
        return {'limit': str(policy['limit']), 'video': str(amount(videos['limit'])+credit-checks),
                'observation': ('대본에 없는 소품이 캐릭터 참조에서 요구됐습니다. 저장된 첫 장면을 대본 기준으로 다시 검사합니다.'
                                if cast_only else evidence)}
    images['limit'] = prep['image_reserve_usd'] = video['image_reserve_usd'] = str(amount(images['limit'])-credit)
    videos['limit'] = prep['video_reserve_usd'] = video['video_reserve_usd'] = str(amount(videos['limit'])+credit-checks)
    prep['visual_review_reserve_usd'] = str(amount(prep['visual_review_reserve_usd'])+checks)
    if cast_only:
        prep['recheck_cast_prop'] = True
        prepare_prop_recheck(first, audits[0])
    else:
        prep['opening_layout_replanned'] = True
        assign_blocking(rows,plan,evidence)
    images['layout_costs'] = {rid:{'prior_cover':str(cap),'usage_usd':str(cost)} for rid,cap,cost in receipts}
    images_row.value = json.dumps(images,ensure_ascii=False)
    videos_row.value = json.dumps(videos,ensure_ascii=False)
    job.options = options
    return True
