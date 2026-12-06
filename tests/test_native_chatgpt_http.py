"""OAuth and native ChatGPT text integration tests; all upstream calls are mocks."""
from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit, urlencode
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
import jwt
import httpx
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def b64u(n):
    return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, 'big')).decode().rstrip('=')


async def run():
    with tempfile.TemporaryDirectory(prefix='mac2api-oauth-offline-') as temp:
        os.environ['MUSE2API_HOME'] = temp
        os.environ['MUSE2API_KEY'] = 'offline-admin'
        # Isolate the user's real Codex CLI credential store. This test only
        # covers OSS text OAuth; it must not see real Codex image readiness.
        os.environ['CODEX_HOME'] = str(Path(temp) / 'codex-no-login')
        import app
        from chatgpt_native_auth import NativeChatGPTAccounts
        from chatgpt_native_backend import NativeChatGPTBackend

        auth = NativeChatGPTAccounts(Path(temp) / 'data')
        backend = NativeChatGPTBackend(auth)
        app.native_chatgpt_accounts = auth
        app.native_chatgpt = backend
        admin = {'Authorization': 'Bearer offline-admin'}
        rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pub = rsa_key.public_key().public_numbers()
        jwks = {'keys': [{'kty': 'RSA', 'kid': 'test-key', 'alg': 'RS256',
                          'n': b64u(pub.n), 'e': b64u(pub.e), 'use': 'sig'}]}
        auth_context = {'nonce': '', 'client_id': 'oaiapp_fixture', 'granted': True,
                        'access': 'oauth-offline-token-' + 'x' * 50}
        requests = []

        def upstream(request: httpx.Request):
            requests.append((request.method, request.url.host, request.url.path))
            if request.url.path == '/api/accounts/oauth/token':
                body = parse_qs(request.content.decode())
                assert body['grant_type'] == ['authorization_code']
                assert body['client_id'] == [auth_context['client_id']]
                assert body['resource'] == ['https://api.openai.com/v1']
                assert body['redirect_uri'] == [auth.REDIRECT_URI]
                now = int(time.time())
                id_token = jwt.encode({'iss': 'https://auth.openai.com', 'sub': 'fixture-sub',
                                       'aud': auth_context['client_id'], 'exp': now + 3600,
                                       'iat': now, 'nonce': auth_context['nonce'],
                                       'email': 'fixture@example.com'}, rsa_key,
                                      algorithm='RS256', headers={'kid': 'test-key'})
                scope = ('openid email offline_access resource.invoke chatgpt.tokens.use.direct'
                         if auth_context['granted'] else 'openid email')
                return httpx.Response(200, json={'access_token': auth_context['access'],
                                                  'refresh_token': 'refresh-fixture',
                                                  'expires_in': 3600, 'id_token': id_token,
                                                  'scope': scope, 'token_type': 'Bearer'})
            if request.url.path.endswith('/jwks.json'):
                return httpx.Response(200, json=jwks)
            if request.url.path == '/v1/models':
                assert request.method == 'GET'
                return httpx.Response(200, json={'models': [{'slug': 'gpt-6.1-sol',
                                                              'display_name': 'GPT-6.1 Sol',
                                                              'visibility': 'list'}]})
            assert request.url.path == '/v1/responses', request.url.path
            assert request.method == 'POST'
            assert request.headers['authorization'] == 'Bearer ' + auth_context['access']
            body = json.loads(request.content)
            assert body['model'] == 'gpt-6.1-sol'
            assert body['stream'] is True and body['store'] is False
            assert body.get('instructions') == 'Trả lời tiếng Việt'
            assert body['input'] == [{'role': 'user', 'content': 'hello'}]
            assert 'tools' not in body and 'prompt' not in body
            raw = ''.join('data: ' + json.dumps(ev) + '\n\n' for ev in (
                {'type': 'response.output_text.delta', 'delta': 'xin chào'},
                {'type': 'response.completed', 'response': {'output': []}},
            ))
            return httpx.Response(200, text=raw,
                                  headers={'content-type': 'text/event-stream'})

        transport = httpx.MockTransport(upstream)
        real_async = httpx.AsyncClient

        def mock_async(**kwargs):
            return real_async(transport=transport, **kwargs)

        async with real_async(transport=httpx.ASGITransport(app=app.app, client=('127.0.0.1', 123)),
                              base_url='http://127.0.0.1:18610') as client:
            assert (await client.post('/admin/chatgpt-native/oauth/start', json={})).status_code == 401
            assert (await client.post('/admin/chatgpt-native/activate', headers=admin)).status_code == 409
            start = (await client.post('/admin/chatgpt-native/oauth/start', headers=admin,
                                       json={})).json()
            p = parse_qs(urlsplit(start['authorize_url']).query)
            assert p['client_id'] == ['dynamic_agent_client']
            assert p['agent_name_hint'] == ['mac2API']
            assert p['resource'] == ['https://api.openai.com/v1']
            assert p['redirect_uri'] == [auth.REDIRECT_URI]
            assert 'chatgpt.tokens.use.direct' in p['scope'][0]
            assert p['ext_agent_host_id'][0].startswith('urn:uuid:')
            assert p['code_challenge_method'] == ['S256']
            auth_context['nonce'] = p['nonce'][0]
            assert (await client.get('/admin/chatgpt-native/oauth/status/' + start['session_id'])).status_code == 401
            assert (await client.get('/admin/chatgpt-native/oauth/status/' + start['session_id'],
                                     headers=admin)).json()['status'] == 'pending'
            callback = '/auth/callback?' + urlencode({'code': 'fixture-code', 'state': p['state'][0],
                                                        'client_id': 'oaiapp_fixture'})
            with patch('chatgpt_native_auth.httpx.AsyncClient', mock_async):
                # A wrong state never exchanges the OAuth code.
                invalid = await client.get('/auth/callback?code=foo&state=not-matching')
                assert invalid.status_code == 400 and not requests
                result = await client.get(callback)
            assert result.status_code == 200, result.text
            assert 'fixture-code' not in result.text
            assert (await client.get(callback)).status_code == 400  # no replay
            state = (await client.get('/admin/chatgpt-native/oauth/status/' + start['session_id'],
                                      headers=admin)).json()
            assert state['status'] == 'completed'
            assert auth.ready()
            assert auth.path.stat().st_mode & 0o777 == 0o600
            assert p['ext_agent_host_id'][0] in auth.path.read_text()
            assert auth_context['access'] in auth.path.read_text()
            accounts = (await client.get('/admin/chatgpt-native', headers=admin)).json()
            assert accounts['ready'] and accounts['oauth_available']
            assert auth_context['access'] not in json.dumps(accounts)
            assert accounts['accounts'][0]['model'] == 'gpt-6.1-sol'
            assert accounts['accounts'][0]['plan_enabled'] is True
            before = len(requests)
            r = await client.post('/admin/chatgpt-native/oauth/start', headers=admin,
                                  json={'account_id': accounts['accounts'][0]['id']})
            assert r.status_code == 200
            returning = parse_qs(urlsplit(r.json()['authorize_url']).query)
            assert returning['client_id'] == ['oaiapp_fixture']
            assert 'agent_name_hint' not in returning
            assert returning['ext_agent_host_id'] == p['ext_agent_host_id']
            assert before == len(requests)  # OAuth start itself never calls upstream
            # A consent refusal does not replace a valid saved credential.
            denied = '/auth/callback?' + urlencode({'error': 'access_denied',
                                                      'state': returning['state'][0]})
            rejected = await client.get(denied)
            assert rejected.status_code == 400 and auth.ready()
            # Only the ChatGPT text grant changes; Gemini and Chrome image remain.
            rules = {'chatgpt/text': {'accounts': ['ext-chatgpt-fixture']},
                     'chatgpt/image': {'accounts': ['ext-chatgpt-fixture']},
                     'gemini-web/text': {'accounts': ['some-gemini-account']}}
            key = app.store.create_client('fixture', ['chatgpt','gemini-web'], rules=rules)
            activated = await client.post('/admin/chatgpt-native/activate', headers=admin)
            assert activated.status_code == 200
            after = app.store.get_client(key['id'])['rules']
            assert after['chatgpt/text']['accounts'] == [backend.account_id]
            assert after['chatgpt/image']['accounts'] == ['ext-chatgpt-fixture']
            assert after['gemini-web/text']['accounts'] == ['some-gemini-account']
            assert app._select_web_gateway('chatgpt', kind='text') is backend
            assert app._select_web_gateway('chatgpt', kind='image') is None
            sent = []
            with patch('chatgpt_native_backend.httpx.AsyncClient', mock_async):
                r = await backend.chat([{'role':'system','content':'Trả lời tiếng Việt'},
                                        {'role':'user','content':'hello'}], 'hello', False, 10,
                                       before_send=lambda:sent.append('text'))
                assert 'xin chào' in r.body.decode()
                s = await backend.chat([{'role':'system','content':'Trả lời tiếng Việt'},
                                        {'role':'user','content':'hello'}], 'hello', True, 10,
                                       before_send=lambda:sent.append('stream'))
                chunks = b''.join([c.encode() if isinstance(c,str) else c async for c in s.body_iterator])
                assert b'[DONE]' in chunks and b'xin ch' in chunks
                assert sent == ['text','stream']
            try:
                backend.image('cat', 10, before_send=lambda: sent.append('image'))
                raise AssertionError('OAuth image route must be disabled before submission')
            except HTTPException as exc:
                assert exc.status_code == 501 and 'image' not in sent
            assert sum(method == 'POST' for method,_,_ in requests) == 3


if __name__ == '__main__':
    asyncio.run(run())
    print('Native ChatGPT OAuth login and direct text HTTP offline tests passed')
