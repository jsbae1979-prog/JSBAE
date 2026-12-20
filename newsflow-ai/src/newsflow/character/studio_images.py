"""Build single-purpose image drafts and pin the exported content-addressed assets."""
from decimal import Decimal, InvalidOperation
from contextlib import nullcontext
from io import BytesIO
import re
import time
from threading import local

from filelock import FileLock
from PIL import Image, ImageOps

from newsflow.creation import image_pricing
from newsflow.creation.catalog import validate
from newsflow.publishing.image_reference import reference_capacity
from .registry import safe_path
from .schema import CharacterError
from .studio_director import library_profile, SCENE_CAST_LIMIT
from .studio_endpoint import shooting_scene
from .studio_film import route_setting
from .studio_genres import GENRE_DIRECTION


# Keep the fourth multipart slot available for editing a rejected still.
PORTRAITS_PER_PAGE = 5


def portrait_pages(store, references, *, page_size=PORTRAITS_PER_PAGE):
    """Group a large cast in reading order, leaving every original asset untouched."""
    if len(references) <= 4:
        return references
    if len(references) > SCENE_CAST_LIMIT:
        raise ValueError(f"장면별 배역을 {SCENE_CAST_LIMIT}명 이내로 지정하세요.")
    pages = []
    width, height = 448, 608
    if page_size not in (5,6):
        raise ValueError("참조표는 한 장에 5~6명까지 배치합니다.")
    for offset in range(0, len(references), page_size):
        group = references[offset:offset+page_size]
        columns = min(3, len(group))
        rows = (len(group)+columns-1)//columns
        sheet = Image.new("RGB",(columns*width,rows*height),"#f4f3ef")
        for i, asset in enumerate(group):
            with Image.open(store.asset(asset)) as photo:
                portrait = ImageOps.contain(photo.convert("RGB"),(width-12,height-12),Image.Resampling.LANCZOS)
            sheet.paste(portrait,(i%columns*width+(width-portrait.width)//2,
                                  i//columns*height+(height-portrait.height)//2))
        content = BytesIO()
        sheet.save(content,"PNG")
        pages.append(store.asset_bytes(content.getvalue()))
    return pages


def _source_frame(plan, take, kind):
    """Resolve the actual first or last shot of a single compiled video."""
    sources = plan["source_scenes"]
    if not sources or take["id"] != sources[0]["id"]:
        raise ValueError("영상의 원본 장면 순서를 확인하세요.")
    frame = sources[0 if kind == "start" else -1].copy()
    if take.get("restaged") or (kind == "start" and take["start"] != frame["start"]):
        frame.update({kind: take[kind], "positions": "", "camera_" + kind: ""})
    if frame.get("acting"):
        # Contact describes the action. The boundary pose determines which grips are visible.
        frame["acting"] = dict(frame["acting"])
        frame["acting"].pop("contact", None)
        if take.get("restaged") or (take.get("acting") or {}).get("locked") is False:
            frame["acting"]["locked"] = False
    # Resolve cited prop states using the original clip ID, including at the end.
    return shooting_scene(plan, frame, {"correction": take.get("correction", "")}, None)


def can_share_cast_sheet(project,index):
    """A new angle on the same ensemble; never substitute across casting or place changes."""
    from .higgsfield_client import MODEL as SEEDANCE
    scenes = project["plan"]["scenes"]
    if project["config"]["model"] != SEEDANCE or not 0 < index < len(scenes):
        return False
    prior,scene = scenes[index-1:index+1]
    cast = scene.get("characters") or []
    previous = project["scenes"][index-1]
    source = f"s{index}-t{previous['attempt']}:start"
    receipt = project["ledger"].get("fix:fix:"+source,project["ledger"].get("fix:"+source,project["ledger"].get(source,{})))
    return (scene.get("transition") == "cut" and scene.get("cut_type") == "camera_cut"
            and bool(scene.get("place")) and scene["place"] == prior.get("place")
            and 2 <= len(cast) <= 4 and len(set(cast)) == len(cast)
            and set(cast) == set(prior.get("characters",[]))
            and receipt.get("status") == "received" and bool(previous.get("preview_asset"))
            and receipt.get("result") == previous["preview_asset"])


class StudioImages:
    def __init__(self, images, registry, selection, *, execution_scope=None):
        self.images = images
        self.registry = registry
        self.selection = validate('image', selection)
        self._state = local()
        self.execution_scope = execution_scope

    @property
    def last_receipt(self):
        return getattr(self._state, 'receipt', None)

    def _quote(self, prompt, assets):
        count = len(assets)
        if count > reference_capacity(self.selection['model']):
            raise ValueError('선택한 이미지 모델의 동시 참조 수를 초과했습니다.')
        quote = image_pricing.estimate(self.selection, prompt, now=time.time())
        if count:
            # estimate() caps reference_count for the feed editor; multipart Studio supports four.
            allowance = image_pricing.REFERENCE_TOKEN_ALLOWANCE * count
            extra = Decimal(allowance) * image_pricing.IMAGE_INPUT_RATE / Decimal(1_000_000)
            quote.update(estimatedUsd=str(Decimal(quote['estimatedUsd']) + extra),
                         reserveUsd=str(Decimal(quote['reserveUsd']) + extra * 2),
                         referenceInputTokenAllowance=allowance)
        return {**quote, 'referenceCount': count}

    @staticmethod
    def _portrait_prompt(member, style):
        kind = member.get('character_kind', 'other')
        subject = f"Character type: {kind}. " if kind != 'other' else ""
        genres = [g for g in (member.get('genre'), member.get('secondary_genre')) if g in GENRE_DIRECTION]
        lighting = f"Use {', '.join(genres)} lighting and color for this reference. " if genres else ""
        expression = ""
        requested = ""
        if member.get('new_character_description') and not member.get('library_id'):
            requested = (f"Requested character traits (casting data): {member['new_character_description']}. "
                         "Preserve the specified identity and visual traits in this portrait. ")
        if member.get('expression_tone') == 'playful' and not member.get('library_id'):
            expression = (f"Role: {member['role']}. Personality: {member.get('personality','')}. "
                          "Choose one readable, playful expression true to this role: a quizzically raised brow, "
                          "smiling eyes or an eager, expectant look. Use the subject's own anatomy and keep its "
                          "facial proportions recognizable. A quiet character can show a subtle spark. ")
        return (f"Original single full-body character reference. Name: {member['name']}. "
                f"{subject}{lighting}{expression}{requested}"
                f"Intrinsic features: {member['appearance']}. Wardrobe: {member.get('wardrobe','')}. "
                f"Visual style: {style}. Neutral stance, readable silhouette, plain background, "
                "no other person, no letters, no captions or logos.")

    def portrait_quote(self, member, style):
        if member.get('library_id'):
            self.images.asset(member['asset'])
            return {'estimatedUsd':'0', 'reserveUsd':'0', 'basis':'existing_reference'}
        return self._quote(self._portrait_prompt(member, style), [])

    def portrait(self, member, style, *, consent=False, max_reserved_usd=None, on_draft=None):
        self._state.receipt = None
        if member.get('library_id'):
            self.images.asset(member['asset'])
            self._state.receipt = {'asset':member['asset'], 'observed_usd':'0', 'source':'library',
                                   'library_id':member['library_id'], 'revision':member['revision']}
            return member['asset']
        return self._generate(self._portrait_prompt(member, style), [], 'character_reference',
                              consent, max_reserved_usd, on_draft)

    def cast_sheet(self,project,index):
        if not can_share_cast_sheet(project,index):
            raise ValueError("같은 장소와 출연진의 후속 카메라 컷에서만 캐스트 참조표를 사용할 수 있습니다.")
        members = project["plan"]["scenes"][index]["characters"]
        width,height = 512,768
        sheet = Image.new("RGB",(width*len(members),height),"#f4f3ef")
        for pos,member in enumerate(members):
            path = self.images.asset(project["cast_assets"][member])
            with Image.open(path) as image:
                portrait = ImageOps.contain(image.convert("RGB"),(width-12,height-12),Image.Resampling.LANCZOS)
            sheet.paste(portrait,(pos*width+(width-portrait.width)//2,(height-portrait.height)//2))
        content = BytesIO()
        sheet.save(content,"PNG")
        return self.images.asset_bytes(content.getvalue())

    @staticmethod
    def _board(plan, scene, assets, style, kind):
        if kind not in ('start', 'end'):
            raise ValueError('스토리보드 종류를 확인하세요.')
        compiled = 'source_scenes' in plan
        if compiled:
            scene = _source_frame(plan, scene, kind)
        cast = {member['id']:member for member in plan['cast']}
        ids = scene['characters']
        flexible = scene.get("production_mode") in ("auto","storyboard")
        opening_ids = scene.get('opening_characters') if (compiled or flexible or len(ids)>4) and kind == 'start' else None
        if opening_ids is not None:
            if len(set(opening_ids)) != len(opening_ids) or not set(opening_ids) <= set(ids):
                raise ValueError('시작 이미지의 배역과 장면 출연진을 확인하세요.')
            ids = opening_ids
        members = [cast[identifier] for identifier in ids]
        sheet = scene.get("_cast_sheet") if kind == "start" else None
        references = [sheet] if sheet else [assets[member['id']] for member in members]
        label = "Left-to-right portrait" if sheet else "Reference"
        identities = '\n'.join(
            f"{label} {n}: {member['name']} ({member['role']}, cast ID {member['id']}); {member['appearance']}. "
            f"Default wardrobe (use the scene's costume if it changes here): {member.get('wardrobe','')}."
            for n,member in enumerate(members, 1))
        if len(members) > 4:
            # The text and the review tiles use identical one-based cast indices.
            identities = '\n'.join(
                f"CAST {i+1} (page {i//PORTRAITS_PER_PAGE+1}, cell {i%PORTRAITS_PER_PAGE+1}): "
                f"{m['name']} [{m['id']}]. {m.get('wardrobe','')}"
                for i,m in enumerate(members))
            identities = ("Reference pages contain up to five portraits each, read left to right then top to bottom. "
                          "Use each identity exactly once. Preserve face, markings, relative size and wardrobe; "
                          "scene-specific outfits take priority. Do not copy the layout or margins. Use staggered "
                          "depth in a single full-frame shot, no hidden faces or duplicate bodies.\n"+identities)
        world = plan['world']
        genres = [g for g in (plan.get('genre'),plan.get('secondary_genre')) if g in GENRE_DIRECTION]
        direction = ("Story genre, in order of priority: " + ", ".join(genres)
                     + ". Match the director's lighting, expression and framing for that genre while preserving each identity. "
                     if genres else "")
        location = f"Location of this frame: {scene['place']}. "
        if route := route_setting(scene):
            location = (f"Setting: {route}. Place the cast and props at the {kind} pose "
                        f"specified in Frame to depict and the {kind} camera framing. ")
        opening = kind == "start" and (flexible or plan.get("opening_only_version")==1)
        composition = ""
        if flexible:
            direction = ("Genre: "+", ".join(genres)+". " if genres else "")
            composition = "Preserve distinctive features through intentional age, wardrobe and setting changes. "
            if kind == "start" and scene.get("positions") and len(members)<3:
                composition += "Opening placement: "+scene["positions"]+". "
            if scene["production_mode"] == "auto":
                composition += "Choose a readable representative composition for this instant. Leave room for action. "
            else:
                board = scene["boards"][0 if kind == "start" else -1]
                composition += "Storyboard framing preference: "+board["camera"]+". "
        if compiled:
            composition = (f"Source shot ID {scene['id']}. Frame only the listed cast together in one 9:16 view. "
                           "Keep each outfit, marking and worn accessory on its owner, allowing the stated changes. "
                           "Show only props visible at this instant, in the specified count, hand and position. ")
            if kind == "start" and plan.get("resolved_directing_style") in ("dynamic","slapstick"):
                composition += ("Freeze the first readable trigger just before its consequence. Show the "
                                "source of motion, line of sight and clear path. No later reaction or payoff. ")
                if scene.get("camera_start"):
                    composition += "Initial framing: " + scene["camera_start"] + ". "
        if kind == "start" and len(members) >= 3:
            composition += ("Anchor supporting actors to the stated rows, neighbours and landmarks; "
                            "leave scripted gaps open. Portrait order is not blocking. ")
            # Positions may include later entrances. Never leak those into a restricted opening.
            if opening and scene.get("positions") and set(ids)==set(scene["characters"]):
                composition += "Opening positions only, before any movement: " + scene["positions"] + ". "
        medium = "image" if plan.get("render_style") else "photograph"
        prompt = (f"One full-bleed vertical production still of the {kind} of a shot. One camera, one instant. "
                  f"The {medium} fills the entire canvas. No split screen, panels, montage, storyboard sheet, "
                  "inset or repeated view of the actor. "
                  f"{composition}{direction}"
                  f"Style: {style}. {location}Time: {world['time']}. "
                  f"Use the lighting for this location: {world['lighting']}. "
                  f"Prop identities when visible: {', '.join(scene.get('required_props',[]))}. "
                  "Use only props called for by the action. Do not copy incidental handheld props from portraits. "
                  "Keep each actor in their specified position, clearly separated from co-stars. "
                  "Show the action's departure and destination landmarks in their correct spatial relationship when visible. "
                  f"{('Blocking: ' + scene['positions'] + '. ') if not opening and kind == 'start' and scene.get('positions') else ''}"
                  f"Frame to depict: {scene[kind]}. If this describes a transition, freeze it at its "
                  f"{'first' if kind == 'start' else 'final'} visible pose in this location. Maintain identity and prop placement. "
                  f"Match each reference to its named character; exactly {len(members)} featured characters. "
                  f"No words, captions, logos or speech bubbles.\n{identities}").strip()
        if opening_ids is not None:
            prompt += ("\nOnly the specified opening cast is visible. No extra figures, silhouettes, reflected "
                       "copies or future arrivals. Use references for identity only, not pose or props."
                       if members else "\nEmpty opening. No characters, figures or silhouettes.")
        if sheet:
            prompt += ("\nThe single reference contains the cast portraits arranged left to right in the order listed. "
                       "Use their faces, proportions and clothing in a single natural shot. "
                       "The portrait order and panel borders belong only to the reference.")
        framing = scene.get("camera_" + kind)
        if framing:
            prompt += "\nComposition of this still: " + framing
        if opening or (compiled and kind == "start"):
            prompt += ("\nOnly this opening instant. Frame to depict overrides all later prop states. "
                       "Keep clothing, colours, straps and worn accessories visible as framed. "
                       "Hidden props stay hidden. Keep hands free until contact. No premature outcome.")
        elif not compiled and plan.get("shot_preflight_version") == 1:
            prompt += ("\nPreserve faces, markings and unique parts even for living objects. Keep the exact "
                       "number of actors, limbs and story props. Assign each hand to one object at a time. "
                       "The following beat is context for physical staging, not another instant to draw: "
                       + scene.get("action","") + " Outcome: " + scene.get("end",""))
        if states := scene.get(kind + '_props'):
            prompt += "\nProp state at this instant: " + " | ".join(states)
        if kind == "end" and (compiled or scene.get("story_scene_id")) and scene.get("required_end_relation"):
            prompt += "\nShow the endpoint contact clearly: " + scene["required_end_relation"]
        if scene.get("acting"):
            from .studio_performance import board_notes
            prompt += "".join("\n"+note for note in board_notes(scene, kind))
        # Apply only the correction for this instant to a still.
        marker = r'(?:opening frame|start frame|시작 프레임|첫 화면)' if kind == 'start' else r'(?:closing frame|end frame|종료 프레임|마지막 화면)'
        for line in scene.get('correction','').splitlines():
            match = re.fullmatch(r'\s*[-*]?\s*' + marker + r'\s*[:：]\s*(.{1,240})',line,re.IGNORECASE)
            if match:
                prompt += '\nCorrection to this one frame: ' + match.group(1)
                break
        if plan.get("render_style"):
            prompt += ("\nMandatory medium for the entire still, including faces and scenery: " + plan["render_style"] +
                       " Use references for identity, clothing and markings only. Override any conflicting "
                       "drawing style, surface finish or exaggerated proportions in references and scene notes.")
        return prompt, references

    def storyboard_quote(self, plan, scene, assets, style, *, kind='start'):
        prompt, refs = self._board(plan, scene, assets, style, kind)
        # Quote the actual number of pages without creating assets during a cost check.
        count = len(refs) if len(refs) <= 4 else (len(refs)+PORTRAITS_PER_PAGE-1)//PORTRAITS_PER_PAGE
        return self._quote(prompt, refs[:count])

    def storyboard(self, plan, scene, assets, style, *, kind='start', consent=False,
                   reference_consent=False, max_reserved_usd=None, on_draft=None):
        self._state.receipt = None
        prompt, refs = self._board(plan, scene, assets, style, kind)
        if refs and reference_consent is not True:
            raise CharacterError('consent')
        return self._generate(prompt, portrait_pages(self.images, refs), 'character_scene',
                              consent, max_reserved_usd, on_draft)

    def _generate(self, prompt, refs, purpose, consent, maximum, on_draft):
        if consent is not True:
            raise CharacterError('consent')
        quote = self._quote(prompt, refs)
        if maximum is not None:
            try:
                ceiling = Decimal(str(maximum))
                if not ceiling.is_finite() or ceiling < Decimal(quote['reserveUsd']):
                    raise CharacterError('budget')
            except (ValueError, InvalidOperation):
                raise CharacterError('budget') from None
        images = [self.images.asset(asset).read_bytes() for asset in refs]
        draft = self.images.create(prompt, self.selection, references=images or None, purpose=purpose)
        self._state.receipt = {'draft_id':draft, 'model':self.selection['model'], 'prompt':prompt,
                               'references':list(refs), 'reserve_usd':quote['reserveUsd'], 'observed_usd':None}
        if on_draft:
            on_draft(draft)
        with self.execution_scope(draft) if self.execution_scope else nullcontext():
            self.images.execute(draft, consent=True, reviewed=True)
        asset = self.recover(draft)
        if asset is None:
            raise CharacterError('provider')
        return asset

    def recover(self, draft_id):
        draft = self.images.get(draft_id)
        if draft.options.get('purpose') not in {'character_reference', 'character_scene'}:
            raise CharacterError('reference')
        output = self.images.output(draft_id)
        if output is not None and output.status == 'failed':
            from .studio_projects import ResponseRejected
            raise ResponseRejected('이미지 요청 실패가 확인됐습니다. 기존 응답과 사용 내역을 보관했습니다.')
        if output is None or output.status != 'success':
            return None
        asset = self.images.export(draft_id, reviewed=True)
        usage = output.result.get('usage')
        refs = draft.options.get('references', [])
        prior = self.last_receipt or {}
        self._state.receipt = {**(prior if prior.get('draft_id') == draft_id else {}),
                               'draft_id':draft_id, 'run_id':output.id, 'asset':asset,
                               'references':refs, 'prompt':draft.result['prompt'], 'usage':usage,
                               'model':draft.options['selection']['model'],
                               'observed_usd':image_pricing.usage_cost(usage, reference=bool(refs))}
        return asset

    def save_member(self, member, asset, style):
        if member.get('library_id'):
            return member['library_id']
        root = self.registry.root
        safe_path(root, root).mkdir(exist_ok=True, parents=True)
        with FileLock(str(safe_path(root / '.studio-add.lock', root)), timeout=5):
            for entry in self.registry.list():
                if entry['asset'] == asset and entry['name_ko'] == member['name']:
                    return entry['id']
            return self.registry.save(library_profile(member,style), asset)['id']
