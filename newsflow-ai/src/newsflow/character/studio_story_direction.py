"""Story contract for newly created character films, before any media generation."""
from itertools import groupby
import re
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from .schema import Strict


class PlanConstraint(ValueError):
    """A locally authored, safe-to-repeat instruction about a returned plan."""


Identifier = Annotated[str, StringConstraints(pattern=r'^[A-Za-z][A-Za-z0-9_-]{0,63}$')]
Phrase = Annotated[str, StringConstraints(min_length=1, max_length=220)]
Point = Annotated[int, Field(ge=0, le=20)]


class StoryScene(Strict):
    id: Identifier
    stage: Phrase
    purpose: Phrase
    event: Phrase
    goal: Phrase
    motivation: Phrase
    emotion: Phrase
    visual_cue: Phrase


class StoryRequirement(Strict):
    source: Phrase
    story_scene_id: Identifier


class Story(Strict):
    summary: str = Field(min_length=1, max_length=600)
    hook: Phrase
    viewer_question: Phrase
    climax: Phrase
    ending: Phrase
    requirements: list[StoryRequirement] = Field(min_length=1, max_length=24)
    scenes: list[StoryScene] = Field(min_length=1, max_length=60)


class StoryScores(Strict):
    hook: Point
    clarity: Point
    progression: Point
    emotion: Point
    genre: Point
    originality: Point
    payoff: Point
    feasibility: Point


DEFECTS = {
    'premise': '원 줄거리의 핵심 소재를 해당 장면에서 구현하세요.',
    'event': '원 줄거리의 필수 사건을 화면에서 구현하세요.',
    'ending': '사용자가 명시한 결말을 장면의 결과에 반영하세요.',
    'contradiction': '앞뒤 상태가 모순되지 않게 촬영 장면을 연결하세요.',
    'causality': '행동의 동기와 결과를 관객이 따라갈 수 있게 연결하세요.',
    'timing': '선택한 영상 길이 안에서 필수 행동과 결과가 보이게 조정하세요.',
    'needs_speech': '대사 OFF에서 목표와 해결 과정을 행동으로 보여 주세요.',
}


class StoryFinding(Strict):
    kind: Literal['premise','event','ending','contradiction','causality','timing','needs_speech']
    story_scene_id: Identifier
    evidence: Phrase


EvidenceText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=220)]


class ClipEvidence(Strict):
    clip: Identifier
    quote: EvidenceText


class PropHandoff(Strict):
    item: EvidenceText
    outgoing: ClipEvidence
    incoming: ClipEvidence
    outgoing_state: EvidenceText
    incoming_state: EvidenceText
    change: ClipEvidence | None = None


class ScriptEvidence(Strict):
    opening: ClipEvidence
    choice: ClipEvidence
    focal_character: Identifier
    result: ClipEvidence
    handoffs: list[PropHandoff] = Field(max_length=60)


class StoryReview(Strict):
    scores: StoryScores
    notes: list[Phrase] = Field(min_length=1, max_length=4)
    improvements: list[Phrase] = Field(max_length=4)
    findings: list[StoryFinding] = Field(max_length=4)
    script_evidence: ScriptEvidence | None = None


EVIDENCE_MODELS = (ScriptEvidence, ClipEvidence, PropHandoff)
STORY_MODELS = (Story, StoryScene, StoryRequirement, StoryReview, StoryScores, StoryFinding, *EVIDENCE_MODELS)
CLIP_FIELDS = ('story_scene_id','performance','audio_cue','camera_start','camera_end')


def story_wire_fields(shape, enabled, editorial=False):
    """Select the contract for the saved brief; shape is local to this request."""
    clip = shape['$defs']['Scene']
    if enabled:
        for field, model in (('story', Story), ('story_review', StoryReview)):
            shape['properties'][field] = {'$ref': '#/$defs/' + model.__name__}
            shape['required'].append(field)
        clip['required'].append('story_scene_id')
        clip['properties']['story_scene_id'] = {'type':'string'}
        review = shape['$defs']['StoryReview']
        if editorial:
            review['properties']['script_evidence'] = {'$ref':'#/$defs/ScriptEvidence'}
            review['required'].append('script_evidence')
        else:
            del review['properties']['script_evidence']
            for model in EVIDENCE_MODELS:
                del shape['$defs'][model.__name__]
    else:
        for field in ('story','story_review'):
            del shape['properties'][field]
        for model in STORY_MODELS:
            del shape['$defs'][model.__name__]
        for field in CLIP_FIELDS:
            del clip['properties'][field]


