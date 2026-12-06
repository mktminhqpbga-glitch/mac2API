"""Offline Gemini Web2API contract tests. All HTTP and content calls use fakes."""
from __future__ import annotations

import asyncio
import base64
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=='
)
COOKIE = 'gemini_fixture_cookie_123456789'


class FakeImage:
    async def save(self, path, filename='output.png', verbose=False):
        saved = Path(path) / filename
        saved.write_bytes(PNG)
        return str(saved)


class FakeGemini:
    started = 0
    generated = 0
    streams = 0
    received_files = []
    proxies = []
    fail_after_send = False

    def __init__(self, psid, psidts, proxy=None):
        assert psid == COOKIE
        self.proxies.append(proxy)

    async def init(self, **kwargs):
        type(self).started += 1

    async def generate_content(self, prompt, files=None):
        type(self).generated += 1
        type(self).received_files.append([Path(x).suffix for x in (files or [])])
        if self.fail_after_send:
            raise ConnectionError('private_secret_cookie_should_never_be_seen')
        if 'ẢNH' in prompt:
            return SimpleNamespace(text='', images=[FakeImage()])
        return SimpleNamespace(text='Xin chào từ Gemini giả lập')

    async def generate_content_stream(self, prompt, files=None):
        type(self).streams += 1
        yield SimpleNamespace(text_delta='Xin chào')
        yield SimpleNamespace(text_delta=' từ Gemini')

    async def close(self):
        pass


