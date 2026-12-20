"""Per-project Windows authority for the manually approved Character Shorts Studio."""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
from pathlib import Path
import re

from newsflow.character.registry import safe_path
from newsflow.character.studio_projects import NotDispatched, StudioError, money
from newsflow.creation.catalog import check_snapshot
from newsflow.video.ai.keys import VideoAIKeyStore
from newsflow.video.elevenlabs_tts import ElevenLabsKeys, ElevenLabsTTS, settings as voice_settings
from . import character_authoring, studio_image_access
from .character_authoring import _Store, _unlinked

_LAUNCH = ContextVar('studio_launch', default=None)
_TICK = ContextVar('studio_tick', default=None)
_USE = ContextVar('studio_key_use', default=None)
ROOT = '/api/character-studio'
PROJECT = re.compile(ROOT + r'/projects/([a-f0-9]{32})(?:/(start|pause|resume|approve-script|edit-start|confirm-start|regenerate|collect|save-edit|save-captions|set-title|set-cover|delete))?\Z')
MEDIA = re.compile(ROOT + r'/projects/[a-f0-9]{32}/assets/(?:s\d+-t\d+\.mp4|final-\d+\.(?:mp4|srt|ass|json)|cover-[a-f0-9]{64}\.jpg)\Z')


def local_only(method, path):
    match = PROJECT.fullmatch(path)
    return bool((method in {'GET','HEAD'} and (path == ROOT or MEDIA.fullmatch(path) or match and not match[2]))
                or method == 'POST' and (path == ROOT+'/projects' or match and match[2] in {'pause','confirm-start','save-edit','save-captions','set-title','set-cover','delete'}))


def deny():
    raise StudioError('이번 작품에 승인된 제작 단계와 공급사 접수 기록을 확인하세요.')


def fingerprint(body):
    return sha256(json.dumps(body, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':')).encode('utf8')).hexdigest()