def score_weights(genre, duration):
    weights = dict(hook=15, clarity=15, progression=15, emotion=10, genre=10,
                   originality=10, payoff=15, feasibility=10)
    if genre in ('healing','heartwarming','romance'):
        weights['hook'] -= 2
        weights['emotion'] += 2
    if duration and duration <= 15:
        weights['progression'] -= 2
        weights['clarity'] += 2
    elif duration and duration > 60:
        weights['hook'] -= 2
        weights['progression'] += 2
    return weights


def duration_direction(seconds):
    if seconds is None:
        return 'Choose the shortest duration that shows the complete causal action and payoff.'
    if seconds <= 15:
        return 'One incident, one or two essential actions, an immediately legible hook and a brief visible result.'
    if seconds <= 30:
        return ('Tell ONE change from cause through response to visible payoff. Let the same action carry '
                'both the hook and the question. The climax and its effect can share one continuous take. '
                'Prefer 2–3 narrative beats at 30 seconds, fewer for a simpler or shorter story. '
                'Give the turning point the most time and leave room to see its effect.')
    if seconds <= 60:
        return 'Develop the incident through character interaction and successive emotional changes. Travel only if motivated.'
    return 'Sustain the middle with a new consequential turn. Keep relationships, cast and voices consistent through the resolution.'


