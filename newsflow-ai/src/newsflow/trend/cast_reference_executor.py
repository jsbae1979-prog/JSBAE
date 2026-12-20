"""Advance at most one cast-image request using the existing studio adapter."""
from newsflow.trend.cast_reference_journal import CastReferenceJournal


def advance(run_id,plan,*,selection,sessions,studio_adapter):
    journal=CastReferenceJournal(sessions)
    record=journal.read(run_id,plan,selection=selection)
    item=next((row for row in record['characters'] if row['state']!='success'),None)
    if item is None:return {'state':'complete'}
    position=item['position'];spec=plan['characters'][position];state=item['state']
    if state in {'unknown','failed','requesting','claimed'}:
        return {'state':'needs_attention','position':position}
    if state=='pending':
        journal.transition(run_id,plan,position,expected='pending',state='claimed')
        try:
            draft=studio_adapter.create_draft(spec['prompt'],selection,request_id=spec['request_id'])
            journal.transition(run_id,plan,position,expected='claimed',state='prepared',fields={'draft_id':draft})
        except Exception:
            journal.transition(run_id,plan,position,expected='claimed',state='failed')
            return {'state':'needs_attention','position':position}
        return {'state':'prepared','position':position}
    if state!='prepared':raise ValueError('기준 이미지 상태를 확인하세요.')
    journal.transition(run_id,plan,position,expected='prepared',state='requesting',fields={'request_id':spec['request_id']})
    try:
        result=studio_adapter.execute(item['draft_id'],request_id=spec['request_id'])
        if not isinstance(result,dict) or result.get('state')!='success':raise ValueError('image result')
        fields={k:result[k] for k in ('asset','sha256','run_id')}
        journal.transition(run_id,plan,position,expected='requesting',state='success',fields=fields)
    except Exception:
        journal.transition(run_id,plan,position,expected='requesting',state='unknown')
        return {'state':'needs_attention','position':position}
    return {'state':'generated','position':position}
