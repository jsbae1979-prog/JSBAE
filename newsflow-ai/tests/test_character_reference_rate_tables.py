"""Replay the sanitized authenticated Dec 11 estimate tables. No network or upload."""
import json
from pathlib import Path
import pytest

from newsflow.character.higgsfield_client import HiggsfieldVideoClient, MODEL as SEED
from newsflow.character.kling import K3, O3, KlingClient, QuoteFormatError
from newsflow.character.schema import CharacterError

TABLES = json.loads((Path(__file__).parent/'fixtures/character_reference_rate_tables.json').read_bytes())
IMG = 'https://example.com/input.jpg'
VID = 'https://example.com/input.mp4'


def quote(model, payload, response=None):
    reply = TABLES[model].copy() if response is None else response
    def mock(method,path,body):
        assert (method,path,body) == ('POST','/estimate/'+model,payload)
        return reply
    if model == SEED:
        client = HiggsfieldVideoClient(lambda:'unused')
    else:
        client = KlingClient.__new__(KlingClient)
        client.model = model
    client._safe_call = mock
    return client.estimate(payload)


@pytest.mark.parametrize('model,params,cost',[
    (K3,dict(image_url=IMG,sound='on'),'0.5355'),
    (O3,dict(first_frame_url=IMG,mode='std',sound='on'),'0.4555'),
    (O3,dict(image_urls=[IMG],mode='pro',sound='on'),'0.5375'),
    (O3,dict(first_frame_url=IMG,last_frame_url=IMG,mode='std',sound='off'),'0.3415'),
    (O3,dict(first_frame_url=IMG,mode='pro',sound='off',multi_shots=True,
             multi_prompt=[dict(prompt='first',duration=2),dict(prompt='second',duration=3)]),'0.4300'),
    (SEED,dict(image_urls=[IMG],resolution='720p',generate_audio=True),'0.8675'),
    (SEED,dict(image_urls=[IMG],audio_urls=[IMG],resolution='1080p',generate_audio=True),'2.1465'),
    (SEED,dict(image_urls=[IMG],video_urls=[VID],resolution='4k',generate_audio=False),'5.3345'),
    (SEED,dict(video_urls=[VID],resolution='480p',generate_audio=True),'0.4955'),
])
def test_account_estimate_tables(model,params,cost):
    assert quote(model,dict(duration=5,**params)) == cost


@pytest.mark.parametrize('model,fields',[
    (O3,dict(mode='4k')),(O3,dict(mode='720p')),(O3,dict(sound='auto')),
    (O3,dict(image_urls=[IMG])),(O3,dict(multi_shots=True)),
    (O3,dict(multi_prompt=[dict(prompt='one',duration=5)])),
    (SEED,dict(video_url=VID)),(SEED,dict(video_urls=[])),
    (SEED,dict(video_urls=VID)),(SEED,dict(resolution='auto')),
    (SEED,dict(generate_audio='true')),(SEED,dict(duration=3)),
])
def test_unknown_combination_stops(model,fields):
    params = (dict(duration=5,mode='std',sound='on',first_frame_url=IMG) if model == O3
              else dict(duration=5,resolution='720p',generate_audio=True,image_urls=[IMG]))
    with pytest.raises((QuoteFormatError, CharacterError)):
        quote(model,{**params,**fields})


@pytest.mark.parametrize('model',[O3,SEED])
@pytest.mark.parametrize('change',['extra_charge','new_currency','units','other_table','repeat','structured_fee'])
def test_unknown_price_or_formula_stops(model,change):
    params = (dict(duration=5,mode='std',sound='on',first_frame_url=IMG) if model == O3
              else dict(duration=5,resolution='720p',generate_audio=True,image_urls=[IMG]))
    reply = TABLES[model].copy()
    text = reply['pricing_description']
    if change == 'extra_charge': text += ' Add a fixed fee of $2.00 for audio.'
    if change == 'new_currency': reply['currency'] = 'EUR'
    if change == 'units': text = text.replace('per second','per frame')
    if change == 'other_table': text = TABLES[K3]['pricing_description']
    if change == 'repeat': text += text
    if change == 'structured_fee': reply['additional_fee'] = '0.2'
    reply['pricing_description'] = text
    with pytest.raises((QuoteFormatError,CharacterError)):
        quote(model,params,reply)
