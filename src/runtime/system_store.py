"""Workspace systems: editable saved drafts and immutable published snapshots."""
from __future__ import annotations

from contextlib import contextmanager, closing
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from src.llm import pin_generation_model_id
from src.runtime.system import DEFAULT_CATALOG_PATH, pin_source_embedding, resolve_system, retriever_from_snapshot
from src.runtime.specs import WorkflowSpec
from src.runtime.subquestion_protocol import FAMILY as SUBQUESTION_FAMILY, instance_limit
from src.runtime.instances import (validate_instances, legacy_instances, compile_workflow,
                                   agent_config, TEMPLATE_NAMES)


class SystemFailure(ValueError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def template_snapshot(*args, **kwargs):
    try:
        return resolve_system(*args, **kwargs).snapshot()
    except (ValueError, OSError) as exc:
        raise SystemFailure(f'所选模板或知识源不可用：{exc}') from exc


def fingerprint(snapshot: dict) -> str:
    body = {k: v for k, v in snapshot.items() if k not in {'config_sha256', 'system_ref'}}
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def pin_snapshot_generation_models(snapshot: dict) -> None:
    """Pin aliases in a new draft or run snapshot, leaving the saved source intact."""
    changed = False
    for agent in [*snapshot['agents'].values(), *snapshot.get('instances', [])]:
        config = agent.get('model_config') or {}
        name = config.get('model_name')
        if name and (pinned := pin_generation_model_id(name)) != name:
            config['model_name'] = pinned
            changed = True
    if changed:
        snapshot['config_sha256'] = fingerprint(snapshot)


def _configure_retrieval(snapshot, mode):
    if not mode:
        return
    snapshot['retrieval_mode'] = mode
    for source in (snapshot.get('sources') or {'single': snapshot.get('source')}).values():
        if source:
            if mode == 'bm25':
                source.pop('embedding_index', None)
            else:
                pin_source_embedding(source)


class SystemStore:
    def __init__(self, root: str | Path | None = None):
        self.root = Path(root or os.getenv('MAQA_SYSTEMS_DIR') or Path(__file__).resolve().parents[2] / 'data/systems')
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / 'systems.sqlite3'
        with self.connection() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS systems (
                    system_id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
                    draft TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS releases (
                    system_id TEXT NOT NULL REFERENCES systems(system_id),
                    version INTEGER NOT NULL, revision INTEGER NOT NULL,
                    document TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(system_id, version), UNIQUE(system_id, revision));
            ''')

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.database, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            with db:
                yield db

    @staticmethod
    def _row(db, system_id):
        row = db.execute('SELECT * FROM systems WHERE system_id=?', (system_id,)).fetchone()
        if row is None:
            raise SystemFailure('问答系统不存在。', 404)
        return row

    def list(self):
        with self.connection() as db:
            ids = [row[0] for row in db.execute('SELECT system_id FROM systems ORDER BY updated_at DESC, system_id')]
        return [self.get(key) for key in ids]

    def get(self, system_id):
        with self.connection() as db:
            row = self._row(db, system_id)
            releases = [json.loads(item[0]) for item in db.execute(
                'SELECT document FROM releases WHERE system_id=? ORDER BY version DESC', (system_id,))]
        return {'system_id': system_id, 'draft_revision': row['revision'], 'draft': json.loads(row['draft']),
                'versions': releases, 'created_at': row['created_at'], 'updated_at': row['updated_at']}

    def _draft(self, system_id, fields, previous=None):
        if fields.get('agents') is not None or fields.get('protocol_ref') or (previous and previous['snapshot'].get('schema_version') in ('2', '3')):
            return self._instance_draft(system_id, fields, previous)
        name = fields['name'].strip()
        if not name or len(name) > 100:
            raise SystemFailure('系统名称需为 1 至 100 个字符。')
        workflow_id, source_id, source_version = (fields.get(k) for k in ('workflow_id', 'source_id', 'source_version'))
        if source_version is not None and not source_id:
            raise SystemFailure('指定知识源版本时必须选择知识源。')
        catalog = os.getenv('MAQA_SYSTEM_CONFIG_PATH') or DEFAULT_CATALOG_PATH
        # Reuse unchanged saved components; a template edit must not silently
        # replace a draft's frozen agent/prompt/protocol configuration.
        base = deepcopy(previous['snapshot']) if previous else template_snapshot(catalog_path=catalog)
        if not previous or previous.get('workflow_id') != workflow_id:
            selected = template_snapshot(workflow_id, catalog_path=catalog)
            base['protocol'], base['workflow_spec'] = selected['protocol'], selected['workflow_spec']
        same_source = previous and (previous.get('source_id'), previous.get('source_version')) == (source_id, source_version)
        if source_id and not same_source:
            selected = template_snapshot(workflow_id, source_id, source_version=source_version, catalog_path=catalog)
            base['source'], base['dataset'] = selected['source'], selected['dataset']
        if source_id and base.get('source', {}).get('source_type') == 'document_corpus' and source_version is None:
            base.pop('source', None)
            base.pop('dataset', None)
        if source_id and 'source' in base:
            source = base['source']
            base['agents']['retriever_v0']['knowledge_sources'] = [{
                'source_id': source_id, 'source_type': source['source_type'],
                **({'source_version': source_version} if source_version is not None else {})}]
        else:
            base.pop('source', None)
            base.pop('dataset', None)
        _configure_retrieval(base, fields.get('retrieval_mode') or base.get('retrieval_mode'))
        base.pop('system_ref', None)
        base['system_id'] = system_id
        base['system_version'] = 'draft'
        base['config_sha256'] = fingerprint(base)
        return {'name': name, 'description': fields.get('description', '').strip(),
                'workflow_id': workflow_id, 'source_id': source_id, 'source_version': source_version, 'snapshot': base}

    def _instance_draft(self, system_id, fields, previous):
        name = fields['name'].strip()
        if not name or len(name) > 100:
            raise SystemFailure('系统名称需为 1 至 100 个字符。')
        old = previous['snapshot'] if previous else None
        try:
            protocol_document, protocol_plan = None, None
            if fields.get('protocol_ref'):
                from src.runtime.protocols import ProtocolRef, compile_protocol, workflow_metadata
                from src.runtime.protocol_store import ProtocolStore
                try:
                    ref = ProtocolRef.model_validate(fields['protocol_ref'])
                    protocol_document = ProtocolStore().resolve(ref.protocol_id, version=ref.version, revision=ref.revision)
                except ValueError as exc:
                    raise SystemFailure(f'协议版本不可用：{exc}') from exc
            spec = protocol_document['spec'] if protocol_document else {}
            agents = validate_instances(fields.get('agents') if fields.get('agents') is not None else legacy_instances(old),
                                        legacy_instances(old) if old else None, max_instances=instance_limit(spec))
            mode = fields.get('execution_mode') or (old or {}).get('execution_mode', 'sequential')
            if mode not in ('sequential', 'parallel'):
                raise ValueError('执行方式必须为 sequential 或 parallel。')
            configs = {a.agent_id: agent_config(a, (old or {}).get('agents', {}).get(a.agent_id)) for a in agents}
            sources = {}
            errors = []
            for a in agents:
                if a.agent_type not in ('expert', 'retriever'):
                    continue
                if not a.source_id:
                    if spec.get('family') == SUBQUESTION_FAMILY and a.agent_type == 'expert':
                        continue  # Local debate consumes shared evidence from the retriever.
                    errors.append(f'{a.name}：请选择知识源。'); continue
                previous_source = (old or {}).get('sources', {}).get(a.agent_id)
                if previous_source is None and old and old.get('source', {}).get('source_id') == a.source_id:
                    previous_source = old['source']
                if previous_source and (previous_source['source_id'], previous_source.get('version')) == (a.source_id, a.source_version):
                    sources[a.agent_id] = deepcopy(previous_source)
                elif a.source_id.startswith('user_') and a.source_version is None:
                    errors.append(f'{a.name}：请选择明确的知识源版本。'); continue
                else:
                    selected = template_snapshot(source_id=a.source_id, source_version=a.source_version,
                        catalog_path=os.getenv('MAQA_SYSTEM_CONFIG_PATH') or DEFAULT_CATALOG_PATH)
                    if selected['source']['source_type'] == 'document_corpus' and a.source_version is None:
                        errors.append(f'{a.name}：请选择明确的知识源版本。'); continue
                    sources[a.agent_id] = selected['source']
                configs[a.agent_id]['knowledge_sources'] = [{'source_id': a.source_id,
                    'source_version': a.source_version, 'source_type': sources[a.agent_id]['source_type']}]
            workflow_id = fields.get('workflow_id')
            try:
                if protocol_document:
                    workflow = workflow_metadata(protocol_document)
                    workflow_id = protocol_document['protocol_id']
                    protocol_plan = compile_protocol(protocol_document['spec'], fields.get('protocol_bindings', {}),
                                                     [a.model_dump(by_alias=True) for a in agents])
                else:
                    workflow = compile_workflow(workflow_id, agents, mode).model_dump(by_alias=True)
            except ValueError as exc:
                errors.append(str(exc)); workflow = None
            snapshot = {'schema_version': '2', 'system_id': system_id, 'system_version': 'draft',
                'instances': [a.model_dump(by_alias=True) for a in agents], 'agents': configs,
                'agent_types': {a.agent_id: a.agent_type for a in agents}, 'sources': sources,
                'execution_mode': mode, 'workflow_spec': workflow,
                'protocol': {'protocol_name': TEMPLATE_NAMES.get(workflow_id, '尚未选择')},
                'configuration_errors': errors}
            if protocol_document:
                snapshot.update(schema_version='3', protocol_document=protocol_document, protocol_plan=protocol_plan,
                    protocol={'protocol_name': protocol_document['name']},
                    protocol_ref={k: v for k, v in fields['protocol_ref'].items() if v is not None},
                    protocol_bindings=deepcopy(fields.get('protocol_bindings', {})))
            _configure_retrieval(snapshot, fields.get('retrieval_mode') or (old or {}).get('retrieval_mode'))
            unique = {(s['source_id'], s.get('version')) for s in sources.values()}
            if len(unique) == 1:
                snapshot['source'] = deepcopy(next(iter(sources.values())))
            snapshot['config_sha256'] = fingerprint(snapshot)
            document = {'name': name, 'description': fields.get('description', '').strip(),
                'workflow_id': workflow_id, 'source_id': None, 'source_version': None,
                'agents': snapshot['instances'], 'execution_mode': mode, 'snapshot': snapshot}
            if protocol_document:
                document.update(protocol_ref=snapshot['protocol_ref'], protocol_bindings=snapshot['protocol_bindings'])
            return document
        except (ValueError, OSError) as exc:
            if isinstance(exc, SystemFailure):
                raise
            raise SystemFailure(str(exc)) from exc

    def create(self, fields):
        system_id = 'sys_' + uuid4().hex
        document = self._draft(system_id, fields)
        pin_snapshot_generation_models(document['snapshot'])
        now = datetime.now(timezone.utc).isoformat()
        with self.connection() as db:
            db.execute('INSERT INTO systems VALUES (?, 1, ?, ?, ?)',
                       (system_id, json.dumps(document, ensure_ascii=False), now, now))
        return self.get(system_id)

    def save(self, system_id, expected_revision, fields):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._row(db, system_id)
            if row['revision'] != expected_revision:
                raise SystemFailure('草稿已发生修改，请重新读取后再保存。', 409)
            document = self._draft(system_id, fields, json.loads(row['draft']))
            pin_snapshot_generation_models(document['snapshot'])
            db.execute('UPDATE systems SET revision=revision+1, draft=?, updated_at=? WHERE system_id=?',
                       (json.dumps(document, ensure_ascii=False), datetime.now(timezone.utc).isoformat(), system_id))
        return self.get(system_id)

    def delete(self, system_id, expected_revision):
        """Remove the composition and releases; run records own their snapshots."""
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._row(db, system_id)
            if row['revision'] != expected_revision:
                raise SystemFailure('草稿已发生修改，请重新读取后再删除。', 409)
            db.execute('DELETE FROM releases WHERE system_id=?', (system_id,))
            db.execute('DELETE FROM systems WHERE system_id=?', (system_id,))

    @staticmethod
    def validate(document):
        if document['snapshot'].get('schema_version') == '3':
            from src.runtime.protocols import compile_protocol, workflow_metadata
            from src.runtime.protocol_store import digest
            snapshot = document['snapshot']
            if snapshot.get('configuration_errors'): raise SystemFailure('；'.join(snapshot['configuration_errors']))
            if fingerprint(snapshot) != snapshot['config_sha256']: raise SystemFailure('保存的配置校验失败。')
            try:
                protocol = snapshot['protocol_document']
                if digest(protocol['spec']) != protocol['spec_sha256']: raise ValueError('协议指纹不一致。')
                agents = validate_instances(snapshot['instances'], max_instances=instance_limit(protocol['spec']))
                plan = compile_protocol(protocol['spec'], snapshot['protocol_bindings'], [a.model_dump(by_alias=True) for a in agents])
                if plan != snapshot['protocol_plan'] or workflow_metadata(protocol) != snapshot['workflow_spec']:
                    raise ValueError('保存的协议与编译结果不一致。')
                for agent_id in snapshot['sources']:
                    retriever_from_snapshot(snapshot, agent_id)
            except (ValueError, OSError) as exc: raise SystemFailure(f'配置校验失败：{exc}') from exc
            return
        if document['snapshot'].get('schema_version') == '2':
            snapshot = document['snapshot']
            if snapshot.get('configuration_errors'):
                raise SystemFailure('；'.join(snapshot['configuration_errors']))
            if fingerprint(snapshot) != snapshot['config_sha256']:
                raise SystemFailure('保存的配置校验失败。')
            try:
                agents = validate_instances(snapshot['instances'])
                expected = compile_workflow(document['workflow_id'], agents, snapshot['execution_mode'])
                if expected.model_dump(by_alias=True) != snapshot['workflow_spec']:
                    raise ValueError('保存的流程与实例不一致。')
                for agent_id in snapshot['sources']:
                    retriever_from_snapshot(snapshot, agent_id)
            except (ValueError, OSError) as exc:
                raise SystemFailure(f'配置或知识源材料校验失败：{exc}') from exc
            return
        if not document.get('workflow_id') or not document.get('source_id'):
            raise SystemFailure('请先选择协作流程和知识源并保存草稿。')
        snapshot = document['snapshot']
        if 'source' not in snapshot:
            raise SystemFailure('请选择明确的知识源版本并保存草稿。')
        if fingerprint(snapshot) != snapshot['config_sha256']:
            raise SystemFailure('保存的配置校验失败。')
        try:
            WorkflowSpec.model_validate(snapshot['workflow_spec'])
            retriever_from_snapshot(snapshot)
        except (ValueError, OSError) as exc:
            raise SystemFailure('配置或知识源材料校验失败，请检查绑定版本，不能自动切换来源。') from exc

    def publish(self, system_id, expected_revision):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._row(db, system_id)
            if row['revision'] != expected_revision:
                raise SystemFailure('草稿已发生修改，请重新读取后再发布。', 409)
            old = db.execute('SELECT document FROM releases WHERE system_id=? AND revision=?',
                             (system_id, expected_revision)).fetchone()
            if old:
                return json.loads(old[0])
            document = json.loads(row['draft'])
            self.validate(document)
            if document['snapshot'].get('schema_version') == '3' and not document['protocol_ref'].get('version'):
                raise SystemFailure('系统发布前请绑定已发布的协议版本。')
            number = db.execute('SELECT COALESCE(MAX(version), 0)+1 FROM releases WHERE system_id=?', (system_id,)).fetchone()[0]
            document.update(version=f'v{number}', draft_revision=expected_revision, created_at=datetime.now(timezone.utc).isoformat())
            document['snapshot']['system_version'] = document['version']
            document['snapshot']['config_sha256'] = fingerprint(document['snapshot'])
            pin_snapshot_generation_models(document['snapshot'])
            db.execute('INSERT INTO releases VALUES (?, ?, ?, ?, ?)',
                       (system_id, number, expected_revision, json.dumps(document, ensure_ascii=False), document['created_at']))
        return document

    def version(self, system_id, version):
        if not isinstance(version, str) or not version.startswith('v') or not version[1:].isdigit() or int(version[1:]) < 1 or version != f'v{int(version[1:])}':
            raise SystemFailure('发布版本格式应为 v1、v2……。')
        with self.connection() as db:
            self._row(db, system_id)
            row = db.execute('SELECT document FROM releases WHERE system_id=? AND version=?', (system_id, int(version[1:]))).fetchone()
        if row is None:
            raise SystemFailure('发布版本不存在。', 404)
        return json.loads(row[0])

    def run_snapshot(self, system_id, version=None, revision=None):
        if (version is None) == (revision is None):
            raise SystemFailure('请选择一个发布版本或已保存草稿修订号。')
        if version is not None:
            document = self.version(system_id, version)
        else:
            system = self.get(system_id)
            if system['draft_revision'] != revision:
                raise SystemFailure('草稿已更新，请重新读取后试运行。', 409)
            document = system['draft']
        self.validate(document)
        snapshot = deepcopy(document['snapshot'])
        snapshot['system_ref'] = {'system_id': system_id, 'name': document['name'],
                                  'kind': 'published' if version else 'draft',
                                  'system_version': version, 'draft_revision': revision if revision else document['draft_revision']}
        return snapshot
