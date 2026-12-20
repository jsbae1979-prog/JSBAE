from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from newsflow.video_models.catalog import CONFIG
from newsflow.character.episode_policy import load_edit_presets
from newsflow.character.studio_caption_layout import BANDS, CANVAS, WIDTH, arrange, ass_text, select_band, wrap_caption
from newsflow.character.studio_film_edit import _caption


FONT = CONFIG.parent/load_edit_presets()['caption']['font']


def test_title_protects_all_edges_at_every_banner_height():
    from newsflow.character.studio_title_layout import protect_title_picture
    for band in (244, 284, 315, 372):
        for width,height in ((720,1280),(1080,1920),(576,1280),(1024,1024),(1920,1080)):
            row = dict(info=dict(width=width,height=height))
            protect_title_picture(row, band)
            assert row["source_crop"] == [0,0,width,height]
            assert row["picture_box"][2] == 1080
            x,y,w,h = row.get("content_box", row["picture_box"])
            assert x >= 0 and y >= band and x+w <= 1080 and y+h <= 1920
            assert abs(w/h - width/height) < .006
            assert all(n%2==0 for n in (x,y,w,h))


def test_box_overlap_outranks_blank_lower_band_and_platform_controls():
    frame = Image.new('RGB',CANVAS)
    y,basis = select_band([(frame,[(170,600,150,160)])],128)
    assert y in BANDS and y+64 < 2*(600-40)
    assert basis == 'detected_face_boxes'


def test_detail_fallback_is_distinguished_from_face_detection():
    frame = Image.new('RGB',CANVAS)
    draw = ImageDraw.Draw(frame)
    for x in range(40,445,2):
        draw.line((x,620,x,725),fill='white')
    assert select_band([(frame,[])],120) == (1170,'frame_detail')
    assert select_band([],120) == (1340,'safe_band')


def test_word_emphasis_never_changes_raw_caption_and_reuses_measured_layout(tmp_path,monkeypatch):
    frame = Image.new('RGB',CANVAS)
    monkeypatch.setattr('newsflow.character.studio_caption_layout._observations',
                        lambda *args:[(frame,[(170,600,150,160)])])
    cue = {'start':0.5,'end':1.9,'text':'드디어 나무다리가 이어졌어!','speaker':'a','scene_id':'s1'}
    scene = {'id':'s1','caption':'오늘은 나무다리가 이어지는 날','dialogue':[
        {'speaker':'a','text':cue['text'],'emotion':'기쁨'}]}
    arrange(tmp_path,None,[Path('sample.mp4')],[{}],[scene],[cue],FONT)
    assert cue['layout']['emphasis'] == '나무다리가'
    assert cue['layout']['planned_emotion'] == '기쁨'
    encoded = ass_text(cue,FONT,_caption)
    assert '나무다리가' in encoded and r'\pos(478,' in encoded and r'\1c&H' in encoded
    cue['text'] = '수정한 말입니다.'
    assert '나무다리' not in ass_text(cue,FONT,_caption)


def test_long_hangul_wraps_at_actual_font_width():
    long_text = '잠깐만요! 나무다리가 정말 이어지는지 확인하고 건너야 하지 않을까요?'
    size, lines = wrap_caption(long_text,FONT)
    assert len(lines) >= 2
    assert all(ImageFont.truetype(str(FONT),size).getlength(line)<=WIDTH for line in lines)


def test_fixed_title_stays_inside_top_band_for_short_and_long_titles():
    from newsflow.character.studio_caption_layout import draw_top_title
    for title in ("사라진 반납 도장", "상단 제목으로 표시할 아주 긴 작품명 " * 20, "가" * 400):
        left, top, right, bottom = draw_top_title(title, FONT).getbbox()
        assert 65 <= left < right <= 1015
        assert 90 <= top < bottom < 315


