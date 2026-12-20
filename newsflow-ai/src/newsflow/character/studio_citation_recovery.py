"""Propose exact citation spans from a saved script before the storyboard review.

Keep the script, image prompts and previous receipts intact. Normalize only
redundant state annotations supported by matching scene evidence.
The complete director validation runs again before the operator can see the draft.
"""
from copy import deepcopy
import re


def paired_excerpts(description, members):
    """Recover literal spans only when both individual excerpts are exact
    projections of one coordinated phrase. Do not infer traits from similarity.
    """
    named = {m['name']:m for m in members if m.get('name')}
    if len(named) != len(members):
        return
    names = '|'.join(re.escape(n) for n in named)
    trait = r'[가-힣A-Za-z0-9]+(?: [가-힣A-Za-z0-9]+){0,4}?'
    pair = rf'(?<!\w)(({names})의 {trait})[과와] (({names})의 {trait})[이가](?=\s|[.?!]|$)'
    for match in re.finditer(pair,description):
        first, a, second, b = match.groups()
        if a == b or any(re.search(r'없|아닌|않|금지|제외',s) for s in (first,second)):
            continue
        for span,name in ((first,a),(second,b)):
            given = named[name].get('description_excerpt','')
            if given == span:
                continue
            if not any(given == description[:match.start()]+span+particle+description[match.end():]
                       for particle in '이가'):
                break
        else:
            for span,name in ((first,a),(second,b)):
                named[name]['description_excerpt'] = span


def _parked_state(name, text):
    """Compare a stationary prop's literal pose, never remove a location or a move."""
    match = re.fullmatch(re.escape(name)+r'[이가은는] (.{3,80}?) (?:배경에 )?(정지|고정|멈춤)'
                         r'(?:, [가-힣 ]{1,24} 손에서 분리됨)?(?: — 이후 등장 없음)?', text)
    if match and not _NEGATIVE.search(match[1]):
        return match.groups()


def _compact(s):
    return ' '.join(s.casefold().split())


def _phrase(text):
    return [x.strip() for x in re.split(r'[.!?。\n]',text) if x.strip()]


def _match(text, sources):
    q = _compact(text)
    return bool(q) and any(q in _compact(s) for s in sources)


def _anchor(quote, sources, *, suffix=False, minimum=5):
    # Only a distinctive, consecutive Korean phrase is evidence of a shared action.
    words = quote.split()
    for n in range(len(words), 1, -1):
        options = {' '.join(words[i:i+n]) for i in range(len(words)-n+1)}
        candidates = [s for s in options if (not suffix or quote.endswith(s))
                      and len(re.findall('[가-힣]',s))>=minimum and _match(s,sources)]
        if len(candidates)==1:
            return candidates[0]
        if candidates:
            return None


def align_clips(plan):
    """Correct only a misplaced verbatim quote with exactly one eligible source."""
    from .studio_story_direction import _clip_words
    evidence = (plan.get('story_review') or {}).get('script_evidence')
    if not evidence:
        return
    for key in ('choice', 'result'):
        citation = evidence[key]
        quote = citation['quote']
        if len(re.findall(r'[가-힣A-Za-z]', quote)) < 6:
            continue
        hits = [s for s in plan['scenes'] if _match(quote, filter(None, _clip_words(s)))]
        if len(hits) == 1 and (key != 'choice' or evidence['focal_character'] in hits[0]['characters']):
            citation['clip'] = hits[0]['id']


_NEGATIVE = re.compile(r'않|못|아니|없|대신|말고|거부|취소|(?:^|\s)안\s|\b(?:not|no|never|without)\b', re.I)


def _terms(text):
    # Only used to locate a literal excerpt. Never put stemmed words in a script.
    return {stem for token in re.findall('[가-힣]{2,}', text)
            if len(stem := re.sub(r'(?<=[가-힣]{2})(?:으로|에서|에게|하는|하며|한다|는다|는|을|를|은|이|가|와|에|의|고|며|다)$','',token)) >= 2
            and stem not in ('순간','모습','상태','장면','천천히','화면','오른쪽','왼쪽')}


