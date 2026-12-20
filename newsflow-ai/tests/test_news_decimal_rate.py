from newsflow.video.news_pronunciation import display_cues, missing_names, readings
from newsflow.video.news_voice_pickup import caption_word_times


def test_decimal_rate_keeps_original_caption_and_unit_precision():
    text = "인상 폭은 0.25%포인트입니다."
    spoken, names = readings(text,{})
    assert spoken == "인상 폭은 영 점 이 오 퍼센트포인트입니다."
    assert missing_names("인상 폭은 0.2%포인트입니다.",names,spoken)
    assert missing_names("인상 폭은 10.25%포인트입니다.",names,spoken)
    assert missing_names("인상 폭은 0.25%입니다.",names,spoken)
    assert not missing_names("인상 폭은 0.25%p입니다.",names,spoken)
    assert not missing_names(spoken,names,spoken)
    cues=display_cues(text,spoken,[{"text":spoken,"start_ms":0,"end_ms":1000}])
    result=caption_word_times(cues,(spoken,[(i*30,(i+1)*30) for i in range(len(spoken))]),names)
    assert result[0]["text"]==text and len(result[0]["word_starts_ms"])==3


def test_percentage_points_and_percent_are_distinct():
    spoken,names = readings("12.05%에서 0.50%p 내렸습니다.",{})
    assert "십이 점 영 오 퍼센트" in spoken and "영 점 오 영 퍼센트포인트" in spoken
    assert missing_names("12.05%p에서 0.50% 내렸습니다.",names,spoken)
    assert not missing_names("12.05%에서 0.50%포인트 내렸습니다.",names,spoken)


def test_same_decimal_with_two_distinct_units_counts_once_each():
    from newsflow.video.news_voice_pickup import pickup_request
    spoken,names=readings("0.25%와 0.25%포인트",{})
    assert not missing_names("0.25%와 0.25%p",names,spoken)
    request=pickup_request((spoken,[(i*35,(i+1)*35) for i in range(len(spoken))]),names["0.25%포인트"],"0.25%포인트")
    assert request[0].startswith("영 점 이 오 퍼센트포인트.")