def test_random_dialogue_design_survives_reopen_and_text_correction(tmp_path, monkeypatch):
    from newsflow.character.studio_caption_layout import caption_fonts
    monkeypatch.setattr("newsflow.character.studio_caption_layout._observations", lambda *args: [])
    def design(seed):
        cues = [dict(scene_id="s1", speaker="루루", text="여기야!", start=n, end=n+.5) for n in range(4)]
        arrange(tmp_path, None, [Path("clip.mp4")], [{}], [{"id":"s1"}], cues, FONT, design_seed=seed)
        return cues
    cues = design("작품 하나")
    layouts = [c["layout"] for c in cues]
    assert cues == design("작품 하나") and cues != design("작품 둘")
    assert len({r["color"] for r in layouts}) == 4
    assert len({r["family"] for r in layouts}) == min(4, len(caption_fonts(FONT)))
    assert len({r["preferred_size"] for r in layouts}) == len({r["x"] for r in layouts}) == 3
    assert all(r["y"] in BANDS[:2] for r in layouts)
    first = cues[0]
    prefix = ass_text(first, FONT, _caption).split("}")[0]
    assert r"\fn"+layouts[0]["family"] in prefix
    first["text"] = "저기야!"
    assert ass_text(first, FONT, _caption).split("}")[0] == prefix


def test_editorial_phrase_and_title_space_apply_to_every_shot():
    from newsflow.character.studio_title_layout import layout_title, picture_box
    title = "사라진 반납 도장"
    shot = {"speech_cues": [{"text": "루루야, 반납도장 어디 있어?"}]}
    image, layout = layout_title(title, "잘못된 문구", [shot], FONT)
    assert layout["emphasis"] == "반납 도장" and layout["display"] == title
    assert layout["lines"] == [title] and layout["font_size"] == 88
    assert layout_title(title, "사라진", [shot], FONT)[1]["emphasis"] == "사라진"
    long = "서랍 속 마지막 열쇠를 찾아 나선 작은 여우의 비밀"
    assert layout_title(long, "마지막 열쇠", [], FONT)[1]["font_size"] < 88
    for w,h in [(720,1280), (1080,1920), (1024,1024), (1920,1080)]:
        x,y,width,height = picture_box(w,h,image.height)
        assert x >= 0 and y >= image.height and y+height <= 1920 and x+width <= 1080
        assert abs(width/height-w/h) < .005
    assert picture_box(1024,1024,image.height) == [0,420,1080,1080]


def test_story_headline_selects_treatment_and_preserves_phrase():
    from newsflow.character.studio_title_layout import layout_hook_title, picture_box
    plan = {"screen_headline": ["사라진 반납 도장", "루루 손에 든 건?!"], "title_emphasis": "반납 도장"}
    tag, meta = layout_hook_title("사라진 반납 도장", plan, [], FONT)
    assert meta["style"] == "paper_tag" and meta["emphasis"] == "반납 도장"
    assert meta["lines"] == plan["screen_headline"] and picture_box(720,1280,tag.height)[1] >= tag.height
    plan["headline_treatment"] = "outlined"
    plain, meta = layout_hook_title("사라진 반납 도장", plan, [], FONT)
    assert meta["style"] == "outlined" and plain.tobytes() != tag.tobytes()
    assert layout_hook_title("소풍", {"screen_headline":["소풍 가는 날","도시락을 열어 봐"]}, [], FONT)[1]["style"] == "outlined"
    assert layout_hook_title("소풍", {"screen_headline":["소풍"]}, [], FONT)[1]["lines"] == ["소풍"]


def test_paper_tag_default_keeps_full_focus_and_a_stable_design_per_project():
    from newsflow.character.studio_title_layout import layout_hook_title, full_width_layout
    plan = dict(screen_title_style="paper_tag_v2",headline_treatment="outlined",
                screen_headline=["바람에 날아간 빨간 연","작은 발이 다리 끝까지 달린다"],title_emphasis="빨간 연",
                caption_design_seed="kite-project")
    image, metrics = layout_hook_title("빨간 연을 잡아라",plan,[],FONT)
    assert metrics["design_version"] == 2 and metrics["emphasis"] == "빨간 연"
    assert metrics["lines"] == plan["screen_headline"] and metrics["band_height"] == image.height
    assert max(image.getpixel((0,0))[:3]) <= 25
    assert image.tobytes() == layout_hook_title("빨간 연을 잡아라",plan,[],FONT)[0].tobytes()
    other, other_metrics = layout_hook_title("빨간 연을 잡아라",{**plan,"caption_design_seed":"other-project"},[],FONT)
    assert other.tobytes() != image.tobytes() and other_metrics["emphasis"] == metrics["emphasis"]
    box, _ = full_width_layout(720,1280,image.height)
    assert box[:3] == [0,image.height,1080]
    single, detail = layout_hook_title("외길",{**plan,"screen_headline":[]},[],FONT)
    assert detail["lines"] == ["외길"] and single.height < image.height