async def run():
    with tempfile.TemporaryDirectory(prefix='mac2api-gemini-web-mock-') as root:
        os.environ['MUSE2API_HOME'] = root
        os.environ['MUSE2API_KEY'] = 'fixture-admin-key'
        import app
        from gemini_web_http import GeminiWebHTTP

        app.gemini_web_http = GeminiWebHTTP(app.CFG.data_dir, client_factory=FakeGemini)
        admin = {'Authorization': 'Bearer fixture-admin-key'}
        key = app.store.create_client('Gemini offline', ['gemini-web'], rules={
            'gemini-web/text': {'accounts': ['ext-gemini-web-example']},
            'gemini-web/image': {'accounts': ['ext-gemini-web-example']},
        })
        client = {'Authorization': 'Bearer ' + key['api_key']}

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app),
                                     base_url='http://127.0.0.1:18610') as http:
            assert (await http.get('/admin/gemini-http')).status_code == 401
            assert (await http.post('/admin/gemini-http/accounts', json={
                'label':'bad', 'psid':COOKIE})).status_code == 401
            added = await http.post('/admin/gemini-http/accounts', headers=admin, json={
                'label': 'Gemini thử nghiệm', 'psid': COOKIE, 'psidts': 'fixture_second_cookie_12345',
                'proxy':'http://demo:password@127.0.0.1:8899'})
            assert added.status_code == 200, added.text
            aid = added.json()['id']
            assert COOKIE not in added.text and 'password' not in added.text
            account_file = Path(app.CFG.data_dir) / 'gemini-web-http-accounts.json'
            assert account_file.is_file() and account_file.stat().st_mode & 0o777 == 0o600
            assert COOKIE not in account_file.read_text()
            key_file = Path(app.CFG.data_dir) / 'gemini-web-http.key'
            assert key_file.is_file() and key_file.stat().st_mode & 0o777 == 0o600
            status = await http.get('/admin/gemini-http', headers=admin)
            assert status.status_code == 200 and status.json()['accounts'][0]['has_proxy']
            assert COOKIE not in status.text and 'password' not in status.text
            assert status.json()['accounts'][0]['state'] == 'unverified'

            # Auth preflight is explicitly triggered and must never generate content.
            checked = await http.post(f'/admin/gemini-http/accounts/{aid}/check', headers=admin)
            assert checked.status_code == 200, checked.text
            assert checked.json()['state'] == 'verified' and FakeGemini.generated == 0
            activated = await http.post('/admin/gemini-http/activate', headers=admin)
            assert activated.status_code == 200, activated.text
            assert activated.json()['client_grants_updated'] == 1
            assert app._default_web_connection('gemini-web') == 'http'
            rules = app.store.get_client(key['id'])['rules']
            assert rules['gemini-web/text']['accounts'] == [app.gemini_web_http.account_id]
            assert rules['gemini-web/image']['accounts'] == [app.gemini_web_http.account_id]
            models = await http.get('/gemini/v1/models', headers=client)
            assert models.status_code == 200
            assert {m['id'] for m in models.json()['data']} >= {'gemini-web/text','gemini-web/image'}

            text_result = await http.post('/gemini/v1/chat/completions', headers=client, json={
                'model':'gemini-web/text', 'messages':[{'role':'user','content':'Xin chào'}]})
            assert text_result.status_code == 200, text_result.text
            assert 'Gemini giả lập' in text_result.text
            stream_result = await http.post('/v1/chat/completions', headers=client, json={
                'model':'gemini-web/text', 'messages':[{'role':'user','content':'Chào'}], 'stream':True})
            assert stream_result.status_code == 200 and 'data: [DONE]' in stream_result.text
            assert 'Xin chào' in stream_result.text and FakeGemini.streams == 1

            imgdata = 'data:image/png;base64,' + base64.b64encode(PNG).decode()
            generated = await http.post('/gemini/v1/images/generations', headers=client, json={
                'model':'gemini-web/image', 'prompt':'ẢNH thử nghiệm', 'images':[imgdata],
                'response_format':'b64_json'})
            assert generated.status_code == 200, generated.text
            assert base64.b64decode(generated.json()['data'][0]['b64_json']) == PNG
            assert FakeGemini.received_files[-1] == ['.png']

            edited = await http.post('/v1/images/edits', headers=client, json={
                'model':'gemini-web/image', 'prompt':'ẢNH chỉnh sửa', 'image':imgdata,
                'response_format':'b64_json'})
            assert edited.status_code == 200, edited.text
            assert base64.b64decode(edited.json()['data'][0]['b64_json']) == PNG
            scoped_edit = await http.post('/gemini/v1/images/edits', headers=client, json={
                'prompt':'ẢNH chỉnh sửa theo đường dẫn Gemini', 'image':imgdata,
                'response_format':'b64_json'})
            assert scoped_edit.status_code == 200, scoped_edit.text

            request = {'model':'gemini-web/image','prompt':'ẢNH bất đồng bộ'}
            idempotency = {**client, 'Idempotency-Key':'gemini-test-request-001'}
            submitted = await http.post('/v1/images/tasks', headers=idempotency, json=request)
            replayed = await http.post('/v1/images/tasks', headers=idempotency, json=request)
            assert submitted.status_code == replayed.status_code == 202
            assert submitted.json()['id'] == replayed.json()['id']
            task_id = submitted.json()['id']
            for _ in range(90):
                result = await http.get('/v1/images/tasks/' + task_id, headers=client)
                if result.json().get('status') in ('completed','failed','interrupted'):
                    break
                await asyncio.sleep(0.03)
            assert result.status_code == 200 and result.json()['status'] == 'completed', result.text

            video = await http.post('/v1/videos', headers=client, json={
                'model':'gemini-web/video','prompt':'Không tạo video thật', 'image':imgdata})
            assert video.status_code == 501 and 'GEMINI_WEB_VIDEO_UNSUPPORTED' in video.text
            veo_alias = await http.post('/v1/videos', headers=admin, json={
                'model':'veo-3.1','prompt':'Không thể chuyển sang Muse'})
            assert veo_alias.status_code == 501
            scoped_video = await http.post('/gemini/v1/videos', headers=client, json={
                'prompt':'Không tạo video thật'})
            assert scoped_video.status_code == 501
            unsupported_image = await http.post('/v1/images/generations', headers=admin, json={
                'model':'gemini-2.5-flash-image', 'prompt':'Không chuyển Muse'})
            assert unsupported_image.status_code == 400
            unsupported_text = await http.post('/v1/chat/completions', headers=admin, json={
                'model':'gemini-2.5-flash', 'messages':[{'role':'user','content':'Không chuyển Muse'}]})
            assert unsupported_text.status_code == 400

            second = await http.post('/admin/gemini-http/accounts', headers=admin, json={
                'label':'Gemini thứ hai', 'psid':COOKIE,
                'proxy':'socks5://127.0.0.1:19090'})
            assert second.status_code == 200
            second_id = second.json()['id']
            assert (await http.post(f'/admin/gemini-http/accounts/{second_id}/check',
                                    headers=admin)).status_code == 200
            app.gemini_web_http._cursor = 0  # verify both accounts selected in turn
            for _ in range(2):
                reply = await http.post('/v1/chat/completions', headers=client, json={
                    'model':'gemini-web/text', 'messages':[{'role':'user','content':'Kiểm tra đa tài khoản'}]})
                assert reply.status_code == 200
            assert FakeGemini.proxies[-2:] == [
                'http://demo:password@127.0.0.1:8899', 'socks5://127.0.0.1:19090']
            assert (await http.delete(f'/admin/gemini-http/accounts/{second_id}',
                                      headers=admin)).status_code == 200

            before = FakeGemini.generated
            FakeGemini.fail_after_send = True
            failed = await http.post('/v1/chat/completions', headers=client, json={
                'model':'gemini-web/text', 'messages':[{'role':'user','content':'Kiểm tra lỗi'}]})
            assert failed.status_code == 502 and 'DELIVERY_UNKNOWN' in failed.text
            assert 'private_secret_cookie' not in failed.text
            assert FakeGemini.generated == before + 1  # never resubmit after uncertain result
            FakeGemini.fail_after_send = False

            disconnected = await http.post(f'/admin/gemini-http/accounts/{aid}/disconnect', headers=admin)
            assert disconnected.status_code == 200 and disconnected.json()['state'] == 'disconnected'
            assert COOKIE not in account_file.read_text()
            unavailable = await http.post('/v1/chat/completions', headers=client, json={
                'model':'gemini-web/text','messages':[{'role':'user','content':'Không fallback'}]})
            assert unavailable.status_code == 503
            removed = await http.delete(f'/admin/gemini-http/accounts/{aid}', headers=admin)
            assert removed.status_code == 200 and removed.json()['removed']

    print('Gemini Web2API HTTP mock integration passed')


if __name__ == '__main__':
    asyncio.run(run())
