"""Local-only movie completion, choice, export and cross-studio checks."""

import io
import json
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from bat_distribution.character_studio_access import local_only
from filelock import FileLock
from PIL import Image
from playwright.sync_api import expect
from test_cloud_workspace_flow import local_server
from test_model_picker_browser import browser as studio_browser  # noqa: F401

from newsflow.character import studio_covers as covers
from newsflow.character.studio_projects import StudioError, save


@pytest.fixture
def movie(app, monkeypatch):
    store = app.state.character_studio
    monkeypatch.setattr(store.runtime, "settings", lambda _: {})
    key = store.create({"synopsis": "친구가 가져온 상자 안에 무엇이 들어 있을까?", "topic": "과자의 비밀"})[
        "id"
    ]
    folder = store.folder(key)
    p = store.read(key)
    video = folder / "final-1.mp4"
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("ffprobe"):
        pytest.skip("Local FFmpeg and FFprobe required")
    subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=360x640:rate=24:duration=2",
            "-c:v",
            "libx264",
            str(video),
        ],
        check=True,
    )
    monkeypatch.setattr(
        store.runtime, "film", SimpleNamespace(ffmpeg=Path(ffmpeg), ffprobe=Path(shutil.which("ffprobe")))
    )
    p.update(
        status="complete",
        stage="complete",
        output=video.name,
        output_sha256=sha256(video.read_bytes()).hexdigest(),
    )
    save(folder, p)
    return store, p, folder


def test_replace_face_and_prop_separately():
    groups = ([(1, "one"), (3, "two")], [(7, "three"), (9, "four")])
    frames = {t: Image.new("RGB", (360, 640), (25 * t, 120, 135)) for t in (1, 3, 7, 9)}
    frames[7].paste("red", (135, 22, 194, 86))
    art = [Image.new("RGBA", (1080, 490), "white")] * 2
    faces = {1: [[120, 38, 60, 54]], 3: [[120, 320, 60, 54]]}
    chosen, check = covers._select_pair(groups, frames, faces, art, 10)
    assert chosen == ((3, "two"), (9, "four"))
    assert "face" in check["a"]["initial_risks"]
    assert "detail" in check["b"]["initial_risks"]
    assert all(not review["selected_overlay_risks"] for review in check.values())


def test_title_separation_keeps_top_and_bottom_even_without_detection(monkeypatch):
    from newsflow.character import studio_caption_layout

    def unavailable(*_):
        raise OSError

    monkeypatch.setattr(studio_caption_layout, "_boxes", unavailable)
    frame = Image.new("RGB", covers.SIZE, "black")
    frame.paste("red", (0, 0, 1080, 90))
    frame.paste("lime", (0, 1850, 1080, 1920))
    assert covers._faces({0: frame.resize((360, 640))}) == {}
    art = Image.new("RGBA", (1080, 490), "white")
    with Image.open(io.BytesIO(covers._poster(frame, art, False))) as image:
        assert min(image.getpixel((540, 380))) > 240
        assert max(image.getpixel((540, 400))) < 230
        assert image.getpixel((540, 424))[0] > 230
        assert image.getpixel((540, 1912))[1] > 230


def test_crops_only_recorded_title_space_for_selected_scene():
    frame = Image.new("RGB", covers.SIZE)
    row = {"start": 5, "seconds": 4, "picture_box": [0, 240, 1080, 1680]}
    p = {"edit": {"top_title": True, "timeline": [row]}}
    assert covers._picture(frame, p, 3) is frame
    assert covers._picture(frame, p, 6).size == (1080, 1680)
    p["edit"]["top_title"] = False
    assert covers._picture(frame, p, 6) is frame


def test_auto_finish_preserves_original_and_old_choices(movie, monkeypatch):
    store, p, folder = movie
    p.update(status="running")

    def finish(folder, project, journal):
        project.update(status="complete")
        return False

    monkeypatch.setattr(store.runtime, "advance", finish)
    lock = FileLock(folder / "worker.lock")
    lock.acquire()
    store._run(folder, p, lock)
    info = store.view(p["id"])
    assert info["cover_selected"] == "a"
    review = covers.read(folder, p)["review"]
    assert review["a"]["seconds"] != review["b"]["seconds"]
    assert all(review[key]["separate_title"] for key in covers.SLOTS)
    assert len(set(info["cover_urls"].values())) == 2
    assert info["status"] == "complete"
    for url in info["cover_urls"].values():
        image = Image.open(store.media(p["id"], url.split("/")[-1]))
        assert image.size == (1080, 1920)
    old = (folder / "project.json").read_bytes()
    choose = {"choice": "b", "version": p["output_sha256"]}
    store.command(p["id"], "set-cover", choose)
    monkeypatch.setattr(covers, "_decode", lambda *_: pytest.fail("unexpected new render"))
    covers.on_finish(store, folder, p)
    assert store.view(p["id"])["cover_selected"] == "b"
    assert old == (folder / "project.json").read_bytes()
    assert p["output_sha256"] == sha256((folder / p["output"]).read_bytes()).hexdigest()
    p["output_sha256"] = "0" * 64
    save(folder, p)
    assert "cover_urls" not in store.view(p["id"])
    with pytest.raises(StudioError):
        store.command(p["id"], "set-cover", choose)
    with pytest.raises(StudioError):
        store.media(p["id"], info["cover_urls"]["a"].split("/")[-1])