def test_generated_title_face_palette_and_composition_are_independent_and_reproducible(monkeypatch):
    from newsflow.character.studio_title_layout import layout_hook_title
    from newsflow.character.studio_title_styles import assign_title_design,TREATMENTS
    samples = {assign_title_design(str(i))["title_font_family"] for i in range(128)}
    assert "Noto Sans KR" in samples
    common = dict(screen_headline=["같은 노란 우산 아래","그 손은 여전히 따뜻했다"], title_emphasis="노란 우산")
    styles,colors = set(),set()
    for seed in map(str,range(20)):
        plan = dict(**common,**assign_title_design(seed),caption_design_seed=seed)
        image,meta = layout_hook_title("노란 우산",plan,[],FONT)
        assert image.size == (1080,284) and meta["emphasis"] == "노란 우산"
        assert meta["main_family"] == plan["title_font_family"]
        styles.add(meta["style"])
        colors.add(meta["accent"])
        if seed=="0":
            assert layout_hook_title("노란 우산",plan,[],FONT)[0].tobytes() == image.tobytes()
    assert styles == set(TREATMENTS) and len(colors)>=4
    monkeypatch.delenv("SystemRoot",raising=False)
    plan = dict(**common,title_font_family="missing",screen_title_style="editorial_v3",caption_design_seed="fixed")
    assert layout_hook_title("노란 우산",plan,[],FONT)[1]["main_family"] == "Noto Sans KR"


def test_title_inks_contrast_and_variation_for_every_card_surface():
    from newsflow.character.studio_title_styles import PALETTES, title_colors, _contrast
    assert _contrast("#ffffff","#000000") == 21
    for _, accent, bg, paper in PALETTES:
        for first, second in ((paper,accent),(paper,bg),(bg,bg)):
            samples = [title_colors(str(i),first,second) for i in range(72)]
            for key in ("main","focus","outline","secondary","secondary_outline"):
                assert len({c[key] for c in samples}) >= 3
            for c in samples:
                for ink in (c["main"],c["focus"]):
                    assert min(_contrast(ink,b) for b in (first,c["outline"])) >= 4.5
                assert _contrast(c["main"],c["focus"]) >= 1.35
                assert min(_contrast(c["secondary"],b) for b in (second,c["secondary_outline"])) >= 4.5


def test_title_inks_are_painted_preserving_complete_focus_and_old_versions():
    from newsflow.character.studio_title_layout import layout_hook_title,set_project_title_option
    from newsflow.character.studio_title_styles import assign_title_design,TREATMENTS
    from PIL import ImageColor
    from random import Random
    seeds = {Random("title-composition-v3/"+str(i)).choice(TREATMENTS):str(i) for i in range(60)}
    assert set(seeds) == set(TREATMENTS)
    for style,seed in seeds.items():
        plan = dict(screen_headline=["배터리 한 칸 남은 배달 로봇","빗속에서 누구를 만날까?"],
                    title_emphasis="마지막 한 칸",caption_design_seed=seed,**assign_title_design(seed))
        project = dict(plan=plan,config={})
        im,meta = layout_hook_title("마지막 한 칸",plan,[],FONT)
        assert meta["design_version"]==5 and meta["style"]==style and meta["emphasis"]=="한 칸"
        pixels = im.getcolors(maxcolors=im.width*im.height)
        for key in ("main","focus","outline","secondary","secondary_outline"):
            color = ImageColor.getrgb(meta["colors"][key])
            # Rotation and antialiasing blend edge pixels with the card.
            assert any(max(abs(x-y) for x,y in zip(px,color))<9 for count,px in pixels if count>=3)
        set_project_title_option(project,False)
        set_project_title_option(project,True)
        assert im.tobytes()==layout_hook_title("마지막 한 칸",plan,[],FONT)[0].tobytes()
        plan.update(screen_title_style="editorial_v4")
        _,previous = layout_hook_title("마지막 한 칸",plan,[],FONT)
        assert previous["design_version"]==4 and "marker" not in previous
        plan.update(screen_title_style="editorial_v3")
        set_project_title_option(project,True)
        _,old = layout_hook_title("마지막 한 칸",plan,[],FONT)
        assert old["design_version"]==3 and "colors" not in old
    _, wrapped = layout_hook_title("별빛을 찾아서",dict(**assign_title_design("test"),
        screen_headline=["아주 긴 한글 제목 "*10,"다음 줄"],title_emphasis="별빛"),[],FONT)
    assert wrapped["style"]=="wrapped" and wrapped["colors"]["focus"]!=wrapped["colors"]["main"]


