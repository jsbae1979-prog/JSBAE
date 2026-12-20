"""Production policy is chosen before submission, then belongs to the saved project."""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright.sync_api import expect
from pydantic import ValidationError

from newsflow.character.studio_projects import Brief, StudioError, StudioProjects, save
from test_cloud_workspace_flow import local_server
from test_model_picker_browser import browser


def test_new_default_and_legacy_journal_are_distinct(tmp_path):
    store = StudioProjects(tmp_path, SimpleNamespace(settings=lambda brief: {}))
    try:
        with pytest.raises(ValidationError):
            Brief(synopsis="막차", production_mode="dynamic")
        fresh = store.create({"synopsis":"막차"})
        assert fresh["production_mode"] == "auto"
        record = store.read(fresh["id"])
        assert record["brief"].pop("production_mode") == "auto"
        record["ledger"] = {"s1-t1:video":{"status":"received", "bound_usd":"1", "actual_usd":"1"}}
        folder = store.folder(record["id"])
        save(folder, record)
        original = (folder/"project.json").read_bytes()
        assert store.listing()[0]["production_mode"] == "precise"
        assert store.view(record["id"])["production_mode"] == "precise"
        assert (folder/"project.json").read_bytes() == original
    finally:
        store.close()


def fixture_plan():
    return {
        "story_summary":"종이배를 따라가던 은우가 친구와 만난다.",
        "key_events":["종이배가 물길을 따라간다.", "친구가 종이배를 건넨다."],
        "cast":[dict(id="a", name="은우", role="학생")],
        "boards":[dict(seconds=8, location="개울가", start="빈손", action="배를 돌려받는다.",
                       end="손에 배를 든다.", characters=["a"], camera="넓게", sound="물소리", transition="cut")],
        "scenes":[dict(id="s1", seconds=8, action="친구를 만난다.", camera="열린 구도", dialogue=[])],
    }


@pytest.mark.parametrize("mode", ["auto", "storyboard", "precise"])
def test_script_gate_and_reopen_retain_selected_mode(tmp_path, mode):
    received = []
    def advance(folder, record, journal):
        received.append((record["brief"]["production_mode"], bool(record.get("script_approved_at"))))
        if record.get("plan"):
            record.update(status="paused")
        else:
            record.update(plan=fixture_plan(), stage="script_review", status="awaiting_script_approval")

    runtime = SimpleNamespace(settings=lambda b: {"model":b["model"]}, advance=advance)
    approval = dict(consent=True, external_references=True, max_cost_usd="1")
    studio = StudioProjects(tmp_path, runtime)
    try:
        key = studio.create(dict(synopsis="친구를 만난다.", genre="romance", directing_style="dynamic",
                                 review_mode="script", production_mode=mode, duration_seconds=8))["id"]
        studio.command(key, "start", approval)
        studio._futures[key].result(timeout=10)
        assert received == [(mode, False)]
        assert studio.view(key)["available_actions"] == ["approve-script"]
        with pytest.raises(StudioError):
            studio.command(key, "resume", approval)
    finally:
        studio.close()
    reopened = StudioProjects(tmp_path, runtime)
    try:
        listing = reopened.listing()[0]
        assert listing["production_mode"] == mode and listing["directing_style"] == "dynamic"
        assert not ({"story_summary", "key_events", "boards", "shot_timeline"} & listing.keys())
        view = reopened.view(key)
        if mode != "precise":
            assert view["story_summary"] and len(view["key_events"]) == 2
            assert "shot_timeline" not in view
        if mode == "storyboard":
            assert view["boards"][0]["characters"] == ["은우"]
        else:
            assert "boards" not in view
        for command in ("approve-script", "resume"):
            reopened.command(key, command, approval)
            reopened._futures[key].result(timeout=10)
        assert received == [(mode, False), (mode, True), (mode, True)]
        assert reopened.read(key)["brief"]["production_mode"] == mode
    finally:
        reopened.close()


def test_mode_cards_settings_reload_and_review_preview(app, browser, monkeypatch):
    studio = app.state.character_studio
    monkeypatch.setattr(studio.runtime, "settings", lambda brief: {"model":brief["model"]})
    with local_server(app) as origin, browser.new_context(viewport={"width":1320, "height":900}) as context:
        context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
        page = context.new_page()
        page.goto(origin+"/studio/create/character")
        cards = page.get_by_role("group", name="제작 모드", exact=True)
        expect(cards.get_by_role("radio")).to_have_count(3)
        auto = cards.get_by_role("radio", name="AI 자율 연출")
        expect(auto).to_be_checked()
        expect(page.get_by_role("combobox",name="영상 길이",exact=True).locator("option:checked")).to_contain_text("최대 45초")
        if folder := os.getenv("CODEX_UI_CAPTURE_DIR"):
            page.locator(".cw-studio").scroll_into_view_if_needed()
            page.screenshot(path=Path(folder)/"character-modes.png")
        dynamic = page.get_by_role("radio", name="빠르고 역동적인 연출")
        dynamic.check()
        for name in ("정밀 연출", "AI 자율 연출", "스토리보드 연출"):
            choice = cards.get_by_role("radio", name=name)
            choice.check()
            expect(choice).to_be_checked()
            expect(dynamic).to_be_checked()
        page.set_viewport_size({"width":390, "height":844})
        assert cards.evaluate("e=>e.scrollWidth <= e.clientWidth + 1")
        page.get_by_label("줄거리", exact=True).fill("종이배를 따라간다.")
        page.get_by_role("button", name="제작 준비", exact=True).click()
        summary = page.get_by_role("region", name="작품 연출")
        expect(summary).to_contain_text("스토리보드 연출")
        key = studio.listing()[0]["id"]
        record = studio.read(key)
        assert record["brief"]["production_mode"] == "storyboard"
        assert record["brief"]["directing_style"] == "dynamic"
        record.update(status="awaiting_script_approval", stage="script_review", plan=fixture_plan())
        save(studio.folder(key), record)
        page.reload()
        expect(summary).to_contain_text("스토리보드 연출")
        expect(page.get_by_text("친구가 종이배를 건넨다.", exact=True)).to_be_visible()
        expect(page.get_by_role("region", name="스토리보드")).to_contain_text("배를 돌려받는다.")
        expect(page.get_by_role("region", name="시간대별 숏")).to_have_count(0)
        if folder:
            page.set_viewport_size({"width":1320, "height":900})
            page.locator("#cw-story-script").screenshot(path=Path(folder)/"character-storyboard.png")
        page.get_by_role("button", name="새 작품", exact=True).first.click()
        expect(auto).to_be_checked()
