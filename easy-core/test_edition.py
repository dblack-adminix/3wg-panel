"""Run inside an isolated container, never against production data."""
import os
import tarfile
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from pathlib import Path

if os.getenv('THREEWG_TEST_MODE') != '1':
    raise RuntimeError('Set THREEWG_TEST_MODE=1 in an isolated test container')
sys.path.insert(0, '/app')
import app as panel
from starlette.requests import Request
from api_keys_store import init_api_keys, create_api_key, delete_api_key


class EditionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original_db = panel.DB_PATH
        cls.temp = tempfile.TemporaryDirectory()
        panel.DB_PATH = Path(cls.temp.name) / 'panel.db'
        panel.init_db()
        init_api_keys(panel.DB_PATH)

    @classmethod
    def tearDownClass(cls):
        panel.DB_PATH = cls.original_db
        cls.temp.cleanup()

    def test_route_boundary(self):
        paths = {r.path for r in panel.app.routes}
        for path in ['/api/users', '/api/audit', '/api/migration', '/api/tools/ping', '/api/backups/auto', '/client/{client_id}/delete', '/clients']:
            with self.subTest(path=path):
                self.assertEqual(path in paths, not panel.IS_EASY)

    def test_integrations_and_peer_management_remain(self):
        paths = {r.path for r in panel.app.routes}
        for path in ['/api/apikeys', '/api/telegram', '/api/monitoring', '/metrics', '/api/peers', '/api/backups', '/api/dashboard', '/client/{client_id}/download']:
            self.assertIn(path, paths)

    def test_snapshot_and_restore_validation(self):
        from unittest.mock import patch
        root = Path(self.temp.name)
        with patch.multiple(panel, DATA_DIR=root, BACKUPS_DIR=root.parent / (root.name + '-backups'),
                            CLIENTS_DIR=root / 'empty-clients'):
            self.addCleanup(panel.shutil.rmtree, panel.BACKUPS_DIR, True)
            archive = panel.api_create_backup_archive()
            self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
            with tempfile.TemporaryDirectory() as target:
                panel.api_extract_backup_archive(archive, Path(target))
                with closing(sqlite3.connect(Path(target) / 'data/panel.db')) as conn:
                    self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            for name, kind in [('data/a', tarfile.SYMTYPE), ('clients/a', tarfile.LNKTYPE),
                               ('data/../bad', tarfile.REGTYPE), ('data/panel.db', tarfile.REGTYPE)]:
                with self.subTest(name=name), tempfile.TemporaryDirectory() as target:
                    with tarfile.open(archive, 'w:gz') as tar:
                        item = tarfile.TarInfo(name)
                        item.type = kind
                        tar.addfile(item)
                    with self.assertRaises(panel.HTTPException):
                        panel.api_extract_backup_archive(archive, Path(target))

    def test_login_limit(self):
        from unittest.mock import patch
        source = Request({'type':'http', 'client':('192.0.2.1', 1234)})
        with patch.object(panel.login_guard.time, 'monotonic', return_value=100):
            for _ in range(12):
                panel.login_guard.success(panel.login_guard.reserve(source))
            for _ in range(10):
                panel.login_guard.reserve(source)
            with self.assertRaises(panel.HTTPException) as error:
                panel.login_guard.reserve(source)
            self.assertEqual(error.exception.status_code, 429)
        with patch.object(panel.login_guard.time, 'monotonic', return_value=161):
            panel.login_guard.success(panel.login_guard.reserve(source))

    def test_owner_auth(self):
        self.assertTrue(panel.authenticate_user(panel.PANEL_USER, panel.PANEL_PASSWORD)['is_admin'])
        self.assertIsNone(panel.authenticate_user(panel.PANEL_USER, 'wrong'))

    def test_database_user_is_core_only(self):
        with panel.db() as conn:
            conn.execute("INSERT OR REPLACE INTO panel_users (username, password_hash, role, created_at) VALUES (?, ?, 'user', 1)", ('edition-user', panel.password_hash('test-user-password')))
        self.assertEqual(panel.authenticate_user('edition-user', 'test-user-password') is not None, not panel.IS_EASY)
        token = panel.make_user_session('edition-user', 'user')
        self.assertEqual(panel.verify_user_session(token) is not None, not panel.IS_EASY)
        with panel.db() as conn:
            conn.execute("UPDATE panel_users SET password_hash=? WHERE username='edition-user'",
                         (panel.password_hash('another-test-password'),))
        self.assertIsNone(panel.verify_user_session(token))

    def test_api_key_lifecycle(self):
        key = create_api_key(panel.DB_PATH, 'integration-test')
        request = Request({'type': 'http', 'headers': [(b'x-api-key', key['token'].encode())]})
        self.assertTrue(panel.api_current_user(request)['is_admin'])
        delete_api_key(panel.DB_PATH, key['id'])
        self.assertIsNone(panel.api_current_user(request))

    def test_easy_background_backup_disabled(self):
        if panel.IS_EASY:
            self.assertIsNone(panel.api_maybe_run_auto_backup(force=True))
            panel.start_auto_backup_worker()
            self.assertFalse(panel.AUTO_BACKUP_THREAD_STARTED)


if __name__ == '__main__':
    unittest.main()