def test_api_and_selected_cover_in_library_and_publishing(client, movie):
    _store, p, folder = movie
    home = client.get("/api/character-studio").json()
    root = "/api/character-studio/projects/" + p["id"]
    url = root + "/set-cover"
    assert local_only("POST", url)
    assert not local_only("POST", root + "/make-paid-cover")
    assert not covers.record(folder, p).exists()

    def post(choice, token=home["csrfToken"]):
        return client.post(
            url,
            data={
                "csrf_token": token,
                "payload": json.dumps({"version": p["output_sha256"], "choice": choice}),
            },
            headers={"Origin": "http://127.0.0.1"},
        )

    assert post("prepare", "bad").status_code == 403
    assert post("b").status_code == 409
    response = post("prepare")
    assert response.status_code == 200, response.text
    pair = response.json()["cover_urls"]
    assert local_only("GET", pair["a"])
    assert not local_only("GET", pair["a"] + ".exe")
    assert post("../other").status_code == 409
    assert post("b").json()["cover_selected"] == "b"
    assert client.get(root).json()["cover_selected"] == "b"
    assert client.get("/api/character-studio").json()["projects"][0]["cover_selected"] == "b"
    for module in ("publishing", "library"):
        projects = client.get("/api/studio/modules/" + module).json()["projects"]
        row = next(r for r in projects if r["id"] == "character-studio:" + p["id"])
        assert row["thumbnailUrl"] == pair["b"]
    jpg = client.get(pair["b"])
    assert (
        jpg.headers["content-type"] == "image/jpeg"
        and Image.open(io.BytesIO(jpg.content)).size == covers.SIZE
    )
    (folder / pair["b"].split("/")[-1]).write_bytes(b"untrusted")
    assert client.get(pair["b"]).status_code == 404


def test_local_failure_does_not_reopen_video(movie, monkeypatch):
    store, p, folder = movie

    def fail(*args):
        raise OSError("offline")

    monkeypatch.setattr(covers, "_decode", fail)
    covers.on_finish(store, folder, p)
    assert p["status"] == "complete" and not covers.record(folder, p).exists()
    assert not p["ledger"]


def test_choose_and_reload_in_right_panel(app, studio_browser, movie):  # noqa: F811
    store, p, _folder = movie
    with (
        local_server(app) as origin,
        studio_browser.new_context(viewport={"width": 1320, "height": 840}) as ctx,
    ):
        ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
        page = ctx.new_page()
        posts = []
        page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
        page.goto(origin + "/studio/create/character?project=" + p["id"])
        page.get_by_role("button", name="썸네일 2개 만들기").click(timeout=8000)
        panel = page.locator("#character-preview .cw-covers")
        first = panel.get_by_role("button", name="썸네일 A 선택")
        second = panel.get_by_role("button", name="썸네일 B 선택")
        expect(first).to_have_attribute("aria-pressed", "true", timeout=20000)
        second.click()
        expect(second).to_have_attribute("aria-pressed", "true")
        page.reload()
        expect(second).to_have_attribute("aria-pressed", "true")
        src = store.view(p["id"])["cover_urls"]["b"]
        expect(page.locator("#character-preview video")).to_have_attribute("poster", src)
        expect(panel.locator("a[download]")).to_have_count(2)
        assert len(posts) == 2 and all(url.endswith("/set-cover") for url in posts)
        page.set_viewport_size({"width": 390, "height": 844})
        expect(second).to_be_visible()
        pos = second.bounding_box()
        assert pos["x"] + pos["width"] <= 390


def test_scan_failure_falls_back_after_saving_the_movie(movie, monkeypatch):
    store, p, folder = movie
    stages = []

    def failed_scan(*args):
        stages.append(store.view(p["id"]))
        assert store.read(p["id"])["auto_cover_version"] == p["output_sha256"]
        raise ValueError("bad shot metadata")

    monkeypatch.setattr(covers, "_candidates", failed_scan)
    store._save_movie(folder, p)
    assert len(stages) == 1 and stages[0]["cover_pending"]
    current = store.view(p["id"])
    assert len(set(current["cover_urls"].values())) == 2 and "cover_pending" not in current
    assert not store.has_active_work()


