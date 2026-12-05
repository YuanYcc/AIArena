"""官方协议模拟、私有管理入口、额度暂停和恢复。"""
import asyncio
from datetime import datetime, timezone
from pathlib import Path
import sys

import pytest

from arena import codex_link, db, generation
from test_integration import ORIGIN, add_model, api_client, call, claim


MOCK_APP_SERVER = r"""
import json
import pathlib
import sys
assert sys.argv[1:4] == ['app-server', '--listen', 'stdio://']
assert 'forced_login_method="chatgpt"' in sys.argv
assert 'shell_tool' in sys.argv
marker = pathlib.Path(sys.argv[0]).with_name('mock-state')
project_mode=False


def send(message):
    print(json.dumps(message), flush=True)


for line in sys.stdin:
    request = json.loads(line)
    if 'id' not in request:
        continue
    method = request['method']
    params = request.get('params', {})
    state = marker.read_text()
    result = {}
    if method == 'account/read':
        result = {'account': {'type': 'chatgpt', 'planType': 'plus'} if state != 'logged_out' else None}
    elif method == 'account/login/start':
        assert params == {'type': 'chatgptDeviceCode'}
        result = {'type': 'chatgptDeviceCode', 'userCode': 'ABCD-4321', 'loginId': 'login1',
                  'verificationUrl': 'https://auth.openai.com/codex/device'}
    elif method == 'account/logout':
        marker.write_text('logged_out')
    elif method == 'account/rateLimits/read':
        result = {'rateLimits': {'primary': {'usedPercent': 100 if state == 'quota' else 5},
                                 'credits': {'hasCredits': state == 'credits', 'unlimited': False}}}
    elif method == 'model/list':
        result = {'data': [{'model': 'mock-model', 'displayName': 'Mock Coding',
                            'supportedReasoningEfforts': [{'reasoningEffort': 'medium'}]}]}
    elif method == 'thread/start':
        assert state == 'ready'
        assert params['sandbox'] == 'read-only' and params['ephemeral']
        assert params['allowProviderModelFallback'] == False
        assert pathlib.Path(params['cwd']).is_dir()
        project_mode=bool(params.get('dynamicTools'))
        result = {'thread': {'id': 'room'}}
    elif method == 'turn/start':
        assert params['effort'] == 'medium'
        result = {'turn': {'id': 'turn1'}}
    elif method not in ('initialize', 'thread/unsubscribe', 'turn/interrupt'):
        raise AssertionError(method)
    send({'id': request['id'], 'result': result})
    if method == 'turn/start':
        base = {'threadId': 'room', 'turnId': 'turn1'}
        if project_mode:
            send({'id':'test-tool','method':'item/tool/call','params':{**base,'tool':'stage_project',
                  'arguments':{'files':{'bot.cpp':'int main(){}','policy.hpp':'#pragma once'}}}})
            assert json.loads(sys.stdin.readline())['result']['success']
        send({'method': 'item/completed',
              'params': {**base, 'item': {'type': 'agentMessage', 'text': 'int main(){}'}}})
        send({'method': 'thread/tokenUsage/updated',
              'params': {**base, 'tokenUsage': {'total': {'inputTokens': 30, 'outputTokens': 6}}}})
        send({'method': 'turn/completed',
              'params': {'threadId': 'room', 'turn': {'id': 'turn1', 'status': 'completed'}}})
"""


async def test_private_runner_protocol_without_network(tmp_path, monkeypatch):
    app = tmp_path / 'mock-codex'
    app.write_text('#!' + sys.executable + '\n' + MOCK_APP_SERVER)
    app.chmod(0o700)
    marker = tmp_path / 'mock-state'
    marker.write_text('logged_out')
    path = tmp_path / 'control.sock'
    monkeypatch.setenv(codex_link.SOCKET, str(path))
    monkeypatch.setenv('ARENA_CODEX_WORK', str(tmp_path / 'work'))
    script = Path('arena/codex_runner.py').resolve()
    proc = await asyncio.create_subprocess_exec(sys.executable, str(script), str(app), str(path))
    try:
        async with asyncio.timeout(8):
            while not path.is_socket() or path.stat().st_mode & 0o777 != 0o660:
                await asyncio.sleep(.04)
        assert (await codex_link.request('status'))['state'] == 'not_connected'
        login = await codex_link.request('login')
        assert set(login) == {'url', 'code'}
        assert login['url'] == 'https://auth.openai.com/codex/device'
        assert (await codex_link.request('status'))['login_pending']
        marker.write_text('ready')
        assert (await codex_link.request('status'))['state'] == 'ready'
        assert (await codex_link.request('models'))['models'][0]['efforts'] == ['medium']
        args = dict(model='mock-model', effort='medium')
        with pytest.raises(codex_link.CodexError) as invalid:
            await codex_link.request('check', model='unavailable-model', effort='medium')
        assert invalid.value.code == 'model'
        assert await codex_link.request('generate', **args, prompt='test', instructions='输出源码',
                                        max_tokens=128, turn_timeout=4) == {
            'source': 'int main(){}', 'input_tokens': 30, 'output_tokens': 6,
        }
        notices=[]
        async def notice(event):
            notices.append(event)
        staged=await codex_link.request('generate', **args, prompt='{"check": null}', instructions='提交项目',
                    project=True,stream=True,max_tokens=128,turn_timeout=4,on_event=notice)
        assert 'policy.hpp' in staged['source']
        assert notices==[{'type':'stage_project','status':'completed'}]
        for state, reason in [('quota', 'quota'), ('credits', 'credits')]:
            marker.write_text(state)
            with pytest.raises(codex_link.CodexError) as stopped:
                await codex_link.request('generate', **args)
            assert stopped.value.code == reason and not stopped.value.attempted
        assert await codex_link.request('logout') == {'state': 'not_connected'}
    finally:
        proc.terminate()
        await proc.wait()