def _excerpt(quote, sources, *, required=(), limit=220):
    """Find the strongest unambiguous sentence in the cited scene only."""
    if _NEGATIVE.search(quote):
        return None
    words = _terms(quote)
    critical = set(re.findall(r'왼손|오른손|왼발|오른발|[0-9]+개|주머니|바닥',quote))
    choices = {}
    for rank, source in enumerate(sources):
        for span in _phrase(source or ''):
            if len(span) > limit or _NEGATIVE.search(span):
                continue
            if any(w not in span for w in critical):
                continue
            overlap = words & _terms(span)
            if len(overlap) < 2 or (required and not required.intersection(overlap)):
                continue
            choices[span] = (len(overlap), sum(map(len,overlap)), -rank)
    best = max(choices.values(),default=None)
    hits = [span for span,score in choices.items() if score == best]
    return hits[0] if len(hits) == 1 else None


def _sound_action(scene, cue):
    # Sometimes the model quotes an effect instead of its trigger. Require
    # the supplied sound AND an explicit, positive visual cause in this clip.
    if not cue or cue not in (scene.get('audio_cue') or '') or _NEGATIVE.search(cue):
        return None
    action = scene['action']
    if _NEGATIVE.search(action):
        return None
    lead = cue.split(' 순간')[0]
    if ' 순간' in cue:
        # Subject and verb must be visible together, allowing a connective ending.
        parts = re.findall('[가-힣]{2,}',lead)
        if len(parts) >= 2:
            verb = parts[-1].removesuffix('는')
            if len(verb)>=2 and parts[-1].endswith('는'):
                # Korean final consonant in e.g. 번지는 → 번진다.
                forms = [verb]
                if (ord(verb[-1])-0xAC00)%28 == 0:
                    forms.append(verb[:-1]+chr(ord(verb[-1])+4)+'다')
                subject = re.sub('(?:가|이|의)$','',parts[0])
                spans = [s for s in _phrase(action) if len(s)<=160 and len(subject)>=2 and parts[0] in s
                         and any(form in s for form in forms) and all(word in s for word in parts[1:-1])]
                if len(spans)==1:
                    return spans[0]
    # A material/contact sound needs the same tool, surface and action.
    touch = re.match(r'([가-힣]{2,})[이가] .*?(벽|칠판|바닥)에 닿',cue)
    if touch and touch[1] in scene['sound']:
        surface = {'벽': r'벽|담벼락', '칠판': r'칠판', '바닥': r'바닥'}.get(touch[2])
        if surface:
            spans = [s for s in _phrase(action) if len(s)<=160 and touch[1] in s
                     and re.search(surface,s) and re.search('그리|그려|쓰는|문지|두드|긁|닿',s)]
            if len(spans)==1 or (spans and '시작' in spans[0] and '내내' in scene['audio_cue']):
                return spans[0]


def _shared_boundary(handoff, prev, nxt, item):
    """Resolve a later event cited as the opening, never infer a missing transfer."""
    change = handoff.get('change')
    if (not change or not nxt.get('id') or change.get('clip') != nxt['id']
            or nxt.get('cut_type') in ('time_transition','location_cut','fantasy_transition')
            or _match(handoff['incoming']['quote'], [nxt['start']])):
        return
    before = [prev['end'], prev['required_end_relation']]
    # Require the same complete phrase on both sides, grounded in the object,
    # the outgoing annotation and both written descriptions of the ending.
    openings = [s.strip() for s in re.split(r'[,;.!?\n]',nxt['start']) if s.strip()]
    outgoing = handoff['outgoing_state']
    incoming = handoff['incoming_state']
    action = nxt['action']
    texts = [*before,nxt['start'],action,outgoing,incoming,change['quote'],
             handoff['incoming']['quote'],handoff['outgoing']['quote']]
    if any(_NEGATIVE.search(x) for x in texts):
        return
    # No inference across a side, grip, count, possession or state change.
    marks = r'왼손|오른손|왼발|오른발|한\s*손|(?:[0-9]+|한|두|세)\s*(?:개|장|권|명|대|마리)|넘겨|건네|받아|잠금|열림|닫힘'
    if any(re.search(marks,x) for x in texts):
        return
    spans = [s for s in openings if len(s.split()) >= 4 and len(s) <= 220
             and _match(s,before) and item & _terms(s) & _terms(outgoing)
             and all(_match(' '.join(s.split()[:3]),[other]) for other in before)
             and all(len(_terms(s) & _terms(other)) >= 3
                     for other in [*before,outgoing,handoff['outgoing']['quote']])]
    if len(spans) != 1:
        return
    # The mistaken annotation and its supplied change must both describe a
    # later action in this clip, and not merely share the name of an actor.
    later = _terms(action) - _terms(nxt['start'])
    if any(len(later & _terms(x)) < 2 for x in (incoming,handoff['incoming']['quote'])):
        return
    actions = [s for s in _phrase(action) if len(s)<=220 and len(_terms(s)&_terms(change['quote']))>=3
               and len(_terms(s)&_terms(incoming))>=3]
    if len(actions) != 1:
        return
    handoff['outgoing']['quote'] = handoff['incoming']['quote'] = spans[0]
    handoff['outgoing_state'] = handoff['incoming_state'] = spans[0]
    change['quote'] = actions[0]


