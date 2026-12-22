import json
from pathlib import Path
import sqlite3
from zipfile import ZipFile

import pytest

from scripts.research_backup import snapshot, restore


def test_snapshot_rejects_live_journal_and_symlink_escape(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'task.sqlite3-wal').write_bytes(b'pending')
    with pytest.raises(RuntimeError, match='journal'):
        snapshot(tmp_path / 'backup', {'cli': source})
    with pytest.raises(ValueError, match='outside'):
        snapshot(source / 'backup', {'cli': source})


def test_archive_and_database_are_checked_before_recovery(tmp_path):
    source = tmp_path / 'input'
    source.mkdir()
    db = sqlite3.connect(source / 'results.sqlite3')
    with db:
        db.execute('CREATE TABLE tasks (id INT)')
        db.execute('INSERT INTO tasks VALUES (17)')
    db.close()
    (source / '.env').write_text('ignored')
    backup = tmp_path / 'snapshot'
    snapshot(backup, {'evaluations': source})
    checks = json.loads((backup / 'restore/checks.json').read_bytes())
    assert checks == {'verified': 1, 'databases': {'evaluations/results.sqlite3': {'tasks': 1}}}
    obj, = (backup / 'objects').iterdir()
    obj.write_bytes(b'altered')
    with pytest.raises(ValueError, match='Invalid restored'):
        restore(backup, tmp_path / 'isolated')
    assert (source / 'results.sqlite3').read_bytes().startswith(b'SQLite format')


def test_snapshot_refuses_credentials_in_archives(tmp_path, monkeypatch):
    source = tmp_path / 'input'
    source.mkdir()
    monkeypatch.setenv('TEST_API_KEY', 'offline-test-only-value')
    with ZipFile(source / 'source.zip', 'w') as z:
        z.writestr('config', 'offline-test-only-value')
    with pytest.raises(RuntimeError, match='credential'):
        snapshot(tmp_path / 'backup', {'cli': source})
