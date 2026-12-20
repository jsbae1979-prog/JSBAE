import json
from array import array
from PIL import Image,ImageDraw
import pytest

from newsflow.character import studio_mark_tracking as tracking
from newsflow.character.studio_marks import KINDS, sprite, arrange, reviewed
from newsflow.character.studio_projects import Brief
from test_character_studio_single_video_qc import film
from test_character_studio_reframe import _plan


def images():
    frames=[]
    for n in range(10):
        pic=Image.new("L",(180,320),31)
        draw=ImageDraw.Draw(pic)
        x=90+(n-3)*2
        draw.ellipse((x-9,145,x+7,167),199)
        draw.rectangle((x-4,158,x+3,162),55)
        frames.append(pic)
    return frames


def test_follow_both_ways_and_stop_on_cut():
    frames=images()
    args=([50,50],3,[1080,1920],[356,523,366,540],[150,230,840,1370])
    path=tracking.follow(frames,*args)
    assert path[0]==[320,523] and path[-1]==[428,523]
    assert tracking.position(path,.5)==[374,523]
    frames[4]=Image.new("L",(180,320),223)
    assert not tracking.follow(frames,*args)
    assert not tracking.follow([frames[4]]*6,*args)
    assert not tracking.follow(images(),*args[:-1],[350,230,900,1300])


def test_review_accepts_tracking_and_legacy():
    from newsflow.character.studio_director import SceneReview
    raw="A1 alert 65 28 65 27 48 45"
    old="A2 impact 20 45 22 43"
    result=SceneReview.model_validate({"pass":True,"issues":[],"correction":"","comic_cues":raw+"\n"+old+"\nA4 unsafe 16 22 14 15 01"})
    result=SceneReview.model_validate(result.model_dump(by_alias=True))
    new,legacy=reviewed(result.comic_cues,[1.,2.])
    assert new["anchor"]==[48,45] and "anchor" not in legacy


def test_style_choice():
    assert Brief(synopsis="출근하는 로봇의 하루").reaction_design=="auto"
    assert tracking.theme({"reaction_art":"2D 애니메이션"})=="ink"
    assert tracking.theme({"reaction_art":"3D 애니메이션"})=="volume"
    assert tracking.theme({"resolved_directing_style":"slapstick"})=="pop"
    assert tracking.theme({"reaction_design":"ink","reaction_style":"bold"})=="ink"
    pcm=array("h",[0]*480+[1600]*160+[0]*800)
    assert tracking._onsets(pcm.tobytes())==[.06]


@pytest.mark.parametrize("kind",KINDS)
def test_designs(kind):
    pictures=[sprite(kind,.45,1.,design,v) for design in ("ink","pop","volume") for v in [0,1]]
    assert len({p.tobytes() for p in pictures})==6
    assert all(p.mode=="RGBA" and p.getbbox() and p.getpixel((0,0))[3]==0 for p in pictures)


def test_audio_tracking_and_limits(monkeypatch):
    plan=dict(genre="comedy",reaction_library_version=2,reaction_seed="abcdef")
    cues=reviewed("A1 alert 33 26 35 28 50 50", [1])
    assert cues[0]["anchor"]==[50,50]
    assert not reviewed("A1 alert 33 26 35 28 50 102",[1])
    scene=dict(reviewed_marks=cues)
    timeline=[dict(info=dict(width=1080,height=1920,duration=45),start=0,seconds=45,trim_start=0,use_native_audio=True)]
    marks=arrange("auto",plan,[scene],timeline)
    monkeypatch.setattr(tracking,"_frames",lambda *a:images()[:9])
    monkeypatch.setattr(tracking,"_read",lambda *a,**k:array("h",[0]*(160*51)+[2000]*160).tobytes())
    def run(seed,tracks=(),captions=()):
        return tracking.refine("binary",["film"],timeline,marks,dict(plan,reaction_seed=seed),[],tracks,captions)[0]
    got=run("1")
    assert got["sync"]=="onset" and got["accent_at"]==1.02 and got["track"]
    assert got==run("1")
    assert {run(str(i))["variant"] for i in range(10)}=={0,1}
    assert run("1",[(None,1.08,.27,"effect")])["sync"]=="effect"
    assert run("1",captions=[(.91,2,"예")])["sync"]=="picture"
    many=dict(reviewed_marks=[dict(kind=KINDS[i],at=.4+3*i,xy=[40,40,40,40]) for i in range(13)])
    events=arrange("comic",plan,[many],timeline)
    assert 4<=len(events)<=6 and all(b["start"]-a["start"]>=5 for a,b in zip(events,events[1:]))


@pytest.mark.parametrize("version",[2,3,4])
def test_tracking_and_motion_graphics_real_encode(film,tmp_path,version):
    import subprocess
    movie=tmp_path/"clip.mp4"
    subprocess.run([film.ffmpeg,"-v","error","-nostdin","-f","lavfi","-i",
        "color=black:s=180x320:r=30:d=4[bg];color=white:s=24x20:r=30:d=4[dot];[bg][dot]overlay=x=30+30*t:y=150",
        "-f","lavfi","-i","sine=440:d=4","-c:v","libx264","-c:a","aac",movie],check=True)
    plan=_plan()
    plan.update(reaction_library_version=version,reaction_seed="1234",reaction_style="comic",reaction_design="pop")
    plan["scenes"][0].update(seconds=4,reviewed_marks=reviewed("A1 alert 33 30 33 30 50 50",[2]))
    result=film.compose(plan,[movie],tmp_path/"edit")
    mark,=result["reaction_marks"]
    assert mark["track"][0][0]<mark["track"][-1][0] and mark["design"]=="pop"
    assert result["sha256"]==film.compose(plan,[movie],tmp_path/"edit")["sha256"]
    assert not result["effects_added"] and result["media"]["has_audio"]
    if version==4:
        assert result["reaction_check"]["verified"]==1
        assert mark["motion_version"]==4 and mark["intensity"]==2
    if version>=3:
        # Check the actual visible interval in decoded pixels, separate from the moving dot.
        pixels=subprocess.check_output([film.ffmpeg,"-v","error","-i",tmp_path/"edit"/"final.mp4",
            "-vf","crop=650:430:30:342,format=gray","-f","rawvideo","-"])
        from PIL import Image
        size=650*430
        frames=[i for i in range(len(pixels)//size) if sum(
            Image.frombytes("L",(650,430),pixels[i*size:(i+1)*size]).histogram()[28:])>150]
        assert 23<=len(frames)<=28 and frames==list(range(min(frames),max(frames)+1))
        assert mark["timing"]=="adaptive" and mark["duration"]==.90

