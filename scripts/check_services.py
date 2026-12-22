"""Isolated loopback acceptance. Requires a verified phase 0A restore."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import httpx

from scripts.launch import Platform, stop
from scripts.research_backup import extended, file_hash, save
from scripts.research_baseline import inspect_catalog
from src.evaluation.experiment_config import digest


def verify(backup, output):
    output.mkdir(parents=True, exist_ok=False)
    index = json.loads((backup / 'index.json').read_bytes())
    if file_hash(backup / 'index.json') != json.loads((backup / 'stable.json').read_bytes())['index_sha256']:
        raise ValueError('快照索引已变更')
    for name, entry in index['files'].items():
        if not name.startswith(('evaluations/', 'cli/mmlu-pro/', 'platform/data/')):
            continue
        path = extended(output / name)
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(backup / 'objects' / entry['sha256'], path)
        assert file_hash(path) == entry['sha256']
    for name in ('knowledge', 'protocols', 'systems'):
        os.environ[f'MAQA_{name.upper()}_DIR'] = str(output / 'platform/data' / name)
    os.environ.update(MAQA_APP_PORT='18471', MAQA_RESEARCH_PORT='18472', MAQA_WEB_PORT='18473',
                      MAQA_EVALUATIONS_DIR=str(output / 'evaluations'), MAQA_EXPERIMENTS_DIR=str(output / 'cli'),
                      MAQA_RUN_DB_PATH=str(output / 'platform/runtime/runs.sqlite3'),
                      MAQA_MMLU_PRO_MANIFEST_DIR=str(output / 'cli/mmlu-pro'),
                      MAQA_DISABLE_MODEL_CALLS='1', PYTHON_DOTENV_DISABLED='1', GSM_REPRO_DISABLE_MODEL_CALLS='1')
    stack = Platform()
    for key in list(stack.env):
        if key.endswith('_API_KEY'):
            stack.env.pop(key)
    evidence = dict(app=str(stack.app), research=str(stack.research))
    before = inspect_catalog(output / 'evaluations')
    assert digest(before) == json.loads((backup / 'baseline.json').read_bytes())['analysis_digest']
    evidence['before'] = digest(before)
    try:
        stack.launch()
        with httpx.Client(base_url='http://127.0.0.1:18473', timeout=60, trust_env=False) as client:
            def request(path, body=None):
                url = '/api/v1/' + path
                result = client.get(url) if body is None else client.post(url, json=body)
                if not result.is_success:
                    raise ValueError((path, result.status_code, result.text[:250]))
                return result.json()
            for path in ('conversations', 'evaluations/overview/sources', 'evaluations/jobs', 'evaluations/options'):
                result = request(path)
                evidence[path] = len(result.get('items', result.get('systems', [])))
            assert evidence['evaluations/overview/sources'] == len(before['catalog'])
            assert client.get('http://127.0.0.1:18471/internal/releases').status_code == 403
            assert client.get('http://127.0.0.1:18472/api/v1/evaluations/jobs').status_code == 403
            assert digest(inspect_catalog(output / 'evaluations')) == digest(before)
            jobs = 'evaluations/mmlu-pro/jobs'
            job = request(jobs, dict(name='offline acceptance', selection='comparison-100',
                methods=['single', 'reflection', 'majority', 'debate'], fake=True))
            path = jobs + '/' + job['job_id']
            def await_state(state):
                for _ in range(450):
                    doc = request(path)
                    if doc['state'] == state:
                        return doc
                    if doc['state'] not in ('running', 'stopping'):
                        raise ValueError((doc['state'], doc['error']))
                    time.sleep(.2)
                raise TimeoutError(state)
            request(path + '/start', {})
            paused = await_state('paused')
            assert paused['actual_calls'] == 100
            running = request(path + '/start', {})
            assert running['state'] == 'running'
            pid = stack.children['RESEARCH'].pid
            stop(stack.children['APP'])
            stack.start('APP')
            stack.wait('APP')
            done = await_state('completed')
            assert done['actual_calls'] == 1500 and done['counts']['completed'] == 400
            assert stack.children['RESEARCH'].pid == pid
            evidence.update(offline_calls=done['actual_calls'], research_pid=pid, after_restart=done['counts'])
            stop(stack.children['RESEARCH'])
            assert client.get('/api/v1/evaluations/jobs').status_code == 503
            request('conversations')
            evidence['fallback'] = '503'
    finally:
        stack.close()
    print(evidence)
    save(output / 'result.json', evidence)


if __name__ == '__main__':
    verify(*(Path(v).resolve() for v in sys.argv[1:]))
