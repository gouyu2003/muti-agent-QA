"""Research service. No interactive database or knowledge workspace initialization."""
import os
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from backend.evaluations_api import router
from backend.research_bridge import Releases, authorize
from src.evaluation.platform_store import EvaluationFailure

load_dotenv()
if os.getenv('MAQA_ROLE') != 'research' or not os.getenv('MAQA_SERVICE_TOKEN'):
    raise RuntimeError('请用统一启动命令运行科研服务。')


def internal(request: Request):
    authorize(request)


app = FastAPI(dependencies=[Depends(internal)], docs_url=None, redoc_url=None, openapi_url=None)
app.state.system_store = Releases()
app.include_router(router)


@app.exception_handler(EvaluationFailure)
async def failure(_request, exc):
    return JSONResponse({'detail': str(exc)}, exc.status)


@app.get('/internal/ready')
def ready():
    return {'role': 'research'}