def test_marker_paint_protects_glyphs_and_scales_with_type():
    from random import Random
    from newsflow.character.studio_title_styles import MARKERS, draw_marker, title_colors, _contrast
    from PIL import ImageChops
    seeds = {Random("title-marker-v5/"+str(i)).choice(MARKERS):str(i) for i in range(80)}
    assert set(seeds) == set(MARKERS)
    line,focus = "꽃잎 한 장", "한 장"
    for surface in ("#fff9e8","#151610"):
        colors = title_colors("a",surface,surface)
        for style,seed in seeds.items():
            widths = []
            for size in (36,86):
                font = ImageFont.truetype(str(FONT),size)
                origin = (60,120)
                card = Image.new("RGBA",(640,180),surface)
                args = (seed,"#ffd13d",colors,font,line,origin,focus,60+font.getlength("꽃잎 "),3,158)
                info = draw_marker(card,*args)
                assert info["style"]==style
                original = Image.new("RGBA",card.size,surface)
                delta = ImageChops.difference(original,card).convert("L")
                if style=="color_only":
                    assert not delta.getbbox() and not info["opacity"]
                    continue
                assert delta.getbbox() and delta.getbbox()[3]<=160
                glyph = Image.new("L",card.size)
                ImageDraw.Draw(glyph).text(origin,line,font=font,fill=255,stroke_width=3,anchor="ls")
                assert not ImageChops.multiply(delta,glyph).getbbox()
                assert 0 < info["opacity"] < 255
                if style!="wave":
                    pigment=Image.new("RGBA",(1,1),info["color"])
                    pigment.putalpha(info["opacity"])
                    rgb=Image.alpha_composite(Image.new("RGBA",(1,1),surface),pigment).getpixel((0,0))[:3]
                    assert _contrast(colors["focus"],"#%02x%02x%02x"%rgb)>=4.5
                widths.append(info["thickness"])
            if widths:
                assert widths[0]<widths[1]


def test_wrapped_title_keeps_marker_and_splits_without_overpainting():
    from newsflow.character.studio_title_layout import layout_hook_title
    from newsflow.character.studio_title_styles import assign_title_design
    plan = dict(**assign_title_design("1"), caption_design_seed="1",
                screen_headline=["매우 긴 한글 문장 "*10,"다음 줄"],title_emphasis="오래된 시계")
    image,meta = layout_hook_title("그날 밤 오래된 시계 바늘이 다시 움직였다",plan,[],FONT)
    assert meta["style"]=="wrapped" and meta["markers"] and image.height==meta["band_height"]
    assert all(m["style"]=="swipe" and m["thickness"]>0 for m in meta["markers"])


def test_full_width_character_dialogue_and_crop(tmp_path,monkeypatch):
    from newsflow.character.studio_title_layout import full_width_layout
    from newsflow.character.studio_caption_layout import COMPACT_SIZES
    for w,h in [(720,1280),(1080,1920),(1024,1024),(1920,1080)]:
        (x,y,width,height),(cx,cy,cw,ch) = full_width_layout(w,h,314)
        assert x == cx == 0 and width == 1080 and cw == w
        assert 314 <= y <= 1920-height and 0 <= cy <= h-ch
        assert abs(cw/ch - width/height) < .006
    monkeypatch.setattr("newsflow.character.studio_caption_layout._observations", lambda *args: [])
    cues = [dict(scene_id="s1", speaker="루루", text="어디 있어?", start=n,end=n+.5) for n in range(3)]
    arrange(tmp_path,None,[Path("clip.mp4")],[{"source_crop":[0,80,720,1070]}],[{"id":"s1"}],cues,FONT,design_seed="작품")
    assert {c["layout"]["preferred_size"] for c in cues} == set(COMPACT_SIZES)
    for cue in cues:
        assert r"\fs"+str(cue["layout"]["preferred_size"]) in ass_text(cue,FONT,_caption)
