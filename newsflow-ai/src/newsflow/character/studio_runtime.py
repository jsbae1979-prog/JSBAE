"""Direct, cast, render and review one versioned film through the configured NewsFlow adapters."""
from __future__ import annotations

from copy import deepcopy
import math
import os
from pathlib import Path
import shutil
import wave

from .compose import digest
from .studio_steps import await_step
from .registry import CharacterRegistry, safe_path
from .schema import CharacterError
from .studio_image_review import StillBlocked, checked_asset
from .studio_title_styles import EDITORIAL_STYLES
from .studio_kling45 import K45, Kling45Client
from .studio_projects import (
    SCRIPT_REVIEW_MESSAGE, ClaudeOutcomeUnknown, NotDispatched, ResponseRejected, StudioError,
    money, needs_script_approval, save, storyboard_rejection,
)


def verified_endpoint(folder, parent):
    path = safe_path(folder/parent["last_frame"], folder)
    if not path.is_file() or digest(path) != parent["last_frame_sha256"]:
        raise StudioError("앞 장면의 검수 프레임이 변경됐습니다.")
    return path


def check_retake_reference(row, parent):
    expected = row.get("reference_previous_sha256")
    if not expected or not parent or parent.get("status") != "approved" or expected != parent.get("last_frame_sha256"):
        raise StudioError("재촬영에 지정한 앞 장면의 종료 프레임이 변경됐습니다. 현재 장면을 확인하세요.")


def confirmed_reshoot(technical, review, times, timeline=None):
    if technical:
        return bool(set(technical) & {"duration", "aspect_ratio", "black_last_frame", "luminance_flicker"})
    valid_count = 9 <= len(times) <= 18 if timeline else len(times) == 9
    if review.get("pass") is not False or review.get("material_contradiction") is not True or not valid_count:
        return False
    indices = set(review.get("evidence_frames", []))
    if timeline:
        return any(shot["start"] <= times[i-1] < times[j-1] < shot["end"]
                   and times[j-1]-times[i-1] <= .35
                   for shot in timeline for i in indices for j in indices if 1 <= i < j <= len(times))
    # Require corroboration in one ordered action burst, not unrelated stills.
    return any(len(indices.intersection(range(start, start + 3))) >= 2 for start in (1, 4, 7))


def apply_series_film_style(brief, scene):
    # Legacy receipts must still use the exact original prompt.
    style = brief.get("render_style")
    if style:
        scene = dict(scene, visual_style=style, render_style=style,
                     series_live_action=brief.get("style") == "실사풍")
    elif brief.get("series_style") == "실사풍":
        from .studio_director import LIVE_ACTION_STYLE
        style = LIVE_ACTION_STYLE
        scene = dict(scene, visual_style=style, series_live_action=True)
    else:
        return scene
    if "timed_world" in scene:
        scene["timed_world"] = dict(scene["timed_world"], visual_style=style)
    return scene


def stage_validated_plan(p, plan):
    """Share the review gate and production settings for validated drafts."""
    brief = p["brief"]
    from .studio_production_mode import story_length, AUTO_MAX_SECONDS
    if story_length(brief) and sum(s["seconds"] for s in plan["scenes"]) > AUTO_MAX_SECONDS:
        raise StudioError("자동 길이는 전체 45초 이내입니다. 이미지·영상 요청 전 대본 분량을 확인하세요.")
    if any(s["seconds"] not in p["config"].get("shot_durations", p["config"]["durations"]) for s in plan["scenes"]):
        raise StudioError("감독의 장면 길이가 선택한 모델의 허용 범위를 벗어났습니다.")
    p.update(title=plan["title"],plan=deepcopy(plan),stage="casting",
             scenes=[{"id":s["id"],"seconds":s["seconds"],"caption":s.get("caption",""),
                      "status":"planned","attempt":1} for s in plan["scenes"]])
    if brief.get("render_style"):
        from .studio_director import apply_render_style
        apply_render_style(brief, p["plan"])
        p["plan"]["render_style"] = brief["render_style"]
    if p["config"].get("shot_preflight_version") == 1:
        p["plan"]["shot_preflight_version"] = 1
    if "fixed_top_title" in p["config"]:
        p["plan"]["fixed_top_title"] = p["config"]["fixed_top_title"]
        p["plan"]["top_title_enabled"] = p["config"]["fixed_top_title"]
    if p["config"].get("safe_title_layout"):
        p["plan"]["safe_title_layout"] = True
        title_style = p["config"].get("screen_title_style")
        if title_style in ("two_line_hook", "full_width_hook", "paper_tag_v2", *EDITORIAL_STYLES):
            p["plan"]["screen_title_style"] = title_style
        if title_style in EDITORIAL_STYLES:
            p["plan"]["title_font_family"] = p["config"]["title_font_family"]
    if p["config"].get("caption_design_seed"):
        p["plan"]["caption_design_seed"] = p["config"]["caption_design_seed"]
    if p["config"].get("audio_policy_version") == 2:
        from .reaction_audio import wants_quiet
        p["plan"].update(audio_policy_version=2, audible_reactions=not wants_quiet(p["brief"].get("synopsis","")),
                         subtitles_enabled=p["brief"].get("subtitles_enabled",True),
                         music_enabled=p["brief"].get("music_enabled",True),
                         music_source=p["brief"].get("music_source","post"))
        if "dialogue_enabled" in brief:
            p["plan"]["dialogue_enabled"] = brief["dialogue_enabled"]
    if p["config"].get("continuity_audit_version")==1:
        p.update(stage="plan",message="완성된 대본 전체의 장면 연결 검토를 준비합니다.")
    elif needs_script_approval(p):
        p.update(status="awaiting_script_approval",stage="script_review",message=SCRIPT_REVIEW_MESSAGE)


