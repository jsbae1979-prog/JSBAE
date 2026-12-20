"""Offline office farce. Run as a script with a destination to export the example."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from test_character_studio_film import Recorder, image

from newsflow.character.studio_audio_policy import scene_audio
from newsflow.character.studio_direction_style import resolve
from newsflow.character.studio_director import Scene, StudioPlan
from newsflow.character.studio_film import FilmEngine, capabilities
from newsflow.character.studio_kling45 import K45
from newsflow.character.studio_single_video import (
    compile_prompt,
    pack,
    public_timeline,
    timed_scene,
    valid_take,
)

TITLE = "퇴근은 한 명만"
PREMISE = "밀린 결재를 종이 분신에게 맡기고 퇴근하려는 사원. 그런데 분신도 퇴근이 더 급하다."
ACCENTS = [
    ("타격 순간 피치카토를 끊는다.", "두 음을 조심스레 되풀이한다.", "종이 펼칠 때 높은 옥타브로 뛴다."),
    ("손잡이에 맞춰 한 음.", "우드블록 한 번.", "추격 직전 한 박자 비우기."),
    ("두 음을 잘게 쪼갠다.", "추월에 맞춰 상승.", "벨을 가리지 않게 줄인다."),
    ("낮은 현에서 상승.", "고음을 유지한다.", "이마에 닿기 직전 음악만 멈춘다."),
    ("손잡이 주고받는 동안 쉰다.", "두 음으로 복귀.", "저음 한 번으로 끝낸다."),
]


def section(index, place, start, action, end, score, beats):
    shots = [
        {"id": f"S{index}_{n}", "seconds": duration, "action": move, "camera": camera, "direction": cue,
         "music": ACCENTS[index-1][n-1]}
        for n, (duration, move, camera, cue) in enumerate(beats, 1)
    ]
    return Scene.model_validate({
        "id": f"S{index}", "seconds": sum(row["seconds"] for row in shots),
        "place": place, "characters": ["min", "paper"], "transition": "cut", "cut_type": "multi_shot",
        "start": start, "action": action, "end": end, "camera": "화면 오른쪽이 퇴근 방향. 시선과 속도를 이어 컷.",
        "positions": start, "shots": shots, "music": score,
        "sound": "복합기 모터와 환풍기 소리. 복도를 달릴 때 구두와 종이 발의 서로 다른 소리를 구분한다.",
    }).model_dump(exclude_none=True)


def example():
    parts = [
        section(1, "복사실", "민이 왼쪽 복합기 유리에 뺨을 대고 졸고 있다. 배출구에 종이 손끝이 보인다.",
                "실수로 복사된 종이 분신이 민을 깨운다.", "민과 분신이 서류 더미 옆에 마주 선다.",
                "졸린 피치카토 두 음을 첫 타격에 끊고 분신이 펼쳐질 때 같은 음형을 높여 반복한다.", [
                    (2, "배출구에서 튀어나온 종이 손이 민의 볼을 찰싹 친다.", "볼과 종이 손 극근접",
                     "왼쪽에서 오른쪽으로 손이 휘고 민의 눈이 번쩍 뜨인다. 찰싹 소리에 맞춰 컷."),
                    (3, "민이 벌떡 일어나자 자기 얼굴이 인쇄된 종이가 길게 뽑힌다.", "중경에서 빠르게 뒤로 이동",
                     "민이 왼쪽 배출구를 내려다보며 숨을 들이켠다. 롤러 소리를 다음 숏까지 잇는다."),
                    (4, "접힌 종이가 바닥까지 내려와 민과 같은 키의 납작한 분신으로 펼쳐진다.", "낮은 전신 구도에서 위로 틸트",
                     "분신이 왼쪽에서 기지개를 켠다. 바스락 소리에 민이 눈을 비비고 오른쪽 서류 더미를 본다."),
                ]),
        section(2, "복사실", "민의 오른쪽 책상에 서류와 빨간 도장 한 개가 있다. 분신은 왼쪽에 서 있다.",
                "민은 일을 넘기고 먼저 퇴근하려 한다.", "분신이 도장을 든 채 복도로 민을 따라간다.",
                "도장 찍는 박자에 우드블록 한 번. 달리기 직전에 한 박자를 비운다.", [
                    (3, "민이 서류 더미를 가리키고 도장을 분신의 오른손에 쥐여 준다.", "민의 어깨 너머 손으로 줌인",
                     "민이 씩 웃는다. 손잡이가 종이에 닿는 톡 소리에 도장 쪽으로 매치 컷."),
                    (3, "분신이 맨 위 서류에 빨간 원 하나를 찍는다. 민이 오른쪽 문으로 발끝을 든다.", "서류 위에서 두 인물까지 초점 이동",
                     "쿵 소리 뒤 민이 안도하고 분신은 민의 구두 쪽으로 눈동자만 굴린다. 시선 컷."),
                    (3, "민이 살금살금 문을 빠져나가자 분신도 도장을 들고 튀어나간다.", "옆모습 전신 추적",
                     "두 사람 모두 오른쪽으로 출발한다. 종이 펴지는 소리에 민의 웃음이 얼어붙는다. 발동작을 이어 컷."),
                ]),
        section(3, "사무실 복도", "민이 앞서고 도장을 쥔 분신이 두 걸음 뒤에서 따라붙는다.",
                "분신이 좁은 틈을 이용해 민을 추월한다.", "분신이 오른쪽 엘리베이터 앞에 먼저 도착한다.",
                "같은 모티프를 짧게 나눠 구두와 종이 발소리에 번갈아 답한다.", [
                    (3, "민이 팔을 크게 흔들며 달리고 분신이 바람에 펄럭이며 따라붙는다.", "벽면 사물함을 스치는 측면 트래킹",
                     "오른쪽으로 이동하며 사물함 세 칸을 지난다. 민의 헐떡임 위로 종이 발소리가 커진다. 전방 컷."),
                    (4, "청소 카트를 피해 민이 크게 돌아갈 때 분신은 몸을 옆으로 세워 카트와 벽 사이를 쏙 통과한다.", "높은 사선 와이드",
                     "도장은 틈 위로 높이 들고 통과한다. 휙 소리에 민이 입을 벌린다. 같은 방향으로 액션 컷."),
                    (2, "앞선 분신이 왼손으로 엘리베이터 버튼을 누른다.", "손끝 클로즈업 후 문으로 짧게 팬",
                     "오른손 도장은 그대로다. 딩 소리와 함께 문이 양옆으로 열리고 분신이 미소 짓는다."),
                ]),
        section(4, "엘리베이터 앞", "분신은 열린 문 안쪽에 서고 뒤따라온 민은 바깥에 선다.",
                "민이 분신을 붙잡으려다 오히려 결재를 당한다.", "민의 이마에 빨간 동그라미가 찍힌다.",
                "현악 상승음을 늘이다가 도장이 닿기 직전 음악만 멈춘다.", [
                    (3, "민이 문 쪽으로 미끄러져 오며 분신의 넥타이를 잡으려 한다.", "바닥에서 구두와 뻗는 손을 따라 전진",
                     "민의 눈썹이 치켜올라간다. 끼익 소리 끝에 구두는 문턱 바로 앞에서 멎는다. 손으로 컷."),
                    (3, "분신이 허리를 납작하게 접어 손을 피하자 민의 얼굴만 앞으로 쑥 나온다.", "문 옆 고정 중경",
                     "오른손 도장은 분신의 등 뒤에 숨는다. 민이 헛손질하며 코로 짧게 숨을 뱉는다. 반응 컷."),
                    (4, "분신이 펴지며 빨간 도장을 민의 이마 한가운데 찍고 뗀다.", "두 얼굴 근접 후 이마에 초점 고정",
                     "민의 두 눈이 도장으로 몰린다. 정적 뒤 뽁 소리와 함께 빨간 원 하나가 남는다. 표정을 잠깐 유지한다."),
                ]),
        section(5, "엘리베이터 앞과 복사실", "민은 문 밖에서 얼어 있고 분신은 문 안에서 오른손에 도장을 들고 있다.",
                "분신만 퇴근하고 민이 결재 도장을 되돌려 받는다.", "서류에 찍힌 원과 민의 이마에 찍힌 원이 나란히 보인다.",
                "문이 닫힐 때 첫 두 음을 복귀시키고 마지막 도장 소리에 짧은 저음 한 번으로 끝낸다.", [
                    (3, "분신이 민의 빈 손바닥에 도장을 쥐여 주고 손을 흔든다.", "열린 문을 정면으로 보는 중경",
                     "민의 손이 도장을 감싼 다음 분신이 손을 놓는다. 분신이 킥 웃자 문이 닫히기 시작한다."),
                    (2, "닫힌 금속 문에 비친 자기 이마를 본 민이 어깨를 툭 떨어뜨린다.", "민의 어깨 너머 반사된 얼굴 클로즈업",
                     "문이 닫히는 소리 뒤 긴 한숨. 이마의 빨간 원을 같은 크기의 서류 도장 자국으로 매치 컷."),
                    (3, "복사실에서 민이 혼자 다음 서류에 도장을 찍고 그 옆에 힘없이 턱을 괸다.", "서류에서 천천히 빠져나와 얼굴과 종이를 한 프레임에 고정",
                     "이마와 서류의 빨간 원 두 개를 함께 보여 준다. 쿵 소리 뒤 눈꺼풀이 처지는 한 박자를 남긴다."),
                ]),
    ]
    plan = StudioPlan.model_validate({
        "title": TITLE, "genre": "comedy", "secondary_genre": "fantasy", "scenes": parts,
        "world": {"setting": "복사실에서 오른쪽 복도를 지나 엘리베이터까지", "time": "저녁",
                  "lighting": "따뜻한 형광등", "visual_style": "Stylized 3D animation with tactile paper textures",
                  "props": ["복합기", "원형 빨간 도장 한 개", "무늬 없는 서류", "청소 카트"]},
        "cast": [
            {"id": "min", "name": "민", "role": "야근 중인 회사원", "character_kind": "human",
             "appearance": "Adult clerk with round cheeks and a short black fringe", "wardrobe": "White shirt, teal tie, black shoes"},
            {"id": "paper", "name": "분신", "role": "민의 납작한 종이 복사본",
             "appearance": "Life-size flat monochrome paper copy of Min with a white cut edge",
             "wardrobe": "Printed grey tie, shirt and shoes, no color"},
        ],
    }).model_dump(exclude_none=True)
    plan.update(directing_style="slapstick", dialogue_enabled=False,
                top_title_enabled=False, subtitles_enabled=False, music_enabled=True, music_source="native",
                audible_reactions=True, audio_policy_version=2)
    brief = {"model": K45, "duration_seconds": 45, "kling_timeline_version": 1, "directing_style": "slapstick",
             "synopsis": PREMISE, "dialogue_enabled": False, "top_title_enabled": False}
    plan["story"] = {"summary": PREMISE, "hook": parts[0]["shots"][0]["action"],
                     "climax": parts[3]["action"], "ending": parts[4]["action"]}
    for part in plan["scenes"]:
        part.update(genre=plan["genre"], secondary_genre=plan["secondary_genre"])
    resolve(plan, brief)
    project = {"brief": brief, "config": {"model": K45, "kling_mode": "direct"}, "ledger": {}, "scenes": [], "plan": plan}
    pack(project)
    scene = timed_scene(plan, plan["scenes"][0])
    scene.update(scene_audio(plan, scene, brief, capabilities(K45)), kling_mode="direct")
    return project, scene


def test_office_rhythm(tmp_path):
    project, scene = example()
    assert valid_take(project, 0, 45) and len(project["scenes"]) == 1
    data = public_timeline(project, True)
    assert data["video_generations"] == data["video_finalizations"] == 0
    shots = data["shot_timeline"]
    assert len(shots) == 15 and [shot["end"] for shot in shots] == [2,5,9,12,15,18,21,25,27,30,33,37,40,42,45]
    start = image(tmp_path, "start.png", "blue")
    client = Recorder()
    body, evidence = FilmEngine(lambda _: client).prepare(K45, scene, start)
    assert len(client.uploads) == 1 and not client.submissions and not project["ledger"]
    assert set(body) == {"prompt","image_url","duration","resolution","draft"}
    assert body["duration"] == 45 and body["resolution"] == "1080p" and not body["draft"]
    text = body["prompt"]
    assert text == evidence["prompt"] == compile_prompt(scene, True)
    assert "No intelligible words" in text and "Original instrumental" in text
    assert PREMISE in text and "slapstick" in text and "fantasy" in text
    no_score = compile_prompt({**scene, "music_source":"post"}, True)
    assert "Original instrumental" not in no_score
    for part in project["plan"]["source_scenes"]:
        for shot in part["shots"]:
            assert all(shot[key] in text for key in ("action","camera","direction","music"))
            assert shot["music"] not in no_score and shot["direction"] in no_score


def export(destination):
    project, scene = example()
    plan = project["plan"]
    shots = iter(scene["shot_timeline"])
    lines = [
        f"# 기상천외한 직장생활 〈{TITLE}〉", "", PREMISE, "",
        "NewsFlow의 단일 촬영 경로를 검증하기 위한 오프라인 예시입니다. Claude가 작성하거나 Higgsfield에 보낸 기록은 없습니다.",
        "", "45초 · 코미디와 판타지 · 슬랩스틱 · 대사와 제목 및 자막 OFF · 원본 음악과 효과음 ON",
        "", "목표는 이야기 5개 구간과 촬영 숏 15개를 영상 생성 1회로 구성하는 것입니다. 아래 시각과 동작은 계획값입니다.",
    ]
    for i, part in enumerate(plan["source_scenes"], 1):
        lines.extend(["", f"## {i}. {part['action']}", "", f"**음악**　{part['music']}", "",
                      "| 초 | 행동 | 카메라 | 연기·음향·연결 |", "|---|---|---|---|"])
        for item in part["shots"]:
            shot = next(shots)
            lines.append(f"| {shot['start']:02}–{shot['end']:02} | {item['action']} | {item['camera']} | {item['direction']} |")
    destination.mkdir(exist_ok=True, parents=True)
    (destination/"office-45s.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    (destination/"office-45s-offline-prompt.txt").write_text(compile_prompt(scene, True),encoding="utf-8")


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        test_office_rhythm(Path(temp))
    export(Path(sys.argv[1]))