# 못 as a negative adverb starts a word, unlike the last syllable of 연못.
_MOTION_NEGATIVE = re.compile(r'않|(?<![가-힣])못|아니|없|대신|말고|거부|취소|(?:^|\s)안\s|척[하한]|\b(?:not|no|never|without)\b', re.I)


def _internal_movement(link, scene):
    """A cause and a subsequent motion in ONE clip aren't a cross-cut transfer."""
    change = link.get('change')
    if not change or change['clip'] != scene['id']:
        return False
    item = link['item'].split('(')[0].strip().split()
    if not item or len(item[-1]) < 2:
        return False
    noun = item[-1]
    before, after = (link[k]['quote'] for k in ('outgoing', 'incoming'))
    sources = _phrase(scene['action'])
    if (noun not in before or noun not in change['quote'] or len(before.split()) < 3
            or len(after.split()) < 3 or before == after
            or any(_MOTION_NEGATIVE.search(s) for s in [before,after,change['quote'],*sources])
            or re.search(r'왼손|오른손|한손|(?:\d+|한|두|세)\s*(?:개|묶음|장|대|권)',
                         link['outgoing_state']+' '+link['incoming_state'])
            or not any(noun in prop for prop in scene['required_props'])):
        return False
    # A colour included in the prop's full name can be absent from the quote.
    def fits(span):
        if before in span:
            return True
        return (len(item)==2 and item[0] in ('빨간','노란','파란','검은','하얀','초록')
                and before.replace(noun,' '.join(item),1) in span)
    starts = [i for i,span in enumerate(sources) if fits(span)]
    ends = [i for i,span in enumerate(sources) if after in span and noun in span]
    if len(starts)!=1 or len(ends)!=1 or starts[0] >= ends[0]:
        return False
    # Require separate corroboration in the shot list, not just a repeated noun.
    return any(change['quote'] in shot['action'] and not _MOTION_NEGATIVE.search(shot['action'])
               and len(_terms(change['quote']) & _terms(sources[ends[0]])) >= 2
               for shot in scene['shots'])


