"""Audit a restored snapshot. No launch, repair, environment migration or model clients."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

from scripts.research_backup import file_hash, save
from src.evaluation import gsm8k_platform as gsm, mmlu_pro, overview, research_notes
from src.evaluation.analysis_sources import AnalysisStore, sources
from src.evaluation import preliminary_analysis as analysis_api
from src.evaluation.experiment import identity
from src.evaluation.experiment_config import digest, read_json


def db_at(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True))


def statuses(path):
    if not path.is_file():
        return {}
    with db_at(path) as db:
        return dict(db.execute('SELECT status,count(*) FROM attempts GROUP BY status'))


def recorded(path, field):
    return read_json(path).get(field) if path.exists() else None


def inspect_catalog(root):
    store = AnalysisStore(root)
    catalog, warnings = overview.catalog(store)
    notes = research_notes.listing(store, export=True)
    with db_at(root / 'platform.sqlite3') as db:
        exposures = db.execute('SELECT * FROM exposures ORDER BY bank_id,sample_id').fetchall()
        imports = {k: n for k, n in db.execute('SELECT archive_id,count(*) FROM cli_results GROUP BY archive_id')}
    focus = {}
    for src in sources(store):
        key = src['id']
        if src.get('selection') == 'comparison-100' and not src.get('fake'):
            focus[key] = analysis_api.domain(store, key)
        if key == 'eval_fc5fce552cb34606b9fe9e7658be3b2e':
            focus[key] = analysis_api.compare(store, analysis_api.Comparison(
                targets=[key + ':lead', key + ':debate']))
        if key == 'eval_6b9eee34574246c6ace3274e46c60a30':
            focus[key] = digest(analysis_api.subquestions(store, key, src['dynamic'][0], 0))
    return dict(catalog=catalog, warnings=warnings, focus=focus, notes=len(notes['items']), notes_digest=digest(notes),
                exposure_count=len(exposures), exposures=digest(exposures), imports=imports)


def audit(target, restored='restore'):
    stable = read_json(target / 'stable.json')
    if stable['index_sha256'] != file_hash(target / 'index.json'):
        raise ValueError('Backup index changed')
    index = read_json(target / 'index.json')
    restore = target / restored
    checks = read_json(restore / 'checks.json')
    if checks['verified'] != len(index['files']):
        raise ValueError('Incomplete restore')
    roots = {k: Path(v) for k, v in index['roots'].items()}
    root = restore / 'evaluations'
    current = identity()
    core = roots['core']
    core_env = gsm.core_identity(core)
    lock = restore / 'platform/docs/复现正式条件-v2-20261111.lock.json'
    conditions = read_json(lock)
    env = dict(platform=current, core=core_env, adapter=gsm.ADAPTER_SHA256, mmlu=mmlu_pro.CODE_SHA256,
               head=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
               conditions=file_hash(lock), platform_matches=conditions['platform_identity'] == current,
               core_matches=conditions['core_identity'] == core_env,
               campaign=(restore / 'core/budgets/campaigns.sqlite3').is_file(),
               training_endpoint=(restore / 'core/runs/step4-20261110-134521/main-train10/endpoint.json').is_file())
    analysis = inspect_catalog(root)
    crosscheck = target / 'crosscheck/analysis.json'
    if crosscheck.exists() and digest(read_json(crosscheck)) != digest(analysis):
        raise ValueError('Independent analytics differ')
    items = {}
    with db_at(root / 'platform.sqlite3') as db:
        for key, state, raw in db.execute('SELECT id,status,document FROM jobs'):
            job = json.loads(raw)
            if digest({k: v for k, v in job.items() if k != 'sha256'}) != job['sha256']:
                raise ValueError(f'Damaged freeze: {key}')
            folder = root / 'jobs' / key
            archive = folder / 'source.zip'
            reasons = [k for k, v in current.items() if job['identity'].get(k) != v]
            items[key] = dict(kind='platform', format=job['schema_version'], state=state, differences=reasons,
                              freeze=job['sha256'], identity=job['identity'], methods=list(job['definitions']),
                              manifest=digest(job['records']), materials=job['request']['context_mode'],
                              source=file_hash(archive) if archive.exists() else None,
                              endpoint=recorded(folder / 'execution.json', 'provider'),
                              attempts=statuses(folder / 'tasks.sqlite3'))
        for key, raw in db.execute('SELECT id,document FROM cli_archives'):
            doc = json.loads(raw)
            items[key] = dict(kind='import', state='read_only', source=doc['source_key'],
                              provenance=doc['provenance'], fingerprint=doc['fingerprint'])
    with db_at(root / 'mmlu-pro/jobs.sqlite3') as db:
        for key, state, raw in db.execute('SELECT id,state,profile FROM jobs'):
            doc = json.loads(raw)
            items[key] = dict(kind='mmlu', state=state, format='profile', freeze=doc['profile_sha256'],
                              code=doc['code_sha256'], endpoint=doc.get('endpoint_sha256'),
                              manifest=doc['manifest']['manifest_sha256'], methods=doc['methods'],
                              calls=dict(db.execute('SELECT state,count(*) FROM calls WHERE job_id=? GROUP BY state', (key,))),
                              superseded=db.execute('SELECT count(*) FROM superseded_calls WHERE job_id=?', (key,)).fetchone()[0])
    for folder in (root / 'gsm8k').glob('gsm_*'):
        meta = read_json(folder / 'platform.json')
        profile = read_json(folder / 'core/profile.json')
        reasons = []
        if meta.get('adapter_sha256') != gsm.ADAPTER_SHA256:
            reasons.append('adapter_sha256')
        if profile['identity'] != core_env:
            reasons.append('core_identity')
        if meta['selection'] == 'formal' and not env['platform_matches']:
            reasons.append('formal_platform_identity')
        if not meta['fake']:
            reasons.extend(k for k in ('campaign', 'training_endpoint') if not env[k])
        with db_at(folder / 'core/results.sqlite3') as db:
            calls = dict(db.execute('SELECT status,count(*) FROM calls GROUP BY status'))
        items[folder.name] = dict(kind='gsm', state=meta['state'], selection=meta['selection'], differences=reasons,
                                  format=profile['schema_version'], identity=profile['identity'],
                                  manifest=profile['manifest_sha256'], freeze=profile['profile_sha256'],
                                  conditions=profile['config'].get('conditions_sha256'), adapter=meta.get('adapter_sha256'),
                                  endpoint=recorded(folder / 'core/endpoint.json', 'endpoint_sha256'), calls=calls)
    if analysis['warnings'] or set(items) != set(analysis['catalog']):
        raise ValueError(analysis['warnings'] or 'Catalog missing records')
    for key, item in items.items():
        state = item['state']
        if state in ('running', 'queued', 'stopping'):
            raise ValueError('Active job requires separate handover')
        item['admission'] = (state if state in ('completed', 'read_only') else
                             'blocked' if item.get('differences') else 'requires_original_preflight')
    for label in roots:
        if label != 'cli' and not label.startswith('extra'):
            continue
        for path in (restore / label).glob('*/provenance.json'):
            folder = path.parent
            doc = read_json(path)
            cfg = read_json(folder / 'config.resolved.json')
            reasons = []
            if Path(cfg['output']).resolve() != roots[label] / folder.name:
                reasons.append('original_path')
            if doc['identity'] != current:
                reasons.append('identity')
            if file_hash(folder / 'source.zip') != doc['source_archive_sha256']:
                reasons.append('source_archive')
            items[f'{label}/{folder.name}'] = dict(kind='cli', format='provenance', provenance=doc,
                attempts=statuses(folder / 'tasks.sqlite3'), differences=reasons,
                admission='blocked' if reasons else 'requires_original_preflight')
        for path in [*(restore / label).glob('stage4/*/summary.json'), *(restore / label).glob('*/summary.json')]:
            items[path.parent.relative_to(restore).as_posix()] = dict(
                kind='report', admission='read_only', summary=file_hash(path))
    for path in (restore / 'core/runs').glob('*/**/profile.json'):
        with db_at(path.parent / 'results.sqlite3') as db:
            counts = dict(db.execute('SELECT status,count(*) FROM tasks GROUP BY status'))
        items[path.parent.relative_to(restore).as_posix()] = dict(
            kind='standalone', admission='completed' if set(counts) == {'completed'} else 'requires_original_preflight',
            identity=recorded(path, 'identity'), profile=file_hash(path), counts=counts)
    result = dict(environment=env, assets=items, analysis_digest=digest(analysis),
                  counts=dict(Counter(v['admission'] for v in items.values())))
    save(target / 'analysis.json', analysis)
    save(target / 'baseline.json', result)
    print(result['counts'], 'platform', len(analysis['catalog']), 'notes', analysis['notes'],
          'exposures', analysis['exposure_count'], 'imported rows', sum(analysis['imports'].values()))
    for key, item in items.items():
        print(key, item['admission'], item.get('differences', []))
    if result['counts'].get('requires_original_preflight'):
        raise ValueError('Incomplete admission baseline')


if __name__ == '__main__':
    audit(Path(sys.argv[1]).resolve(), *sys.argv[2:])
