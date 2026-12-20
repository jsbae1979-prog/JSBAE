"""Decide what evidence a clip must supply to the following continuous shot."""
import re
from PIL import Image, ImageStat


def shared_setup(plan, index):
    """A camera cut can change the angle without resetting the subject or props."""
    if index < 1:
        return False
    before, after = plan["scenes"][index-1:index+1]
    if after.get("transition") != "cut" or after.get("cut_type") not in {"camera_cut", "match_cut"}:
        return False
    def norm(value):
        return " ".join((value or "").casefold().split())
    place = norm(after.get("place"))
    if not place or place != norm(before.get("place")):
        return False
    if set(before.get("characters", ())).intersection(after.get("characters", ())):
        return True
    def props(shot):
        return {norm(re.split(r"\s+[—–-]\s+|[:：]", item, 1)[0]) for item in shot.get("required_props", ())} - {""}
    return bool(props(before) & props(after))


# Older plans describe the final physical relationship in prose. Only use it
# when the prop is part of the planned scene and a concrete relation is named.
_CONTACT = re.compile(r'\b(?:holds?|holding|grips?|gripping|clutch(?:es|ing)?|grasps?|grasping|'
                      r'carr(?:ies|ying)|attached|latched|fastened|secured|locked in|rests? on|'
                      r'wedged|tied|taut|tucked|clamped)\b|(?:붙잡|움켜|쥐|쥔|잡은|잡고|들고|'
                      r'끼워|체결|잠겨|잠긴|걸린|매달|묶인|묶여|고정된|맞닿|팽팽)',re.I)


def required_end_relation(scene):
    # A modern director intentionally leaves this field empty when incidental
    # contact in the closing composition has no bearing on the outcome.
    if "required_end_relation" in scene:
        return (scene["required_end_relation"] or "").strip()
    ending = scene.get("end","")
    return ending if scene.get("required_props") and _CONTACT.search(ending) else ""


def _spatial_rms(path):
    with Image.open(path) as image:
        thumbnail = image.convert('RGB')
        thumbnail.thumbnail((96,96))
        return max(ImageStat.Stat(thumbnail).stddev)


def handoff_evidence(plan, scene_index, frames):
    scenes = plan['scenes']
    if scene_index + 1 >= len(scenes) or scenes[scene_index + 1]['transition'] != 'continue':
        return None
    current, following = scenes[scene_index:scene_index+2]
    shared = [key for key in current['characters'] if key in following['characters']]
    # Only flag an unmistakably textureless endpoint after both earlier frames
    # showed detail, for a continuous shot that needs a shared subject.
    # This cannot say where an actor is, whether they walked, or what was spoken.
    first, middle, last = (_spatial_rms(path) for path in frames[:3])
    return {'next_scene':following['id'], 'next_start':following['start'],
            'next_positions':following.get('positions',''), 'shared_cast':shared,
            'next_shot':{k:following[k] for k in ('action','essential_action','camera','camera_start',
                         'end','required_props','seconds','staging','sound','audio_cue') if following.get(k)},
            'flat_endpoint_after_visible_detail':bool(shared and last <= 1.6 and min(first,middle) >= 16),
            'endpoint_spatial_rms':round(last,2)}


def shooting_scene(plan, scene, row, parent):
    """Resolve one take without changing the approved script or a saved supplier request."""
    scene = scene.copy()
    manual = row.get('retake_direction')
    if scene.get('acting') and (manual or row.get('retake_motion')):
        scene['acting'] = {**scene['acting'], 'locked': False}
    scene['correction'] = '' if row.get('visual_recheck') else manual or row.get('correction','')
    replacement = row.get('retake_motion')
    if replacement and not manual and not scene.get('shots'):
        for key in ('start','action','camera','end'):
            scene[key] = replacement[key]
        # The replacement describes both framings. Old staging notes can contradict it.
        scene.update(positions='', camera_start='', camera_end='', correction='', restaged=True)
    review = (parent or {}).get('review') or {}
    handoff = review.get('continuation_handoff') or {}
    if (scene.get('transition') == 'continue' and parent and parent.get('status') == 'approved'
            and review.get('pass') is True
            and handoff.get('next_scene') == scene['id'] and handoff.get('opening')
            and handoff.get('frame_sha256') == parent.get('last_frame_sha256') and handoff.get('frame_sha256')):
        scene.update(start=handoff['opening'], positions='', camera_start='', observed_opening=True)
    evidence = (plan.get('story_review') or {}).get('script_evidence') or {}
    for side, phase in (('incoming','start'), ('outgoing','end')):
        if phase == 'start' and scene.get('observed_opening'):
            continue
        states = []
        for transfer in evidence.get('handoffs', []):
            citation = transfer[side]
            if citation['clip'] != scene['id']:
                continue
            # A manual storyboard revision may have removed the cited action.
            cited = ' '.join(citation['quote'].casefold().split())
            sources = [scene[phase]]
            if phase == 'end':
                sources.append(scene.get('required_end_relation',''))
            if scene.get('restaged') or any(cited in ' '.join(s.casefold().split()) for s in sources):
                states.append(transfer['item'] + ': ' + transfer[side+'_state'])
        if states:
            scene[phase+'_props'] = list(dict.fromkeys(states))
    return scene
