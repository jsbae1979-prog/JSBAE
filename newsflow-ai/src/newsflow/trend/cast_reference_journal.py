"""Durable and isolated cast-image requests; no image provider calls here."""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
import re
from newsflow.db.models import AppSetting
from newsflow.trend.keyframe_journal import _money, _selection_hash


def _key(run_id):
    if not isinstance(run_id,str) or not re.fullmatch(r'[a-f0-9]{32}',run_id):
        raise ValueError('기준 이미지 작업을 확인하세요.')
    return 'trend.cast-reference:'+run_id


def _digest(plan):
    if not isinstance(plan,dict) or not re.fullmatch(r'[a-f0-9]{64}',str(plan.get('sha256',''))):
        raise ValueError('기준 이미지 계획을 확인하세요.')
    raw=json.dumps({k:v for k,v in plan.items() if k!='sha256'},ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf8')
    if hashlib.sha256(raw).hexdigest()!=plan['sha256']:raise ValueError('기준 이미지 계획이 변경됐습니다.')
    return plan['sha256']


class CastReferenceJournal:
    def __init__(self,sessions):self.sessions=sessions

    def read(self,run_id,plan,*,selection):
        digest=_digest(plan)
        with self.sessions() as session:
            row=session.get(AppSetting,_key(run_id));data=json.loads(row.value) if row else None
        if (not isinstance(data,dict) or data.get('plan_sha256')!=digest
                or data.get('selection_sha256')!=_selection_hash(selection)
                or not isinstance(data.get('characters'),list)
                or len(data['characters'])!=len(plan['characters'])):
            raise ValueError('기준 이미지 기록을 확인하세요.')
        return deepcopy(data)

    def create(self,run_id,plan,*,selection,reserves,limit,authorized):
        digest=_digest(plan);cast=plan.get('characters')
        if (authorized is not True or not isinstance(cast,list) or len(cast)>8
                or not isinstance(reserves,list) or len(reserves)!=len(cast)
                or [x.get('position') for x in cast]!=list(range(len(cast)))):
            raise ValueError('캐릭터 기준 이미지 계획을 확인하세요.')
        amounts=[_money(v) for v in reserves];maximum=_money(limit)
        if any(v<=0 for v in amounts) or sum(amounts,Decimal(0))>maximum:
            raise ValueError('기준 이미지 비용을 확인하세요.')
        value={'version':1,'plan_sha256':digest,'selection_sha256':_selection_hash(selection),
               'limit':str(maximum),'characters':[{'position':i,'reserve':str(cost),'state':'pending'}
                                                  for i,cost in enumerate(amounts)]}
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            key=_key(run_id);old=session.get(AppSetting,key)
            if old:
                existing=json.loads(old.value)
                if any(existing.get(k)!=value[k] for k in ('version','plan_sha256','selection_sha256','limit')):
                    raise ValueError('다른 기준 이미지 작업이 존재합니다.')
                if [x.get('reserve') for x in existing['characters']] != [x['reserve'] for x in value['characters']]:
                    raise ValueError('기준 이미지 비용 기록이 다릅니다.')
                return deepcopy(existing)
            session.add(AppSetting(key=key,value=json.dumps(value,ensure_ascii=False)))
        return deepcopy(value)

    def transition(self,run_id,plan,position,*,expected,state,fields=None):
        allowed={('pending','claimed'),('claimed','prepared'),('claimed','failed'),
                 ('prepared','requesting'),('prepared','failed'),('requesting','success'),
                 ('requesting','failed'),('requesting','unknown')}
        fields=fields or {};digest=_digest(plan)
        if ((expected,state) not in allowed or type(position) is not int or not isinstance(fields,dict)
                or not isinstance(plan.get('characters'),list) or not 0 <= position < len(plan['characters'])):
            raise ValueError('기준 이미지 상태 변경을 확인하세요.')
        if state=='prepared' and (set(fields)!={'draft_id'} or type(fields['draft_id']) is not int or fields['draft_id']<1):
            raise ValueError('기준 이미지 초안을 확인하세요.')
        if state=='requesting' and (set(fields)!={'request_id'} or fields['request_id']!=plan['characters'][position]['request_id']):
            raise ValueError('기준 이미지 요청을 확인하세요.')
        if state=='success' and (set(fields)!={'asset','sha256','run_id'} or
                not re.fullmatch(r'[a-f0-9]{64}',str(fields.get('sha256',''))) or
                fields.get('asset')!='studio-'+fields['sha256']+'.png' or
                type(fields.get('run_id')) is not int or fields['run_id']<1):
            raise ValueError('기준 이미지 결과를 확인하세요.')
        if state not in {'prepared','requesting','success'} and fields:
            raise ValueError('기준 이미지 상태를 확인하세요.')
        with self.sessions.begin() as session:
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row=session.get(AppSetting,_key(run_id));data=json.loads(row.value) if row else None
            if not data or data.get('plan_sha256')!=digest or not 0<=position<len(data['characters']):
                raise ValueError('기준 이미지 기록을 확인하세요.')
            entry=data['characters'][position]
            if entry['state']!=expected:raise ValueError('이미 처리했거나 결과를 확인해야 합니다.')
            entry.update(state=state,**fields);row.value=json.dumps(data,ensure_ascii=False)
            return deepcopy(entry)
