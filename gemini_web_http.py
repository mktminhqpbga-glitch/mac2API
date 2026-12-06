"""Direct Gemini Web HTTP adapter (experimental, opt-in, no browser).

This module only uses owner-supplied Google session cookies. It never submits
test generations, starts Chrome, retries an unknown delivery or falls back to
another provider. The Web RPC is unofficial and may stop working at any time.
"""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import inspect
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time
from typing import Callable
from uuid import uuid4

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from gemini_image_http import _sniff, GeminiImageHTTPError
from web_providers import MAX_IMAGE_BYTES


class GeminiWebHTTPError(GeminiImageHTTPError):
    pass


def _cookie_ok(value: str, required: bool = True) -> bool:
    return (isinstance(value, str) and (8 <= len(value) <= 8192 if required else len(value) <= 8192)
            and not any(ord(c) < 33 or ord(c) == 127 for c in value) and ';' not in value)


def _safe_error(exc: Exception, *, sent: bool) -> GeminiWebHTTPError:
    """Return fixed Vietnamese errors; never expose cookie, request or proxy URLs."""
    try:
        from gemini_webapi.exceptions import AuthError, UsageLimitExceeded, TemporarilyBlocked
    except ImportError:
        AuthError = UsageLimitExceeded = TemporarilyBlocked = ()
    if isinstance(exc, AuthError):
        return GeminiWebHTTPError('Phiên Gemini hết hạn hoặc Google yêu cầu đăng nhập lại.',
                                  401, 'GEMINI_SESSION_EXPIRED')
    if isinstance(exc, UsageLimitExceeded):
        return GeminiWebHTTPError('Gemini thông báo đã hết lượt sử dụng tài khoản.',
                                  429, 'GEMINI_QUOTA_EXHAUSTED')
    if isinstance(exc, TemporarilyBlocked):
        return GeminiWebHTTPError('Google tạm hạn chế phiên hoặc địa chỉ mạng.',
                                  403, 'GEMINI_ACCESS_RESTRICTED')
    code = getattr(exc, 'status_code', None)
    if code is None:
        code = getattr(getattr(exc, 'response', None), 'status_code', None)
    if code in (401, 403):
        return GeminiWebHTTPError('Phiên Gemini bị từ chối hoặc đã hết hạn. Hãy kết nối lại.', 401, 'GEMINI_SESSION_EXPIRED')
    if code == 429:
        return GeminiWebHTTPError('Gemini đã báo hết hạn mức hoặc giới hạn tần suất.', 429, 'GEMINI_QUOTA_EXHAUSTED')
    if isinstance(exc, HTTPException) and isinstance(exc.detail, dict):
        return GeminiWebHTTPError(str(exc.detail.get('message') or 'Gemini không thể xử lý yêu cầu.'),
                                  exc.status_code, str(exc.detail.get('code') or 'GEMINI_WEB_ERROR'))
    if sent:
        return GeminiWebHTTPError('Chưa rõ kết quả sau khi gửi Gemini. Không tự động gửi lại.', 502, 'DELIVERY_UNKNOWN')
    return GeminiWebHTTPError('Chưa kết nối được Gemini Web HTTP. Yêu cầu chưa được gửi.', 503,
                              'GEMINI_HTTP_UNAVAILABLE')


def _single_send_client_type():
    """The upstream _generate decorator retries POST after network failures.

    Bypass just that decorator for our per-request client; fail closed if a
    future upstream version no longer exposes the unwrapped generator.
    """
    # The optional browser-cookie3 package makes upstream initialization read
    # browser storage. Fail closed to keep authentication explicitly opt-in.
    if importlib.util.find_spec('browser_cookie3') is not None:
        raise GeminiWebHTTPError('Đã phát hiện bộ tự đọc cookie Chrome. Hãy dùng phiên Gemini nhập thủ công.',
                                 503, 'GEMINI_BROWSER_COOKIE_PLUGIN_UNSAFE')
    try:
        from gemini_webapi import GeminiClient
    except ImportError:
        raise GeminiWebHTTPError('Chưa cài gemini-webapi.', 503, 'GEMINI_DEPENDENCY_MISSING') from None
    original = getattr(getattr(GeminiClient, '_generate', None), '__wrapped__', None)
    if not inspect.isasyncgenfunction(original):
        raise GeminiWebHTTPError('Phiên bản gemini-webapi chưa xác nhận chống gửi trùng.', 503,
                                 'GEMINI_LIBRARY_UNSAFE')

    class SingleSendGeminiClient(GeminiClient):
        async def _generate(self, *args, **kwargs):
            async for part in original(self, *args, **kwargs):
                yield part

    return SingleSendGeminiClient


