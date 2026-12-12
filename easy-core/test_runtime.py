"""Exercise the private RPC protocol against fake VPN state, never a real node."""
import base64
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

if os.getenv('THREEWG_TEST_MODE') != '1' or Path('/var/run/docker.sock').exists():
    raise RuntimeError('Run in an isolated test image without Docker mounts')

import app
import runtime_broker as broker


class RuntimeTest(unittest.TestCase):
    def test_scoped_operations(self):
        app.init_db()
        key = base64.b64encode(os.urandom(32)).decode()
        with tempfile.TemporaryDirectory() as work, patch.object(broker, 'SOCKET', work+'/test.sock'), \
                patch.object(app, 'sh', return_value='[Interface]') as shell:
            threading.Thread(target=broker.serve, daemon=True).start()
            for _ in range(100):
                if Path(broker.SOCKET).exists():
                    break
                time.sleep(.01)
            cfg = app.PROTOCOLS['wireguard']
            address = str(next(app.ipaddress.ip_network(cfg['network']).hosts())) + '/32'
            add = broker.remote(app.add_peer_live, app)
            append = broker.remote(app.append_peer, app)
            remove = broker.remote(app.remove_peer, app)
            add('wireguard', key, key, address)
            append('wireguard', 'test', key, key, address)
            remove('wireguard', key)
            self.assertTrue(shell.called)
            self.assertTrue(all(call.args[0]==cfg['container'] for call in shell.call_args_list))
            count = shell.call_count
            with self.assertRaises(RuntimeError):
                append('wireguard', 'bad\nname', key, key, address)
            with self.assertRaises(RuntimeError):
                add('wireguard', 'invalid', key, address)
            self.assertEqual(shell.call_count,count)