def persistent_hold(link, prev, nxt):
    """Find a stationary holder outside the opening shot. Never rewrite framing."""
    if (not prev.get('place') or prev['place'] != nxt.get('place')
            or nxt.get('cut_type') not in ('multi_shot','camera_cut','match_cut','continuous')
            or not nxt.get('opening_characters')):
        return None
    offscreen = (set(prev['characters']) & set(nxt['characters'])) - set(nxt['opening_characters'])
    if len(offscreen)!=1:
        return None
    item = link['item'].split('(')[0].strip()
    # Reconcile only a remaining stack/bundle that the same person still holds.
    # An explicitly cited change must have happened before the cut.
    change = link.get('change')
    if change and (change['clip']!=prev['id'] or not _match(change['quote'],[prev['action']])):
        return None
    if not re.fullmatch(r'[가-힣 ]{2,40}',item) or any(w in nxt['start'] for w in item.split()):
        return None
    state = re.match(r'^([가-힣]{2,12}) (두 팔로|양손으로|두 손으로) ',link['outgoing_state'])
    if (not state or not link['incoming_state'].startswith(state[0])
            or not (link['outgoing_state']==link['incoming_state'] or change)):
        return None
    name, grip = state.groups()
    identities = nxt.get('cast_identity',{})
    if identities and not identities.get(next(iter(offscreen)),'').endswith(' / '+name):
        return None
    if name in nxt['start'] or name not in nxt['positions'] or item.split()[0] not in prev['end']:
        return None
    subject = re.escape(name)+r'[은는이가] 남은 '
    obj = r'(?:'+re.escape(item)+'|'+re.escape(item.split()[-1])+r')[을를] '
    posture = r'(안은|든|쥔) 채'
    previous = re.search(subject+obj+posture,prev['end'])
    if not previous:
        return None
    verb = {'안은':'안고','든':'들고','쥔':'쥐고'}[previous[1]]
    if not re.search(subject+obj+grip+' '+verb,prev['required_end_relation']):
        return None
    blocked = re.compile(r'왼손|오른손|한 손|한손|내려놓|놓치|버리|놓았|떨어뜨|건네|넘겨|바꾸|빼앗|집어|받아|주워|다른|'
                         r'(?:\d+|한|두|세)\s*(?:개|묶음|꾸러미)|(?:\d+|두|세)\s*장|색이 바뀌')
    words = [prev['end'],prev['required_end_relation'],nxt['action'],nxt['start'],nxt['end'],
             nxt.get('essential_action',''),nxt.get('required_end_relation',''),
             link['incoming_state'],link['outgoing_state'],link['incoming']['quote'],
             *(shot['action'] for shot in nxt.get('shots',[]))]
    if any(_MOTION_NEGATIVE.search(s) or blocked.search(s) for s in words):
        return None
    held = [s for s in _phrase(nxt['action']) if len(s)<=220 and
            re.fullmatch(subject+re.escape(item)+r'[을를] (?:'+grip+' )?'+previous[1]+
                         r' 채 (?:뒤에서 |배경에서 |그대로 )?(?:굳어|멈춰|서) 있다',s)]
    end_obj = r'(?:'+re.escape(item)+'|'+re.escape(item.split()[0])+r')[을를] '
    if (len(held)==1 and re.search(subject+end_obj+previous[1]+' 채',nxt['end'])
            and name in link['incoming']['quote'] and item in link['incoming']['quote']):
        return held[0]
    return None


def _handover_boundary(link, scene, following, cast):
    """Relocate a completed in-shot handover to a proven, unchanged cut."""
    change = link.get('change')
    if not change or change['clip'] != scene['id'] or not following:
        return False
    item = link['item']
    name = re.fullmatch(r'([가-힣A-Za-z0-9 ]{2,40}) 1(개|장|권|대)', item)
    if not name:
        return False
    left, right = link['outgoing_state'], link['incoming_state']
    poses = [re.match(re.escape(item)+r',\s*([가-힣A-Za-z0-9]{2,16}) (오른손|왼손)에 쥐어짐(?:,|$)', s)
             for s in (left, right)]
    if not all(poses):
        return False
    giver, origin = poses[0].groups()
    receiver, grip = poses[1].groups()
    if giver == receiver:
        return False
    for person in (giver, receiver):
        ids = [m['id'] for m in cast if m['name']==person]
        if (len(ids)!=1 or ids[0] not in scene['characters']
                or (person==receiver and ids[0] not in following['characters'])):
            return False
    if (re.search(r'왼손|오른손', left[poses[0].end():]+right[poses[1].end():])
            or '왼손' in right and grip == '오른손' or '오른손' in right and grip == '왼손'):
        return False
    label = name[1]
    head = label.split()[-1]
    if len(head)<2:
        return False
    transfer = f"{receiver} {grip}에 {item}"
    line = change['quote'].rstrip('.')
    if (not re.fullmatch(re.escape(giver)+r'[이가] '+re.escape(transfer)+r'[을를] 건넨다',line)
            or sum(s['action'].rstrip('.')==line for s in scene['shots']) != 1):
        return False
    owner = f"{receiver} {grip}"
    source = f"{giver} {origin}"
    for clip, required in ((scene,source+' → '+owner), (following,owner)):
        matches = [prop for prop in clip['required_props'] if head in prop]
        if len(matches)!=1 or not re.fullmatch(re.escape(item+' ('+required)+r'(?:으로 전달)?\)',matches[0]):
            return False
    ends = [scene['end'], following['start']]
    if any(len(x)>220 or x.count(head)!=1 or receiver not in x
           or not re.search(re.escape(f"{grip}에 {label}")+r"[을를] 쥐고",x) for x in ends):
        return False
    if not re.search(re.escape(item)+r"[을를] "+re.escape(owner)+r"에 건넨다", scene['action']):
        return False
    if any(re.search(r'내려놓|떨어뜨|잃어|놓치|바꾸|두 개|아니|않|못|대신', part)
           for part in [scene['action'], following['action'], *[s['action'] for s in scene['shots']+following['shots']]]
           if head in part):
        return False
    for s in [left,right,link['outgoing']['quote'],link['incoming']['quote'],*ends]:
        if (_NEGATIVE.search(s) or re.search(r'놓친|다른|떨어|버리|바뀌|[2-9]\d*개|두 개',s)):
            return False
    if (head not in link['outgoing']['quote'] or owner not in link['incoming']['quote']
            or head not in link['incoming']['quote'] or source not in link['incoming']['quote']):
        return False
    stable = item+' ('+owner+')'
    link.update(outgoing=dict(clip=scene['id'],quote=ends[0]),
                incoming=dict(clip=following['id'],quote=ends[1]),
                outgoing_state=stable,incoming_state=stable,change=None)
    return True


