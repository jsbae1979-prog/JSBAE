"""Per-take direction shared by the character director, stills, shooting and edit."""


def direction(brief):
    text = (
        ' Use compact English acting notes. For interactions give acting.actor (cast ID initiating '
        'the essential action), responder (visible cast ID) and response (one observable change AFTER '
        'the action). Vary reactions by personality and anatomy. Leave absent roles null. In contact '
        'name the touching parts and grip during the key beat. Put the exact before/after holder, '
        'orientation and release in start/end and handoffs. No premature contact. Use locked=true '
        'only for a stationary framing: preserve screen sides, scale and landmarks between matching '
        'compositions, let the actors provide motion. Allow motivated tracking and cuts. '
        'For years passing keep each cast ID. In looks give only changes from portrait per actor, '
        'preserving distinguishing features. Changes persist until replaced; empty change restores '
        'the portrait. Give matching incoming pose, contact and camera explicitly for a visual echo. '
        'At a time or fantasy cut choose light warm, cool, dark or cut to match the story and a '
        'visible source, e.g. sunlight. Do not generate a transition overlay inside the footage.'
    )
    if brief.get('dialogue_enabled') is False:
        text += (' Tell the story silently with anticipation, a legible action and its visible consequence. '
                 'State who notices what. Give reactions time to land. Do not mime words or explain with text.')
        if brief.get('music_enabled', True) and brief.get('music_source','post') == 'post':
            text += (' Optionally set acting.score_at in clip seconds for one pivotal gesture to quiet '
                     'the score around it. Leave ordinary beats unmarked.')
    return text


def bind_beats(scenes, error):
    """Carry per-role changes into later shots without modifying library assets."""
    looks = {}
    for scene in scenes:
        beat = scene.get('acting') or {}
        ids = scene['characters']
        label = f"장면 {scene['id']}"
        for key in ('actor','responder'):
            if beat.get(key) and beat[key] not in ids:
                raise error(f'{label}: 행동과 반응의 배역을 화면에 등장하는 ID로 지정하세요.')
        if beat.get('responder') and not (beat.get('response') or '').strip():
            raise error(f'{label}: 상대가 행동을 본 뒤 어떤 반응을 보이는지 작성하세요.')
        changed = set()
        for look in beat.get('looks', []):
            who = look['actor']
            if who not in ids or who in changed:
                raise error(f'{label}: 이 장면에 나오는 배역별로 외형 변화를 한 번씩 지정하세요.')
            changed.add(who)
            looks[who] = look['change'].strip()
        current = [dict(actor=k, change=looks[k]) for k in ids if looks.get(k)]
        notes = {k:v for k,v in beat.items() if v or (k == 'score_at' and v == 0)}
        notes.pop('looks', None)
        if current:
            notes['looks'] = current
        if scene.get('cut_type') not in ('time_transition','fantasy_transition'):
            notes.pop('light', None)
        if notes:
            scene['acting'] = notes
        else:
            scene.pop('acting', None)


def _shared(beat):
    if beat.get('locked'):
        yield 'Locked view: keep axis, scale and landmarks; no zoom or reframing.'
    if beat.get('looks'):
        yield 'Same identities, override portrait only here: ' + '; '.join(
            f"{item['actor']} {item['change']}" for item in beat['looks'])


def board_notes(scene, kind):
    beat = scene['acting']
    yield from _shared(beat)
    if beat.get('contact'):
        yield ('Keep grip and contact area legible. Depict only contact already present at this instant. '
               'Action context: ' + beat['contact'])
    if kind == 'start' and beat.get('response'):
        yield 'Show the state before the reaction. Do not anticipate the outcome.'


def take_notes(scene):
    beat = scene['acting']
    yield from _shared(beat)
    if beat.get('contact'):
        yield 'Contact: ' + beat['contact']
    if beat.get('response'):
        yield f"After {beat.get('actor','the trigger')} acts, {beat.get('responder','reaction')}: {beat['response']}"


def edit_beats(scenes, timeline, score):
    """Use the export clock. Do not move video, speech or subtitle boundaries."""
    colors = {'warm':'0xFFF0CA', 'cool':'0xDFEFFF', 'dark':'black'}
    accents = []
    for i, (scene, row) in enumerate(zip(scenes, timeline, strict=True)):
        beat = scene.get('acting') or {}
        light = beat.get('light')
        if i and light and row['cut_type'] in ('time_transition','fantasy_transition'):
            prior = timeline[i-1]
            settle = (scenes[i-1].get('staging') or {}).get('settle_seconds', 0)
            # Leave at least half the hold visible. No hold means a clean cut.
            out = min(.45, settle * .5, prior['seconds']*.2)
            row['transition_light'] = 'cut'
            if light in colors and out >= .08:
                row.update(transition_light=light, fade_color=colors[light],
                           fade_in=round(min(.28,row['seconds']*.15),3), fade_out_previous=round(out,3))
        at = beat.get('score_at')
        if score and at is not None and 0 <= at < scene['seconds']:
            trim = row['trim_start']
            duration = row['info']['duration']
            if trim <= at < duration:
                accents.append(round(row['start'] + (at-trim)*row['seconds']/(duration-trim), 3))
    return accents


def score_filter(accents):
    if not accents:
        return ''
    # A shallow dip, then a slower release. Cap overlapping dips at 32%.
    ramps = [f"clip(min((t-({t}-.24))/.24,({t}+.54-t)/.54),0,1)" for t in accents]
    return f",volume='1-0.32*min(1,{'+'.join(ramps)})':eval=frame"