class StudioRuntime:
    def __init__(self, state):
        from newsflow.intelligence.api_settings import APIBudgetService
        from .authoring import AuthoringAI
        from .studio_film import FilmEngine
        self.state = state
        self.registry = CharacterRegistry(state.config.data_dir, state.image_studio)
        self.authoring = getattr(state, "character_authoring", None) or AuthoringAI(
            state.api_keys, APIBudgetService(state.sessions))
        self.film = FilmEngine(self.client, state.character.ffmpeg, state.character.ffprobe)

    def client(self, model):
        from .higgsfield_client import HiggsfieldVideoClient, MODEL
        from .kling import KlingClient, DEFAULTS
        if self.state.character.video_override:
            return self.state.character.video_override
        key = self.state.character.video_keys.key
        if model == MODEL:
            return HiggsfieldVideoClient(key)
        if model == K45:
            return Kling45Client(key)
        from .studio_film import capabilities
        info = capabilities(model)
        return KlingClient(key, {**DEFAULTS, "video_model":model,
                                "native_resolution":info["default_resolution"],
                                "clip_seconds":min(info["durations"])}, precise=True)

    def settings(self, brief):
        from newsflow.creation.catalog import read_defaults
        from newsflow.intelligence.api_settings import read_api_settings
        from .studio_film import capabilities
        from .studio_director import director_options, director_quote, SCENE_CAST_LIMIT
        model = K45 if brief["model"] == "auto" else brief["model"]
        capability = capabilities(model)
        if not capability or not capability.get("durations"):
            raise StudioError("선택한 영상 모델의 지원 정보를 확인하세요.")
        for choice in brief["cast"]:
            self.registry.snapshot(choice["character_id"])
        director = read_api_settings(self.state.sessions, "claude_api").model
        try:
            from .studio_director import prepare_director
            timed = brief.get("kling_timeline_version")==1 and model == K45 and brief.get("duration_seconds") and brief["duration_seconds"] <= 45
            allowed = list(range(1,brief["duration_seconds"]+1)) if timed else capability["durations"]
            prepared = prepare_director(self.registry,{**brief,"allowed_durations":allowed},model=director)
            bound = director_quote(self.authoring, director, director_options(director,brief).max_tokens,prepared)["estimated_max_usd"]
        except ValueError:
            bound = None
        rate = (capability.get("pricing") or {}).get("per_second",{}).get("on")
        seconds = brief.get("duration_seconds")
        if seconds is not None:
            totals = {0}
            for second in range(1,seconds+1):
                if any(second-n in totals for n in capability["durations"]):
                    totals.add(second)
            if seconds not in totals:
                raise StudioError("선택한 모델의 장면 길이로 이 영상 길이를 구성할 수 없습니다.")
        note = "연출 계획을 확정한 뒤 장면마다 공급사 견적을 확인합니다."
        if rate and seconds:
            note = f"영상 {seconds}초 참고액 US${money(rate[0])*seconds:.2f}~{money(rate[1])*seconds:.2f}. 이미지·연출·품질 검사는 별도입니다."
        mode = brief.get("kling_mode","draft") if model == K45 else None
        if model == K45:
            prices = capability["pricing"]
            final = money(prices["final_per_second"])
            draft = money(prices["draft_per_second"]) if mode=="draft" else 0
            note = ("Kling 4.5 · 480p 시안 → Claude 통과 시 1080p 완성. " if draft
                    else "Kling 4.5 · 시안 없이 바로 1080p 제작. ")
            note += (f"{seconds}초 영상비 US${(draft+final)*seconds:.3f}." if seconds else f"초당 영상비 US${draft+final:.3f}.")
            note += " 이미지·연출·검수·재촬영은 별도입니다."
        if len(brief["cast"]) > 4 or any(x in brief.get("synopsis","") for x in ("단체사진","단체 사진","단체 촬영","전 직원")):
            note += f" 한 장면에 최대 {SCENE_CAST_LIMIT}명까지 함께 배치할 수 있습니다. 새 배역은 인물별 이미지 비용이 발생합니다."
        note += " Claude가 전체 대본의 소품·의상·동작 연결을 별도 1회 검토한 뒤 생성 이미지와 배역 참조를 검수합니다."
        note += " 장면 이미지 보류 시 승인액 안에서 같은 이미지의 확대 검수를 1회 추가합니다."
        from .studio_image_review import image_repair_enabled
        note += " 이미지 오류는 승인액 안에서 최대 2회 수정·재검수합니다." if image_repair_enabled(brief) else " 이미지 자동 수정은 꺼져 있습니다."
        timed = brief.get("kling_timeline_version")==1 and model == K45 and seconds and seconds <= 45
        if brief.get("auto_reshoots"):
            note += " 품질 오류가 확인되면 전체 영상을 최대 1회 다시 촬영합니다." if timed else " 영상 자동 재촬영은 오류 장면당 1회입니다."
        else:
            note += " 영상 재촬영은 직접 선택할 때만 진행합니다."
        if seconds is None and "production_mode" in brief:
            note += " 이야기에 맞게 전체 길이를 최대 45초 안에서 정합니다."
        if brief.get('production_mode','precise') != 'precise':
            if seconds:
                from .studio_single_video import clip_lengths
                count = len(clip_lengths(model,seconds))
                note += f" 촬영 {count}구간 · 이야기 장면 수와 별개입니다."
                if count == 1:
                    note += " 재촬영 시 전체 영상에 적용됩니다."
        elif timed:
            note += " 시간대별 숏을 한 번에 촬영합니다. 재촬영은 영상 전체에 적용됩니다."
        return {"model":model,"kling_mode":mode,"director":director, "durations":capability["durations"],
                **({"shot_durations":list(range(1,seconds+1))} if timed else {}),
                "image":{**read_defaults(self.state.sessions, "image"),"size":"864x1536"},
                "director_bound":bound, "estimate_usd":None, "estimate_note":note,"continuity_audit_version":1}

    def _directed(self, operation):
        from .studio_director import director_usage_usd
        author = self.authoring
        author.last_failure = None
        author.last_reservation = None
        try:
            result = operation()
        except Exception as exc:
            failure = author.last_failure or {}
            if failure.get("dispatched") is False:
                reason = failure.get("reason")
                messages = {
                    "studio_scope":"저장된 작품 설정과 현재 제작 단계가 일치하지 않습니다. 캐릭터 제작실의 프로그램 버전과 프로젝트 기록을 확인한 뒤 재개하세요.",
                    "request_shape":"감독 요청을 구성하는 중 모델의 입력 크기 또는 형식 조건을 충족하지 못했습니다. 작품의 입력·참조 구성을 확인하세요.",
                    "unresolved_requests":"Claude 접수 기록 중 진행 중이거나 결과가 확인되지 않은 요청이 있습니다. 해당 요청의 실행 기록을 확인한 뒤 재개하세요.",
                    "authentication_required":"Claude에 저장된 모델과 계정 인증을 확인한 뒤 재개하세요.",
                    "episode_limit":"Claude 예상 비용이 이 단계에 승인된 금액을 초과합니다. 표시된 비용을 확인하세요.",
                    "settings":"Claude 사용 승인과 모델별 단가·요청 한도를 설정에서 확인한 뒤 재개하세요.",
                }
                message = messages.get(reason, "Claude 전송 전 요청 조건을 충족하지 못했습니다. 캐릭터 배역·모델·참조 및 저장한 API 연결을 확인하세요.")
                raise NotDispatched(message+" 이번 요청은 전송되지 않았습니다.") from exc
            if failure.get("response_received") or (author.last_reservation and author.last_candidate is not None):
                raise ResponseRejected("Claude의 응답을 받았지만 장면 계획 또는 검수 형식이 맞지 않습니다. 사용 내역을 보존했습니다.") from exc
            if author.last_reservation and failure:
                http = failure.get("http") or {}
                raise ClaudeOutcomeUnknown(http.get("request_issue") or failure.get("reason"),
                                           http.get("http_status"),http.get("request_fields")) from exc
            raise
        return result, director_usage_usd(author)

    def images(self, p):
        from .studio_images import StudioImages
        return StudioImages(self.state.image_studio,self.registry,p["config"]["image"],
                            execution_scope=getattr(self,"image_scope",None))

    def _image(self, p, folder, journal, key, estimate, dispatch):
        def on_draft(identifier):
            p["ledger"][key]["draft_id"] = identifier
            save(folder,p)
        return journal.paid(key, estimate, lambda:dispatch(on_draft))

    @staticmethod
    def recoverable(p):
        return all(entry.get("draft_id") for entry in p["ledger"].values() if entry["status"] == "sending")

    def _recover_images(self, p, preserved_rejection=None):
        for key,item in p["ledger"].items():
            if key == "director" and preserved_rejection:
                continue
            if item["status"] != "sending":
                continue
            if item.get("draft_id"):
                images = self.images(p)
                try:
                    asset = images.recover(item["draft_id"])
                except ResponseRejected:
                    item["status"] = "invalid_response"
                    raise
                if asset:
                    item.update(status="received", result=asset, actual_usd=images.last_receipt.get("observed_usd"))
                    continue
            raise StudioError("이전 요청의 공급사 결과가 아직 확인되지 않았습니다.")

    def advance(self, folder, p, journal):
        if p.get("still_edit"):
            from .studio_image_review import edit_start
            self._recover_images(p)
            return edit_start(self,folder,p,journal)
        from .studio_director import (LibraryProfileConstraint, PlanConstraint, direct, director_options, director_quote, plan_repair_feedback,
                                      truncated_director_limit,
                                      director_diagnostic_message, remember_failed_plan, recovered_plan, saved_candidate)
        from . import studio_schema_recovery as recovery
        from . import studio_library_translation as translation
        from .authoring import STUDIO_DIRECTOR_WIRE_VERSION
        from .studio_single_video import pack
        if p.get("plan") and p.get("config",{}).get("continuity_audit_version")==1 and not p.get("continuity_audit"):
            from .studio_script_audit import run
            run(self,p,journal)
            pack(p)
            if not needs_script_approval(p):
                return False
        else:
            pack(p)
        if needs_script_approval(p):
            p.update(status="awaiting_script_approval",stage="script_review",message=SCRIPT_REVIEW_MESSAGE)
            return False
        proof = recovery.evidence(p, getattr(journal,'sessions',None))
        try:
            self._recover_images(p, proof)
        except ResponseRejected:
            if not storyboard_rejection(p):
                raise
        if storyboard_rejection(p):
            return self._drain_rejected(folder,p)
        if not p.get("plan"):
            key = recovery.KEY if proof else "director"
            if proof:
                p["schema_replacement"] = proof
            else:
                p["director_wire_version"] = STUDIO_DIRECTOR_WIRE_VERSION
            corrective = p.get("director_repair") if p["config"].get("audio_policy_version") == 2 else None
            if p["brief"].get("story_direction_version") == 1 and "related_stories" not in p["brief"]:
                from .studio_story_history import select_story_history
                p["brief"]["related_stories"] = select_story_history(folder, p["brief"], sessions=getattr(journal,"sessions",None))
                save(folder, p)
            brief = {**p["brief"],"allowed_durations":p["config"].get("shot_durations",p["config"]["durations"])}
            previous = p["ledger"].get(key,{})
            previous_limit = truncated_director_limit(p)
            local_plan = previous.get('result') if previous.get('status')=='received' else None
            source = translation.latest_response(p) if not proof and previous.get('status')=='not_sent' else previous
            target = None
            if source.get("status") == "invalid_response":
                local_plan = recovered_plan(folder,p,source.get("response_diagnostic") or {},self.registry,brief)
                if local_plan is None and corrective and not proof:
                    target = translation.prepare(folder,p,self.registry,brief)
                    if target:
                        corrective['kind']='library_translation'
                    elif corrective.get('kind')=='library_translation':
                        raise StudioError("캐릭터 보관함 번역 원본과 접수 결과를 확인하세요. 추가 요청은 보내지 않습니다.")
                    elif corrective.get('state')=='pending' and saved_candidate(folder,p,source.get('response_diagnostic') or {}) is None:
                        raise StudioError("보관된 감독 원본을 확인할 수 없어 유료 보정을 시작하지 않았습니다.")
                if local_plan is None and not target and not previous_limit and not (corrective and corrective["state"] == "pending" and not proof):
                    prefix = "감독의 자동 보정 한 회를 사용했습니다. " if corrective or proof else ""
                    raise StudioError(prefix+director_diagnostic_message(previous)+" 새 유료 요청은 전송하지 않았습니다.")
            if local_plan is None and not target and corrective and corrective["state"] == "attempted" and p["ledger"].get("director",{}).get("status") != "received":
                raise StudioError("감독의 자동 보정 한 회를 사용했습니다. 마지막 응답과 사용 내역을 확인하세요.")
            if local_plan is None:
                tokens = translation.token_limit(target[1]) if target else director_options(p["config"]["director"],brief,previous_limit).max_tokens
                from .studio_director import prepare_director
                prepared = None if target else prepare_director(
                    self.registry,brief,model=p["config"]["director"],previous_limit=previous_limit,before_reservation=True,
                    repair_feedback=corrective["feedback"] if corrective else None,
                    repair_source=(folder,p) if corrective else None)
                bound = director_quote(self.authoring,p["config"]["director"],tokens,prepared)["estimated_max_usd"]
                p["config"]["director_bound"] = bound
            def make_plan():
                attempt = 1 + sum(k.startswith("director:prior:") for k in p["ledger"])
                kwargs = {"previous_limit":previous_limit} if previous_limit else {}
                if corrective:
                    corrective["state"] = "attempted"
                    save(folder,p)
                    kwargs["repair_feedback"] = corrective["feedback"]
                    kwargs["repair_source"] = (folder,p)
                def generate():
                    from .studio_director_archive import on_reply, store
                    def archive(reply):
                        p['ledger'][key]['response_archive'] = store(folder,p,key,attempt,reply)
                        save(folder,p)
                    observer = on_reply.set(archive)
                    try:
                        if target:
                            from newsflow.intelligence.provider import Options
                            options = Options(model=p['config']['director'],max_tokens=tokens,timeout=120)
                            result = self.authoring.generate(translation.DIRECTION,{'fields':target[1]},
                                translation.LibraryEnglish,options,provider='claude_api',consent=True,
                                request_id=f"episode:{p['id']}:script:{attempt}",max_reserved_usd=bound)
                            return translation.apply(target,result)
                        plan = direct(self.authoring,self.registry,brief,model=p["config"]["director"],prepared=prepared,
                                      request_id=recovery.request_id(p["id"]) if proof else f"episode:{p['id']}:script:{attempt}",consent=True,max_reserved_usd=bound,
                                      **kwargs)
                        if any(s["seconds"] not in brief["allowed_durations"] for s in plan["scenes"]):
                            raise PlanConstraint("감독의 장면 길이가 모델의 허용 범위를 벗어났습니다.")
                        return plan
                    except (ValueError, CharacterError) as exc:
                        remember_failed_plan(p,self.authoring,key,exc,max_tokens=tokens if not corrective else None)
                        archived = p["ledger"][key].get("response_archive") or {}
                        # A truncated reply is not a correction of a complete, metered script.
                        if (not corrective and (not previous_limit or isinstance(exc, PlanConstraint))
                                and archived.get("file") and p["config"].get("audio_policy_version") == 2):
                            feedback = plan_repair_feedback(self.authoring, exc, brief)
                            if feedback:
                                seconds = brief.get("duration_seconds")
                                total = sum(feedback["previous_scene_seconds"])
                                if seconds and total and total != seconds:
                                    feedback["issues"].append(
                                        f"장면 합계 {total}초를 목표 {seconds}초로 맞추고 각 행동과 반응 시간도 함께 확인하세요.")
                                p["director_repair"] = {"state":"pending","feedback":feedback}
                                if isinstance(exc,LibraryProfileConstraint):
                                    p["director_repair"]["kind"]="library_translation"
                        raise
                    finally:
                        on_reply.reset(observer)
                return self._directed(generate)
            try:
                plan = local_plan if local_plan is not None else journal.paid(key,bound,make_plan)
            except ResponseRejected:
                if truncated_director_limit(p):
                    p["message"] = "대본 응답이 출력 한도에서 끝났습니다. 누적 승인액 안에서 출력 한도를 높여 한 번 다시 작성합니다."
                    return False
                if not corrective and p.get("director_repair",{}).get("state") == "pending":
                    p["message"] = "응답에서 확인한 대본 오류를 반영해 승인 금액 안에서 한 번 보정합니다."
                    return False
                entry = p["ledger"].get(key,{})
                if entry.get("response_diagnostic"):
                    raise ResponseRejected(director_diagnostic_message(entry)) from None
                raise
            stage_validated_plan(p, plan)
            return False
        plan = p["plan"]
        style = plan["world"]["visual_style"]
        if p["brief"].get("render_style") and style != p["brief"]["render_style"]:
            raise StudioError("저장된 대본과 선택한 그림체가 다릅니다. 이미지와 촬영을 진행하기 전에 대본을 확인해 주세요.")
        images = self.images(p)
        for member in plan["cast"]:
            key = member["id"]
            if key in p["cast_assets"]:
                continue
            p.update(stage="casting",message=member["name"]+"의 대표 이미지를 준비하고 있습니다.")
            bound = images.portrait_quote(member,style)["reserveUsd"]
            def portrait(callback):
                asset = images.portrait(member,style,consent=True,max_reserved_usd=bound,on_draft=callback)
                return asset, images.last_receipt.get("observed_usd")
            asset = self._image(p,folder,journal,"portrait:"+key,bound,portrait)
            if p["config"].get("image_review_version") == 1 and not member.get("library_id"):
                try:
                    asset = checked_asset(self,folder,p,journal,images,"portrait:"+key)
                except StillBlocked as exc:
                    p["held_portrait"] = key
                    raise StudioError(f"{exc} 새 작품에서 캐릭터 설명을 조정하거나 보관함에서 배역을 선택하세요.") from exc
            if p["brief"]["save_characters"]:
                p.setdefault("saved_cast",{})[key] = images.save_member(member,asset,style)
            p["cast_assets"][key] = asset
            return False
        waiting = False
        for index, (scene, row) in enumerate(zip(plan["scenes"],p["scenes"], strict=True)):
            if row["status"] == "approved":
                continue
            from .studio_endpoint import shared_setup
            if (p["config"].get("shot_preflight_version") == 1 and row["status"] == "planned"
                    and row["attempt"] == 1 and shared_setup(plan,index)
                    and f"s{index+1}-t1:video" not in p["ledger"]):
                from .higgsfield_client import MODEL as SEEDANCE
                previous = p["scenes"][index-1]
                if previous["status"] != "approved":
                    continue
                verified_endpoint(folder,previous)
                row["compare_previous"] = True
                if p["config"]["model"] == SEEDANCE:
                    row.update(reference_previous=True,auto_reference=True,
                               reference_previous_sha256=previous["last_frame_sha256"])
            if row.get("reference_previous"):
                from .higgsfield_client import MODEL as SEEDANCE
                if not index or p["config"]["model"] != SEEDANCE:
                    raise StudioError("앞 장면을 참조하려면 두 번째 이후 장면과 Seedance Reference 모델이 필요합니다.")
            parent = p["scenes"][index-1] if index and (scene["transition"] == "continue" or row.get("reference_previous")) else None
            if row.get("reference_previous") and row["status"] == "planned":
                # A crash after the receipt was persisted must not upload or quote again.
                stem = f"s{index+1}-t{row['attempt']}"
                received = p["ledger"].get(stem+":video",{})
                if received.get("status") == "received":
                    row.update(status="submitted",receipt=received["result"],target=stem+".mp4")
                    return False
            if row.get("reference_previous") and row["status"] == "submitted":
                p["current_scene_id"] = row["id"]
                take = "재촬영" if row["attempt"] > 1 else "촬영"
                p["message"] = f"{index+1}/{len(p['scenes'])} 장면의 {take} 결과를 확인하고 있습니다."
                if self._poll(folder,p,row):
                    return False
                waiting = True
                continue
            if parent and parent["status"] != "approved":
                continue
            if row.get("reference_previous") and row["status"] == "planned":
                check_retake_reference(row,parent)
            match = index > 0 and (scene.get("cut_type") == "match_cut" or row.get("compare_previous"))
            if match and row["status"] in {"awaiting_parent", "downloaded"} and p["scenes"][index-1]["status"] != "approved":
                continue
            p["current_scene_id"] = row["id"]
            p["message"] = f"{index+1}/{len(p['scenes'])} 장면을 제작하고 있습니다."
            if row.get("video_phase") == "draft":
                p.update(stage="video",message=f"{index+1}/{len(p['scenes'])} 장면 · 480p 시안을 제작하고 있습니다.")
            elif row.get("video_phase") in ("direct","final"):
                p.update(stage="video",message=f"{index+1}/{len(p['scenes'])} 장면 · 1080p 영상을 제작하고 있습니다.")
            if row["status"] == "awaiting_parent":
                prior = p["scenes"][index-1]
                verified_endpoint(folder, prior)
                last_review = row.get("review_parent_sha256", row.get("parent_sha256") if parent else None)
                if last_review == prior["last_frame_sha256"]:
                    row["status"] = "approved"
                else:
                    row.update(status="downloaded", recheck=True)
                return False
            if row["status"] == "submitted":
                if self._poll(folder,p,row):
                    return False
                waiting = True
                continue
            if waiting and p.get("brief",{}).get("review_mode") == "manual":
                return True
            try:
                self._scene(folder,p,journal,images,index,scene,row,parent)
            except StillBlocked as error:
                row.update(status="review",quality_verdict="NEEDS_REVIEW",quality_message=str(error))
                p.update(status="needs_review",message=str(error)+" 해당 장면의 연출을 확인하세요.")
            except ResponseRejected:
                if not storyboard_rejection(p):
                    raise
                return self._drain_rejected(folder,p)
            return False
        if waiting:
            return True
        if not all(row["status"] == "approved" and row.get("video_phase") != "draft" for row in p["scenes"]):
            raise StudioError("앞 장면의 품질 검토 결과를 확인하세요.")
        if await_step(p,"editing",None,identity=[r.get("sha256") for r in p["scenes"]]):
            return False
        message = "장면과 감정 표현음·배경음악을 합성하고 있습니다." if plan.get("dialogue_enabled") is False else "자막과 음성을 맞추고 있습니다."
        p.update(stage="editing",message=message,current_scene_id=None)
        from .studio_title_preference import begin_edit
        begin_edit(folder,p)
        edit_dir = safe_path(folder / f"edit-{p['generation']}",folder)
        edit_dir.mkdir(exist_ok=True)
        voices = [{**line,"path":folder/line["path"]} for r in p["scenes"] for line in r.get("voices",[])]
        from .studio_marks import edit_settings, take_marks, completion_message
        edit_plan = {**plan, **edit_settings(p),
                     "scenes":[{**scene,**take_marks(row),**{k:row[k] for k in ("audio_mode","speech_cues","speech_source_sha256") if k in row},
                                     "picture_reframe":(row.get("review") or {}).get("picture_reframe"),
                                     "seconds":row["seconds"],"external_voice":bool(row.get("voices"))}
                                    for scene,row in zip(plan["scenes"],p["scenes"],strict=True)]}
        result = self.film.compose(edit_plan,[folder/r["clip"] for r in p["scenes"]],edit_dir,voices=voices)
        final = folder / f"final-{p['generation']}.mp4"
        movie = Path(result["file"])
        if not movie.is_absolute():
            movie = edit_dir / movie
        movie = safe_path(movie,edit_dir)
        if final.exists():
            if digest(final) != result["sha256"]:
                raise StudioError("저장된 완성본과 편집 기록의 해시가 다릅니다.")
        else:
            try:
                os.link(movie,final)
            except OSError:
                pending = final.with_suffix(".partial")
                shutil.copyfile(movie,pending)
                pending.replace(final)
        p["edit"] = result
        p["caption_directory"] = edit_dir.name
        p.update(output=final.name,output_sha256=digest(final),stage="complete",status="complete",
                 message=completion_message("완성 영상을 저장했습니다.", result))
        return False

    def _drain_rejected(self,folder,p):
        waiting = [row for row in p["scenes"] if row["status"] == "submitted"]
        if waiting:
            p["message"] = "이미지 요청이 거절되어 이미 접수한 영상의 결과를 먼저 회수하고 있습니다."
            for row in waiting:
                if self._poll(folder,p,row):
                    return False
            return True
        blocked = storyboard_rejection(p)
        output = self.state.image_studio.output(blocked[3])
        details = (output.result or {}) if output else {}
        status = details.get("http_status")
        prefix = f"이미지 공급사 응답 HTTP {status}. " if type(status) is int else ""
        raise ResponseRejected(prefix + f"{blocked[0]+1}번 장면의 {('시작' if blocked[1]=='start' else '종료')} 화면 묘사를 수정한 뒤 재개하세요. 이미 접수한 영상과 실패 기록은 보관했습니다.")

    def _poll(self, folder, p, row):
        path = safe_path(folder / row["target"],folder)
        diagnostics = {}
        if hasattr(type(self.film), "poll_with_facts"):
            state = self.film.poll_with_facts(p["config"]["model"], row["receipt"], path, diagnostics)
        else:
            state = self.film.poll(p["config"]["model"],row["receipt"],path)
        if state == "completed":
            row.update(status="downloaded",clip=path.name,sha256=digest(path))
            if row.get("video_phase"):
                kind = "480p 시안" if row["video_phase"] == "draft" else "1080p 본편"
                p.update(stage="quality",message=f"Claude가 {kind}의 동작과 장면 연결을 검수하고 있습니다.")
            return True
        if state in {"failed","nsfw","canceled"}:
            from .studio_costs import terminal_message
            row.update(status="failed",provider_status=state,quality_message=terminal_message(state))
            if diagnostics:
                row.update(diagnostics)
                row["quality_message"] += " 공급사 응답 · " + diagnostics["provider_hint"]
            if state == "nsfw":
                from .studio_moderation import analyze, notice
                report = analyze(p, p["scenes"].index(row))
                if report:
                    row["moderation_analysis"] = report
                    row["quality_message"] = terminal_message(state, auto=True) + notice(report)
            p.update(status="needs_review", message=row["quality_message"])
            return True
        return False

    def collect(self,folder,p):
        for index,row in enumerate(p['scenes'],1):
            if row['status']=='submitted' and row.get('receipt'):
                stem = f"s{index}-t{row['attempt']}"
                preview = row.get("video_phase") == "draft"
                known = p['ledger'].get(stem+(':draft:video' if preview else ':video'),{})
                expected = stem+('-draft.mp4' if preview else '.mp4')
                if known.get('status')!='received' or known.get('result')!=row['receipt'] or row.get('target')!=expected:
                    raise StudioError('접수 기록과 영상 저장 위치가 일치하지 않습니다.')
                self._poll(folder,p,row)
                p['status']='collecting'
                save(folder,p)
        return any(row['status']=='submitted' and row.get('receipt') for row in p['scenes'])

    def _scene(self,folder,p,journal,images,index,scene,row,parent):
        from .studio_director import compact_motion, review_scene, review_quote
        from .studio_film import capabilities
        plan, model = p["plan"],p["config"]["model"]
        prefix = f"s{index+1}-t{row['attempt']}"
        from .studio_single_video import valid_take, timed_scene, align_voices
        if not valid_take(p,index,row["seconds"]):
            raise StudioError("단일 촬영 시간표가 변경되어 추가 요청을 보내지 않았습니다.")
        if row["status"] == "draft_passed":
            if await_step(p,"draft",index,identity=row.get("sha256")):
                return
            from .studio_draft import finalize
            return finalize(self.film,folder,p,journal,index)
        draft = model == K45 and p["config"]["kling_mode"] == "draft" and row.get("video_phase") != "final"
        take = prefix+("-draft" if draft else "")
        from .studio_endpoint import shooting_scene
        scene = shooting_scene(plan,scene,row,parent)
        if plan.get("single_video"):
            scene = timed_scene(plan,scene)
        if p["config"].get("shot_preflight_version") == 1:
            scene["shot_preflight"] = True
        scene.update(seconds=row["seconds"], external_voice=bool(row.get("voices")))
        from .studio_marks import filming_policy
        effects = filming_policy(p)
        if row.get("reference_previous"):
            scene.update(reference_previous=True,match_reference=True)
            if row["status"] == "planned":
                check_retake_reference(row,parent)
                start = verified_endpoint(folder,parent)
        measured = plan.get("audio_policy_version") == 2
        if measured:
            from .studio_audio_policy import scene_audio
            policy = scene_audio(plan,scene,p["brief"],capabilities(model))
            scene.update(policy)
            row["audio_mode"] = policy["audio_mode"]
        if row["status"] == "downloaded":
            p["stage"] = "quality"
            clip = safe_path(folder/row["clip"],folder)
            if digest(clip) != row["sha256"]:
                raise StudioError("저장된 영상이 바뀌었습니다. 장면을 확인하세요.")
            if model == K45:
                p["message"] = f"{index+1}번 장면 · Claude가 " + ("480p 시안을" if draft else "1080p 영상을") + " 검수하고 있습니다."
            check_dir = safe_path(folder/(take+"-qc"),folder)
            check_dir.mkdir(exist_ok=True)
            prior = parent
            if prior is None and index and (scene.get("cut_type") == "match_cut" or row.get("compare_previous")):
                prior = p["scenes"][index-1]
                scene["match_reference"] = True
            previous = verified_endpoint(folder, prior) if prior is not None else None
            params = (row.get("request") or {}).get("params",{})
            if params.get("multi_shots") is True:
                durations = [shot.get("duration") for shot in params.get("multi_prompt",[])]
                if (len(durations) == len(scene.get("shots",[])) and all(type(d) is int and d > 0 for d in durations)
                        and sum(durations) == scene["seconds"]):
                    scene["executed_shot_seconds"] = durations
            if effects:
                scene["native_marks"] = effects
            quality = self.film.inspect(clip,check_dir,scene,previous_frame=previous if parent else None)
            if model == K45:
                media = quality["media"]
                short_side = min(media["width"],media["height"])
                if (draft and not 448 <= short_side <= 512) or (not draft and short_side < 1080):
                    raise StudioError("수신한 영상 해상도가 요청과 다릅니다. 원본을 보관하고 후속 제작을 중단했습니다.")
            row["metrics"] = quality.get("metrics",{})
            row["action_times"] = quality.get("action_times", [])
            if previous is not None and (scene["transition"] == "continue" or row.get("compare_previous")
                                         or row.get("reference_previous") and scene.get("shot_preflight")):
                first = safe_path(Path(quality["first_frame"]),folder)
                row["boundary_frames"] = {
                    "previous_clip_sha256":prior["sha256"], "previous_end":prior["last_frame"],
                    "previous_end_sha256":digest(previous), "clip_sha256":row["sha256"],
                    "first_frame":first.relative_to(folder).as_posix(), "first_frame_sha256":digest(first),
                }
                scene["compare_incoming_boundary"] = True
            # A small pixel change or a large boundary difference is a cue for visual
            # inspection, not proof of missing action or broken continuity.
            technical = [k for k in quality["issues"] if k not in {"no_observed_motion", "continuity_jump"}]
            semantic = {}
            visual_recheck = row.get("visual_recheck")
            local_recheck = row.get('ambient_reassessment') or {}
            reuse_visual = local_recheck.get('pending') is True
            speech = None
            if not technical:
                if measured and row["audio_mode"] != "external":
                    from .studio_speech_review import inspect_speech
                    speech = row.get("native_speech_review") or row.get("speech_review")
                    if (not speech or row.get("speech_checked_sha256") != row["sha256"]
                            or speech["status"] == "unavailable"):
                        wordless_source = scene.get("dialogue_enabled") is False or (
                            (scene.get("music_source") == "native" or scene.get("audible_reactions"))
                            and not scene["native_dialogue"])
                        speech = inspect_speech(clip,scene["native_dialogue"],ffmpeg=self.film.ffmpeg,
                                                **({"wordless":True} if wordless_source else {}))
                        row.update(speech_review=speech,speech_checked_sha256=row["sha256"])
                    if speech["status"] == "unavailable":
                        raise StudioError(speech["reason"]+" 음성 인식 도구를 확인한 뒤 같은 촬영분으로 재개하세요.")
                    scene["speech_review"] = speech
                scene["action_times"] = row["action_times"]
                if effects:
                    scene["effect_context"] = quality.get("effect_context", [])
                if scene.get("shot_timeline"):
                    scene["sample_map"] = quality.get("metrics",{}).get("shot_samples",[])
                    scene["rhythm"] = quality.get("metrics",{}).get("rhythm",{})
                if quality.get("near_end_frame"):
                    scene["near_end_frame"] = quality["near_end_frame"]
                    scene["near_end_seconds"] = quality["near_end_seconds"]
                review_id = prefix+(":draft:qc" if draft else ":qc")
                if visual_recheck:
                    from .studio_visual_recheck import key as visual_key
                    if (visual_recheck != visual_key(p,index) or
                            p["ledger"].get(visual_recheck,{}).get("status") == "invalid_response"):
                        raise StudioError("이전 촬영본이나 검수 기록이 변경되었습니다.")
                    review_id = visual_recheck
                if row.get("recheck"):
                    row["recheck_parent_sha256"] = prior["last_frame_sha256"]
                    review_id += ":" + prior["last_frame_sha256"][:16]
                if reuse_visual:
                    receipt = p['ledger'].get(review_id, {})
                    semantic = receipt.get('result') or {}
                    if (local_recheck.get('review_receipt') != review_id or local_recheck.get('sha256') != row['sha256']
                            or receipt.get('status') != 'received' or semantic.get('pass') is not True
                            or semantic != row.get('review')):
                        raise StudioError('보관한 영상 검수 결과가 변경되었습니다. 음향 재검수를 중지했습니다.')
                else:
                    frames = [Path(quality[k]) for k in ("first_frame","middle_frame","last_frame")]
                    frames.extend(Path(frame) for frame in quality.get("action_frames", []))
                    refs = [self.state.image_studio.asset(p["cast_assets"][k]) for k in scene["characters"]]
                    if previous:
                        frames.append(previous)
                    # Packed films can use different casts in different sections.
                    frames.extend(refs[:24])
                    bound = review_quote(self.authoring,p["config"]["director"])["estimated_max_usd"]
                    semantic = journal.paid(review_id,bound,lambda:self._directed(lambda:
                        review_scene(self.authoring,{**plan, "reaction_style":p.get("brief",{}).get("reaction_style","off")},
                                     scene,frames,model=p["config"]["director"],
                                     request_id=p["id"]+":"+review_id,consent=True,max_reserved_usd=bound)))
            if speech and speech["evidence"].get("semantic_review_eligible") and semantic.get("speech_verdict"):
                from .studio_speech_review import resolve_semantic
                speech = resolve_semantic(speech,semantic["speech_verdict"],request_id=p["id"]+":"+review_id)
                row["speech_review"] = speech
            if measured and not technical and not draft:
                from .studio_audio_policy import can_replace_offscreen
                if not visual_recheck and can_replace_offscreen(scene,semantic,speech):
                    # The recorded picture is usable. Replace the whole mixed source track
                    # only when both the script and observed shot put the voice off camera.
                    replacement = {**scene,"external_indices":list(range(len(scene["dialogue"])))}
                    dubbed = self._voices(folder,p,replacement,index,journal)
                    if scene.get("shot_timeline"):
                        align_voices(dubbed,replacement)
                    if sum(v["duration"] for v in dubbed) <= row["seconds"]-.12:
                        row.update(voices=dubbed, audio_mode="external", native_speech_review=speech,
                                   speech_review={"status":"pass","reason":"화면 밖 대사를 별도 음성으로 검수했습니다."},
                                   audio_repair="replace_offscreen_mix",speech_cues=[])
                        speech = None
            speech_issue = bool(speech and speech["status"] != "pass")
            if (not technical and not speech_issue and not reuse_visual and not visual_recheck
                    and semantic.get("closing_only_unclear") and quality.get("near_end_frame")):
                from .studio_closing_review import eligible, recheck
                if eligible(p, index, semantic):
                    semantic = recheck(self, folder, p, journal, semantic, quality)
                    if semantic.get("pass"):
                        p["message"] = "마지막 장면 확대 재검토를 통과했습니다. 합성을 이어갑니다."
            if technical or not semantic.get("pass") or speech_issue:
                issues = list((quality.get("issue_labels") or technical) if technical else semantic.get("issues") or [])
                if speech_issue:
                    issues.append(speech["reason"])
                if not issues:
                    issues.append("장면 품질 재검토 필요")
                # Findings describe a rejected take. They must never become positive filming instructions.
                correction = semantic.get("correction") or quality.get("corrective_direction") or ""
                if speech_issue:
                    correction += " Follow the listed Korean lines exactly once. Do not improvise." if scene.get("native_dialogue") else "No spoken words."
                row.update(status="review",quality_message=" · ".join(issues), correction=correction.strip())
                row.pop("retake_motion", None)
                if (semantic.get("retake_motion") and semantic.get("material_contradiction")
                        and not scene.get("shots") and not scene.get("shot_timeline")):
                    row["retake_motion"] = semantic["retake_motion"]
                row["review"] = semantic
                confirmed = confirmed_reshoot(technical, semantic, row["action_times"], scene.get("shot_timeline")) or bool(speech and speech["status"]=="mismatch")
                # Prefer the existing local edit path for technical-only issues or an intact prior take.
                reusable = any(old["id"] == row["id"] and old.get("status") == "approved" and old.get("clip")
                               and old.get("sha256") for old in p.get("history",[]))
                edit_first = reusable or bool(technical and set(technical) <= {"aspect_ratio","duration"})
                if edit_first:
                    row["quality_message"] += " · 기존 촬영분과 편집 가능 여부를 먼저 확인하세요."
                if not edit_first and not visual_recheck and not reuse_visual and row["attempt"] == 1 and p.get("brief",{}).get("auto_reshoots",0) and confirmed:
                    row["quality_verdict"] = "RETRY"
                    self.invalidate(p,row["id"])
                    p["message"] = ("확인된 품질 문제를 반영해 전체 영상을 한 번 다시 촬영합니다." if plan.get("single_video")
                                    else "확인된 품질 문제를 반영해 해당 장면을 한 번 다시 촬영합니다.")
                else:
                    row["quality_verdict"] = "FAIL" if confirmed else "NEEDS_REVIEW"
                    message = ("480p 시안 미통과로 1080p 제작을 보류했습니다. " if draft else
                               "원본을 보존했습니다. 장면을 재생해 확인하세요. ")
                    p.update(status="needs_review",message=message + row["quality_message"])
            else:
                row["quality_verdict"] = "PASS_WITH_WARNING" if semantic.get("warnings") else "PASS"
                if draft:
                    checked = (semantic.get("closing_evidence") or {}).get("receipt") or review_id
                    row.update(status="draft_passed",review=semantic,approved_draft=dict(
                        receipt=row["receipt"],clip=row["clip"],sha256=row["sha256"],review_key=checked))
                    p.update(stage="video",message=f"{index+1}번 480p 시안 통과 · 1080p 제작 준비 중입니다.")
                    return
                if speech:
                    from .studio_audio_policy import apply_verified_audio
                    apply_verified_audio(row,speech,row["seconds"])
                    if speech["cues"]:
                        from .studio_voice_continuity import screen_voice_continuity
                        prior = [r["voice_continuity"] for r in p["scenes"][:index]
                                 if r.get("status") == "approved" and r.get("voice_continuity")]
                        row["voice_continuity"] = screen_voice_continuity(
                            clip,speech,prior,scene_id=row["id"],ffmpeg=self.film.ffmpeg)
                        from .studio_lip_timing import screen_lip_timing
                        row["lip_timing"] = screen_lip_timing(clip,speech,semantic,ffmpeg=self.film.ffmpeg)
                last = safe_path(Path(quality["last_frame"]),folder)
                row.update(status="approved",last_frame=last.relative_to(folder).as_posix(),
                           last_frame_sha256=digest(last),review=semantic)
                if reuse_visual:
                    local_recheck['pending'] = False
                    row.pop('quality_message', None)
                    row.pop('correction', None)
                if previous is not None:
                    row["review_parent_sha256"] = digest(previous)
                row.pop("visual_recheck",None)
                row.pop("recheck",None)
                row.pop("recheck_parent_sha256",None)
            return
        from .studio_moderation import guard, repair_scene, retake_report
        report = retake_report(p, index)
        if "voices" not in row:
            voices = self._voices(folder,p,scene,index,journal)
            if scene.get("shot_timeline"):
                align_voices(voices, scene)
                row["voices"] = voices
                return
            row["voices"] = voices
            duration = sum(v["duration"] for v in row["voices"])
            if measured and scene["native_dialogue"]:
                from newsflow.intelligence.korean import speech_seconds
                duration += sum(speech_seconds(line["text"]) for line in scene["native_dialogue"])
            needed = math.ceil(duration + 0.22) if duration else 0
            from .studio_production_mode import story_length
            if (scene.get("production_mode") in ("auto","storyboard") or story_length(p["brief"])) and needed > scene["seconds"]:
                row.pop("voices")
                raise StudioError("음성 길이가 승인한 촬영 구간보다 깁니다. 영상 생성 전 대사 분량을 확인하세요.")
            row["seconds"] = next((n for n in sorted(p["config"]["durations"])
                                   if n >= max(needed,scene["seconds"])),0)
            if not row["seconds"]:
                row.pop("voices")
                row["seconds"] = scene["seconds"]
                raise StudioError("대사 실측 길이가 모델의 한 장면 최대 길이를 넘습니다. 영상 생성 전에 중단했습니다.")
            return
        if parent:
            if not row.get("reference_previous"):
                start = verified_endpoint(folder,parent)
            row["parent_sha256"] = parent["last_frame_sha256"]
        style = plan["world"]["visual_style"]
        def generate_board(kind):
            key = prefix+":"+kind
            recorded = p["ledger"].get(key,{})
            if recorded.get("status") == "received":
                return recorded["result"]
            board_scene = scene
            bound = images.storyboard_quote(plan,board_scene,p["cast_assets"],style,kind=kind)["reserveUsd"]
            if kind == "start" and index and not parent and row["attempt"] == 1:
                from .studio_images import can_share_cast_sheet
                from .studio_costs import project_costs
                if can_share_cast_sheet(p,index):
                    exposure = project_costs(p,getattr(journal,"sessions",None))["exposure"]
                    if (row.get("board_reference_mode") == "cast_sheet_v1"
                            or exposure + money(bound) > money(p["approval"]["max_cost_usd"])):
                        sheet = images.cast_sheet(p,index)
                        board_scene = {**scene,"_cast_sheet":sheet}
                        bound = images.storyboard_quote(plan,board_scene,p["cast_assets"],style,kind=kind)["reserveUsd"]
                        row.update(board_reference_mode="cast_sheet_v1",board_reference_asset=sheet)
            def dispatch(callback):
                asset = images.storyboard(plan,board_scene,p["cast_assets"],style,kind=kind,consent=True,
                             reference_consent=True,max_reserved_usd=bound,on_draft=callback)
                return asset,images.last_receipt.get("observed_usd")
            return self._image(p,folder,journal,key,bound,dispatch)
        def board(kind):
            if kind=="start" and row.get("edited_start"):
                approved = checked_asset(self,folder,p,journal,images,row["edited_start"],row=row)
                row.pop("inspection_asset",None)
                return approved
            original = generate_board(kind)
            if p["config"].get("image_review_version") == 1:
                approved = checked_asset(self,folder,p,journal,images,prefix+":"+kind,row=row)
                row.pop("inspection_asset",None)
                return approved
            return original
        p["stage"] = "storyboard"
        from .studio_projects import cast_reference_resolution
        alternate = cast_reference_resolution(p)
        if not parent and alternate:
            start = self.state.image_studio.asset(p["cast_assets"][scene["characters"][0]])
            row["reference_mode"] = "cast_portraits"
            scene["start"] = ("Identity images in order: " + ", ".join(scene["characters"])
                              + ". Follow the scene for scale and pose. " + scene["start"])
        elif not parent:
            from .studio_moderation import previous_board
            row["preview_asset"] = previous_board(p, index, images, scene) or board("start")
            start = self.state.image_studio.asset(row["preview_asset"])
        elif row.get("auto_reference") and row["attempt"] == 1:
            # Verify the new framing against the real preceding frame before paying for motion.
            row["preview_asset"] = board("start")
        end = None
        capability = capabilities(model)
        if scene.get("end_image_needed") and capability["last"]:
            end = self.state.image_studio.asset(board("end"))
        if p.get("brief",{}).get("review_mode") in {"image","manual"}:
            asset = row.get("preview_asset")
            if not asset and not parent and alternate:
                asset = p["cast_assets"][scene["characters"][0]]
            if await_step(p,"image",index,asset=asset,identity=[digest(start), digest(end) if end else None,
                    digest(self.state.image_studio.asset(asset)) if asset else None, row.get("parent_sha256")]):
                return
        p["stage"] = "video"
        p["message"] = f"{index+1}/{len(p['scenes'])} 장면 촬영을 준비합니다."
        if model == K45:
            scene["kling_mode"] = p["config"]["kling_mode"]
            row["video_phase"] = "draft" if draft else "direct"
        video_key = prefix+(":draft:video" if draft else ":video")
        if video_key in p["ledger"] and p["ledger"][video_key]["status"] == "received":
            receipt = p["ledger"][video_key]["result"]
        else:
            portraits = [p["cast_assets"][k] for k in scene["characters"]]
            if (capability["image_references"] and len(portraits) > 4 and not end
                    and (capability["first"] is None or scene["transition"] != "continue")):
                from .studio_images import portrait_pages
                portraits = portrait_pages(self.state.image_studio, portraits)
                scene["cast_pages"] = len(portraits)
            refs = [self.state.image_studio.asset(asset) for asset in portraits]
            if row.get("reference_previous"):
                # Preserve the original framing only as a secondary guide. A
                # previously filmed storyboard is already paid for and saved.
                prior_take = next((old for old in reversed(p.get("history", [])) if old["id"] == row["id"]), {})
                rejected_picture = (prior_take.get("review") or {}).get("pass") is False
                preview = (row.get("preview_asset") if row.get("auto_reference") and row["attempt"] == 1
                           else None if rejected_picture else prior_take.get("preview_asset"))
                if rejected_picture and prior_take.get("preview_asset"):
                    row["composition_reference_status"] = "excluded_rejected_picture"
                if preview and len(refs) + 2 <= capability["reference_limit"]:
                    from newsflow.publishing.service import PublishingError
                    from newsflow.video.news_images import NewsImageError
                    try:
                        composition = self.state.image_studio.asset(preview)
                    except (FileNotFoundError, PublishingError, NewsImageError):
                        composition = None
                        row["composition_reference_status"] = "unavailable"
                    if composition and composition != start and composition not in refs:
                        refs.insert(0,composition)
                        scene["composition_reference"] = True
                        row["preview_asset"] = preview
            def compact(_text):
                from .studio_film import SEEDANCE, _fixed_directions, motion_room
                fixed = _fixed_directions(scene, bool(capability["audio"]), True, model == SEEDANCE)
                limit = min(850, motion_room(fixed))
                bound = p["config"]["director_bound"]
                return journal.paid(prefix+":compress",bound,lambda:self._directed(lambda:
                    compact_motion(self.authoring,scene,limit=limit,model=p["config"]["director"],
                                   request_id=p["id"]+":"+prefix+":compress",consent=True,max_reserved_usd=bound)))
            # Cached boards skip journal.paid. Publish the current scene before the
            # uploader checks the accepted image and its review against disk.
            save(folder, p)
            if effects:
                scene["native_marks"] = effects
            if report:
                scene = repair_scene(scene, report)
            scene = apply_series_film_style(p["brief"], scene)
            payload, evidence = self.film.prepare(model,scene,start,end=end,
                    references=refs if capability["image_references"] else (),
                    **({"resolution":alternate} if alternate else {}),
                    audio=bool(capability["audio"]),compress=compact)
            guard(p,row,evidence)
            quote = self.film.estimate(model,payload)
            row["request"] = evidence
            if parent:
                row["request_parent_sha256"] = digest(start)
                row["request_parent_id"] = parent["id"]
            def submit():
                from newsflow.video.ai.higgsfield import _NotSent
                try:
                    return self.film.submit(model,payload,f"{p['id']}-{prefix}"),None
                except _NotSent as exc:
                    raise NotDispatched("영상 요청 전 중단됐습니다. 모델 설정을 확인한 뒤 재개하세요.") from exc
            receipt = journal.paid(video_key,quote,submit)
        row.update(status="submitted",receipt=receipt,target=take+".mp4")

    def _voices(self,folder,p,scene,index,journal):
        if not scene["dialogue"] or scene.get("external_indices") == []:
            return []
        from tempfile import TemporaryDirectory
        from .studio_speech_review import inspect_speech, review_speech_semantics, speech_review_quote
        from newsflow.video.elevenlabs_tts import ElevenLabsTTS, settings
        from newsflow.video.tts import WindowsTTS
        config = settings(self.state.sessions)
        voices, offset = [], 0
        cast = {c["id"]:c for c in p["plan"]["cast"]}
        windows = WindowsTTS()
        measured = "external_indices" in scene
        for i, line in enumerate(scene["dialogue"]):
            if "external_indices" in scene and i not in scene["external_indices"]:
                continue
            member = cast.get(line["speaker"],{})
            name = f"speech-{index+1}-{i+1}.wav"
            target = safe_path(folder/name,folder)
            cache = {}
            if measured:
                identity = {"scene":scene["id"], "speaker":line["speaker"], "text":line["text"]}
                cache = p.setdefault("voice_cache", {}).setdefault(name, {"identity":identity})
                if cache["identity"] != identity:
                    raise StudioError("저장된 음성의 대사나 화자가 달라 원본을 보존했습니다.")

            def audio_receipt():
                with wave.open(str(target),"rb") as source:
                    duration = source.getnframes()/source.getframerate()
                if duration <= 0:
                    raise StudioError("생성된 음성의 길이를 확인하세요.")
                return {"path":name,"duration":duration,"sha256":digest(target)}

            def synthesize():
                if config["enabled"] and not cache.get("local_pending"):
                    voice_id = member.get("voice_id") or config["voice_id"]
                    voice_config = {**config,"voice_id":voice_id}
                    factory = getattr(self,"speech_provider",None)
                    tts = (factory(voice_config,name,line) if factory else
                           ElevenLabsTTS(self.state.config.data_dir,voice_config,consent=True))
                    try:
                        allowance = tts.subscription(len(line["text"]))
                        if allowance["remaining"] < len(line["text"]):
                            raise ValueError
                    except Exception as exc:
                        raise NotDispatched("음성 생성 전 구독 상태와 잔여 크레딧을 확인하세요.") from exc
                    tts.synthesize_timed(line["text"],target,"elevenlabs",180)
                else:
                    choices = windows.korean_voices()
                    if not choices:
                        raise StudioError("한국어 음성을 Windows 또는 ElevenLabs에서 설정하세요.")
                    voice = member.get("voice") or choices[0]["name"]
                    if measured:
                        with TemporaryDirectory(dir=folder) as temp:
                            staged = Path(temp)/name
                            windows.synthesize(line["text"],staged,voice,180)
                            staged.rename(target)
                    else:
                        windows.synthesize(line["text"],target,voice,180)
                return audio_receipt(), "0"
            key = "voice:"+name
            if cache.get("result"):
                result = cache["result"]
            elif key in p["ledger"]:
                result = journal.paid(key,0,synthesize)
            elif measured and target.exists():
                if not cache.get("local_pending"):
                    raise StudioError("기존 음성과 대사의 연결 기록을 확인하세요. 원본을 보존했습니다.")
                result = audio_receipt()
            elif config["enabled"] and not cache.get("local_pending"):
                result = journal.paid(key,0,synthesize)
            else:
                if measured:
                    cache["local_pending"] = True
                    save(folder,p)
                result,_ = synthesize()
            if not target.is_file() or digest(target) != result["sha256"]:
                raise StudioError("음성 파일을 확인하세요.")
            voice = {**result,**line,"scene_id":scene["id"],"start_seconds":offset}
            if measured:
                cache.update(result=result,local_pending=False)
                report = cache.get("review")
                if not report or report["status"] == "unavailable":
                    save(folder,p)
                    report = inspect_speech(target,[line],ffmpeg=self.film.ffmpeg)
                    cache["review"] = report
                    save(folder,p)
                if report["evidence"].get("semantic_review_eligible"):
                    check = f"speech-check:s{index+1}-l{i+1}:{result['sha256'][:16]}"
                    if p["ledger"].get(check, {}).get("status") == "invalid_response":
                        raise StudioError("기존 대사 검수 응답의 형식을 확인하세요. 음성을 보존했습니다.")
                    model = p["config"]["director"]
                    bound = speech_review_quote(self.authoring,model)
                    report = journal.paid(check,bound,lambda:self._directed(lambda:review_speech_semantics(
                        self.authoring,report,model=model,request_id=p["id"]+":"+check,consent=True,
                        max_reserved_usd=bound)))
                    cache["review"] = report
                    save(folder,p)
                if report["status"] != "pass":
                    raise StudioError("별도 한국어 음성 검수 · "+report["reason"]+" 생성한 음성을 보존했습니다.")
                voice["speech_cues"] = report["cues"]
            voices.append(voice)
            offset += result["duration"]
        return voices

    def invalidate(self,p,identifier):
        from .studio_film import dependent_scenes
        rows = {r["id"]:r for r in p["scenes"]}
        if identifier not in rows or rows[identifier]["status"] not in {"approved","review","failed"}:
            raise StudioError("다시 촬영할 장면을 선택하세요.")
        referenced = {key for key,row in rows.items() if row.get("reference_previous") or row.get("compare_previous")}
        affected = [identifier,*[k for k in dependent_scenes(p["plan"],identifier,include_match_reviews=True,referenced=referenced)
                                  if rows[k]["status"] != "planned"]]
        from .studio_moderation import can_retake
        if not can_retake(p, p["scenes"].index(rows[identifier])):
            raise StudioError("이 작품의 장면별 최대 촬영 횟수에 도달했습니다.")
        if any(rows[k]["status"] == "submitted" for k in affected):
            raise StudioError("이미 접수된 장면의 결과를 먼저 확인하세요.")
        for key in affected:
            row = rows[key]
            if key != identifier and row["status"] in {"approved","awaiting_parent"}:
                row["status"] = "awaiting_parent"
                continue
            if key != identifier and row["status"] in {"downloaded","review"} and row.get("clip"):
                # A changed boundary requires a comparison, not another upload.
                row.update(status="downloaded", recheck=True)
                continue
            p["history"].append(deepcopy(row))
            keep = {k:row[k] for k in ("id","caption","seconds","voices","correction","retake_direction","retake_motion",
                                        "reference_previous","reference_previous_sha256") if k in row}
            if row.get("audio_repair"):
                keep.pop("voices",None)
            attempt = row["attempt"]+1
            row.clear()
            row.update(**keep,status="planned",attempt=attempt)
        if p.get("output"):
            p.setdefault("prior_outputs",[]).append(p.pop("output"))
            p["generation"] += 1
