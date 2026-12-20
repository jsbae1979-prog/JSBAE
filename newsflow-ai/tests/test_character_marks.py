"""Fake Claude, real local motion graphics and H.264. No new request is used for the accents."""
import json
import subprocess
import pytest
from PIL import Image
from newsflow.character.studio_marks import KINDS, arrange, reviewed, sprite, profile
from newsflow.character.studio_projects import Brief
from newsflow.character.studio_director import review_scene
from test_character_studio_reframe import _plan, film
from test_character_authoring_v3 import build


@pytest.mark.parametrize("kind",KINDS)
def test_sprite(kind):
    a=sprite(kind,.35)
    assert a.mode=="RGBA" and a.getbbox()
    assert a.tobytes()!=sprite(kind,.95).tobytes()


def test_placement():
    assert Brief(synopsis="두 사람이 반갑게 만나 인사한다.").reaction_style=="auto"
    assert profile("auto","comedy","dynamic")=="comic"
    assert profile("auto","healing","gentle")=="soft"
    assert profile("bold","horror","gentle")=="bold"
    bad="A0 wind 30 29 30 27\nA2 wind 30 29 30 27\nA1 wind 30 29 70 10\nA1 ;unsafe 30 29 30 27"
    assert not reviewed(bad,[1])
    choices=reviewed("A1 alert 28 23 30 22\nA2 wind 45 25 46 25",[1,2])
    row=dict(start=0,seconds=15,info=dict(width=1080,height=1920,duration=15))
    scene=dict(reviewed_marks=choices)
    assert not arrange("off",{},[scene],[row])
    assert len(arrange("comic",{},[scene],[row]))==1
    assert not arrange("comic",{},[scene],[row],title_height=500)
    assert not arrange("comic",{},[scene],[dict(row,picture_reframe={"start":0})])
    low=dict(reviewed_marks=reviewed("A1 sweat 40 69 41 70",[1]))
    assert not arrange("comic",{},[low],[row],[(.1,2,"자막")])
    assert arrange("comic",{},[low],[row])[0]["kind"]=="sweat"


def test_one_analysis_and_overlay(tmp_path,film):
    frame=tmp_path/"frame.png"
    Image.new("RGB",(180,320),"black").save(frame)
    plan=_plan()
    plan.update(reaction_style="auto",genre="comedy")
    scene=plan["scenes"][0]
    scene["seconds"]=4
    author, adapter, _=build("claude_api",{"pass":True,"issues":[],"correction":"",
        "comic_cues":"A2 alert 30 30 32 29","story_beat_observation":{"status":"confirmed","observation":"행동 확인"}})
    response=review_scene(author,plan,scene,[frame]*7,model="claude-sonnet-4-6",consent=True,request_id="qc:shape")
    assert len(adapter.bodies)==1 and "optional_comic_direction" in json.loads(adapter.bodies[0]["messages"][0]["content"][0]["text"])
    scene["reviewed_marks"]=response["reviewed_marks"]
    path=tmp_path/"v.mp4"
    subprocess.run([film.ffmpeg,"-nostdin","-v","error","-f","lavfi","-i","color=black:s=144x256:r=12:d=4",
                    "-f","lavfi","-i","sine=f=440:d=4","-c:v","libx264","-c:a","aac",path],check=True)
    out=tmp_path/"edit"
    result=film.compose(plan,[path],out)
    assert len(result["reaction_marks"])==1 and result["media"]["has_audio"]
    assert film.compose(plan,[path],out)["sha256"]==result["sha256"]
    sample=subprocess.check_output([film.ffmpeg,"-v","error","-i",out/"final.mp4","-vf",
                                "fps=4,crop=320:320:160:400,scale=1:1,format=gray","-f","rawvideo","-"])
    assert len(sample)==16 and max(sample[:3])<3 and max(sample[4:6])>6 and max(sample[8:])<3