def test_header_and_partial_reframe_do_not_hide_the_whole_clip():
    plan=dict(reaction_library_version=2)
    row=dict(info=dict(width=1080,height=1920,duration=45),start=0,seconds=45,trim_start=0,
             source_crop=[0,0,1080,1920],content_box=[90,320,900,1600])
    scene=dict(reviewed_marks=reviewed("A1 alert 32 35 32 36 50 50",[12]))
    event,=arrange("comic",plan,[scene],[row],title_height=320)
    assert event["points"]==[378,880,378,896]
    row.pop("content_box")
    row.pop("source_crop")
    row["picture_reframe"]=dict(start=32,end=43)
    assert arrange("bold",plan,[scene],[row])
    row["picture_reframe"]["start"]=11
    assert not arrange("bold",plan,[scene],[row])

def test_expression_end_tile_limits_the_effect():
    from newsflow.character.studio_director import SceneReview
    outcome=SceneReview.model_validate({"pass":True,"issues":[],"correction":"",
        "comic_cues":"A1 sleep 32 36 32 36 50 50 A2"})
    cues=reviewed(outcome.comic_cues,[2,2.47])
    assert cues[0]["until"]==2.47
    row=dict(info=dict(width=1080,height=1920,duration=5),start=0,seconds=5,trim_start=0)
    event,=arrange("comic",{"reaction_library_version":3},[dict(reviewed_marks=cues)],[row])
    assert event["start"]+event["duration"]==pytest.approx(2.47)
    assert reviewed("A1 alert 30 34 30 34 55 55 A9",[2])[0].get("until") is None


def test_release_on_cut_or_end_of_motion():
    def trace(frames):
        event=dict(kind="speed",start=1,duration=.78,window_end=1.78,points=[340,535,360,535])
        path=tracking._visible_path(frames,2,event,[50,50],[1080,1920],[140,230,820,1350],[0,0],1.)
        return path,event
    seq=images()
    path,e=trace(seq[:7]+[Image.new("L",(180,320),235)]*5)
    assert len(path)==7 and .45<e["duration"]<.5
    path,e=trace(seq[:6]+[seq[5]]*6)
    assert .4<e["duration"]<.55 and len(path)==7
    assert not trace([seq[0]]*11)[0]


def test_attack_and_fade():
    def opacity(t):
        return sprite("alert",t,1.,"volume",0,.90).getchannel("A").getextrema()[1]
    assert opacity(.01)<opacity(.06)<opacity(.16)==opacity(.72)
    assert opacity(.72)>opacity(.88)>opacity(.95)>opacity(.99)

def test_v4_cue_roundtrip_and_protected_region():
    from newsflow.character.studio_director import SceneReview
    from newsflow.character.studio_mark_finish import place
    raw="A1 spirit 40 35 40 35 50 50 A2 I3 W42 B35,31,56,51 B50,60,71,74"
    result=SceneReview.model_validate({"pass":True,"issues":[],"correction":"","comic_cues":raw})
    cue,=reviewed(result.comic_cues,[.7,1.6])
    assert reviewed("A1 alert 32 36 32 36 50 50 I1",[1.])[0]["intensity"]==1
    assert cue["subject_width"]==42 and cue["intensity"]==3 and len(cue["protect"])==2
    event=dict(kind="cloud",safe=[20,320,970,1440],guards=[[348,460,600,600]],origin=[400,500],
               scale=.94,track=[[400,500],[404,512]])
    assert place(event) and event["adjusted"]
    event["guards"]=[[0,0,1080,1920]]
    assert not place(event)


def test_pan_is_not_character_acceleration(monkeypatch):
    monkeypatch.setattr(tracking,"_camera",lambda a,b,c:(2,0))
    path=[[300+i*12,520] for i in range(5)]
    event=dict(kind="speed")
    assert not tracking._character_motion(images(),0,5,path,[50,50],[1080,1920],event,2)
    path[-1][0]+=35
    assert tracking._character_motion(images(),0,5,path,[50,50],[1080,1920],event,2)
    assert event["camera_estimated"] and event["flow"][-1]>event["flow"][0]


def test_audit_retry_only_adjusts_defect(monkeypatch):
    from newsflow.character import studio_mark_finish as audit
    marks=[dict(kind="cloud",safe=[20,320,970,1440],guards=[],origin=[400,500],
                scale=.94,track=[[400,500],[404,512]]) for _ in range(2)]
    monkeypatch.setattr(audit,"inspect",lambda b,p,e,fps:[0] if p<2 else [])
    calls=[]
    def render(items,n):
        calls.append(len(items))
        return n
    final,report=audit.checked_render(None,marks,render)
    assert calls==[2,2,1] and report["omitted"]==1
    assert final[0]["scale"]==.94 and report["verified"]==1