def ground_movements(plan):
    """Normalize only supported links before full validation, also in automatic mode."""
    links = ((plan.get('story_review') or {}).get('script_evidence') or {}).get('handoffs', [])
    scenes = {s['id']:s for s in plan['scenes']}
    order = list(scenes)
    for link in list(links):
        before, after = link['outgoing'], link['incoming']
        prev, nxt = scenes.get(before['clip']), scenes.get(after['clip'])
        if not prev or not nxt:
            continue
        if prev is nxt:
            index = order.index(prev['id'])
            if (index+1 < len(order) and _handover_boundary(
                    link, prev, scenes[order[index+1]], plan.get('cast', []))):
                continue
            if _internal_movement(link,prev):
                links.remove(link)
            continue
        if (order.index(nxt['id']) != order.index(prev['id'])+1 or len(prev['end'])>220
                or _match(after['quote'],[nxt['start']])):
            continue
        held = persistent_hold(link,prev,nxt)
        if held:
            # The cut happens after the change. Both sides refer to the remaining
            # object. Discard ungrounded annotation details, never alter the shot.
            before['quote'] = prev['end']
            after['quote'] = held
            name, grip = re.match(r'^([가-힣]{2,12}) (두 팔로|양손으로|두 손으로) ',link['outgoing_state']).groups()
            stable = name+' '+grip+' '+held.split(' ',1)[1].split(' 채 ')[0].replace(grip+' ','')+' 상태'
            link['outgoing_state'] = link['incoming_state'] = stable
            link['change'] = None


def _prop_citations(handoff, prev, nxt):
    item = _terms(handoff['item'].split('(')[0]) - {'빨간','노란','파란','검은','하얀','자루'}
    if not item:
        return
    _shared_boundary(handoff,prev,nxt,item)
    outgoing, incoming = handoff['outgoing_state'], handoff['incoming_state']
    if (not handoff.get('change') and _match(handoff['outgoing']['quote'],[prev['end'],prev['required_end_relation']])
            and _match(handoff['incoming']['quote'],[nxt['start']])):
        if re.fullmatch(re.escape(outgoing)+r'\s*[-—·]\s*동일 상태 유지',incoming):
            handoff['incoming_state'] = outgoing
        # A released prop parked in the background can have an explicit
        # carry-over citation for the whole pose, with no pickup in the next shot.
        name = handoff['item'].split('(')[0].strip()
        if (name and name not in nxt['start']+nxt['action']+nxt['end']
                and re.search(re.escape(prev['id'])+r' (?:끝|종료|마지막)과 동일', handoff['incoming']['quote'])
                and name in handoff['outgoing']['quote']):
            for phrase in _phrase(prev['end']):
                state = _parked_state(name,phrase)
                if state and state == _parked_state(name,outgoing) == _parked_state(name,incoming):
                    handoff['incoming_state'] = handoff['outgoing_state'] = phrase
    for direction, fields in [('outgoing',[prev['end'],prev['required_end_relation']]),
                              ('incoming',[nxt['start']])]:
        citation = handoff[direction]
        if _match(citation['quote'],fields) or _NEGATIVE.search(citation['quote']):
            continue
        state = handoff[direction+'_state']
        match = _excerpt(state+' '+citation['quote'], fields, required=item)
        if match:
            citation['quote'] = match
    # A trailing completed-task note is not a second physical state. Preserve
    # owner, colour, count, grip and position exactly, and require proof in both
    # clips. A genuine change still requires the director's change citation.
    if (not handoff.get('change') and outgoing.startswith(incoming+', ')
            and re.fullmatch('[가-힣]{2,10} 완료 후', outgoing[len(incoming)+2:])
            and '완성' in prev['end'] and '완성' in nxt['start']
            and any(k in prev['end'] and k in nxt['start'] for k in item)
            and _match(handoff['outgoing']['quote'],[prev['end'],prev['required_end_relation']])
            and _match(handoff['incoming']['quote'],[nxt['start']])):
        handoff['outgoing_state'] = incoming


