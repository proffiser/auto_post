"""Read the labelled views card of the observed individual Reel panel."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.services import vmos_instagram_stats as mobile
from test_vmos_instagram_stats import fixture_phone, observed, PACKAGE


def panel(value='0',title='Статистика видео Reels'):
    def text(value,bounds):
        return {'resource-id':'ig_text','text':value,'bounds':bounds,'package':PACKAGE}
    return [text(title,'[205,117][762,177]'),text('Просмотры','[90,1492][275,1532]'),
        text(value,'[90,1567][120,1627]'),text('Зрители','[602,1492][732,1532]'),
        text('--','[602,1567][636,1627]'),text('Подписки','[602,1751][756,1791]'),
        text('999','[602,1826][632,1886]')]


@pytest.mark.parametrize('value,expected',[('0',{'views':0}),('123',{'views':123}),
    ('1,2K',{'views':1200}),('--',{}),('',{}),('Нет данных',{})])
def test_only_the_labelled_views_card_is_an_observation(value,expected):
    assert mobile.reel_insights_views(panel(value),PACKAGE)==expected


@pytest.mark.parametrize('fault',['account_panel','missing_title','missing_label','duplicate_value',
    'other_column','too_far','wrong_package','malformed_bounds'])
def test_ambiguous_or_unrelated_panel_cannot_supply_a_count(fault):
    nodes=panel('123')
    if fault=='account_panel':nodes[0]['text']='Статистика аккаунта'
    elif fault=='missing_title':nodes.pop(0)
    elif fault=='missing_label':nodes.pop(1)
    elif fault=='duplicate_value':nodes.append(dict(nodes[2]))
    elif fault=='other_column':nodes[2]['bounds']='[602,1567][632,1627]'
    elif fault=='too_far':nodes[2]['bounds']='[90,1826][120,1886]'
    elif fault=='wrong_package':
        for node in nodes:node['package']='other.app'
    else:nodes[2]['bounds']='invalid'
    assert mobile.reel_insights_views(nodes,PACKAGE)=={}


@pytest.mark.parametrize('author_matches',[True,False])
async def test_collector_opens_only_the_exact_owners_insights(auth_client,monkeypatch,author_matches):
    pid,aid,login,url,_=await fixture_phone(auth_client,monkeypatch)
    state={'panel':False}
    initial=observed(login if author_matches else 'other','Статистика')
    initial[-1].update(clickable='true',enabled='true',bounds='[45,1777][259,1827]')
    async def nodes(*args):return panel() if state['panel'] else initial
    async def tap(*args):state['panel']=True
    client=SimpleNamespace(phone_command=AsyncMock(return_value='Status: ok'))
    @asynccontextmanager
    async def connection():yield client
    phone=SimpleNamespace(android_user_id=0,package_name=PACKAGE,pad_code='PAD',vmos=client,_back=AsyncMock())
    monkeypatch.setattr(mobile.vmos_tiktok,'client',connection)
    monkeypatch.setattr(mobile,'InstagramPhone',lambda *args,**kwargs:phone)
    monkeypatch.setattr(mobile,'_ensure_owner_profile',AsyncMock())
    monkeypatch.setattr(mobile,'read_native_profile_nodes',nodes)
    click=AsyncMock(side_effect=tap);monkeypatch.setattr(mobile,'_native_tap',click)
    monkeypatch.setattr(mobile.asyncio,'sleep',AsyncMock())
    result=await mobile.collect_instagram_phone_metrics(str(aid),{pid:url})
    assert result==({pid:{'views':0}} if author_matches else {})
    assert click.await_count==int(author_matches)


@pytest.mark.parametrize('fault',[None,'other_owner','disabled','not_clickable','duplicate','other_label'])
def test_insights_action_requires_one_enabled_owner_button(fault):
    nodes=observed(value='Статистика');nodes[-1].update(clickable='true',enabled='true')
    if fault=='other_owner':nodes[0]['text']='other'
    elif fault=='disabled':nodes[-1]['enabled']='false'
    elif fault=='not_clickable':nodes[-1]['clickable']='false'
    elif fault=='duplicate':nodes.append(dict(nodes[-1]))
    elif fault=='other_label':nodes[-1]['text']='Promote'
    assert (mobile._owner_insights_action(nodes,PACKAGE,'expected') is not None)==(fault is None)


async def test_unknown_screen_after_insights_is_preserved(monkeypatch):
    phone=SimpleNamespace(package_name=PACKAGE,pad_code='PAD',vmos=object(),_back=AsyncMock())
    monkeypatch.setattr(mobile,'_native_tap',AsyncMock())
    monkeypatch.setattr(mobile,'read_native_profile_nodes',AsyncMock(return_value=[{'text':'Security challenge'}]))
    monkeypatch.setattr(mobile.asyncio,'sleep',AsyncMock())
    with pytest.raises(mobile.VMOSCloudError):await mobile.read_reel_insights(phone,{})
    phone._back.assert_not_awaited()
