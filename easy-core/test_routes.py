"""Only run in a disposable panel container with test-only data."""
import os
import unittest
from unittest.mock import patch

if os.getenv('THREEWG_TEST_MODE') != '1' or os.path.exists('/var/run/docker.sock'):
    raise RuntimeError('Isolated test image required')

import app
from fastapi.testclient import TestClient


class Routes(unittest.TestCase):
    def setUp(self):
        app.init_db()
        self.client = TestClient(app.app)
        self.addCleanup(self.client.close)
        self.addCleanup(app.app.dependency_overrides.clear)
        self.identity = {'id': 42, 'username':'test', 'is_admin':False}
        app.app.dependency_overrides[app.auth] = lambda: self.identity

    def test_owner_only(self):
        row = dict(id=1,owner_id=43,name='fake',protocol='wireguard',config_path='/tmp/mock')
        with patch.object(app,'load_client',return_value=row), patch.object(app,'read_conf',return_value='dummy') as reader:
            for suffix in ['download','download-vpn','qr/native','qr/amnezia-vpn','qr/native/download','qr/amnezia-vpn/download']:
                self.assertEqual(self.client.get('/client/1/'+suffix).status_code,404)
            reader.assert_not_called()
            self.identity['id']=43
            response = self.client.get('/client/1/download')
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.text,'dummy')
            self.assertEqual(response.headers['cache-control'],'no-store')
            self.assertEqual(self.client.get('/client/1/qr/native').status_code,200)

    def test_dashboard_and_credentials(self):
        self.assertEqual(self.client.get('/api/dashboard').status_code,401)
        self.assertEqual(self.client.post('/api/auth/login',json={'username':app.PANEL_USER,'password':app.PANEL_PASSWORD}).status_code,200)
        app.app.dependency_overrides[app.api_require_auth] = app.admin_user
        with patch.object(app,'api_live_maps',return_value=({},{})), patch.object(app,'api_protocol_state',return_value={}):
            self.assertEqual(self.client.get('/api/dashboard').status_code,200)
            self.assertEqual(self.client.get('/api/monitoring').status_code,200)
            self.assertEqual(self.client.get('/api/backups').status_code,200)
            self.assertEqual(self.client.get('/api/users').status_code,404 if app.IS_EASY else 200)