def propose(raw):
    from .studio_director import StudioPlan
    # Reject unknown fields / malformed content before resolving any references.
    approved = StudioPlan.model_validate(raw).model_dump()
    result = deepcopy(approved)
    align_clips(result)
    scenes = {s['id']:s for s in result['scenes']}
    for scene in scenes.values():
        staging = scene.get('staging')
        if not staging:
            continue
        if len(scene['characters'])==1 and staging['together']==scene['characters']:
            staging['together'] = []
        cue = staging['cue_trigger']
        actions = [scene['action'],scene['essential_action'],*(s['action'] for s in scene['shots'])]
        if cue and not _match(cue,actions):
            # Retain an exact suffix including the verb. Don't drop a negation.
            match = _anchor(cue,actions,suffix=True)
            if match and cue.endswith(match) and not re.search(r'않|못|아니|없이|안\s',cue):
                spans = [s for text in actions for s in _phrase(text) if match in s and len(s)<=160]
                staging['cue_trigger'] = spans[0] if len(spans)==1 else match
            elif linked := _sound_action(scene,cue):
                staging['cue_trigger'] = linked
    evidence = (result.get('story_review') or {}).get('script_evidence') or {}
    for key in ('opening','choice','result'):
        citation = evidence.get(key)
        if not citation or not (scene := scenes.get(citation['clip'])):
            continue
        from .studio_story_direction import _clip_words
        sources = [scene['action'],scene['essential_action'],scene['start'],scene['end']]
        valid = _clip_words(scene) + ([scene['sound'],scene['audio_cue']] if key=='opening' else [])
        if not _match(citation['quote'], filter(None,valid)):
            if span := _excerpt(citation['quote'],sources):
                citation['quote'] = span
    ground_movements(result)
    for handoff in evidence.get('handoffs',[]):
        before, after = handoff['outgoing'], handoff['incoming']
        prev, nxt = scenes.get(before['clip']), scenes.get(after['clip'])
        if not prev or not nxt:
            continue
        if prev is nxt or after['quote']==persistent_hold(handoff,prev,nxt):
            continue
        _prop_citations(handoff,prev,nxt)
        ends = [prev['end'],prev['required_end_relation']]
        if not _match(before['quote'],ends) and _match(before['quote'],[prev['action']]):
            # A cited action must also have visible evidence at its endpoint.
            context = before['quote']+' '+handoff['item']+' '+handoff['outgoing_state']
            candidates = [s for s in _phrase(prev['end']) if _anchor(s,[context],minimum=4)]
            if len(candidates)==1 and len(candidates[0])<=220:
                before['quote'] = candidates[0]
        if not _match(after['quote'],[nxt['start']]) and _match(after['quote'],ends):
            match = _anchor(after['quote'],[nxt['start']])
            spans = [s for s in _phrase(nxt['start']) if match and match in s]
            if len(spans)==1 and len(spans[0])<=220:
                after['quote'] = spans[0]
        destinations = re.findall(r'([가-힣]{3,} (?:안|밖|위|아래|옆|뒤|앞))(?:으로|로) ',before['quote'])
        if (not handoff.get('change') and handoff['outgoing_state']!=handoff['incoming_state']
                and _match(before['quote'],[prev['action']]) and _match(before['quote'],ends)
                and _match(after['quote'],[nxt['start']]) and _anchor(after['quote'],ends)
                and len(destinations)==1
                and all(destinations[0] in handoff[side+'_state'] for side in ('outgoing','incoming'))
                and any(name in handoff['incoming_state'] for name in prev['characters']
                        if name in handoff['outgoing_state'] and name not in nxt['characters'])
                and not re.search(r'아니|않|없|못|밖으로 나|떠나|벗어',handoff['incoming_state'])):
            handoff['change'] = dict(before)
    return result
