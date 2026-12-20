"""Offline regressions for saved director envelopes and Image Studio drafts."""
import pytest
from PIL import Image, ImageDraw, ImageFont

from newsflow.character import image_caption as caption
from newsflow.character.authoring import AuthoringResponseError, response_object
from newsflow.character.image_direction import ordered_direction
from newsflow.character.studio_citation_recovery import _excerpt, _sound_action
from newsflow.character.studio_director import director_document, director_options, director_request_settings


def motion(topic, **kw):
    return ordered_direction(topic, True, 0, 1, 15, scene_audio=True, korean_cast=True,
                             audible_reactions=True, flowing=True, **kw)


@pytest.mark.parametrize('topic', ['네 칸 만화 속 회사원', '분할 이미지에서 바람을 맞는다',
                                    '커피를 마시고 시계를 본다', '네 칸이 동시에 움직인다. 3초에 고개를 든다.',
                                    '긴 장면 ' * 300])
def test_v8_model_timing_keeps_only_user_panel_and_time_directions(topic):
    text = motion(topic, natural_timing=True, caption='월요병')
    assert text.startswith(topic) and len(text) <= 2000
    added = text[len(topic):]
    assert not any(char.isdigit() for char in added)
    assert not any(term in added for term in ('동시에', '각 칸', '주동작', 'panels', '피로', '눈꺼풀', '반응 후'))
    assert '감탄사' in added and 'No spoken words' in added and 'Korean (ko-KR) only' in added
    assert 'last frame' in added and 'instrumental background music' in added


def test_v8_respects_audio_and_action_requests_without_forcing_expression():
    def natural(topic):
        return motion(topic, natural_timing=True)
    assert 'requested Korean lines' in natural('“안녕하세요”라고 말한다')
    assert 'No human voices' in natural('음악만')
    assert 'Silent video' in natural('무음 영상') and 'background music' not in natural('무음 영상')
    assert '모두 사라진 다음' in natural('양 세 마리를 세다가 잠이 든다')
    assert 'dog bark' in natural('강아지와 놀기') and 'dog bark' not in natural('잠든 강아지')


def test_caption_matte_covers_drift_only_on_bright_plain_background():
    plain = Image.new('RGB', (120, 80), 'white')
    frame = plain.copy()
    ImageDraw.Draw(frame).rectangle((48, 24, 62, 55), fill='navy')
    matte = caption._stationary_ink([frame]*4, plain, True)
    assert matte.getpixel((67, 40)) > 200 and matte.getpixel((80, 40)) == 0


def test_flow_and_reaction_only():
    text = motion("아이의 목소리로 감탄하며 하늘을 올려다본다.")
    assert "continuous visible action" in text and "무게중심" in text
    assert "와!" in text and "No spoken words" in text and "호칭" in text
    assert "background voices" not in text and "instrumental background music" in text
    assert "No spoken words" in motion('“와!”라고 외친다.')
    assert "No spoken words" in motion("대사 없이 강아지와 달린다")
    assert "real bark" in motion("대사 없이 강아지와 달린다")
    assert "웃음소리" in motion("아이들이 웃는다")
    assert "후…" in motion("한숨을 쉰다")
    assert "requested Korean lines" in motion('남자가 “기다렸어요”라고 말한다.')
    assert "No human voices" in motion("고개를 들고 웃는다. 음악만")
    assert "Silent video" in motion("놀란다",sound=False)
    assert "Never close eyes" in motion("양 세 마리를 세다가 잠이 든다")
    original = "미소 짓는다. " * 166
    compact = motion(original)
    assert original in compact and len(compact)<=2000 and "No spoken words" in compact


def test_emotion_matches_topic_without_reading_caption_or_rewriting_approved_shots():
    topic = "출근하는 여성이 잠시 멈춰 햇볕을 즐기고 있어"
    new = motion(topic, expressive=True, caption="월요병 극뽁!")
    assert "피로" in new and "0.8초" in new and "눈을 살며시 감고" in new
    assert "월요병" not in new and "0.8초" not in motion(topic)
    assert "눈을 살며시 감고" not in motion(topic + " 눈을 뜬 채", expressive=True)
    assert "피로" not in motion("가족이 강아지와 달린다", expressive=True)
    assert "0.8초" not in motion("대사를 말한다", expressive=True)
    timed = motion("0-4초 커피, 4-8초 시계, 8-15초 퇴장", expressive=True)
    assert "9.9-10.8s" not in timed and "시계" in timed


