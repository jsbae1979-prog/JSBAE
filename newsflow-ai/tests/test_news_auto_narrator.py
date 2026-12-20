from newsflow.video.news_narrator import choose_news_voice, for_news_draft


def test_article_controls_one_voice_without_replacing_explicit_settings():
    voices = [dict(name="Warm and Friendly",voice_id="warm",sample_label="한국어 샘플"),
              dict(name="Clear Korean Lecturer",voice_id="clear",sample_label="한국어 샘플"),
              dict(name="Lecturer",voice_id="unknown",sample_label="기본 샘플")]
    visit = choose_news_voice({"title":"새해 목표","scenes":[{"narration":"성수동 체험 공간이 열려요."}]},voices,"clear")
    finance = choose_news_voice({"title":"금리 결정","scenes":[{"narration":"기준금리가 동결됐어요."}]},voices,"warm")
    assert visit["voice_id"] == "warm" and finance["voice_id"] == "clear"
    assert for_news_draft({"voice_id":"clear","model":"v2"},{"news_narrator":visit})=={"voice_id":"warm","model":"v2"}
    assert for_news_draft({"voice_id":"mine"},{"news_narrator":visit})=={"voice_id":"mine"}
    assert choose_news_voice({"scenes":[]},[],"saved")["voice_id"] == "saved"
