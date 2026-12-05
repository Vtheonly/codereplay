from copy import deepcopy

import pytest

from codereplay.files import Store
from codereplay.models import ReplayError
from codereplay.naming import export_naming_request, import_naming_response
from codereplay.transforms import transform


def test_naming_exchange_preserves_binding_after_earlier_column_shift(tmp_path):
    source=tmp_path/'source';source.mkdir()
    (source/'app.py').write_text('def total(a, b):\n    return a + b\n\nprint(total(2, 3))\n')
    store=Store(tmp_path/'store');before=store.scan(source)
    request=export_naming_request(before,store,'darija-dz')
    symbols={s['name']:s for s in request['symbols'] if s['kind']=='param'}
    response={'version':1,'fingerprint':request['fingerprint'],'paths':[], 'renames':[
        {'symbol_id':symbols['a']['id'],'new_name':'first_amount','review_public':True},
        {'symbol_id':symbols['b']['id'],'new_name':'second_amount','review_public':True}]}
    spec=import_naming_response(request,response)
    transform(before,store,tmp_path/'target',spec)
    text=(tmp_path/'target/app.py').read_text()
    assert 'def total(first_amount, second_amount):' in text
    assert 'return first_amount + second_amount' in text
    assert request['path_language']=='en'
    assert not request['symbols'][0].get('code')


def test_naming_response_rejects_stale_unknown_duplicate_or_injected_operations(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'app.py').write_text('value=1\n')
    store=Store(tmp_path/'store');request=export_naming_request(store.scan(source),store)
    valid={'version':1,'fingerprint':request['fingerprint'],'renames':[], 'paths':[]}
    invalid=[dict(valid,fingerprint='stale'),dict(valid,operations=[]),dict(valid,renames={}),
             dict(valid,paths=[{'path_id':'unknown','new_path':'other.py'}])]
    suggestion={'symbol_id':request['symbols'][0]['id'],'new_name':'answer','review_public':True}
    invalid.append(dict(valid,renames=[suggestion,suggestion]))
    for response in invalid:
        with pytest.raises(ReplayError):import_naming_response(request,response)
    damaged=deepcopy(request);damaged['symbols'][0]['name']='different'
    with pytest.raises(ReplayError):import_naming_response(damaged,valid)
