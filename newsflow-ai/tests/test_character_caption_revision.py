import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from newsflow.character.compose import digest
from newsflow.character.studio_film import FilmEngine
from newsflow.character.studio_projects import save


@pytest.mark.parametrize("directory",["edit-1","reviewed-1-0123456789abcdef"])
def test_revise_automatic_and_reviewed_captions_without_replacing_audio(app,client,directory):
    ffmpeg = os.environ.get("NEWSFLOW_FFMPEG") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("NEWSFLOW_FFPROBE") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe: pytest.skip("local FFmpeg required")
    studio = app.state.character_studio
    identifier = studio.create({"synopsis":"고양이가 숲에서 길을 찾는 이야기","duration_seconds":10})["id"]
    folder = studio.folder(identifier)
    project = studio.read(identifier)
    scene = dict(id="kit",seconds=2,transition="cut",audio_mode="native",
                 speech_cues=[dict(start=.2,end=1.5,text="갑시다",speaker="단비")])
    plan = dict(audio_policy_version=2,music_enabled=False,scenes=[scene])
    source = folder/"s1-t1.mp4"
    subprocess.run([ffmpeg,"-v","error","-f","lavfi","-i","color=c=white:s=180x320:r=30","-f","lavfi","-i",
                    "sine=f=220","-t","2","-c:v","libx264","-c:a","aac",str(source)],check=True)
    studio.runtime.film = FilmEngine(None,Path(ffmpeg),Path(ffprobe))
    result = studio.runtime.film.compose(plan,[source],folder/directory)
    shutil.copyfile(folder/directory/"final.mp4",folder/"final-1.mp4")
    project.update(status="complete",stage="complete",plan=plan,scenes=[],generation=1,edit=result,
                   caption_directory=directory,output="final-1.mp4",output_sha256=result["sha256"])
    save(folder,project)
    url = "/api/character-studio/projects/"+identifier
    view = client.get(url).json()
    assert "save-captions" in view["available_actions"]
    headers = {"Origin":"http://127.0.0.1"}
    token = client.get("/api/character-studio").json()["csrfToken"]
    def post(v,changes,**more):
        payload = dict(expected_updated_at=v["updated_at"],expected_sha256=v["caption_version"],changes=changes)
        payload.update(more)
        return client.post(url+"/save-captions",headers=headers,data={"csrf_token":token,"payload":json.dumps(payload)})
    assert post(view,[dict(index=0,text="길을 찾아요",start=0)]).status_code == 409
    assert post(view,[dict(index=0,text="새 글")],expected_sha256="wrong").status_code == 409
    assert client.post(url+"/save-captions",data={"payload":"{}"}).status_code == 403
    changes = [dict(index=0,text="길을 찾아요!")]
    response = post(view,changes)
    assert response.status_code == 200,response.text
    edited = response.json()
    assert post(view,changes).status_code == 409
    assert edited["caption_lines"] == [[.2,1.5,"길을 찾아요!"]]
    assert edited["output_url"].endswith("/final-2.mp4")
    assert len(set(edited["cover_urls"].values())) == 2
    assert edited["cover_version"] == digest(folder/"final-2.mp4")
    cues = client.get(edited["caption_urls"]["json"]).json()["cues"]
    assert cues[0]["recognized_text"] == "갑시다"
    again = post(edited,[dict(index=0,text="길을 찾습니다.")])
    assert again.status_code == 200,again.text
    assert len(set(again.json()["cover_urls"].values())) == 2
    assert again.json()["cover_version"] == digest(folder/"final-3.mp4")
    assert client.get(again.json()["caption_urls"]["json"]).json()["cues"][0]["recognized_text"] == "갑시다"
    def stream(file,track):
        return subprocess.check_output([ffmpeg,"-v","error","-i",str(folder/file),"-map","0:"+track,
                                        "-c","copy","-f","hash","-hash","sha256","pipe:1"])
    assert stream("final-1.mp4","a") == stream("final-2.mp4","a") == stream("final-3.mp4","a")
    assert stream("final-1.mp4","v") != stream("final-2.mp4","v")
    assert digest(folder/"final-1.mp4") == result["sha256"]
    assert studio.read(identifier)["ledger"] == project["ledger"]