def test_failed_pair_recovered_without_new_render_or_changed_journal(movie, monkeypatch):
    store, p, folder = movie
    with monkeypatch.context() as interrupted:
        attempts = []

        def failed(*args):
            attempts.append(1)
            raise OSError("temporary failure")

        interrupted.setattr(covers, "_decode", failed)
        store._save_movie(folder, p)
        assert len(attempts) == 2
    assert store.listing()[0]["cover_failed"]
    original = (folder / "project.json").read_bytes()
    store.recover_covers().result(timeout=20)
    assert len(store.listing()[0]["cover_urls"]) == 2
    assert (folder / "project.json").read_bytes() == original
    assert covers.digest(folder / p["output"]) == p["output_sha256"]
    monkeypatch.setattr(covers, "_decode", lambda *_: pytest.fail("healthy pair was rebuilt"))
    store.recover_covers().result(timeout=20)


@pytest.mark.parametrize("damage", ["removed", "corrupt", "lost_index"])
def test_repair_pair_reloads_cards_and_keeps_choice(movie, damage):
    store, p, folder = movie
    store._save_movie(folder, p)
    store.command(p["id"], "set-cover", {"choice": "b", "version": p["output_sha256"]})
    first = store.listing()[0]
    slot = folder / first["cover_urls"]["a"].split("/")[-1]
    if damage == "removed":
        slot.unlink()
    elif damage == "corrupt":
        slot.write_bytes(b"corrupt")
    else:
        covers.record(folder, p).unlink()
    assert "cover_urls" not in store.listing()[0]
    with FileLock(folder / "worker.lock"):
        store.recover_covers().result(timeout=10)
    assert "cover_urls" not in store.view(p["id"])
    store.recover_covers().result(timeout=20)
    repaired = store.listing()[0]
    assert repaired["cover_urls"] == first["cover_urls"]
    if damage != "lost_index":
        assert repaired["cover_selected"] == "b"


def test_no_recovery_for_unrelated_or_uncommitted_output(movie, monkeypatch):
    store, p, folder = movie
    monkeypatch.setattr(covers, "_decode", lambda *_: pytest.fail("unrelated movie"))
    store.recover_covers().result(timeout=10)
    p["auto_cover_version"] = p["output_sha256"]
    p.update(status="running")
    save(folder, p)
    store.recover_covers().result(timeout=10)
    assert not covers.record(folder, p).exists()


@pytest.mark.parametrize("trigger", ["prepare", "finish", "recover"])
def test_visibility_during_thumbnail_generation_is_reversible(movie, client, monkeypatch, trigger):
    """Pause a real cover job under worker.lock, then hide and restore its completed movie."""
    import json
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from test_video_covers import pair

    store, p, folder = movie
    identifier = p["id"]
    key = "character-studio:" + identifier
    p["auto_cover_version"] = p["output_sha256"]
    save(folder, p)
    route = "/api/studio/modules/library?section=items"
    token = client.get(route).json()["csrfToken"]
    started, resume = Event(), Event()

    def prepare(directory, project, film, *, simple=False):
        started.set()
        assert resume.wait(15)
        pair(SimpleNamespace(folder=directory, project=project))

    monkeypatch.setattr(covers, "ensure", prepare)

    def generate():
        if trigger == "prepare":
            store.command(identifier, "set-cover", {"choice": "prepare", "version": p["output_sha256"]})
        elif trigger == "recover":
            store._repair_missing_covers()
        else:
            with FileLock(folder / "worker.lock"):
                store._save_movie(folder, p)

    def visible():
        return any(row["id"] == key for row in client.get(route).json()["projects"])

    def post(action, *keys):
        return client.post("/api/studio/library/" + action, data=dict(
            csrf_token=token, items=json.dumps(keys), confirm="true"), headers={"Origin": "http://127.0.0.1"})

    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(generate)
        try:
            assert started.wait(5)
            original = (folder / "project.json").read_bytes()
            assert store.has_active_work() and visible()
            assert post("remove", key, "character-studio:" + "f"*32).status_code == 404
            assert visible()
            assert post("remove", key).status_code == 200
            assert not visible()
            assert post("restore", key).status_code == 200
            assert visible()
            assert post("remove", key).status_code == 200
            assert not work.done()
        finally:
            resume.set()
        work.result(timeout=10)
    assert not visible() and covers.read(folder, p)["selected"] == "a"
    assert (folder / "project.json").read_bytes() == original
    assert sha256((folder / p["output"]).read_bytes()).hexdigest() == p["output_sha256"]
    assert not store.has_active_work()
    assert post("restore", key).status_code == 200 and visible()