def test_four_panels_move_together_with_sequenced_actions():
    direction = motion('네 칸이 동시에 움직인다. 0-4초 커피, 4-9초 시계, 9-15초 퇴장', expressive=True)
    assert 'Preserve all original panels' in direction and '동시에' in direction
    assert '9.9-10.8s' not in direction and 'No spoken words' in direction


def test_glare_preserves_coloured_text_but_not_a_moving_subject():
    early = []
    for i in range(6):
        frame = Image.new('RGB', (200, 180), 'white')
        frame.paste('navy', (40, 22, 120, 46))
        frame.paste('gold', (120, 52, 180, 65))
        frame.paste('black', (20+i*15, 75, 83+i*15, 175))
        if i < 3:
            frame.paste('white', (61, 22, 74, 46))
        early.append(frame)
    alpha = caption._stationary_ink(early, Image.new('RGB', frame.size, 'white'), True)
    assert alpha.getpixel((69, 36)) > 245 and alpha.getpixel((141, 58)) > 245
    assert not alpha.crop((0, 80, 200, 180)).getbbox()


def test_keep_older_quoted_direction():
    previous = ordered_direction("하늘을 올려다본다", True,0,1,15,scene_audio=True,
                                 korean_cast=True,audible_reactions=True)
    assert "including any background voices" in previous and "무게중심" not in previous


@pytest.mark.parametrize("paper,ink", [(35,235),(230,25)])
def test_stylized_copy_when_ocr_fails(paper,ink,monkeypatch,tmp_path):
    def sample(dx, lettering=True):
        im=Image.new("L",(360,640),paper)
        draw=ImageDraw.Draw(im)
        if lettering:
            draw.text((80+dx,63),"MOONLIGHT",font=ImageFont.truetype(str(caption.font_path()),30),fill=ink)
        draw.ellipse((120,260,190,355),fill=ink)
        return im.tobytes()
    frames=[sample(i%2) for i in range(8)]
    monkeypatch.setattr(caption,"_read_caption",lambda *a:0)
    assert caption.caption_start(frames,'MOONLIGHT',tmp_path,15) is None
    blank=sample(0,False)
    assert caption.caption_start([blank]*8,'MOONLIGHT',tmp_path,15)==0
    assert not caption.persistent_lettering(frames[:-1]+[blank])
    assert not caption.persistent_lettering(frames[:3]+[blank]+frames[4:])
    assert caption.fallback_start([['새벽,','산책!']]*8,'새벽 산책',15) is None


def envelope(text,stop='end_turn'):
    return dict(stop_reason=stop,content=[dict(type='text',text=text)])


def test_director_only_single_final_fence():
    text='기획 메모\n```json\r\n{"title":"가을"}\r\n```'
    reply=envelope(text)
    assert response_object(director_document(reply),'claude_api')=={'title':'가을'}
    assert reply==envelope(text)
    with pytest.raises(AuthoringResponseError):
        response_object(reply,'claude_api')
    for bad in (text+text,text+' extra','{}\n'+text,text[:-3],text.replace('"title":','"title":1,"title":')):
        with pytest.raises(AuthoringResponseError):
            response_object(director_document(envelope(bad)),'claude_api')
    with pytest.raises(AuthoringResponseError):
        response_object(director_document(envelope(text,'max_tokens')),'claude_api')


def test_director_token_allowance_and_retention():
    brief=dict(performance_version=1,story_direction_version=1,duration_seconds=30)
    model='claude-sonnet-4-6'
    assert director_options(model,brief).max_tokens==32000
    assert director_options(model,dict(brief,duration_seconds=60)).max_tokens==48000
    assert director_options(model,brief,32000).max_tokens==64000
    assert director_options(model,brief,80000).max_tokens==128000
    assert director_options('other',brief).max_tokens<=9000
    system,_=director_request_settings(brief)
    assert "Privately compare two openings" in system and "drop-off point" in system
    assert "Never predict views" in system and "No notes, preamble" in system


def test_proof_requires_actual_positive_action():
    cue='여행자가 멈추는 순간'
    scene=dict(action='여행자가 기차 앞에 멈추고 고개를 든다.',audio_cue=cue+' 음악이 잦아든다')
    assert _sound_action(scene,cue) in scene['action']
    assert not _sound_action(dict(scene,action='여행자가 멈추지 않는다.'),cue)
    assert not _sound_action(dict(scene,action='손님이 멈추고 인사한다.'),cue)
    assert not _excerpt('오른손에 우표를 들고 기다린다',['왼손에 우표를 들고 기다린다'])
    assert not _excerpt('여행자가 열차를 타지 않는다',['여행자가 열차를 탄다'])
