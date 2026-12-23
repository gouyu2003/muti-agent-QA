"""Versioned execution inputs, isolated from the full environment kept for audit."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

from src.evaluation.experiment_config import ROOT, atomic_json, digest, read_json
from src.runtime.version import source_fingerprint

VERSION = 1
REGISTRY = 'src/evaluation/method_modules.json'


def modules(folder, names):
    return {f'src/{folder}{name}.py' for name in names.split()}


COMMON = (modules('', '__init__ llm llm_usage model_errors process_lock') |
          modules('evaluation/', '__init__ compatibility experiment_config experiment_store') |
          modules('runtime/', '__init__ version'))
BENCH = modules('evaluation/', 'mmlu_pro gsm8k_platform benchmark_lock')
HOT = (modules('', 'config_loader graph observability router state') |
       modules('agents/', '__init__ answer_validator json_utils llm_retry planner retriever structured_output') |
       modules('runtime/', 'context instances models nodes protocol_agents protocol_runtime protocols protocols_v2 '
               'repository service specs sqlite_repository subquestion_protocol system system_store') |
       modules('knowledge/', '__init__ bm25_retriever corpus embedding hotpotqa_context hotpotqa_loader store') |
       modules('evaluation/', 'experiment experiment_data experiment_methods experiment_report experiment_scores hotpotqa metrics'))
PLATFORM = (modules('evaluation/', 'platform_datasets platform_reports platform_store platform_worker') |
            modules('runtime/', 'interactive'))
OTHER = (modules('', 'interactive_bootstrap') |
         modules('runtime/', 'chat_context chat_messages chat_response chat_store history interactive_worker protocol_store') |
         modules('evaluation/', 'analysis_sources batch overview overview_review platform_archives platform_job_actions '
                 'platform_review platform_workspace preliminary_analysis research_notes') | modules('knowledge/', 'cli'))


def fail(message):
    from src.evaluation.platform_store import EvaluationFailure
    raise EvaluationFailure(message, 409)


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def selected(definitions):
    methods = set()
    for key, definition in definitions.items():
        snap = definition['snapshot']
        spec = (snap.get('protocol_document') or {}).get('spec') or {}
        kinds = {s['kind'] for s in spec.get('stages', [])}
        methods.add(key)
        if spec.get('family'):
            methods.add(spec['family'])
        if 'lead' in kinds:
            methods.add('lead')
        if kinds & {'critique', 'revise'}:
            methods.add('debate')
        if 'diagnose' in kinds:
            methods.add('subquestion_adaptive')
    return sorted(methods)


def core(kind, methods, identity):
    if not all(identity.get(k) for k in ('python', 'dependencies', 'source_sha256', 'templates')):
        fail('实验条件已变化，缺少核验材料，请恢复原解释器。')
    if kind not in ('platform', 'cli', 'mmlu', 'gsm'):
        fail('缺少核验材料，实验类型未知。')
    registered = read_json(ROOT / REGISTRY)
    known = COMMON | HOT | PLATFORM | BENCH | OTHER
    actual = {p.relative_to(ROOT).as_posix() for p in (ROOT / 'src').rglob('*.py')}
    required = set(COMMON)
    for name, paths in registered.items():
        if not isinstance(paths, list) or not paths or any(
                p not in actual or p in COMMON | HOT | PLATFORM | BENCH | OTHER for p in paths):
            fail(f'缺少核验材料，协议模块登记无效 {name}')
        known.update(paths)
        if kind in ('platform', 'cli') and name in methods:
            required.update(paths)
    if actual - known:
        fail('缺少核验材料，未归类的执行模块 ' + ', '.join(sorted(actual - known)))
    if kind in ('platform', 'cli'):
        required.update(HOT)
        if kind == 'platform':
            required.update(PLATFORM)
        for name in set(methods) & {'lead', 'debate', 'subquestion_adaptive'}:
            if name not in registered:
                fail(f'缺少核验材料，方法未登记 {name}')
    else:
        required.add('src/evaluation/benchmark_lock.py')
        required.add('src/evaluation/mmlu_pro.py' if kind == 'mmlu' else 'src/evaluation/gsm8k_platform.py')
    if required - actual:
        fail('缺少核验材料，执行文件缺失 ' + ', '.join(sorted(required - actual)))
    # The research environment is pinned as a unit, including transitive SDK dependencies.
    return dict(kind=kind, methods=methods, python=identity['python'], dependencies=identity['dependencies'],
                files={p: sha(ROOT / p) for p in sorted(required)},
                templates=identity['templates'] if kind in ('cli', 'platform') else {})


def environment():
    from .experiment import identity
    return identity()


def _git_code_version():
    build_id = os.getenv('MAQA_CODE_VERSION', '').strip()
    if build_id:
        return f'build:{build_id}+source-sha256:{source_fingerprint()}'
    commit = ''
    try:
        head = (ROOT / '.git' / 'HEAD').read_text(encoding='utf-8').strip()
        if head.startswith('ref: '):
            ref = head[5:].strip()
            ref_path = ROOT / '.git' / ref
            if ref_path.is_file():
                commit = ref_path.read_text(encoding='utf-8').strip()
            elif (ROOT / '.git' / 'packed-refs').is_file():
                for line in (ROOT / '.git' / 'packed-refs').read_text(encoding='utf-8').splitlines():
                    if line and not line.startswith('#') and line.endswith(' ' + ref):
                        commit = line.split(' ', 1)[0]
                        break
        else:
            commit = head
    except OSError:
        commit = ''
    valid = len(commit) in range(40, 65) and all(ch in '0123456789abcdef' for ch in commit)
    return f'{"git:" + commit + "+" if valid else ""}source-sha256:{source_fingerprint()}'


def observe():
    from .gsm8k_platform import frontend_observation
    return dict(code=_git_code_version(), frontend=frontend_observation('audit')['sha256'],
                executable=sys.executable)


def freeze(directory, kind, methods, inputs, *, current=None):
    from .experiment import archive_source
    current = current or environment()
    directory.mkdir(exist_ok=True, parents=True)
    if (directory / 'source.zip').exists() or (directory / 'conditions.json').exists():
        fail('已有冻结记录，禁止覆盖。')
    inputs_hash = digest(inputs)
    contract = core(kind, methods, current)
    archive = archive_source(directory)
    if environment() != current or contract != core(kind, methods, current):
        fail('实验条件已变化，冻结期间文件或依赖发生变化，请重新预检。')
    original = dict(version=VERSION, inputs=inputs_hash, core=contract, identity=current,
                    archive=archive, observed=observe())
    atomic_json(directory / 'conditions.json', original)
    return dict(version=VERSION, sha256=digest(original))


def verify(directory, ref, kind, inputs, phase, *, current=None):
    if not isinstance(ref, dict) or ref.get('version') != VERSION or not ref.get('sha256'):
        fail('缺少核验材料，无法识别冻结格式，请恢复原记录。')
    current = environment() if current is None else current
    event = dict(at=datetime.now(timezone.utc).isoformat(), phase=phase, permitted=False,
                 observed=observe(), identity=current, reference=ref)
    try:
        original = read_json(directory / 'conditions.json')
        if digest(original) != ref['sha256'] or original.get('version') != VERSION:
            fail('缺少核验材料，原始清单校验失败，请恢复冻结副本。')
        if sha(directory / 'source.zip') != original['archive']:
            fail('缺少核验材料，原始源码包损坏，请恢复冻结副本。')
        if digest(inputs) != original['inputs']:
            fail('实验条件已变化，题单、协议或配置不同，请核对原始记录。')
        expected = original['core']
        actual = core(kind, expected['methods'], current)
        differences = []
        for field in expected:
            if expected[field] != actual.get(field):
                if isinstance(expected[field], dict):
                    differences.extend(f'{field}.{k}' for k in sorted(set(expected[field]) | set(actual[field]))
                                       if expected[field].get(k) != actual[field].get(k))
                else:
                    differences.append(field)
        if differences or actual != expected:
            fail('实验条件已变化，请恢复原版本或新建任务。差异 ' + ', '.join(differences))
        event.update(permitted=True, reason='core_match',
                     changes=[k for k, v in original['identity'].items() if current.get(k) != v],
                     loaded=sorted(k for k in sys.modules if k.startswith('src.')))
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        event['reason'] = str(exc)
        fail(f'缺少核验材料，请恢复原始清单和源码包。{exc}')
    except ValueError as exc:
        event['reason'] = str(exc)
        raise
    finally:
        if directory.is_dir():
            atomic_json(directory / 'admissions' / (uuid4().hex + '.json'), event)


def platform_inputs(job):
    return {k: v for k, v in job.items() if k not in ('sha256', 'compatibility')}


def admit_platform(directory, job, phase, current):
    if job.get('schema_version') in (1, 2) and 'compatibility' not in job:
        if current != job['identity']:
            fail('源码、提示词或依赖已变化，请恢复原版代码和环境。')
        return
    if job.get('schema_version') != 3:
        fail('缺少核验材料，未知任务格式，保留历史查看。')
    verify(directory, job.get('compatibility'), 'platform', platform_inputs(job), phase, current=current)
    if job['request']['context_mode'] == 'system_sources':
        from .platform_store import freeze_materials
        from copy import deepcopy
        for definition in job['definitions'].values():
            snapshot = deepcopy(definition['snapshot'])
            folder = (directory / 'materials').resolve()
            for source in snapshot.get('sources', {}).values():
                for path in (source.get('resolved_path'), source.get('index_path'),
                             (source.get('embedding_index') or {}).get('vector_path')):
                    if path and not Path(path).resolve().is_relative_to(folder):
                        fail('实验条件已变化，材料路径越界。')
            try:
                freeze_materials(snapshot, folder)
            except OSError as exc:
                fail(f'缺少核验材料，知识源或索引读取失败。{exc}')
