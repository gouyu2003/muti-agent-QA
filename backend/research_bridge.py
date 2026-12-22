"""Loopback-only link. The browser sees neither the credential nor draft endpoints."""
import hmac
import os

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from src.evaluation.platform_store import EvaluationFailure
from src.runtime.system_store import fingerprint

HEADER = 'x-maqa-service'
PREFIX = '/api/v1/evaluations'


def authorize(request):
    key = os.environ.get('MAQA_SERVICE_TOKEN')
    if not key or not hmac.compare_digest(request.headers.get(HEADER, '').encode(), key.encode()):
        raise HTTPException(403, '内部服务凭证无效。')


def base(role):
    return f"http://127.0.0.1:{int(os.environ['MAQA_' + role + '_PORT'])}"


class Releases:
    def fetch(self, **params):
        try:
            response = httpx.get(base('APP') + '/internal/releases', params=params,
                headers={HEADER: os.environ['MAQA_SERVICE_TOKEN']}, trust_env=False, timeout=60)
            data = response.json()
            if response.status_code != 200:
                raise EvaluationFailure(data.get('detail', '发布版本读取失败。'), response.status_code)
            return data
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise EvaluationFailure('应用服务不可用，无法读取已发布版本。', 503) from exc

    def list(self):
        return self.fetch()

    def run_snapshot(self, system_id, version):
        snap = self.fetch(system_id=system_id, version=version)
        ref = snap.get('system_ref', {})
        if (ref.get('kind') != 'published' or ref.get('system_id') != system_id or
                ref.get('system_version') != version or fingerprint(snap) != snap.get('config_sha256')):
            raise EvaluationFailure('已发布系统版本或摘要不一致。', 409)
        return snap


def install(app):
    @app.get('/internal/releases', include_in_schema=False)
    def release(request: Request, system_id: str | None = None, version: str | None = None):
        authorize(request)
        store = request.app.state.system_store
        if system_id is None and version is None:
            return [dict(system_id=row['system_id'], versions=[
                dict(name=v['name'], version=v['version']) for v in row['versions']])
                for row in store.list() if row['versions']]
        if not system_id or not version:
            raise HTTPException(422, '请指定系统及已发布版本。')
        return store.run_snapshot(system_id, version)

    @app.api_route(PREFIX + '/{tail:path}', methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD'])
    async def proxy(request: Request, tail: str):
        if not os.environ.get('MAQA_SERVICE_TOKEN'):
            raise HTTPException(503, '科研服务未配置，请使用平台统一启动命令。')
        headers = {k: v for k, v in request.headers.items() if k.lower() in
                   {'accept', 'content-type', 'authorization', 'cookie', 'last-event-id', 'if-none-match'}}
        headers[HEADER] = os.environ['MAQA_SERVICE_TOKEN']
        client = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(None, connect=3))
        try:
            url = base('RESEARCH') + request.scope['raw_path'].decode('ascii')
            if request.url.query:
                url += '?' + request.url.query
            req = client.build_request(request.method, url, headers=headers, content=request.stream())
            response = await client.send(req, stream=True)
        except (KeyError, ValueError, httpx.HTTPError):
            await client.aclose()
            return JSONResponse({'detail': '科研服务不可用，请检查启动日志。实验不会切换到应用环境。'}, 503)
        async def close():
            await response.aclose()
            await client.aclose()
        return StreamingResponse(response.aiter_raw(), status_code=response.status_code,
            headers={k: v for k, v in response.headers.items() if k not in {'connection', 'transfer-encoding'}},
            background=BackgroundTask(close))
