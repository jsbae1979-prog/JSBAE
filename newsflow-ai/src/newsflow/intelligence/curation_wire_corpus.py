"""Large-corpus Claude format: ranked sources use article IDs and exact titles."""
from copy import deepcopy
from pydantic import ValidationError
from .curation import (GLOBAL_PROFILE, CurationValidationError, component_total,
                       ranking_model, representative_article)
from .curation_wire import derives_recency

VERSION='article_id_title_v1'
THRESHOLD=100
INSTRUCTION=(
    ' For this large-corpus analysis, comparisons are an array of groups with article_ids, reason and uncertainties. '
    'Each supplied article ID belongs in exactly one comparison; compare every supplied article. '
    'Never use invented group numbers or an article_groups array. '
    'For ranking items, selected_article_id and source_title replace any earlier instruction to use article_ids. '
    'Each ranking item identifies its chosen group by selected_article_id: an actual supplied article ID belonging '
    'to that comparison. Include source_title as the exact unmodified title of that article. '
    'Check that every ranking item describes the same incident as its selected article and comparison; '
    'choose different groups, do not mix facts from other groups. '
    'Provide components, reason, summary and feed_copy; omit rank and score, which the app derives. '
    'For each numeric claim, verify it against the titles and summaries in that exact group. '
    'If unsure of a claim, omit the entire claim instead of guessing or altering a number.'
)

def output_schema(schema, evidence):
    result=deepcopy(schema)
    for definition in result['$defs'].values():
        p=definition.get('properties',{})
        if derives_recency(evidence) and 'recency' in p:
            p.pop('recency');definition['required']=[n for n in definition['required'] if n!='recency']
        if 'components' in p and 'article_ids' in p:
            p.pop('article_ids');p['selected_article_id']={'type':'integer'};p['source_title']={'type':'string'}
            definition['required']=[n for n in definition['required'] if n not in ('article_ids','rank','score')]
            definition['required'] += ['selected_article_id','source_title']
            p.pop('rank',None);p.pop('score',None)
    for name in ('recommended_article_id','selection_reason'):
        result['properties'].pop(name,None)
        if name in result.get('required',[]):result['required'].remove(name)
    return result

def decode(output,evidence):
    if not isinstance(output,dict) or not isinstance(output.get('comparisons'),list) or not isinstance(output.get('ranking'),list):
        raise CurationValidationError('curation_schema')
    articles={a['id']:a for a in evidence['articles']}; groups={}; seen=set()
    for group in output['comparisons']:
        ids=group.get('article_ids') if isinstance(group,dict) else None
        if not isinstance(ids,list) or not ids or any(type(i) is not int for i in ids):
            raise CurationValidationError('curation_schema')
        for identifier in ids:
            if identifier in seen or identifier not in articles:
                raise CurationValidationError('curation_coverage',coverage_check={'duplicate':int(identifier in seen),'unexpected':int(identifier not in articles)})
            seen.add(identifier);groups[identifier]=ids
    missing=set(articles)-seen
    if missing:raise CurationValidationError('curation_coverage',coverage_check={'missing':len(missing)})
    selected=set(); rank=[]
    for row in output['ranking']:
        if not isinstance(row,dict) or type(row.get('selected_article_id')) is not int:
            raise CurationValidationError('curation_schema')
        identifier=row['selected_article_id'];title=row.get('source_title')
        if identifier not in groups or title != articles[identifier]['title']:
            raise CurationValidationError('curation_group')
        group=groups[identifier];key=frozenset(group)
        if key in selected:raise CurationValidationError('curation_group')
        selected.add(key)
        item=deepcopy(row);item.pop('selected_article_id');item.pop('source_title')
        if 'rank' in item or 'score' in item or 'article_ids' in item:
            raise CurationValidationError('curation_score_order')
        if derives_recency(evidence):
            components=item.get('components')
            if not isinstance(components,dict) or 'recency' in components:raise CurationValidationError('curation_schema')
            components['recency']=representative_article(articles,group)['curation_recency']
        rank.append({**item,'article_ids':sorted(group),'rank':len(rank)+1,'score':0})
    result={**output,'ranking':rank}
    try:result=ranking_model(evidence['curation_contract']).model_validate(result).model_dump()
    except ValidationError as exc:
        raise CurationValidationError('curation_schema',schema_issues=exc.errors(include_input=False,include_context=False,include_url=False)) from None
    for item in result['ranking']:
        item['score']=component_total(item['components'],global_policy=evidence['curation_contract']['profile']==GLOBAL_PROFILE)
    result['ranking'].sort(key=lambda item:item['score'],reverse=True)
    for i,item in enumerate(result['ranking'],1):item['rank']=i
    return result