class GeminiWebHTTP:
    provider = 'gemini-web'
    account_id = 'gemini-web:http-pool'
    label = 'Gemini Web HTTP'

    def __init__(self, data_dir, *, client_factory: Callable | None = None):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / 'gemini-web-http-accounts.json'
        self.key_path = self.data_dir / 'gemini-web-http.key'
        self._lock = threading.RLock()
        self._busy: set[str] = set()
        self._cursor = 0
        self._client_factory = client_factory

    def _cipher(self, *, create=False):
        # The machine-local 0600 key protects copied account exports; access to
        # both key and data still requires the same trusted macOS user.
        from cryptography.fernet import Fernet
        if create and not self.key_path.exists():
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            flags |= getattr(os, 'O_NOFOLLOW', 0)
            try:
                fd = os.open(self.key_path, flags, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, 'wb') as out:
                    out.write(Fernet.generate_key())
                    out.flush()
                    os.fsync(out.fileno())
        try:
            info = self.key_path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_size > 128):
                raise ValueError('unsafe key file')
            return Fernet(self.key_path.read_bytes())
        except (OSError, ValueError):
            raise GeminiWebHTTPError('Khóa bảo vệ tài khoản Gemini không hợp lệ.', 503,
                                     'GEMINI_ACCOUNT_STORE_LOCKED') from None

    def _read(self):
        try:
            meta = self.path.lstat()
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                    or meta.st_mode & 0o077 or meta.st_size > 128 * 1024):
                raise GeminiWebHTTPError('Kho tài khoản Gemini không an toàn.', 503)
            obj = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(obj, dict) and isinstance(obj.get('accounts'), list):
                records = [x.copy() for x in obj['accounts'] if isinstance(x, dict)]
                if records:
                    if any('auth_ciphertext' not in x for x in records):
                        raise GeminiWebHTTPError('Kho Gemini thiếu dữ liệu phiên được bảo vệ.', 503,
                                                 'GEMINI_ACCOUNT_STORE_LOCKED')
                    cipher = self._cipher()
                    for account in records:
                        if 'auth_ciphertext' in account:
                            try:
                                creds = json.loads(cipher.decrypt(account.pop('auth_ciphertext').encode()))
                                account['psid'] = creds['psid']
                                account['psidts'] = creds.get('psidts') or ''
                                account['proxy'] = creds.get('proxy') or ''
                            except Exception:
                                raise GeminiWebHTTPError('Không giải mã được phiên Gemini đã lưu.', 503,
                                                         'GEMINI_ACCOUNT_STORE_LOCKED') from None
                return records
            raise GeminiWebHTTPError('Kho tài khoản Gemini không hợp lệ.', 503)
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError):
            raise GeminiWebHTTPError('Không đọc được kho tài khoản Gemini.', 503) from None

    def _write(self, accounts):
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Do not chmod shared data_dir: it may be in use by other providers.
        cipher = self._cipher(create=True)
        sealed = []
        for account in accounts:
            item = account.copy()
            secrets = {key: item.pop(key, '') for key in ('psid', 'psidts', 'proxy')}
            item['auth_ciphertext'] = cipher.encrypt(json.dumps(secrets, ensure_ascii=False).encode()).decode()
            sealed.append(item)
        fd, tmp = tempfile.mkstemp(prefix='.gemini-web-', dir=self.data_dir)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as out:
                json.dump({'accounts': sealed}, out, ensure_ascii=False)
                out.flush()
                os.fsync(out.fileno())
            if self.path.is_symlink():
                raise GeminiWebHTTPError('Đường dẫn lưu tài khoản không an toàn.', 409)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    @staticmethod
    def _public(account):
        return {key: account.get(key) for key in
                ('id', 'label', 'enabled', 'state', 'last_checked_at', 'created_at', 'updated_at',
                 'last_error_code', 'last_error_at')}
        # No cookies, proxy password or raw upstream responses in public data.

    def list_accounts(self):
        with self._lock:
            return [{**self._public(a), 'has_proxy': bool(a.get('proxy'))} for a in self._read()]

    def status(self):
        accounts = self.list_accounts()
        package = self._client_factory is not None or importlib.util.find_spec('gemini_webapi') is not None
        active = sum(1 for a in accounts if a['enabled'] and a['state'] == 'verified')
        return {'provider': self.provider, 'mode': 'http', 'account_id': self.account_id,
                'label': self.label, 'configured': bool(accounts), 'ready': bool(active and package),
                'text_ready': bool(active and package), 'image_ready': bool(active and package),
                'video_ready': False, 'verified_live_image': False, 'verified_live_video': False,
                'requires_chrome': False, 'browser_required': False, 'requires_api_key': False,
                'dependency_available': package, 'accounts': accounts,
                'reason': 'dependency_missing' if not package else 'session_unverified' if not active else 'ready'}

    def add_account(self, label, psid, psidts='', proxy=''):
        if not _cookie_ok(psid) or not _cookie_ok(psidts, required=False):
            raise GeminiWebHTTPError('Cookie Gemini không hợp lệ.', 400, 'GEMINI_INVALID_COOKIE')
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= 80:
            raise GeminiWebHTTPError('Tên tài khoản cần có từ 1 đến 80 ký tự.', 400)
        self._validate_proxy(proxy)
        now = int(time.time())
        item = {'id': 'gemini-http-' + uuid4().hex[:16], 'label': label.strip(),
                'psid': psid, 'psidts': psidts, 'proxy': proxy, 'enabled': True,
                'state': 'unverified', 'last_checked_at': None, 'created_at': now, 'updated_at': now,
                'last_error_code': None, 'last_error_at': None}
        with self._lock:
            accounts = self._read()
            accounts.append(item)
            self._write(accounts)
        return self._public(item)

    @staticmethod
    def _validate_proxy(proxy):
        if not isinstance(proxy, str) or len(proxy) > 1024 or (proxy and not re.fullmatch(
                r'(?:https?|socks5h?)://[^\s/@]+(?::[^\s/@]*)?@?[^\s/]+', proxy)):
            raise GeminiWebHTTPError('Proxy phải là URL HTTP(S)/SOCKS5 hợp lệ.', 400)

    def update_account(self, account_id, *, label=None, proxy=None, enabled=None, psid=None, psidts=None):
        with self._lock:
            accounts = self._read()
            entry = next((a for a in accounts if a.get('id') == account_id), None)
            if entry is None:
                raise GeminiWebHTTPError('Không tìm thấy tài khoản Gemini.', 404)
            if account_id in self._busy:
                raise GeminiWebHTTPError('Tài khoản đang chạy tác vụ.', 409)
            if label is not None:
                if not isinstance(label, str) or not 1 <= len(label.strip()) <= 80:
                    raise GeminiWebHTTPError('Tên tài khoản không hợp lệ.', 400)
                entry['label'] = label.strip()
            if proxy is not None:
                self._validate_proxy(proxy)
                entry['proxy'] = proxy
            if enabled is not None:
                entry['enabled'] = bool(enabled)
            if psid is not None:
                if not _cookie_ok(psid) or not _cookie_ok(psidts or '', required=False):
                    raise GeminiWebHTTPError('Cookie Gemini không hợp lệ.', 400)
                entry.update(psid=psid, psidts=psidts or '', enabled=True, state='unverified',
                             last_checked_at=None, last_error_code=None, last_error_at=None)
            entry['updated_at'] = int(time.time())
            self._write(accounts)
            return self._public(entry)

    def delete_account(self, account_id):
        with self._lock:
            if account_id in self._busy:
                raise GeminiWebHTTPError('Tài khoản đang chạy tác vụ.', 409)
            accounts = self._read()
            remaining = [a for a in accounts if a.get('id') != account_id]
            if len(remaining) == len(accounts):
                raise GeminiWebHTTPError('Không tìm thấy tài khoản Gemini.', 404)
            self._write(remaining)
        return {'removed': True, 'account_id': account_id}

    def disconnect_account(self, account_id):
        with self._lock:
            if account_id in self._busy:
                raise GeminiWebHTTPError('Tài khoản đang chạy tác vụ.', 409)
            accounts = self._read()
            item = next((a for a in accounts if a.get('id') == account_id), None)
            if item is None:
                raise GeminiWebHTTPError('Không tìm thấy tài khoản Gemini.', 404)
            item.pop('psid', None)
            item.pop('psidts', None)
            item.update(state='disconnected', enabled=False, updated_at=int(time.time()))
            self._write(accounts)
            return self._public(item)

    def _mark(self, account_id, state, error_code=None):
        with self._lock:
            accounts = self._read()
            for account in accounts:
                if account.get('id') == account_id:
                    account['state'] = state
                    account['last_checked_at'] = int(time.time())
                    account['last_error_code'] = error_code
                    account['last_error_at'] = int(time.time()) if error_code else None
                    self._write(accounts)
                    break

    def _client(self, account):
        klass = self._client_factory or _single_send_client_type()
        return klass(account['psid'], account.get('psidts') or None,
                     proxy=account.get('proxy') or None)

    def _acquire(self):
        with self._lock:
            accounts = [a for a in self._read() if a.get('enabled') and a.get('psid')
                        and a.get('state') == 'verified']
            if not accounts:
                raise GeminiWebHTTPError('Chưa có tài khoản Gemini HTTP có thể sử dụng.', 503, 'GEMINI_NO_ACCOUNT')
            start = self._cursor % len(accounts)
            for offset in range(len(accounts)):
                account = accounts[(start + offset) % len(accounts)]
                if account['id'] not in self._busy:
                    self._busy.add(account['id'])
                    self._cursor = start + offset + 1
                    return account
            raise GeminiWebHTTPError('Các tài khoản Gemini đang bận; không gửi trùng.', 429, 'GEMINI_BUSY')

    def _release(self, account):
        with self._lock:
            self._busy.discard(account['id'])

    async def check(self, account_id):
        """Explicit administrator action: initialize session, never generate content."""
        with self._lock:
            if account_id in self._busy:
                raise GeminiWebHTTPError('Tài khoản đang xử lý tác vụ; kiểm tra sau khi hoàn tất.', 409)
            account = next((a for a in self._read() if a.get('id') == account_id), None)
        if account is None:
            raise GeminiWebHTTPError('Không tìm thấy tài khoản Gemini.', 404)
        if not account.get('psid'):
            raise GeminiWebHTTPError('Hãy kết nối lại tài khoản Gemini.', 409)
        client = self._client(account)
        try:
            await client.init(timeout=20, auto_close=False, auto_refresh=False, verbose=False)
            self._mark(account_id, 'verified')
        except Exception as exc:
            err = _safe_error(exc, sent=False)
            self._mark(account_id, 'expired' if err.status_code == 401 else 'unverified',
                       err.detail.get('code') if isinstance(err.detail, dict) else 'GEMINI_CHECK_FAILED')
            raise err from None
        finally:
            try:
                await client.close()
            except Exception:
                pass
        return next(a for a in self.list_accounts() if a['id'] == account_id)

    async def _generate(self, account, prompt, *, images=None, stream=False, timeout=120, before_send=None):
        client = self._client(account)
        sent = False
        try:
            async with asyncio.timeout(timeout):
                await client.init(timeout=min(30, timeout), auto_close=False, auto_refresh=False, verbose=False)
                if before_send:
                    before_send()
                sent = True
                if stream:
                    async for chunk in client.generate_content_stream(prompt, files=images or None):
                        yield chunk
                else:
                    result = await client.generate_content(prompt, files=images or None)
                    yield result
            self._mark(account['id'], 'verified')
        except Exception as exc:
            error = _safe_error(exc, sent=sent)
            self._mark(account['id'], 'expired' if error.status_code == 401 else 'unverified',
                       error.detail.get('code') if isinstance(error.detail, dict) else 'GEMINI_FAILED')
            raise error from None
        finally:
            try:
                await client.close()
            except Exception:
                pass

    def _input_files(self, refs, folder):
        paths = []
        for ref in refs or []:
            if not isinstance(ref, str) or not ref.startswith('data:image/'):
                raise GeminiWebHTTPError('Chỉ hỗ trợ ảnh tham chiếu đã được xác thực.', 400)
            header, sep, payload = ref.partition(',')
            if not sep or not header.endswith(';base64'):
                raise GeminiWebHTTPError('Ảnh tham chiếu không hợp lệ.', 400)
            try:
                data = base64.b64decode(payload, validate=True)
            except Exception:
                raise GeminiWebHTTPError('Ảnh tham chiếu không đúng định dạng.', 400) from None
            ext = _sniff(data)
            if not ext or len(data) > MAX_IMAGE_BYTES:
                raise GeminiWebHTTPError('Ảnh tham chiếu phải là PNG, JPEG hoặc WebP dưới 20 MiB.', 400)
            path = Path(folder) / (uuid4().hex + ext)
            path.write_bytes(data)
            paths.append(path)
        return paths

    def image(self, prompt, timeout=120, before_send=None, *, references=None):
        if not isinstance(prompt, str) or not prompt.strip():
            raise GeminiWebHTTPError('Hãy nhập mô tả ảnh.', 400)
        if not isinstance(timeout, (int, float)) or not 0 < timeout <= 3600:
            raise GeminiWebHTTPError('Thời gian chờ không hợp lệ.', 400)
        if not self.status()['dependency_available']:
            raise GeminiWebHTTPError('Chưa cài gemini-webapi.', 503)
        account = self._acquire()
        try:
            async def run():
                with tempfile.TemporaryDirectory(prefix='mac2api-gemini-http-') as directory:
                    files = self._input_files(references, directory)
                    instruction = ('Hãy CHỈNH SỬA ảnh tham chiếu theo mô tả sau và trả ảnh mới: '
                                   if files else 'Hãy TẠO MỘT ẢNH MỚI theo mô tả và trả ảnh mới: ') + prompt
                    async for response in self._generate(account, instruction, images=files,
                                                         timeout=timeout, before_send=before_send):
                        try:
                            from gemini_webapi.types.image import GeneratedImage
                        except ImportError:
                            GeneratedImage = type('GeneratedImage', (), {})
                        images = [x for x in (getattr(response, 'images', None) or [])
                                  if isinstance(x, GeneratedImage) or self._client_factory is not None]
                        if not images:
                            raise GeminiWebHTTPError('Gemini không trả ảnh được tạo. Có thể hết lượt hoặc bị từ chối.',
                                                     502, 'GEMINI_IMAGE_NOT_CREATED')
                        try:
                            saved = await images[0].save(path=directory, filename='output.png', verbose=False)
                            output = Path(saved).resolve()
                            if not output.is_relative_to(Path(directory).resolve()):
                                raise ValueError('outside temporary directory')
                            data = output.read_bytes()
                        except Exception:
                            raise GeminiWebHTTPError('Không tải được ảnh Gemini qua HTTP; không gửi lại.',
                                                     502, 'GEMINI_IMAGE_DOWNLOAD_FAILED') from None
                        ext = _sniff(data)
                        if not ext or not data or len(data) > MAX_IMAGE_BYTES:
                            raise GeminiWebHTTPError('Gemini không trả tệp ảnh hợp lệ.', 502)
                        return data, ext
            return asyncio.run(run())
        finally:
            self._release(account)

    async def chat(self, messages, prompt, stream, timeout, *, before_send=None):
        if not isinstance(prompt, str) or not prompt.strip():
            raise GeminiWebHTTPError('Hãy nhập nội dung chat.', 400)
        if not isinstance(timeout, (int, float)) or not 0 < timeout <= 3600:
            raise GeminiWebHTTPError('Thời gian chờ không hợp lệ.', 400)
        if not self.status()['dependency_available']:
            raise GeminiWebHTTPError('Chưa cài gemini-webapi.', 503)
        account = self._acquire()
        cid, timestamp = 'chatcmpl-' + uuid4().hex, int(time.time())

        def chunk(delta, finish=None):
            return {'id': cid, 'object': 'chat.completion.chunk', 'created': timestamp,
                    'model': 'gemini-web/text', 'choices': [{'index': 0, 'delta': delta,
                                                           'finish_reason': finish}]}

        if stream:
            async def generator():
                last = ''
                try:
                    yield 'data: ' + json.dumps(chunk({'role': 'assistant'}), ensure_ascii=False) + '\n\n'
                    async for output in self._generate(account, prompt, stream=True,
                                                       timeout=timeout, before_send=before_send):
                        delta = getattr(output, 'text_delta', None)
                        if delta is None:
                            content = str(getattr(output, 'text', '') or '')
                            delta = content[len(last):] if content.startswith(last) else content
                            last = content
                        if delta:
                            yield 'data: ' + json.dumps(chunk({'content': delta}), ensure_ascii=False) + '\n\n'
                    yield 'data: ' + json.dumps(chunk({}, 'stop'), ensure_ascii=False) + '\n\n'
                except Exception as exc:
                    err = _safe_error(exc, sent=True)
                    yield 'data: ' + json.dumps({'error': err.detail}, ensure_ascii=False) + '\n\n'
                finally:
                    self._release(account)
                yield 'data: [DONE]\n\n'

            return StreamingResponse(generator(), media_type='text/event-stream', headers={
                'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
        try:
            response = None
            async for output in self._generate(account, prompt, timeout=timeout, before_send=before_send):
                response = output
            text = str(getattr(response, 'text', '') or '')
            return {'id': cid, 'object': 'chat.completion', 'created': timestamp,
                    'model': 'gemini-web/text', 'choices': [{'index': 0, 'finish_reason': 'stop',
                        'message': {'role': 'assistant', 'content': text}}],
                    'usage': {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}}
        finally:
            self._release(account)
