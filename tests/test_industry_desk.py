from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_desk import _geometry
from generic_agents.models import User
from tests.test_forest_agent_journeys import _publish
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _operator, _post, _create
from tests.test_setup_trial import _ok


def test_situation_pin_assistant_and_draft_access_follow_the_signer(client, account):
    with TestClient(app) as field:
        operator, _, foreign = _operator(field, account[2])
        release = _publish(client, operator)
        base = URL + '/' + release['id']
        key = next(b['key'] for b in release['businesses'] if b['sheet']['code']=='smoke')
        def start(subject):
            return _ok(client.post(base+'/tasks',json=_create(key, title=subject+'火情', subject=subject)))
        row = start('东坡')
        other = start('西林区')
        path = base + '/tasks/' + row['id']
        data = _ok(client.get(base+'/situation'))
        assert len(data['items'])==2 and all(i['point'] is None for i in data['items'])
        assert field.get(base+'/situation',headers={'X-Workspace-ID':foreign}).status_code==404
        token = dict(request_id=str(uuid4()), version=row['version'],revision=0,longitude=117.55, latitude=24.33,
                     reason='护林员核对')
        assert field.post(path+'/place',json=token).status_code==403
        accepted = _post(field,path,row,'accept')
        assert field.post(path+'/place',json=token).status_code==409
        token['version']=accepted['version']
        for _ in range(2):
            assert _ok(field.post(path+'/place',json=token))['revision']==1
        assert client.post(path+'/place',json={**token,'request_id':str(uuid4())}).status_code==409
        assert field.post(path+'/place',json={**token,'latitude':90.2}).status_code==422
        draft = path + '/draft-access'
        version = dict(version=accepted['version'])
        assert client.post(draft,json=version).status_code==409
        key = _ok(field.post(draft,json=version))
        q = dict(**version,request_id=str(uuid4()),thread=str(uuid4()),question='在哪里')
        url = path+'/conversation'
        for _ in range(2):
            messages = _ok(field.post(url,json=q))
            assert len(messages)==1 and '117.55' in str(messages)
        assert _ok(client.get(url))==[]
        assert _ok(field.get(base+'/tasks/'+other['id']+'/conversation'))==[]
        engine().dispose()
        assert _ok(field.get(url))==messages
        assert field.post(url,json={**q,'question':'当前进度'}).status_code==409
        assert _ok(field.post(draft,json=version))==key
        rows = _ok(field.get(base+'/situation'))['items']
        assert [i['point']['revision'] for i in rows if i['point']]==[1]
        assert key['key'] not in str(rows)
        _post(field,path,accepted,'advance',note='接警，等待调度')
        assert field.post(draft,json=version).status_code==409
        with Session(engine()) as db,db.begin():
            db.get(User,operator).active=False
        assert field.get(url).status_code in (401,403,404)


def test_map_uses_declared_coordinates_and_matrix_geometry():
    from types import SimpleNamespace as Item
    tile = dict(id='4',tile_width=256,tile_height=256,
                geometry=dict(crs='EPSG:3857',origin_x=0,origin_y=1024,resolution=1))
    con = Item(data=dict(protocol='wmts',catalog_sha256='a',
        catalog=dict(layers=[dict(id='L',matrix_sets=[dict(id='M',matrices=[tile])])])))
    preview=Item(data=dict(catalog_sha256='a', selection=dict(
        layer='L',matrix_set='M',matrix='4',row=1,col=2,max_row=2,max_col=3)))
    assert _geometry(con,preview)['bounds']==[512,256,1024,768]
    con.data['catalog_sha256']='b'
    with pytest.raises(ValueError):
        _geometry(con,preview)
