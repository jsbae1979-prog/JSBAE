"""Use the installed character services for an authorized scheduled episode."""
from newsflow.character.authoring import provider_for_model
from newsflow.character.kling import check as checked_settings
from newsflow.character.registry import CharacterRegistry
from newsflow.character.topics import TopicStore
from newsflow.intelligence.api_providers import MAX_REQUEST_BYTES
from newsflow.intelligence.api_settings import APIBudgetService, _prices, read_api_settings
from newsflow.scheduler.character_drafts import create_character_drafts
from newsflow.scheduler.character_reservation import next_topic, verify_character
from newsflow.scheduler.content_workflow import WorkflowError
from .scheduled_character_authority import character_step


class CharacterAdapter:
    def __init__(self, app, run_id, policy):
        self.app, self.run_id, self.policy = app, run_id, dict(policy)
        self.service = app.state.character
        self.registry = CharacterRegistry(app.state.config.data_dir, app.state.image_studio)
        self.topics = TopicStore(app.state.config.data_dir)

    def quote(self, stage, flow):
        if stage in {'concept','plan','script'}:
            model = checked_settings(self.policy['settings'])['script_model']
            provider = provider_for_model(model)
            config = read_api_settings(self.app.state.sessions, provider)
            if not config.approved or config.model != model:
                raise WorkflowError('예약한 대본 모델 설정을 확인하세요.')
            bound = APIBudgetService._cost({'prompt_tokens':MAX_REQUEST_BYTES,'completion_tokens':1400 if stage=='concept' else 400 if stage=='plan' else 4000,
                                            'search_calls':0}, _prices(config))
            if bound > config.request_limit_usd:
                raise WorkflowError('대본 요청 한도를 확인하세요.')
            return str(bound)
        if stage == 'image':
            import time
            from newsflow.character.auto_character import reference_prompt
            from newsflow.creation.catalog import snapshot
            from newsflow.creation.image_pricing import estimate
            prompt=reference_prompt(flow['artifacts']['concept'])
            return str(estimate(snapshot('image',self.policy['image_selection']),prompt,now=time.time())['reserveUsd'])
        if stage == 'submit':
            identifier = (flow['artifacts'].get('create') or {}).get('job_id')
            job = self.service.read(identifier)
            if (job.get('state') != 'quoted' or job.get('quote_hash') !=
                    (flow['artifacts'].get('prepare') or {}).get('quote_hash')):
                raise WorkflowError('예약된 영상 견적을 확인하세요.')
            return str(job['quote_total_usd'])
        raise WorkflowError('캐릭터 예약 단계를 확인하세요.')

    def execute(self, stage, flow, request_id):
        if stage == 'concept':
            from newsflow.character.auto_character import AutoCharacterBrief,AUTO_CHARACTER_INSTRUCTION,planning_payload,recover_brief
            from newsflow.intelligence.provider import Options
            from .scheduled_character_authority import character_concept_step
            model=checked_settings(self.policy['settings'])['script_model'];provider=provider_for_model(model)
            payload=planning_payload()
            author=self.app.state.character_authoring
            try:
                with character_concept_step(self.app,self.run_id,request_id,payload):
                    brief=author.generate(AUTO_CHARACTER_INSTRUCTION,payload,AutoCharacterBrief,
                        Options(model=model,max_tokens=1400,timeout=120),provider=provider,request_id=request_id,
                        consent=True,kind='script',max_reserved_usd=str(flow['limit']))
            except Exception:
                from copy import deepcopy
                import json
                from newsflow.db.models import ScheduledRun
                from newsflow.character.registry import safe_text
                failure=deepcopy(getattr(author,'last_failure',None))
                candidate=deepcopy(getattr(author,'last_candidate',None))
                if isinstance(failure,dict) and failure.get('response_received') is True and failure.get('reason')=='schema':
                    try: return recover_brief(candidate).model_dump()
                    except (ValueError,TypeError): pass
                try:
                    safe_text(candidate)
                    if not isinstance(candidate,dict) or len(json.dumps(candidate,ensure_ascii=False))>32000: candidate=None
                except (ValueError,TypeError): candidate=None
                with self.app.state.sessions.begin() as session:
                    run=session.get(ScheduledRun,self.run_id)
                    if run:
                        run.options={**run.options,'character_concept_failure':{'failure':failure,'candidate':candidate}}
                raise
            return brief.model_dump()
        if stage == 'image':
            from newsflow.character.auto_character import reference_prompt
            from .scheduled_character_authority import character_image_step
            studio=self.app.state.image_studio
            draft=studio.create(reference_prompt(flow['artifacts']['concept']),self.policy['image_selection'],purpose='character_reference')
            with character_image_step(self.app,self.run_id,request_id,draft):
                studio.execute(draft,consent=True,reviewed=True)
            generated=studio.output(draft)
            if not generated or generated.status!='success':
                raise WorkflowError('캐릭터 이미지 생성 결과를 확인하세요.')
            asset=studio.export(draft,reviewed=True)
            return {'draft_id':draft,'generation_id':generated.id,'asset':asset}
        if stage == 'register':
            from newsflow.character.auto_character import AutoCharacterBrief
            from newsflow.scheduler.character_reservation import freeze_character
            brief=AutoCharacterBrief.model_validate(flow['artifacts']['concept'])
            asset=flow['artifacts']['image']['asset']
            profile=self.registry.save(brief.profile.model_dump(),asset)
            topic=self.topics.add(profile['id'],brief.topic)
            return {'character':freeze_character(self.registry,profile['id']),'topic_id':topic['id']}
        if stage == 'plan':
            from newsflow.character.duration_plan import DurationPlan,DURATION_INSTRUCTION,planning_payload,apply_duration
            from newsflow.intelligence.provider import Options
            from .scheduled_character_authority import character_plan_step
            frozen=self.policy['character'];profile=verify_character(self.registry,frozen)
            topic=next_topic(self.topics,self.service,frozen['character_id'])
            payload=planning_payload(profile,topic['topic'])
            model=checked_settings(self.policy['settings'])['script_model'];provider=provider_for_model(model)
            with character_plan_step(self.app,self.run_id,request_id,payload):
                result=self.app.state.character_authoring.generate(DURATION_INSTRUCTION,payload,DurationPlan,
                    Options(model=model,max_tokens=400,timeout=120),provider=provider,request_id=request_id,
                    consent=True,kind='script',max_reserved_usd=str(flow['limit']))
            _,story=apply_duration(checked_settings(self.policy['settings']),result.model_dump())
            return {'topic_id':topic['id'],'topic':topic['topic'],'story':story}
        if stage == 'create':
            frozen = flow['artifacts']['register']['character'] if flow.get('version') == 3 else self.policy['character']
            profile = verify_character(self.registry, frozen)
            if flow.get('version') in {2,3}:
                from newsflow.character.duration_plan import apply_duration
                planned=flow['artifacts']['plan'] if flow.get('version')==2 else {
                    'topic_id':flow['artifacts']['register']['topic_id'],
                    'topic':flow['artifacts']['concept']['topic'],
                    'story':flow['artifacts']['concept']['story']}
                rows=self.topics.with_usage(frozen['character_id'],self.service.listing())
                topic=next((row for row in rows if row['id']==planned['topic_id'] and row['topic']==planned['topic']
                            and row['status']=='new'),None)
                if not topic: raise WorkflowError('예약된 캐릭터 주제가 변경됐습니다.')
                settings, story = apply_duration(checked_settings(self.policy['settings']),planned['story'])
            else:
                topic = next_topic(self.topics, self.service, frozen['character_id'])
                settings=checked_settings(self.policy['settings']);story=None
            reference = self.registry.images.asset(profile['asset']).read_bytes()
            identifier, _ = self.service.create_episode(topic['topic'], self.policy['limit'],
                reference=reference, settings=settings, request_id=request_id, profile=profile)
            if story is not None:
                with self.service.lock():
                    job=self.service.read(identifier)
                    if job.get('state') != 'needs_script': raise WorkflowError('캐릭터 이야기 상태를 확인하세요.')
                    job['scheduled_story_plan']=story;self.service.save(job)
            return {'job_id':identifier, 'topic_id':topic['id']}
        created = flow['artifacts'].get('create') or {}
        identifier = created.get('job_id')
        if stage == 'script':
            self.service.authoring = self.app.state.character_authoring
            try:
                with character_step(self.app,self.run_id,identifier,'script'):
                    self.service.write(identifier,consent=True)
            except Exception:
                job = self.service.read(identifier)
                if job.get('state') != 'script_failed' or job.get('response_received') is not True:
                    raise
                from newsflow.scheduler.character_timing import recover_story
                recover_story(self.service,identifier)
            job = self.service.read(identifier)
            if job.get('state') != 'script_review' or not job.get('script'):
                raise WorkflowError('생성된 캐릭터 대본을 확인하세요.')
            frozen=flow['artifacts']['register']['character'] if flow.get('version')==3 else self.policy['character']
            self.topics.update_status(frozen['character_id'],created['topic_id'],'scripted')
            return {'job_id':identifier, 'script_hash':job['script_hash']}
        if stage == 'prepare':
            with character_step(self.app,self.run_id,identifier,'prepare'):
                self.service.prepare(identifier,consent=True,script_reviewed=False)
            job = self.service.read(identifier)
            if job.get('state') != 'quoted' or not job.get('quote_hash'):
                raise WorkflowError('캐릭터 영상 견적을 확인하세요.')
            return {'job_id':identifier, 'quote_hash':job['quote_hash']}
        if stage == 'submit':
            quoted = flow['artifacts']['prepare']['quote_hash']
            with character_step(self.app,self.run_id,identifier,'submit'):
                self.service.submit(identifier,consent=True,quote_hash=quoted)
            return {'job_id':identifier}
        if stage == 'check':
            with character_step(self.app,self.run_id,identifier,'check'):
                self.service.check(identifier,consent=True)
            state = self.service.read(identifier).get('state')
            if state == 'clips_review': return {'status':'success','job_id':identifier}
            if state == 'generating': return {'status':'running','job_id':identifier}
            raise WorkflowError('캐릭터 장면 생성 상태를 확인하세요.')
        if stage == 'render':
            with character_step(self.app,self.run_id,identifier,'render'):
                self.service.render(identifier,reviewed=False)
            if self.service.read(identifier).get('state') != 'completed':
                raise WorkflowError('완성된 캐릭터 영상을 확인하세요.')
            return {'job_id':identifier}
        if stage == 'drafts':
            return {'draft_ids':create_character_drafts(self.app.state.sessions,self.service,self.run_id,
                                                       identifier,self.policy['platforms'])}
        raise WorkflowError('캐릭터 예약 단계를 확인하세요.')
