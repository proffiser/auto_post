from datetime import UTC,datetime
from uuid import UUID
import pytest
from app.db.base import SessionMaker
from app.db.models import VmosTask,Account,PublishVia
from app.services.vmos_tasks import direct_task_id


@pytest.mark.parametrize('code,state,logged_in',[
    ('SECURITY_CHALLENGE','needs_review',False),
    ('PHONE_CHECK_UNAVAILABLE','success',True),
    ('LOGIN_REQUIRED','required',False),
])
async def test_security_review_is_distinct_from_outage_and_relogin(auth_client,code,state,logged_in):
    created=await auth_client.post('/accounts',json={'platform':'instagram','username':'review_instagram',
        'password':'synthetic','vmosPadCode':'IG-REVIEW','publishVia':'browser'})
    assert created.status_code==201
    aid=created.json()['id']
    assert (await auth_client.post(f'/accounts/{aid}/vmos/manual-login-confirmed')).status_code==200
    async with SessionMaker() as s:
        account=await s.get(Account,UUID(aid));account.publish_via=PublishVia.vmos
        s.add(VmosTask(id=direct_task_id(),account_id=UUID(aid),pad_code='IG-REVIEW',
            operation='session_check',status='failed',error_code=code,
            error_message='Manual verification needed',created_at=datetime.now(UTC),finished_at=datetime.now(UTC)))
        await s.commit()
    listing=(await auth_client.get('/accounts')).json()['items']
    row=next(a for a in listing if a['id']==aid)
    assert row['vmosLoginState']==state and row['hasVmosManualLogin'] is logged_in
    if code=='SECURITY_CHALLENGE':
        result=await auth_client.post(f'/accounts/{aid}/vmos/profile',json={'nickname':'New name'})
        assert result.status_code==422 and result.json()['code']=='VMOS_LOGIN_REQUIRED'
