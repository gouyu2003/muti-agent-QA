"""Loopback-only link. The browser sees neither the credential nor draft endpoints."""
import hmac
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from src.evaluation.platform_store import EvaluationFailure, published_snapshot
from src.runtime.system_store import fingerprint

HEADER = 'x-maqa-service'
PREFIX = '/api/v1/evaluations'


def authorize(request):
    key = os.environ.get('MAQA_SERVICE_TOKEN')
    if not key or not hmac.compare_digest(request.headers.get(HEADER, '').encode(), key.encode()):
        raise HTTPException(403, '内部服务凭证无效。')


def base(role):
    return f"http://127.0.0.1:{int(os.environ['MAQA_' + role + '_PORT'])}"


@asynccontextmanager
async def proxy_pool(app):
    if not os.environ.get('MAQA_SERVICE_TOKEN'):
        yield
        return
    async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(None, connect=3)) as client:
        app.state.research_client = client
        try:
            yield
        finally:
            del app.state.research_client


def checked_release(snap, system_id, version):
    ref = snap.get('system_ref', {})
    if (ref.get('kind') != 'published' or ref.get('system_id') != system_id or
            ref.get('system_version') != version or fingerprint(snap) != snap.get('config_sha256')):
        raise EvaluationFailure('已发布系统版本或摘要不一致。', 409)
    return snap


class Releases:
    def __init__(self, client):
        self.client = client

    def fetch(self, **params):
        try:
            response = self.client.get(base('APP') + '/internal/releases', params=params,
                headers={HEADER: os.environ['MAQA_SERVICE_TOKEN']})
            data = response.json()
            if response.status_code != 200:
                raise EvaluationFailure(data.get('detail', '发布版本读取失败。'), response.status_code)
            return data
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise EvaluationFailure('应用服务不可用，无法读取已发布版本。', 503) from exc

    def list(self):
        return self.fetch()

    def run_snapshot(self, system_id, version):
        return checked_release(self.fetch(system_id=system_id, version=version), system_id, version)


def release_options(store):
    # Check all versions where they live. Only availability crosses the service boundary.
    if isinstance(store, Releases):
        return store.fetch(availability=True)['systems']
    systems = []
    for item in store.list():
        for version in item['versions']:
            system_id, number = item['system_id'], version['version']
            reason = None
            try:
                checked_release(published_snapshot(store, system_id, number), system_id, number)
            except EvaluationFailure as exc:
                reason = str(exc)
            systems.append(dict(system_id=system_id, version=number, name=version['name'],
                                available=reason is None, unavailable_reason=reason))
    return systems


def install(app):
    @app.get('/internal/releases', include_in_schema=False)
    def release(request: Request, system_id: str | None = None, version: str | None = None,
                availability: bool = False):
        authorize(request)
        store = request.app.state.system_store
        if system_id is None and version is None:
            if availability:
                return {'systems': release_options(store)}
            return [dict(system_id=row['system_id'], versions=[
                dict(name=v['name'], version=v['version']) for v in row['versions']])
                for row in store.list() if row['versions']]
        if not system_id or not version:
            raise HTTPException(422, '请指定系统及已发布版本。')
        return store.run_snapshot(system_id, version)

    @app.api_route(PREFIX + '/{tail:path}', methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD'])
    async def proxy(request: Request, tail: str):
        client = getattr(request.app.state, 'research_client', None)
        if not os.environ.get('MAQA_SERVICE_TOKEN') or client is None:
            raise HTTPException(503, '科研服务未配置，请使用平台统一启动命令。')
        headers = {k: v for k, v in request.headers.items() if k.lower() in
                   {'accept', 'content-type', 'authorization', 'cookie', 'last-event-id', 'if-none-match'}}
        headers[HEADER] = os.environ['MAQA_SERVICE_TOKEN']
        try:
            url = base('RESEARCH') + request.scope['raw_path'].decode('ascii')
            if request.url.query:
                url += '?' + request.url.query
            # Do not merge a shared client's cookie jar into a browser request.
            req = httpx.Request(request.method, url, headers=headers, content=request.stream())
            response = await client.send(req, stream=True)
        except (KeyError, ValueError, httpx.HTTPError):
            return JSONResponse({'detail': '科研服务不可用，请检查启动日志。实验不会切换到应用环境。'}, 503)
        return StreamingResponse(response.aiter_raw(), status_code=response.status_code,
            headers={k: v for k, v in response.headers.items() if k not in {'connection', 'transfer-encoding'}},
            background=BackgroundTask(response.aclose))
