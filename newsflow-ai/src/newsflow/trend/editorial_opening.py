"""Editor-approved reframing of a verified pickup detail after a bounded preflight."""
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import re

from PIL import Image
from newsflow.db.models import AppSetting
from .editorial_motion import read
from .keyframe_journal import _plan_hash
from .opening_layout import inspection_attempt
from .scene_inspection import request_key


def candidate(session, job):
    if not job or job.status != 'interrupted':
        return None
    flow = (job.options or {}).get('content_workflow',{})
    arts = flow.get('artifacts',{})
    if flow.get('mode') != 'trend_shorts' or flow.get('state') != 'ready' or (arts.get('video') or {}).get('image_first_run_id') != job.id:
        return None
    images=read(session,'trend.keyframes:'+job.id)
    videos=read(session,'trend.videos:'+job.id)
    clips=videos.get('scenes') or []
    pos=next((i for i,v in enumerate(clips) if v['state'] != 'downloaded'),None)
    if pos is None or not all(v['state']=='pending' and not v.get('provider_request_id') and not v.get('attempts') for v in clips[pos:]):
        return None
    frame=images['scenes'][pos]
    if inspection_attempt(frame)!=4 or not frame.get('direction_refinement',{}).get('still_detail') or frame.get('editorial_crop') or frame['state']!='success':
        return None
    src=arts.get('narration_audio') or arts.get('scene_directions') or {}
    plan=read(session,'trend.keyplan:'+str(src.get('request_id'))).get('plan')
    if not plan or _plan_hash(plan)!=src.get('plan_hash') or not src['plan_hash']==images['plan_hash']==videos['plan_hash']:
        return None
    shot=plan['scenes'][pos]; story=plan['story']['scenes'][pos]
    audit=read(session,'trend.check:'+request_key(job.id,'opening',pos,4))
    review=audit.get('opening_review') or {}
    if (shot['connection']!='cut' or not plan['directions']['scenes'][pos].get('recurring_prop')
            or not re.search(r'들어|집어|집는다|pick.?up|grasp|lift',story['movement'],re.I)
            or audit.get('plan')!=src['plan_hash'] or audit.get('file')!=frame.get('sha256')
            or frame.get('asset')!='studio-'+frame['sha256']+'.png'
            or audit.get('verdict',{}).get('result')!='repair' or review.get('physical_start',{}).get('status')!='revise'
            or not re.search(r'이미.{0,15}(?:들|손)|already.{0,20}(?:held|holding|raised)',review['physical_start']['evidence'],re.I)):
        return None
    return {'position':pos+1,'revision':job.revision,'sha256':frame['sha256'],'asset':frame['asset'],
            'plan':src['plan_hash'],'prior':clips[pos-1]['sha256'] if pos else None,'observation':audit['verdict']['observation'],
            'expected':story['movement'],'seconds':shot['seconds'],'review_url':'/api/trend/runs/'+job.id+'/remaining-scenes?inspect_clip=true'}


def crop(studio,item,side='left'):
    raw=studio.asset(item['asset']).read_bytes()
    if sha256(raw).hexdigest()!=item['sha256'] or side not in ('left','right'):
        raise ValueError('원본 이미지와 검토 구도를 확인하세요.')
    with Image.open(BytesIO(raw)) as src:
        width,height=src.size
        unit=int(min(width*.76/9,height*.72/16))
        if unit<16:
            raise ValueError('원본 이미지 해상도를 확인하세요.')
        w,h=unit*9,unit*16
        left=round((width-w)*(.08 if side=='left' else .92))
        top=round(height*.025)
        frame=src.crop((left,top,left+w,top+h)).convert('RGB')
        out=BytesIO()
        frame.save(out,'PNG')
    return out.getvalue()


def confirm(session,job,item,studio,reviewer,note,side):
    if reviewer not in ('codex','local_editor') or not 8<=len(note.strip())<=300:
        raise ValueError('검토자와 실제 화면에서 확인한 내용을 입력하세요.')
    raw=crop(studio,item,side)
    asset=studio.asset_bytes(raw)
    digest=sha256(studio.asset(asset).read_bytes()).hexdigest()
    if asset!='studio-'+digest+'.png':
        raise ValueError('새 이미지 파일 식별자를 확인하세요.')
    ir=session.get(AppSetting,'trend.keyframes:'+job.id)
    images=json.loads(ir.value);pos=item['position']-1
    frame=images['scenes'][pos]
    cue=('Begin MID-LIFT on the single object already held in the supplied opening. Complete the upward motion just once. '
         'Do not reach back down or add another object. Show the held detail, then the scripted gaze, line, and final camera move.')
    frame['editorial_crop']={'asset':frame['asset'],'sha256':frame['sha256'],'previous_note':frame.get('staging_correction','')}
    frame.update(asset=asset,sha256=digest,staging_correction=cue)
    audit={'source':item['sha256'],'file':digest,'plan':item['plan'],'prior':item['prior'],'reviewer':reviewer,
           'observation':note.strip(),'cue':cue,'side':side,'confirmed_at':datetime.now(timezone.utc).isoformat()}
    session.add(AppSetting(key='trend.editorial-opening:'+request_key(job.id,'opening',pos,4),value=json.dumps(audit,ensure_ascii=False)))
    ir.value=json.dumps(images,ensure_ascii=False)
    job.status='dispatching';job.revision+=1;job.updated_at=datetime.now(timezone.utc)
    job.message=f"{pos+1}번 장면의 시작 구도를 확인했습니다. 이 구도로 촬영합니다."


def approved(session,run,pos,frame,digest,plan_hash,prior):
    source=frame.get('editorial_crop') or {}
    if not source or digest!=frame.get('sha256') or frame.get('asset')!='studio-'+str(digest)+'.png':
        return False
    receipt=read(session,'trend.editorial-opening:'+request_key(run,'opening',pos,4))
    record=read(session,'trend.check:'+request_key(run,'opening',pos,4))
    return bool(receipt and receipt.get('file')==digest and receipt.get('source')==source.get('sha256')==record.get('file')
                and receipt.get('plan')==plan_hash==record.get('plan') and receipt.get('prior')==prior
                and record.get('verdict',{}).get('result')=='repair' and receipt.get('reviewer') in ('codex','local_editor')
                and receipt.get('cue')==frame.get('staging_correction') and receipt.get('observation'))
