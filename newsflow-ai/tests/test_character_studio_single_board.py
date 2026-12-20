"""The image adapter and still reviewer see one directed instant per video boundary."""
from copy import deepcopy
from io import BytesIO

import pytest
from PIL import Image

from newsflow.character.studio_endpoint import shooting_scene
from newsflow.character.studio_image_review import repair_spec, review_input
from newsflow.character.studio_images import StudioImages
from newsflow.creation.catalog import DEFAULTS
from newsflow.creation.image_studio import ImageStudio


@pytest.fixture
def production(tmp_path):
    store = ImageStudio(None, tmp_path, None)
    images = StudioImages(store, None, dict(DEFAULTS["image"], size="864x1536"))

    def photo(color):
        data = BytesIO()
        Image.new("RGB", (144, 256), color).save(data, "PNG")
        return store.asset_bytes(data.getvalue())

    assets = dict(host=photo("red"), guest=photo("blue"), pilot=photo("green"))
    first = dict(id="porch", characters=["guest", "host"], place="veranda",
                 start="The cup sits on a tray", camera_start="Two-shot at eye level", positions="Host on left",
                 action="Lift the cup", end="Empty tray", required_props=["one porcelain cup"],
                 acting=dict(contact="Both hands around cup", looks=[dict(actor="host", change="linen apron")]))
    last = dict(id="landing", characters=["pilot"], place="hangar",
                start="Engines stop", end="Pilot waving", camera_end="Low angle",
                required_props=["orange flag"], required_end_relation="Flag in left hand",
                end_image_needed=True)
    merged = dict(first, characters=["guest", "host", "pilot"], end=last["end"],
                  required_props=first["required_props"] + last["required_props"], end_image_needed=True)
    cast = [dict(id=k, name=k, role=k, appearance=k, wardrobe=outfit, asset=assets[k],
                 revision=2, library_id="saved-" + k)
            for k, outfit in zip(assets, ["suit", "red scarf", "flight jacket"], strict=True)]
    plan = dict(cast=cast, world=dict(time="day", lighting="soft", visual_style="pastel"),
                scenes=[merged], source_scenes=[first, last], shot_preflight_version=1)
    row = dict(id="porch", status="planned", attempt=1, preview_asset=photo("pink"),
               retake_direction="Start frame: Raise brow\nEnd frame: Smile")
    ledger = {"s1-t1:" + kind: dict(status="received", draft_id=i, result=photo(color))
              for i, (kind, color) in enumerate([("start", "pink"), ("end", "gold")], 1)}
    return images, dict(plan=plan, cast_assets=assets, scenes=[row], ledger=ledger,
                        brief=dict(auto_image_repair=True), config=dict(image_review_version=1))


@pytest.mark.parametrize("kind,actors,wanted,excluded", [
    ("start", ["guest", "host"],
     ["porch", "veranda", "Two-shot at eye level", "Host on left", "one porcelain cup", "red scarf", "linen apron", "Raise brow"],
     ["pilot", "flag", "flight jacket", "Empty tray", "Both hands around cup", "Smile"]),
    ("end", ["pilot"], ["landing", "hangar", "Pilot waving", "Low angle", "flight jacket",
                        "orange flag", "Flag in left hand", "Smile"],
     ["guest", "host", "veranda", "cup", "red scarf", "linen apron", "Raise brow"]),
])
def test_quote_dispatch_review_and_repair_share_one_frame(production, kind, actors, wanted, excluded):
    images, p = production
    plan, assets = p["plan"], p["cast_assets"]
    original = deepcopy(p)
    files = images.images.assets()
    take = shooting_scene(plan, plan["scenes"][0], p["scenes"][0], None)
    refs = [assets[actor] for actor in actors]
    quote = images.storyboard_quote(plan, take, assets, "pastel", kind=kind)
    assert quote["referenceCount"] == len(refs)
    images._generate = lambda prompt, inputs, *args: (prompt, inputs)
    prompt, inputs = images.storyboard(plan, take, assets, "pastel", kind=kind, consent=True, reference_consent=True)
    assert inputs == refs
    assert all(text in prompt for text in [*wanted, "9:16", *("cast ID " + actor for actor in actors)])
    assert not any(text in prompt for text in excluded)
    key = "s1-t1:" + kind
    payload, photo, signature, _ = review_input(p, images, key)
    assert photo and payload["requested_still"] == prompt
    assert payload["panels"] == [f"CAST {i}" for i in range(1, len(refs) + 1)]
    assert p == original and images.images.assets() == files
    target = p["ledger"][key]["result"]
    decision = dict(still_status="defect", evidence="손이 겹침", correction="Separate hands")
    p["ledger"]["still:" + key] = dict(status="received", result=dict(
        signature=signature, asset=target, decision=decision))
    fix, inputs, _ = repair_spec(p, images, key)
    assert inputs == [*refs, target] and fix.startswith(prompt)


def test_restaging_preserves_original_cast_and_skips_old_framing(production):
    images, p = production
    plan = p["plan"]
    row = p["scenes"][0]
    row.pop("retake_direction")
    row["retake_motion"] = dict(start="Cup on stool", action="Turn", camera="Pan", end="Facing left")
    start = review_input(p, images, "s1-t1:start")[0]["requested_still"]
    assert "Cup on stool" in start and "Two-shot" not in start and "Host on left" not in start and "pilot" not in start
    assert plan["source_scenes"][0]["start"] == "The cup sits on a tray"


def test_same_shot_end_still_keeps_opening_as_comparison(production):
    images, p = production
    plan = p["plan"]
    plan["source_scenes"] = plan["source_scenes"][:1]
    plan["scenes"] = deepcopy(plan["source_scenes"])
    payload, *_ = review_input(p, images, "s1-t1:end")
    assert "Empty tray" in payload["requested_still"]
    assert payload["panels"] == ["CAST 1", "CAST 2", "OPENING"]


def test_review_signature_tracks_only_the_relevant_cast(production):
    images, p = production
    def signature():
        return review_input(p, images, "s1-t1:start")[2]
    before = signature()
    p["plan"]["cast"][2]["wardrobe"] = "flying suit"
    assert signature() == before
    p["plan"]["cast"][1]["wardrobe"] = "yellow scarf"
    assert signature() != before


def test_prop_only_opening_does_not_borrow_later_portraits(production):
    images, p = production
    plan = p["plan"]
    p["scenes"][0].pop("retake_direction")
    first = plan["source_scenes"][0]
    first.update(characters=[], positions="", camera_start="Close up", acting=None)
    payload, *_ = review_input(p, images, "s1-t1:start")
    assert payload["panels"] == []
    assert "exactly 0 featured characters" in payload["requested_still"]
    assert "pilot" not in payload["requested_still"]
