"""Prepare a separate formal series and exercise admission only. Never dispatch a worker."""
import argparse
import json
import os
from pathlib import Path
import hashlib
import subprocess

from dotenv import load_dotenv
from src.evaluation import compatibility as checks
from src.evaluation import gsm8k_platform as gsm
from src.evaluation.experiment_config import ROOT, atomic_json, digest, read_json
from src.evaluation.platform_store import EvaluationFailure, EvaluationStore


def derive(root, folder):
    previous = read_json(ROOT / 'experiments/gsm8k-formal-v2-20261111.json')
    prior_sha = previous.pop('conditions_sha256')
    source = 'docs/复现正式条件-v2-20261111.lock.json'
    raw = (ROOT / source).read_bytes()
    if hashlib.sha256(raw).hexdigest() != prior_sha:
        raw = subprocess.check_output(['git', 'show', 'HEAD:' + source], cwd=ROOT)
    if hashlib.sha256(raw).hexdigest() != prior_sha:
        raise ValueError('原锁文件与正式配置不匹配。')
    old = json.loads(raw)
    if (old['formal_config'] != previous or old['core_identity'] != gsm.core_identity(root)
            or old['test_manifest_sha256'] != gsm.FIXED_HASHES['formal'] or old['test_count'] != 100
            or set(previous['methods']) != set(gsm.METHODS) or not previous['parameters_verified']
            or not old['reference_endpoint_sha256']):
        raise ValueError('原正式系列的验证条件不完整。')
    manifest = gsm._manifest(root, 'formal', None)
    if digest({k: v for k, v in manifest.items() if k != 'manifest_sha256'}) != old['test_manifest_sha256']:
        raise ValueError('正式题单内容不一致。')
    folder.mkdir(parents=True, exist_ok=False)
    locked = dict(schema_version=2, purpose='gsm8k-formal-freeze', previous_conditions_sha256=prior_sha,
                  formal_config=previous, test_manifest_sha256=old['test_manifest_sha256'],
                  reference_endpoint_sha256=old['reference_endpoint_sha256'], core_identity=old['core_identity'],
                  platform_identity=checks.core('gsm', previous['methods'], checks.environment()),
                  observed=checks.observe())
    path = folder / 'conditions.lock.json'
    atomic_json(path, locked)
    atomic_json(folder / 'formal.json', dict(previous, conditions_sha256=checks.sha(path)))


def audit():
    root = gsm.core_root()
    folder = gsm.series_dir()
    if not folder.exists():
        derive(root, folder)
    config = read_json(folder / 'formal.json')
    lock = gsm.verify_formal_lock(root, config, layered=True)
    plan = gsm.create_job('GSM8K 正式准入核验', config['methods'], 'formal', 100, None, fake=False)
    key = plan['job_id']
    path = gsm.job_dir(key)
    env = gsm._environment(True)
    ref = Path(os.getenv('GSM_REPRO_REFERENCE_ENDPOINT') or root / 'runs/step4-20261110-134521/main-train10/endpoint.json')
    ledger = root / 'budgets/campaigns.sqlite3'
    before = checks.sha(ledger) if ledger.is_file() else None
    report = dict(job_id=key, tasks=plan['counts'], samples=plan['samples'], methods=plan['methods'],
                  profile=plan['profile_sha256'], lock=config['conditions_sha256'], planned_calls=plan['planned_calls'],
                  endpoint_matches=lock['reference_endpoint_sha256'] == digest(env['GSM_REPRO_BASE_URL'].rstrip('/')),
                  has_training_reference=ref.is_file(), has_budget_ledger=ledger.is_file())
    if plan['fake'] or plan['counts']['pending'] != 400 or plan['planned_calls'] != 1500:
        raise ValueError('正式任务规模不符。')
    try:
        report['admission'] = gsm.start_job(key, False, preflight_only=True)
    except EvaluationFailure as exc:
        report['blocked'] = str(exc)
    report['model_calls'] = len(gsm._read_db(path)[1])
    report['budget_unchanged'] = before == (checks.sha(ledger) if ledger.is_file() else None)
    if report['model_calls'] or not report['budget_unchanged'] or gsm._metadata(path)['state'] != 'draft':
        raise RuntimeError('预检边界失效。')
    atomic_json(path / 'formal-preflight.json', report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int('blocked' in report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--isolated', type=Path, required=True)
    parser.add_argument('--core', type=Path, required=True)
    args = parser.parse_args()
    load_dotenv(ROOT / '.env')
    isolated = args.isolated.resolve()
    if isolated.is_relative_to(EvaluationStore.resolve_root()) or isolated.is_relative_to(args.core.resolve()):
        parser.error('使用新的隔离目录，不能写入既有评测库或外部核心。')
    isolated.mkdir(parents=True, exist_ok=False)
    os.environ.update(MAQA_EVALUATIONS_DIR=str(isolated), GSM_REPRO_ROOT=str(args.core.resolve()),
                      GSM_REPRO_SERIES_DIR=str(isolated / 'gsm8k-formal-v3'), GSM_REPRO_DISABLE_MODEL_CALLS='1')
    raise SystemExit(audit())
