from decimal import Decimal
from types import SimpleNamespace
from app.services.ai_cost import usage_values,estimate_cost


def price():return SimpleNamespace(input_price=Decimal('1'),cached_input_price=Decimal('.1'),output_price=Decimal('2'),
    audio_input_price=Decimal('10'),audio_output_price=Decimal('20'),batch_multiplier=Decimal('.5'))


def test_audio_tokens_are_not_charged_twice_inside_total_input():
    usage=usage_values({'usage':{'prompt_tokens':200,'completion_tokens':20,
        'prompt_tokens_details':{'cached_tokens':50,'audio_tokens':100},'completion_tokens_details':{'audio_tokens':0}}},audio_expected=True)
    assert estimate_cost(usage,price())==Decimal('.001095')
    assert estimate_cost(usage,price(),execution_mode='BATCH')==Decimal('.0005475')


def test_missing_usage_is_unknown_and_missing_audio_split_is_not_zero():
    assert usage_values({}) is None
    usage=usage_values({'usage':{'input_tokens':100,'output_tokens':10}},audio_expected=True)
    assert usage['input_tokens']==100 and usage['cached_input_tokens'] is None and usage['audio_input_tokens'] is None
    assert estimate_cost(usage,price()) is None


def test_malformed_provider_token_counts_do_not_create_negative_cost():
    assert usage_values({'usage':{'input_tokens':-1,'output_tokens':10}}) is None
    assert usage_values({'usage':{'input_tokens':10,'output_tokens':10,'input_tokens_details':{'cached_tokens':11}}}) is None
def test_structured_schema_with_a_field_named_type_is_not_image_input():
    from app.services.ai_cost import input_shape
    from app.services.creative_search import strict_schema
    from app.services.unified_video_gate import UnifiedVideoGateResult
    payload={'text':{'format':{'type':'json_schema','schema':strict_schema(UnifiedVideoGateResult)}},
        'input':[{'role':'user','content':[{'type':'input_image','image_url':'data:image/jpeg;base64,fixture','detail':'low'}]}]}
    shape=input_shape(payload)
    assert shape['image_count']==1 and shape['image_detail']=='low'
    assert shape['text_characters']>0