class Access:
    def __init__(self, app, profile, nativefactory, image_access):
        self.app, self.profile = app, _unlinked(profile)
        self.projects = app.state.character_studio
        self.images = image_access
        if (_unlinked(app.state.config.data_dir) != self.profile
                or _unlinked(self.projects.root) != self.profile / 'character-studio'
                or image_access.profile != self.profile
                or not getattr(app.state.character, '_manual_character_execution_enabled', False)):
            deny()
        self.author_owner = app.state.character._character_authoring_connection
        self._archive_native = nativefactory
        self.video_keys = _Store(self,'higgsfield',VideoAIKeyStore,nativefactory())
        self.voice_keys = _Store(self,'elevenlabs',ElevenLabsKeys,nativefactory())

    def wrap(self, normal, authenticated):
        async def call(scope,receive,send):
            path, method = scope.get('path',''), scope.get('method','')
            item = PROJECT.fullmatch(path)
            if scope.get('type') != 'http':
                return await normal(scope,receive,send)
            if local_only(method,path):
                return await authenticated(scope,receive,send)
            if method != 'POST' or not item or not item[2]:
                return await normal(scope,receive,send)
            token = _LAUNCH.set((self,item[1],'collect') if item[2]=='collect' else (self,item[1]))
            try:
                return await authenticated(scope,receive,send)
            finally:
                _LAUNCH.reset(token)
        return call

    def bind(self):
        runtime = self.projects.runtime
        advance = runtime.advance
        def scoped_advance(folder, project, journal):
            from newsflow.character.studio_director_archive import scoped_crypt
            if _LAUNCH.get() != (self,project['id']) or folder != self.projects.folder(project['id']):
                deny()
            tick = _TICK.set({'owner':self,'id':project['id'],'uploads':set(),'used':set()})
            author = character_authoring._REQUEST.set({'owner':self.author_owner,'action':'character_studio',
                                                       'studio':self})
            archive = scoped_crypt.set(self.crypt_director_reply)
            try:
                self.project()
                return advance(folder,project,journal)
            finally:
                scoped_crypt.reset(archive)
                character_authoring._REQUEST.reset(author)
                _TICK.reset(tick)
        runtime.advance = scoped_advance
        collect = runtime.collect
        def scoped_collect(folder,project):
            owner = (self,project['id'])
            launch = _LAUNCH.get()
            if folder != self.projects.folder(project['id']):
                deny()
            if launch == owner:
                # A later shot stopped at review while an earlier shot is still rendering.
                # Narrow this tick to read-only retrieval of already submitted receipts.
                saved = self.projects.read(project['id'])
                if saved.get('status') != 'collecting' or (saved.get('collection_return') or [None])[0] != 'needs_review':
                    deny()
            elif launch != (*owner,'collect'):
                deny()
            scope = _LAUNCH.set((*owner,'collect'))
            tick = _TICK.set({'owner':self,'id':project['id'],'collect':True})
            try:
                self.project()
                return collect(folder,project)
            finally:
                _TICK.reset(tick)
                _LAUNCH.reset(scope)
        runtime.collect = scoped_collect
        runtime.authoring = self.author_owner.authoring
        runtime.image_scope = self.image_scope
        runtime.film.client_for_model = self.video
        runtime.speech_provider = self.speech

    def crypt_director_reply(self,folder,identifier,name,block,payload,writing):
        from newsflow.character import studio_director_archive as archive
        from newsflow.intelligence.credentials import CredentialError
        from newsflow.oauth.vault import VaultError
        tick = _TICK.get() or {}
        match = archive.NAME.fullmatch(name)
        if (not match or tick.get('owner') is not self or tick.get('id') != identifier or tick.get('collect')
                or _LAUNCH.get() != (self,identifier) or folder != self.projects.folder(identifier)):
            deny()
        project = self.projects.read(identifier)
        ledger = project['ledger']
        sequence = 1 + sum(key.startswith('director:prior:') for key in ledger)
        expected = int(match[2])
        key = ('director:format-v2' if match[1]=='recovery' else 'director')
        if key == 'director' and expected < sequence:
            key = f'director:prior:{expected}'
        row = ledger.get(key,{})
        if project['status'] != 'running' or expected > sequence or key=='director:format-v2' and expected!=sequence:
            deny()
        if writing:
            if (expected != sequence or row.get('status')!='sending' or not block or len(payload)>archive.BLOCK
                    or key not in tick['used']):
                deny()
        elif (row.get('status') not in ('invalid_response','sending')
              or not any((row.get(field) or {}).get('file')==name for field in ('response_archive','response_diagnostic'))):
            deny()
        if block is not None and (not re.fullmatch(r'[a-f0-9]{64}',block[0]) or type(block[1]) is not int
                                  or not 0 <= block[1] < archive.MAX_BYTES//archive.BLOCK):
            deny()
        if not 0 < len(payload) <= (2*archive.BLOCK if block else 131072):
            deny()
        try:
            native = self._archive_native()
            method = native.protect if writing else native.unprotect
            return method(bytearray(payload),archive.entropy(identifier,name,block))
        except VaultError:
            raise CredentialError('대본 응답 보호 저장소를 사용할 수 없습니다.') from None

    def project(self):
        tick = _TICK.get()
        if not tick or tick.get('owner') is not self:
            deny()
        collecting = tick.get('collect') is True
        launch = (self,tick['id'],'collect') if collecting else (self,tick['id'])
        if _LAUNCH.get() != launch:
            deny()
        p = self.projects.read(tick['id'])
        from newsflow.character.studio_costs import project_costs
        paid = project_costs(p,self.app.state.sessions)['exposure']
        approval = p.get('approval',{})
        if (p['id'] != tick['id'] or p['status'] != ('collecting' if collecting else 'running') or approval.get('external_references') is not True
                or not 0 < money(approval.get('max_cost_usd')) or not collecting and paid > money(approval['max_cost_usd'])):
            deny()
        return p

    def sending(self, p, key, *, consume=False):
        if _TICK.get() and _TICK.get().get('collect'):
            deny()
        row = p['ledger'].get(key,{})
        if row.get('status') != 'sending':
            deny()
        if consume:
            used = _TICK.get()['used']
            if key in used:
                deny()
            used.add(key)
        return row

    def authorizes(self, instruction, schema, options, provider, request_id, kind, payload, image, ceiling):
        from newsflow.character.studio_director import (
            StudioPlan, PlanFieldRepair, CompressedMotion, SceneReview, COMPACT_DIRECTION,
            clip_review_instruction, FIELD_REPAIR_DIRECTION, director_request_settings, isolated_repair,
            director_options, truncated_director_limit,
        )
        from newsflow.character.studio_speech_review import SpeechVerdict, SEMANTIC_DIRECTION, spoken_words
        from newsflow.character import studio_library_translation as translation
        from newsflow.character import studio_image_review as still
        from newsflow.character import studio_closing_review as closing
        from newsflow.character import studio_script_audit as audit
        from newsflow.character.studio_production_mode import schema_for
        p = self.project()
        if provider != 'claude_api' or options.model != p['config']['director'] or not isinstance(payload,dict):
            return False
        if schema is audit.Audit:
            key = audit.review_key(p,self.app.state.sessions)
            valid = (audit.eligible(p) and p.get('stage')=='plan' and request_id==p['id']+':'+key
                     and instruction==audit._instruction(p['brief'].get('production_mode')) and kind=='analysis' and image is None
                     and options.max_tokens==audit.TOKENS and options.timeout==180 and payload==audit.document(p))
        elif schema is still.StillVerdict:
            key = request_id.removeprefix(p['id']+':').removesuffix(':sheet2')
            if (not key.startswith('still:') or request_id != still.review_id(p,key)
                    or kind != 'analysis'
                    or options.max_tokens != still.TOKENS or options.timeout != 120):
                return False
            source = key[6:].removesuffix(':clean').removesuffix(':detail')
            if key != still.inspection_key(p,source):
                return False
            expected, sheet, _, _ = still.review_input(p,self.projects.runtime.images(p),source)
            valid = payload == expected and image == sheet and instruction == still._inspection_direction(expected)
        elif schema is translation.LibraryEnglish:
            key = 'director'
            repair = p.get('director_repair') or {}
            if (repair.get('kind') != 'library_translation' or repair.get('state') != 'attempted'
                    or p.get('plan') or p.get('schema_replacement')):
                return False
            brief = {**p['brief'],'allowed_durations':p['config'].get('shot_durations',p['config']['durations'])}
            target = translation.prepare(self.projects.folder(p['id']),p,self.projects.runtime.registry,brief)
            sequence = 1 + sum(k.startswith('director:prior:') for k in p['ledger'])
            valid = (target and sequence >= 2 and request_id == f"episode:{p['id']}:script:{sequence}"
                     and instruction == translation.DIRECTION and payload == {'fields':target[1]}
                     and options.max_tokens == translation.token_limit(target[1]) and options.timeout == 120
                     and kind == 'script' and image is None)
        elif schema is schema_for(p['brief']) or (schema is PlanFieldRepair and schema_for(p['brief']) is StudioPlan):
            if (p.get('director_repair') or {}).get('kind')=='library_translation':
                return False
            key = 'director'
            sequence = 1 + sum(k.startswith('director:prior:') for k in p['ledger'])
            from newsflow.character import studio_schema_recovery as recovery
            expected = f"episode:{p['id']}:script:{sequence}"
            if p.get('schema_replacement'):
                if not recovery.evidence(p,self.app.state.sessions):
                    return False
                key, expected = recovery.KEY, recovery.request_id(p['id'])
            direction, settings = director_request_settings(p['brief'])
            if schema_for(p['brief']) is not StudioPlan:
                from newsflow.character.studio_director import prepare_director
                repair = p.get('director_repair') or {}
                expected_payload = prepare_director(
                    self.projects.runtime.registry, p['brief'], model=options.model,
                    repair_feedback=repair.get('feedback'))[-1][1]
                if payload != expected_payload:
                    return False
            plan_options = director_options(options.model,p['brief'],truncated_director_limit(p))
            tokens, timeout = plan_options.max_tokens, plan_options.timeout
            if schema is PlanFieldRepair:
                corrective = p.get('director_repair') or {}
                if key != 'director' or corrective.get('state') != 'attempted' or sequence < 2:
                    return False
                target = isolated_repair(self.projects.folder(p['id']),p)
                if not target:
                    return False
                _, index, fields, scene_context = target
                settings.update(scene_number=index+1,fields_in_order=fields,scene_context=scene_context,
                                correct_previous_plan=corrective['feedback'])
                direction += FIELD_REPAIR_DIRECTION
                tokens, timeout = 1600, 120
            valid = (instruction == direction and request_id == expected and kind == 'script' and image is None
                     and p.get('plan') is None and options.max_tokens == tokens and options.timeout == timeout
                     and all(k in payload and payload[k] == value for k,value in settings.items())
                     and payload.get('story_direction_version') == p['brief'].get('story_direction_version')
                     and payload.get('related_stories', []) == p['brief'].get('related_stories', [])
                     and payload.get('new_character_description', '') == p['brief'].get('new_character_description', '')
                     and payload.get('synopsis') == p['brief']['synopsis'])
        elif schema is SceneReview and instruction == closing.DIRECTION:
            if (kind != 'analysis' or options.max_tokens != closing.TOKENS or options.timeout != 120
                    or not p.get('scenes') or not p.get('plan') or not isinstance(image,bytes)):
                return False
            target = closing.prepare(self.projects.folder(p['id']),p,payload.get('frames_sha256'))
            if not target:
                return False
            key, expected, sheet = target
            valid = request_id == p['id']+':'+key and payload == expected and image == sheet
        elif schema is SpeechVerdict:
            match = re.fullmatch(re.escape(p['id'])+r':(speech-check:s([1-9]\d*)-l([1-9]\d*):([0-9a-f]{16}))',request_id)
            if (not match or instruction != SEMANTIC_DIRECTION or kind != 'analysis'
                    or image is not None or options.max_tokens != 600 or options.timeout != 90):
                return False
            key, index, number, short_hash = match.groups()
            scenes = (p.get('plan') or {}).get('scenes',[])
            if int(index)>len(scenes) or int(number)>len(scenes[int(index)-1]['dialogue']):
                return False
            line = scenes[int(index)-1]['dialogue'][int(number)-1]
            name = f'speech-{index}-{number}.wav'
            cache = p.get('voice_cache',{}).get(name,{})
            result = cache.get('result') or {}
            review = cache.get('review') or {}
            evidence = review.get('evidence') or {}
            folder = self.projects.folder(p['id'])
            wav = safe_path(folder/name,folder)
            checksum = result.get('sha256') or ''
            planned = [{'speaker':line['speaker'],'text':spoken_words(line['text']).strip()}]
            valid = (review.get('status') == 'uncertain' and evidence.get('semantic_review_eligible') is True
                     and checksum.startswith(short_hash) and result.get('path') == name and wav.is_file()
                     and sha256(wav.read_bytes()).hexdigest()==checksum and evidence.get('planned') == planned
                     and payload == {'plan':planned,'observed':[s['text'] for s in evidence['segments']]})
        else:
            key = request_id.removeprefix(p['id']+':')
            matched = re.fullmatch(r's([1-9]\d*)-t([1-9]\d*):(?:draft:)?(qc|compress)(?::([a-f0-9]{16})|:visual2:([a-f0-9]{64}))?',key)
            if (not matched or request_id != p['id']+':'+key or not 1 <= int(matched[1]) <= len(p['scenes'])):
                return False
            index = int(matched[1])-1
            row = p['scenes'][index]
            if ':draft:' in key:
                if matched[3]!='qc' or row.get('video_phase')!='draft':
                    return False
            elif matched[3]=='qc' and row.get('video_phase')=='draft':
                return False
            if matched[5]:
                from newsflow.character.studio_visual_recheck import key as visual_key, matches_clip
                if (matched[3] != 'qc' or row.get('visual_recheck') != key or key != visual_key(p,index)
                        or not matches_clip(self.projects.folder(p['id']),row)):
                    return False
            elif row.get('visual_recheck'):
                return False
            elif matched[4]:
                scenes = (p.get('plan') or {}).get('scenes',[])
                if matched[3] != 'qc' or not row.get('recheck') or not 0 < index < len(scenes):
                    return False
                previous = p['scenes'][index-1]
                digest = previous.get('last_frame_sha256') or ''
                boundary = scenes[index]
                continuous = boundary.get('transition') == 'continue'
                match_cut = boundary.get('transition') == 'cut' and boundary.get('cut_type') == 'match_cut'
                from newsflow.character.studio_endpoint import shared_setup
                linked = row.get('compare_previous') and shared_setup(p['plan'],index)
                if (not (continuous or match_cut or linked or row.get('reference_previous')) or row['id'] != boundary['id']
                        or previous['id'] != scenes[index-1]['id'] or previous['status'] != 'approved'
                        or not re.fullmatch(r'[a-f0-9]{64}',digest)
                        or row.get('recheck_parent_sha256') != digest or matched[4] != digest[:16]):
                    return False
                folder = self.projects.folder(p['id'])
                endpoint = safe_path(folder / previous.get('last_frame',''),folder)
                if not endpoint.is_file() or sha256(endpoint.read_bytes()).hexdigest() != digest:
                    return False
            elif matched[3] == 'qc' and row.get('recheck'):
                return False
            saved_plan = p.get('plan') or {}
            mode = saved_plan.get('production_mode')
            valid = (int(matched[2]) == row['attempt'] and options.max_tokens == 2000
                     and ((matched[3] == 'qc' and instruction == clip_review_instruction(saved_plan)
                           and payload.get('required_render_style') == (saved_plan.get('render_style') or None)
                           and (mode not in ('auto','storyboard') or payload.get('production_mode') == mode)
                           and schema is SceneReview and kind == 'analysis'
                           and row['status'] == 'downloaded' and isinstance(image,bytes) and 0 < len(image) < 2_000_000)
                          or (matched[3]=='compress' and instruction == COMPACT_DIRECTION and schema is CompressedMotion and kind=='script' and image is None)))
        return bool(valid and money(ceiling) == money(self.sending(p,key,consume=True)['bound_usd']))

    @contextmanager
    def image_scope(self, draft_id):
        p = self.project()
        matches = [k for k,v in p['ledger'].items() if v.get('draft_id') == draft_id and v['status']=='sending']
        if len(matches) != 1:
            deny()
        key, = matches
        row = self.images.app.state.image_studio.get(draft_id)
        selection = check_snapshot(row.options['selection'],'image')
        if selection != p['config']['image']:
            deny()
        engine = self.projects.runtime.images(p)
        plan = p['plan']
        style = plan['world']['visual_style']
        refs = list(row.options.get('references',[]))
        if p.get("still_edit"):
            from newsflow.character.studio_image_review import start_edit_spec
            if key != p["still_edit"]["key"] or row.options.get("purpose") != "character_scene":
                deny()
            prompt, expected = start_edit_spec(p)
        elif key.startswith('fix:'):
            from newsflow.character.studio_image_review import repair_spec
            prompt, expected, purpose = repair_spec(p,engine,key[4:])
            if row.options.get('purpose') != purpose:
                deny()
        elif key.startswith('portrait:'):
            member = next((c for c in plan['cast'] if key == 'portrait:'+c['id']),{})
            if not member or member.get('library_id') or row.options.get('purpose') != 'character_reference':
                deny()
            prompt, expected = engine._portrait_prompt(member,style), []
        else:
            match = re.fullmatch(r's(\d+)-t(\d+):(start|end)',key)
            if not match or not 1<=int(match[1])<=len(plan['scenes']) or row.options.get('purpose')!='character_scene':
                deny()
            index = int(match[1])-1
            if int(match[2]) != p['scenes'][index]['attempt']:
                deny()
            from newsflow.character.studio_endpoint import shooting_scene
            job = p['scenes'][index]
            parent = p['scenes'][index-1] if index else None
            scene = shooting_scene(plan,plan['scenes'][index],job,parent)
            if match[3] == 'start' and job.get('board_reference_mode') == 'cast_sheet_v1':
                if int(match[2]) != 1 or job.get('reference_previous'):
                    deny()
                sheet = engine.cast_sheet(p,index)
                if job.get('board_reference_asset') != sheet:
                    deny()
                scene['_cast_sheet'] = sheet
            prompt, expected = engine._board(plan,scene,p['cast_assets'],style,match[3])
            if len(expected) > 4:
                # Derive the exact ordered pages from the approved original cast, never draft inputs.
                from newsflow.character.studio_images import portrait_pages
                expected = portrait_pages(engine.images, expected)
        quote = engine._quote(prompt,expected)
        if (row.result['prompt'] != prompt or refs != expected or row.options.get('reference')
                or money(quote['reserveUsd']) != money(self.sending(p,key,consume=True)['bound_usd'])):
            deny()
        hashes = [sha256(self.app.state.image_studio.asset(r).read_bytes()).hexdigest() for r in refs]
        token = studio_image_access._REQUEST.set({'owner':self.images,'draft':draft_id,'used':False,
                  'portrait_edit':key.startswith(('fix:portrait:', 'fix:fix:portrait:')),
                  'character_reference_sha256':hashes,'character_quote':quote})
        try:
            yield
        except Exception as exc:
            draft = self.app.state.image_studio.get(draft_id)
            if (not self.app.state.image_studio.output(draft_id)
                    and (draft.options.get('image_budget') or {}).get('dispatchState') in {None,'not_sent'}):
                raise NotDispatched('이미지 전송 전에 중단됐습니다. OpenAI 모델 연결과 설정 한도를 확인하세요.') from exc
            raise
        finally:
            studio_image_access._REQUEST.reset(token)

    def active_key(self, provider):
        self.project()
        if _USE.get() != (self,provider):
            deny()

    @contextmanager
    def key_for(self, provider):
        self.project()
        if _TICK.get().get('collect') and provider!='higgsfield':
            deny()
        token = _USE.set((self,provider))
        try:
            yield
        finally:
            _USE.reset(token)

    def speech(self, config, name, line):
        p = self.project()
        m = re.fullmatch(r'speech-([1-9]\d*)-([1-9]\d*)\.wav',name)
        if not m or not config['enabled']:
            deny()
        scene = p['plan']['scenes'][int(m[1])-1]
        if line != scene['dialogue'][int(m[2])-1]:
            deny()
        saved = voice_settings(self.app.state.sessions)
        member = next((c for c in p['plan']['cast'] if c['id']==line['speaker']),{})
        if config != {**saved,'voice_id':member.get('voice_id') or saved['voice_id']}:
            deny()
        self.sending(p,'voice:'+name,consume=True)
        tts = ElevenLabsTTS(self.profile,config,consent=True,keys=self.voice_keys)
        expected = self.projects.folder(p['id'])/name
        class Voice:
            def subscription(_, count):
                if count != len(line['text']):
                    deny()
                with self.key_for('elevenlabs'):
                    return tts.subscription(count)
            def synthesize_timed(_,text,target,voice,seconds):
                if text != line['text'] or target!=expected or voice!='elevenlabs' or seconds!=180:
                    deny()
                marker = 'utterance:'+name
                if marker in _TICK.get()['used']:
                    deny()
                _TICK.get()['used'].add(marker)
                self.sending(self.project(),'voice:'+name)
                with self.key_for('elevenlabs'):
                    return tts.synthesize_timed(text,target,voice,seconds)
        return Voice()

    def video(self, model):
        from newsflow.character.studio_kling45 import K45, Kling45Client
        from newsflow.character.higgsfield_client import HiggsfieldVideoClient, MODEL
        from newsflow.character.kling import KlingClient, DEFAULTS
        from newsflow.character.studio_film import capabilities
        project = self.project()
        if project.get("still_edit") or project['config']['model'] != model:
            deny()
        spec = capabilities(model)
        client = (Kling45Client(self.video_keys.key) if model == K45 else
                  HiggsfieldVideoClient(self.video_keys.key) if model == MODEL else
                  KlingClient(self.video_keys.key,{**DEFAULTS,'video_model':model,
                  'native_resolution':spec['default_resolution'],'clip_seconds':min(spec['durations'])},precise=True))
        wrapped = ScopedVideo(self,client)
        if _TICK.get().get('collect'):
            from types import SimpleNamespace
            return SimpleNamespace(check=wrapped.check,fetch=wrapped.fetch)
        return wrapped


class ScopedVideo:
    def __init__(self, access, client):
        self.access,self.client = access,client

    def _reviewed_by_operator(self, p, key, checked):
        """Bind a manual still decision to the same reviewed draft and unfilmed take."""
        match = re.fullmatch(r'(?:fix:){0,2}(s([1-9]\d*)-t([1-9]\d*))(?::edit[1-9]\d*)?:(start|end)',key)
        if not match or int(match[2]) > len(p['scenes']):
            return False
        number = int(match[2])
        row = p['scenes'][number-1]
        signature = checked.get('signature')
        if (not signature or row.get('id') != p.get('current_scene_id')
                or row.get('attempt') != int(match[3]) or row.get('status') != 'planned'
                or row.get('receipt') or row.get('clip') or match[1]+':video' in p['ledger']
                or match[1]+':draft:video' in p['ledger']
                or not p['ledger'][key].get('draft_id') or 'fix:'+key in p['ledger']
                or (checked.get('decision') or {}).get('still_status') not in ('defect','uncertain')):
            return False
        board = dict(scene_id=row['id'],number=number,source=key,asset=checked['asset'],signature=signature)
        if (row.get('accepted_stills',{}).get(key) != board
                or not any(event.get('action') == 'accept-board' and event.get('stage') == 'storyboard'
                           and all(event.get(k)==v for k,v in board.items()) for event in p.get('operator_events',[]))):
            return False
        from newsflow.character.studio_image_review import review_input
        return review_input(p,self.access.projects.runtime.images(p),key)[2] == signature

    def upload_reference(self,path):
        p = self.access.project()
        if p.get("still_edit"):
            deny()
        names = set(p['cast_assets'].values())
        for key,item in p['ledger'].items():
            if not re.fullmatch(r'(?:fix:){0,2}s[1-9]\d*-t[1-9]\d*:(edit[1-9]\d*:start|start|end)',key) or item['status']!='received':
                continue
            if ':edit' in key and key != p['scenes'][0].get('edited_start'):
                continue
            if p['config'].get('image_review_version') == 1:
                from newsflow.character.studio_image_review import inspection_key
                receipt = p['ledger'].get(inspection_key(p,key),{})
                checked = receipt.get('result') or {}
                if (receipt.get('status')!='received' or checked.get('asset')!=item['result']
                        or (checked.get('decision',{}).get('still_status')!='pass'
                            and not self._reviewed_by_operator(p,key,checked))):
                    continue
            names.add(item['result'])
        known = {self.access.app.state.image_studio.asset(n) for n in names}
        folder = self.access.projects.folder(p['id'])
        endpoint_digest = None
        for row in p['scenes']:
            if row.get('last_frame') and row.get('last_frame_sha256'):
                frame = safe_path(folder/row['last_frame'],folder)
                if frame == Path(path) and sha256(frame.read_bytes()).hexdigest() == row['last_frame_sha256']:
                    known.add(frame)
                    if row.get('status') == 'approved':
                        endpoint_digest = row['last_frame_sha256']
        if Path(path) not in known:
            from newsflow.character.studio_film import capabilities
            from newsflow.character.studio_images import portrait_pages
            spec = capabilities(p["config"]["model"])
            current = next((s for s in p["plan"]["scenes"] if s["id"] == p.get("current_scene_id")), None)
            if not (spec and spec["image_references"] and current and len(current["characters"]) > 4):
                deny()
            portraits = [p["cast_assets"][actor] for actor in current["characters"]]
            store = self.access.app.state.image_studio
            if Path(path) not in {store.asset(name) for name in portrait_pages(store, portraits)}:
                deny()
        with self.access.key_for('higgsfield'):
            url = self.client.upload_reference(path)
        _TICK.get()['uploads'].add(url)
        if endpoint_digest is not None:
            _TICK.get().setdefault('endpoint_uploads',{})[url] = endpoint_digest
        return url

    def estimate(self,body):
        p = self.access.project()
        tick = _TICK.get()
        required = []
        for key in ('image_url','image_urls','first_frame_url','last_frame_url','last_image_url','end_image_url'):
            if key in body:
                value = body[key]
                required.extend(value if isinstance(value,list) else [value])
        if not required or not set(required)<=tick['uploads'] or not body.get('duration') in p['config']['durations']:
            deny()
        with self.access.key_for('higgsfield'):
            quoted = self.client.estimate(body)
        tick['quote'] = fingerprint(body), money(quoted)
        return quoted

    def estimate_final(self,draft_id,seconds):
        from newsflow.character.studio_draft import reviewed_id
        p = self.access.project()
        idx = next((i for i,r in enumerate(p['scenes']) if r['id']==p.get('current_scene_id')),None)
        if (idx is None or p['scenes'][idx]['seconds'] != seconds
                or draft_id != reviewed_id(self.access.projects.folder(p['id']),p,idx)):
            deny()
        with self.access.key_for('higgsfield'):
            quoted = self.client.estimate_final(draft_id,seconds)
        _TICK.get()['quote'] = fingerprint({'draft_id':draft_id}), money(quoted)
        return quoted

    def submit_scene(self,body,key):
        p = self.access.project()
        match = re.fullmatch(p['id']+r'-(s([1-9]\d*)-t([1-9]\d*))(-final)?',key)
        if not match or not 1<=int(match[2])<=len(p['scenes']):
            deny()
        idx = int(match[2])-1
        row = p['scenes'][idx]
        if row.get('reference_previous'):
            from newsflow.character.higgsfield_client import MODEL as SEEDANCE
            previous = p['scenes'][idx-1] if idx else {}
            refs = body.get('image_urls')
            digest = previous.get('last_frame_sha256')
            if (p['config']['model'] != SEEDANCE or previous.get('status') != 'approved'
                    or not isinstance(digest,str) or not re.fullmatch(r'[a-f0-9]{64}',digest)
                    or row.get('reference_previous_sha256') != digest
                    or row.get('request_parent_id') != previous['id'] or row.get('request_parent_sha256') != digest
                    or not isinstance(refs,list) or not refs
                    or _TICK.get().get('endpoint_uploads',{}).get(refs[0]) != digest):
                deny()
        from newsflow.character.studio_kling45 import K45
        charge = match[1]+':video'
        from newsflow.character.studio_single_video import valid_take
        if not valid_take(p,idx,row['seconds']):
            deny()
        if match[4]:
            from newsflow.character.studio_draft import reviewed_id
            if (p['config']['model'] != K45 or set(body) != {'draft_id'}
                    or body['draft_id'] != reviewed_id(self.access.projects.folder(p['id']),p,idx)):
                deny()
        elif p['config']['model'] == K45:
            draft = p['config'].get('kling_mode') == 'draft'
            if (p['config'].get('kling_mode') not in ('draft','direct') or body.get('draft') is not draft
                    or row.get('video_phase') != ('draft' if draft else 'direct') or row['status']!='planned'):
                deny()
            if draft:
                charge = match[1]+':draft:video'
        bound = self.access.sending(p,charge,consume=True)['bound_usd']
        if (row['attempt'] != int(match[3]) or not match[4] and row['seconds'] != body.get('duration')
                or _TICK.get().get('quote') != (fingerprint(body),money(bound))):
            deny()
        with self.access.key_for('higgsfield'):
            return self.client.submit_scene(body,key)

    def check(self,receipt):
        p = self.access.project()
        if not any(r.get('receipt')==receipt and r['status']=='submitted' for r in p['scenes']):
            deny()
        with self.access.key_for('higgsfield'):
            status = self.client.check(receipt)
        _TICK.get()['checked'] = status
        return status

    def fetch(self,status,target,cancel):
        p = self.access.project()
        if status is not _TICK.get().get('checked') or status.state != 'completed':
            deny()
        safe_path(Path(target),self.access.projects.folder(p['id']))
        with self.access.key_for('higgsfield'):
            return self.client.fetch(status,target,cancel)