async def test_admin_guards_codex_and_resume_preserve_history(api_client, monkeypatch):
    client, node = api_client
    headers = {'Origin': ORIGIN}
    route = '/api/admin/codex/'
    called = []
    exhausted = True

    async def fake_request(action, **values):
        called.append(action)
        if action == 'login':
            return {'url': 'https://auth.openai.com/codex/device', 'code': 'MOCK-TEMP'}
        if action == 'check' and exhausted:
            raise codex_link.CodexError('quota')
        if action == 'generate':
            return {'source': 'int main(){}', 'input_tokens': 30, 'output_tokens': 6}
        return {'state': 'ready', 'windows': []}

    monkeypatch.setenv(codex_link.SOCKET, '/tmp/unit-test-codex.sock')
    monkeypatch.setattr(codex_link, 'request', fake_request)
    assert client.post(route+'login', json={}).status_code == 403
    assert client.post(route+'login', json={}, headers={**headers, 'Host': 'public.example'}).status_code == 403
    assert client.post(route+'logout', json={}, headers=headers).status_code == 422
    assert called == []
    response = client.post(route+'login', json={}, headers=headers)
    assert response.status_code == 200 and response.json()['code'] == 'MOCK-TEMP'
    assert 'no-store' == response.headers['cache-control']
    with db.connect() as conn:
        record = conn.execute("SELECT after FROM audit WHERE operation='codex.login'").fetchone()
        assert record['after'] == {'action': 'login'}
    add_model(client, 'codex-team')
    call(client, 'model.provider', {'id': 'codex-team', 'service': codex_link.SERVICE,
                                   'provider_model': 'mock-model', 'provider_effort': 'medium'})
    batch = call(client, 'generation.add', {'name': '授权渠道验收', 'models': ['codex-team'], 'max_calls': 1,
                                            'opens_at': datetime.now(timezone.utc).isoformat()})
    with db.connect() as conn:
        row = generation.claim(conn)
    assert row['provider_effort'] == 'medium' and row['batch_id'] == batch['id']
    await generation.run_session(None, {}, row)
    assert called == ['login', 'check']
    with db.connect() as conn:
        saved = conn.execute('SELECT status,calls,error FROM generation_run').fetchone()
        assert saved == {'status': 'paused', 'calls': 0, 'error': 'ChatGPT 额度已用完'}
        assert generation.claim(conn) is None
    assert call(client, 'generation.resume', {'id': row['id']})['status'] == 'queued'
    with db.connect() as conn:
        resumed = generation.claim(conn)
    assert resumed['id'] == row['id']
    exhausted = False
    processing = asyncio.create_task(generation.run_session(None, {}, resumed))
    try:
        async with asyncio.timeout(5):
            while True:
                with db.connect() as conn:
                    pending=conn.execute('SELECT build_id FROM generation_run WHERE id=%s',(row['id'],)).fetchone()
                if pending['build_id']:
                    break
                await asyncio.sleep(.03)
        build = claim(client, node, 'build')
        assert build is not None
        with db.connect() as conn:
            saved = conn.execute('SELECT build_id,calls,input_tokens,output_tokens FROM generation_run').fetchone()
        assert saved == {'build_id': build['target'], 'calls': 1, 'input_tokens': 30, 'output_tokens': 6}
    finally:
        processing.cancel()
        await asyncio.gather(processing, return_exceptions=True)


def test_register_codex_model_by_catalog_selection(api_client):
    client, _ = api_client
    data = {'provider_model': 'catalog-sol', 'name': 'Catalog Sol'}
    created = call(client, 'model.register_codex', data)
    same = call(client, 'model.register_codex', {**data, 'name': 'Changed display name'})
    assert same == created and created['service'] == codex_link.SERVICE
    assert created['provider_effort'] is None and created['name'] == 'Catalog Sol'
    model = client.get('/api/models/' + created['id']).json()
    assert model['model']['version'] == 'catalog-sol' and model['seat'] is None

    add_model(client, 'existing-team')
    existing = call(client, 'model.provider', {'id': 'existing-team', 'service': codex_link.SERVICE,
                                               'provider_model': 'existing-model', 'provider_effort': 'medium'})
    assert call(client, 'model.register_codex', {'provider_model': 'existing-model', 'name': 'From catalog'}) == existing
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) AS n FROM model').fetchone()['n'] == 2
        assert conn.execute('SELECT count(*) AS n FROM model_version').fetchone()['n'] == 2
