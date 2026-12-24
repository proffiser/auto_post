from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID
from pydantic import BaseModel,ConfigDict,Field,model_validator


class BudgetUpdate(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    daily_limit_usd:Decimal=Field(ge=0,le=1000000,max_digits=18,decimal_places=9)
    daily_limit_requests:int=Field(ge=0,le=1000000)
    source_limit_usd:Decimal|None=Field(default=None,ge=0,le=100000)
    source_limit_requests:int|None=Field(default=None,ge=0,le=100000)
    enabled:bool=True


class BudgetCreate(BudgetUpdate):
    environment:Literal['production','staging','development']
    user_id:UUID|None=None
    flow_id:UUID|None=None
    campaign_id:UUID|None=None
    source_checksum:str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$')
    operation_type:str|None=Field(default=None,max_length=64)
    model:str|None=Field(default=None,max_length=120)


class PriceCreate(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    provider:Literal['openai']='openai'
    model:str=Field(min_length=1,max_length=120)
    input_price:Decimal=Field(ge=0,le=1000000)
    cached_input_price:Decimal=Field(ge=0,le=1000000)
    output_price:Decimal=Field(ge=0,le=1000000)
    audio_input_price:Decimal|None=Field(default=None,ge=0,le=1000000)
    audio_output_price:Decimal|None=Field(default=None,ge=0,le=1000000)
    batch_multiplier:Decimal=Field(default=Decimal('1'),gt=0,le=1)
    effective_from:datetime
    effective_to:datetime|None=None

    @model_validator(mode='after')
    def dates(self):
        if self.effective_from.tzinfo is None or self.effective_to and self.effective_to.tzinfo is None:raise ValueError('Укажите часовой пояс')
        if self.effective_to and self.effective_to<=self.effective_from:raise ValueError('Некорректный период')
        return self
