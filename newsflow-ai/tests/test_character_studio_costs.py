from decimal import Decimal
from types import SimpleNamespace
from copy import deepcopy

from newsflow.character.studio_costs import image_amount, claude_amount, project_costs
from newsflow.creation import image_pricing


def test_image_only_settles_complete_matching_token_breakdowns():
    selection={"provider":"openai","model":image_pricing.IMAGE_MODELS[0],"size":"864x1536","quality":"medium"}
    usage={"input_tokens":3145,"output_tokens":280,"total_tokens":3425,
           "input_tokens_details":{"text_tokens":553,"image_tokens":2592},
           "output_tokens_details":{"text_tokens":0,"image_tokens":280}}
    budget={"generationId":2,"pricingVersion":image_pricing.VERSION,"billingStatus":"usage_calculated",
            "usage":usage,"observedUsd":"0.031901","reserveUsd":"2.137152"}
    draft=SimpleNamespace(id=1,kind="image_draft",options={"image_budget":budget,"purpose":"character_scene","selection":selection})
    result=SimpleNamespace(id=2,kind="feed_image",status="success",options={"draft_id":1,"execution":selection},result={"usage":deepcopy(usage)})
    entry={"bound_usd":"2.137152"}
    assert image_amount(draft,result,entry,selection)==Decimal("0.031901")
    del result.result["usage"]["input_tokens_details"]
    assert image_amount(draft,result,entry,selection) is None
    result.result["usage"]=deepcopy(usage)
    budget["pricingVersion"]="unknown"
    assert image_amount(draft,result,entry,selection) is None
    budget["pricingVersion"]=image_pricing.VERSION
    result.status="failed"
    assert image_amount(draft,result,entry,selection) is None


def test_claude_requires_verified_standard_usage_and_exact_tariff_snapshot():
    p={"id":"my-project","config":{"director":"my-model"}}
    r=SimpleNamespace(status="success",finished_at=True,provider="claude_api",model="my-model",kind="script",
                      bounds={"studio_standard_input":"my-project"},reserved_usd="0.5",estimated_usd="0.018",
                      prices={"input":"3","output":"15","search":"10"},
                      usage={"prompt_tokens":1000,"completion_tokens":1000,"search_calls":0})
    assert claude_amount(r,p,{"bound_usd":"0.5"})==Decimal("0.018")
    r.prices["output"]="14"
    assert claude_amount(r,p,{"bound_usd":"0.5"}) is None
    r.prices["output"]="15"
    r.bounds.clear()
    assert claude_amount(r,p,{"bound_usd":"0.5"}) is None


def test_provider_quote_failure_unknown_and_excess_are_preserved():
    p={"ledger":{"shot:video":{"status":"received","bound_usd":"1.2","actual_usd":None},
                 "failed":{"status":"invalid_response","bound_usd":"1.5","actual_usd":None},
                 "unknown":{"status":"sending","bound_usd":"0.2","actual_usd":None},
                 "over":{"status":"received","bound_usd":"0.1","actual_usd":"0.3"},
                 "not sent":{"status":"not_sent","bound_usd":"9","actual_usd":"0"}}}
    assert project_costs(p)["exposure"]==Decimal("3.2")