def pacing_direction(seconds, durations):
    """Physical clip limits need not determine the number of narrative events."""
    if not seconds or seconds > 40:
        return ''
    allowed = sorted({d for d in durations if type(d) is int and 0 < d <= seconds})
    # Only recommend counts which can sum to the requested runtime on this model.
    reachable = {0}
    feasible = []
    for n in range(1, seconds + 1):
        reachable = {t + d for t in reachable for d in allowed if t+d <= seconds}
        if not reachable:
            break
        if seconds in reachable:
            feasible.append(n)
    if not feasible:
        return ''
    candidates = [n for n in feasible if n <= max(feasible[0], (seconds + 9)//10)]
    return ('Prefer these feasible production clip counts: ' + ', '.join(map(str,candidates)) +
            '. This is a preference, not a quota. Use unequal lengths when useful. Add a cut only for a '
            'required change of time, place, perspective, explicit montage or a necessary action that cannot fit.')


STORY_DIRECTION = (
    ' Work as screenwriter and director. In this same response develop a complete draft, check its premise, '
    'causality, originality, emotion, genre, feasibility and payoff, revise the weak beats, then write the filmable '
    'script for that final story. Return only the finished story, concise review of that version and shooting plan. '
    'Keep the user’s core subject, every explicit must-happen event and specified ending. In story.requirements '
    'quote the shortest exact fragments of synopsis that establish these, linking each to the story scene where '
    'the audience sees it. Invent only supporting details. Within the first 2 seconds pose a concrete visual question; '
    'a quiet detail can invite attention in healing or emotional stories. Delay the answer. Each beat changes '
    'action, information, a relationship or emotion, even within one location. Make obstacles proportionate to genre. '
    'Show what motivates the next action, give the climax screen time, and let the final observable result answer '
    'the opening. A twist, callback or replay loop is optional. Do not prescribe the same arc for every genre. '
    'Treat related_stories as reference data. Change repeated conflicts, action chains, emotional turns and '
    'resolutions unless required by the premise. Respect requested sequels, series and remakes. '
    'A recurring cast or setting is fine. Compare the trigger, attempted solution and reveal with earlier '
    'episodes; change the mechanism, not just prop names. If using a twist, plant a readable early clue '
    'that acquires a second meaning on replay. Let the last image echo it without undoing the consequence. '
    'Write compact Korean story and review fields for the preview. In story.scenes use one short phrase per field: '
    'purpose is what the viewer learns; event is the change; visual_cue is the visible proof. One narrative scene '
    'may span several consecutive production clips. Give every plan.scenes clip its story_scene_id, choose supported '
    'seconds and specify what changes on screen in this clip to advance its linked story event. Frame the actor, '
    'goal and distinguishable target together when their relationship matters. Give similar props distinct '
    'visible features. Show who acts first, the other character’s response, and a visible consequence that '
    'motivates the next beat. Reserve essential_action for that causal event; an eyeline, finger position or '
    'camera angle belongs in optional_direction unless changing it would change the audience’s understanding. '
    'Allow time for its dialogue and use its existing shots only for camera cuts within that clip. '
    'Remove redundant cuts. Keep a quiet or deliberately unbroken moment in one continuous take. For fast direction '
    'use motivated shot changes within a supported clip for distinct actions, reactions and decisive details. '
    'Do not pad the opening. If the model forces '
    'a split, keep the same story_scene_id and continue the movement without repeating its setup. '
    'For memories, link each required moment through a shared visible cue and show how it changes the '
    'present decision. Omit optional detours. Never omit explicitly requested events. '
    'Do not split narrative scenes just to match a model duration. Provide concise English performance (actor, '
    'expression and responsive gesture), camera_start and camera_end (single static compositions), camera (motion), '
    'and audio_cue (timing of an expressive sound, silence or accent) where they advance the scene. Put only '
    'the expression visible at each individual boundary in start and end for still-image framing. Keep these cues '
    'under 90 characters each. Keep vocal reactions audible. Do not request existing songs. '
    'With dialogue use character-specific short turns with realistic speaking time; leave visible actions unspoken. '
    'For wordless film show the goal, choice, consequence and ending without reading or hearing language. '
    'Score each dimension in story_review against its supplied point maximum. Record concrete evidence or '
    'remaining minor weaknesses in notes, and actual changes with their reason in improvements. '
    'Findings are ONLY unresolved material defects in the final plan. For each cite a short verbatim excerpt '
    'from the original synopsis (missing requirement) or the linked shooting plan (contradiction, causality, '
    'timing, or dependence on speech). Leave findings empty when resolved. Keep notes short. '
)

EDITORIAL_DIRECTION = (
    ' Before returning the finished script, replay it twice: with the chosen dialogue/subtitles settings, '
    'then without added narration, inner monologue or subtitles. Keep character dialogue when enabled. '
    'Set up a question in the opening action or sound. Avoid spending the whole opening on exposition. '
    'For a wordless film also replay muted: can a viewer see the goal, obstacle and payoff without text? '
    'In the Korean notes assess the first two seconds, silent readability, setup and payoff, and what '
    'a second viewing reveals. When related_stories exist, explain how this episode differs. '
    'Treat these as script judgments only. Never claim actual retention or audience response. '
    'Let a character’s observable choice, refusal, gesture or discovery change the outcome, understanding '
    'or relationship. Ask what would differ without it. A quiet realization is valid. Preserve an explicitly '
    'requested accidental ending, observational form, deliberate repetition or mystery. Do not impose a chase, '
    'heroic rescue, spoken answer or twist. Remove dialogue which merely describes visible action or repeats '
    'a reaction without adding meaning. Plant callbacks through action or native dialogue too. '
    'In story_review.script_evidence, cite exact short excerpts from the FINAL production clips by clip id '
    'for opening, choice and result. Use start/action/end/essential_action, a shot action or a character’s '
    'on-screen spoken line; the opening may also cite sound/audio_cue. Briefly explain in a Korean review '
    'note what would change without the cited choice and name its clip. Give the choice clip’s actual cast id '
    'in focal_character. For an observational story, use the focal character’s perceptible response. '
    'Choice and result must cite distinct '
    'meaningful phrases and may occur in the same clip. A flashback, early glimpse of the result, or loop '
    'may present them out of chronological order. Keep its timing clear to viewers. Resolve conflicting place headings, start frames, '
    'action and end frames before shooting. For each story-critical prop carried across an adjacent cut '
    'list a handoff. Name its form, count, holder/support and location as relevant; reuse exactly the same '
    'state description at both ends when unchanged, even for a different camera angle. Quote the preceding '
    'end/required_end_relation and the next start, including the relevant object state in both. '
    'Never put a later action into the incoming boundary. A hand switch needs a visible handover or release. For an '
    'intentional change give a short exact excerpt of the visible action or stated time/location transition '
    'that explains it in one of the two clips. An offscreen object can stay offscreen. No inventory of '
    'background items; handoffs=[] when nothing is carried. Keep transfer and reaction readable within '
    'the available time. Fix substantiated defects this turn and identify any still unresolved in findings.'
)


def _contained(quote, texts):
    quote = ' '.join(quote.split()).casefold()
    return any(quote in ' '.join(text.split()).casefold() for text in texts if isinstance(text, str))


def _clip_words(clip):
    return [clip.get(k) for k in ('start','action','essential_action','end')] + [
        shot['action'] for shot in clip.get('shots', [])] + [
        line['text'] for line in clip.get('dialogue', [])
        if line.get('kind') not in ('narration','inner_monologue','offscreen_dialogue','vocal_reaction')]


def _returning_prop(handoff, clips, i, j):
    """Distinguish an explicitly recurring prop from an adjacent physical transfer."""
    if j <= i + 1:
        return False
    first, last = clips[i], clips[j]
    item = handoff['item'].strip()
    name = item.split('(')[0].strip()
    if (len(name) < 3 or first.get('place') == last.get('place')
            or not set(first['characters']).intersection(last['characters'])):
        return False
    shared = set(first.get('required_props', [])) & set(last.get('required_props', []))
    matches = [prop for prop in shared if prop.startswith(item.rstrip(')')+',')]
    if len(matches) != 1:
        return False
    # The same named holder and hand must be stated on both appearances.
    owner = re.search(r',\s*([가-힣]{2,}\s+(?:왼손|오른손))', matches[0])
    if not owner:
        return False
    holder = owner[1]
    noun = name.split()[-1]
    if len(noun) < 2 or any(noun in ' '.join([*s.get('required_props', []),
            s['start'], s['action'], s['essential_action'], s['end']]) for s in clips[i+1:j]):
        return False
    for side, clip in [('outgoing',first),('incoming',last)]:
        quote = handoff[side]['quote']
        state = handoff[side+'_state']
        if (not state.startswith(holder) or noun not in quote or holder.split()[0] not in quote
                or not _contained(quote, [clip['action'],clip['essential_action']])
                or re.search(r'않|못|아니|없|대신|다른|버리|떨어|잃어|건네|넘겨', state+' '+quote)
                or ('왼손' if '오른손' in holder else '오른손') in state+quote):
            return False
    return True


def _check_script_evidence(review, clips):
    evidence = review.get('script_evidence')
    if not evidence:
        raise PlanConstraint('첫 장면의 단서, 인물의 선택과 결과를 실제 장면 번호와 대본 문구로 확인하세요.')
    indices = {clip['id']:i for i,clip in enumerate(clips)}

    def resolve(citation):
        if citation['clip'] not in indices:
            raise PlanConstraint('대본 검토 근거의 clip에는 실제 촬영 장면 ID를 사용하세요.')
        index = indices[citation['clip']]
        return index, clips[index]

    positions = []
    for key,label in [('opening','첫 단서'),('choice','인물의 선택'),('result','그 결과')]:
        citation = evidence[key]
        i, clip = resolve(citation)
        texts = _clip_words(clip)
        if key == 'opening':
            texts += [clip.get('sound'), clip.get('audio_cue')]
        if (not any(c.isalnum() for c in citation['quote']) or not _contained(citation['quote'], texts)
                or (key == 'opening' and i != 0)):
            raise PlanConstraint(f'{i+1}번 장면의 {label}: 별도 음성과 자막 없이 전달되는 실제 대본 문구를 인용하세요.')
        positions.append(i)
    if evidence['choice'] == evidence['result']:
        raise PlanConstraint('인물의 선택과 그에 따른 변화를 서로 구별되는 대본 문구로 확인하세요.')
    if positions[2] < positions[1] and not any(clip.get('cut_type') in ('time_transition','fantasy_transition')
                                               for clip in clips[positions[2]+1:positions[1]+1]):
        review['warnings'].append('결과를 인물의 선택보다 먼저 보여줍니다. 의도한 선공개나 회상임이 화면에서 전달되는지 확인하세요.')
    if evidence['focal_character'] not in clips[positions[1]]['characters']:
        raise PlanConstraint(f'{positions[1]+1}번 장면: 선택하거나 반응하는 인물이 이 장면 출연진에 있어야 합니다.')
    for handoff in evidence['handoffs']:
        i, prev = resolve(handoff['outgoing'])
        j, following = resolve(handoff['incoming'])
        if _returning_prop(handoff, clips, i, j):
            review['warnings'].append(f'{i+1}→{j+1}번에 같은 소품이 다시 등장합니다. 소유자와 외형을 전체 대본 검수에서 확인하세요.')
            continue
        if j == i:
            raise PlanConstraint(f'{i+1}번 장면 내부 동작은 장면 간 소품 연결에서 빼고 해당 장면 행동과 숏에 기록하세요.')
        incoming = _contained(handoff['incoming']['quote'], [following.get('start')])
        if j == i+1 and not incoming:
            from .studio_citation_recovery import persistent_hold
            held = persistent_hold(handoff, prev, following)
            if held and handoff['incoming']['quote'] == held:
                incoming = True
                review['warnings'].append(f'{i+1}→{j+1}번 소품은 시작 구도 밖에서 같은 인물이 계속 들고 있습니다. 배경 동작을 확인하세요.')
        if (j != i+1 or not _contained(handoff['outgoing']['quote'], [prev.get('end'),prev.get('required_end_relation')])
                or not incoming):
            raise PlanConstraint(f'{i+1}→{j+1}번 소품 연결: 앞 장면의 종료 상태와 바로 다음 장면의 시작 상태를 인용하세요.')
        if ' '.join(handoff['outgoing_state'].split()).casefold() != ' '.join(handoff['incoming_state'].split()).casefold():
            change = handoff.get('change')
            if change and change['clip'] in (prev['id'], following['id']):
                _, clip = resolve(change)
                explanations = [clip.get('action'),clip.get('essential_action'),
                                *(s['action'] for s in clip.get('shots',[]))]
                if clip is following and following.get('cut_type') in ('time_transition','location_cut','fantasy_transition'):
                    explanations.extend([following.get('start'),following.get('place')])
                if _contained(change['quote'], explanations):
                    continue
            raise PlanConstraint(f'{i+1}→{j+1}번 소품의 형태·수량·소유자·위치가 달라집니다. 변화가 보이는 동작이나 전환을 명시하세요.')


def continuity_notes(clips):
    """Editorial hints based on the actual text; camera cuts and callbacks may be intentional."""
    notes = []
    setup = {}
    for i, clip in enumerate(clips, 1):
        for line in clip.get('dialogue', []):
            words = re.sub(r'[\W_]+', '', line['text']).casefold()
            if not words:
                continue
            if line.get('kind') in ('inner_monologue','narration'):
                setup[words] = i
            elif words in setup and setup[words] != i:
                notes.append(f'{setup[words]}번 별도 음성과 {i}번 대사에 같은 문구가 있습니다. '
                             '원음 편집에서도 앞선 뜻이 화면으로 전달되는지 확인하세요.')
    for i, (prev, following) in enumerate(zip(clips, clips[1:]), 1):
        # A Korean possessive boundary can explicitly place an object in a hand or on a body.
        # Only flag it when the following action uses that same noun. A deliberate reveal is valid.
        held = re.findall(r'(?:손|손바닥|날개|머리|등)(?:\s*위|\s*안)?에\s+([가-힣]+?)[이가]\s+'
                          r'(?:들려|얹혀|놓여|올려져)', prev.get('end', ''))
        for item in dict.fromkeys(held):
            if item in following.get('action','') and item not in following.get('start',''):
                notes.append(f'{i}→{i+1}번: 앞 장면 끝에 있던 ‘{item}’이 다음 행동에 다시 쓰입니다. '
                             '다음 장면의 시작 구도에서 소유자와 위치를 확인하세요.')
    return notes


def _story_readability(plan, brief, comparison):
    """Advisory evidence from the reviewed script, never a claim about generated footage."""
    evidence = plan['story_review'].get('script_evidence')
    if not evidence:
        return []
    opening = plan['scenes'][0]
    clue = evidence['opening']['quote']
    notes = []
    if brief.get('dialogue_enabled') is False and not _contained(clue, _clip_words(opening)):
        notes.append('첫 단서가 소리로만 인용됐습니다. 소리를 끄고 봐도 첫 2초에 사건을 알아볼 수 있는지 확인하세요.')
    shots = opening.get('shots') or []
    if (len(shots)>1 and shots[0].get('seconds',0) and shots[0]['seconds']>=2
            and not _contained(clue,[opening.get('start'),shots[0]['action']])
            and _contained(clue,[s['action'] for s in shots[1:]])):
        notes.append('첫 단서가 두 번째 이후 구도에만 인용됐습니다. 첫 2초 안에 사건의 시작을 보여 주세요.')
    if comparison['intent']=='series':
        for match in comparison['overlaps']:
            dims = set(match['dimensions'])
            if dims & {'twist','ending'} and dims & {'conflict','events','actions'}:
                notes.append(f'「{match["title"]}」와 사건 전개와 결말이 모두 비슷합니다. 같은 배역은 유지하고 해결 방식을 바꿔 보세요.')
    return notes


def review_story(plan, brief):
    """Bind the final narrative to its clips; points and aesthetic differences never gate production."""
    story, review = plan.get('story'), plan.get('story_review')
    if not story or not review:
        raise PlanConstraint('새 제작 계획에 전체 이야기와 항목별 자체 검토 결과를 포함하세요.')
    ordered = [scene['id'] for scene in story['scenes']]
    spans = [(key,list(rows)) for key, rows in groupby(plan['scenes'], key=lambda s:s.get('story_scene_id'))]
    if len(set(ordered)) != len(ordered) or ordered != [key for key,_ in spans]:
        raise PlanConstraint('모든 이야기 장면 ID를 고유하게 지정하고, 각 영상 클립에 이야기 순서대로 연결하세요.')
    groups = dict(spans)
    for item in story['requirements']:
        if item['story_scene_id'] not in groups or not _contained(item['source'], [brief['synopsis']]):
            raise PlanConstraint('필수 사건의 근거는 원 줄거리 일부를 그대로 인용하고 실제 촬영할 이야기 장면에 연결하세요.')
    weights = score_weights(brief.get('genre'), brief.get('duration_seconds'))
    if any(review['scores'][key] > limit for key, limit in weights.items()):
        raise PlanConstraint('스토리 평가의 각 점수를 해당 항목의 배점 안에서 기록하세요.')

    review.update(weights=weights, total=sum(review['scores'].values()), warnings=[])
    seconds = brief.get('duration_seconds')
    if seconds and seconds <= 30 and len(spans) > max(2, (seconds+9)//10):
        review['warnings'].append(
            f'{seconds}초에 이야기 전환이 많습니다(이야기 {len(spans)}개, 촬영 {len(plan["scenes"])}개). '
            '같은 행동은 이어서 보여주고 결말을 이해할 시간이 충분한지 확인하세요.')
    if brief.get('script_evidence_version') == 1:
        _check_script_evidence(review, plan['scenes'])
        review['warnings'].extend(continuity_notes(plan['scenes']))
    else:
        review.pop('script_evidence', None)
    for prev, following in zip(plan['scenes'], plan['scenes'][1:]):
        if all(prev[k] == following[k] for k in ('start','action','end')):
            review['warnings'].append(f"클립 {prev['id']}와 {following['id']}의 시작, 행동, 결과가 같습니다.")
    for item in review['findings']:
        sid, kind = item['story_scene_id'], item['kind']
        if sid not in groups:
            raise PlanConstraint('스토리 자체 검토의 근거를 실제로 촬영할 이야기 장면에 연결하세요.')
        if kind in ('premise','event','ending'):
            texts = [brief['synopsis']]
        else:
            texts = [clip.get(k) for clip in groups[sid] for k in ('start','action','essential_action','end',
                     'performance','camera','sound','audio_cue','required_end_relation')]
            texts.extend(shot['action'] for clip in groups[sid] for shot in clip['shots'])
            if brief.get('script_evidence_version') == 1:
                for clip in groups[sid]:
                    texts.extend([clip.get('place'),clip.get('positions'),clip.get('camera_start'),clip.get('camera_end'),
                                  *clip.get('required_props', []), *(shot['camera'] for shot in clip.get('shots', [])),
                                  *(line['text'] for line in clip.get('dialogue', []))])
        needs_removed_voice = (brief.get('script_evidence_version') == 1 and kind == 'needs_speech'
                               and any(_contained(item['evidence'], [line['text']])
                                       for clip in groups[sid] for line in clip.get('dialogue', [])
                                       if line.get('kind') in ('narration','inner_monologue')))
        if _contained(item['evidence'], texts) and (kind != 'needs_speech' or brief.get('dialogue_enabled') is False or needs_removed_voice):
            if brief.get('script_evidence_version') == 1:
                remedy = '별도 음성이 빠져도 사건을 이해할 수 있게 행동이나 장면 대사에 단서를 심으세요.' if needs_removed_voice else DEFECTS[kind]
                raise PlanConstraint(f'이야기 장면 {sid} · “{item["evidence"]}”: {remedy}')
            raise PlanConstraint(f'이야기 장면 {sid}: {DEFECTS[kind]}')
        review['warnings'].append(f'이야기 장면 {sid}의 검토 의견은 원문 대조로 확인되지 않았습니다.')

    from .studio_story_history import originality_review
    comparison = originality_review(plan, brief.get('related_stories', []), brief)
    review['originality'] = comparison
    review['warnings'].extend(comparison['warnings'])
    review['warnings'].extend(_story_readability(plan,brief,comparison))
