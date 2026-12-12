import ast
import importlib.util
import re
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('edition', ROOT / 'app/edition.py')
edition = importlib.util.module_from_spec(spec)
spec.loader.exec_module(edition)


class EasyBypassTest(unittest.TestCase):
    def test_easy_routes_exclude_bypass(self):
        self.assertFalse(edition.easy_page_allowed('/bypass'))
        for path in ['/api/routing/bypass', '/api/routing/bypass/sources']:
            self.assertFalse(edition.easy_route_allowed(path))
        self.assertTrue(edition.easy_page_allowed('/apikeys'))
        self.assertTrue(edition.easy_route_allowed('/api/peers'))

    def test_neither_edition_loads_saved_bypass(self):
        tree = ast.parse((ROOT / 'app/app.py').read_text())
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'read_conf')
        settings = Mock(side_effect=AssertionError('Easy must ignore bypass settings'))
        namespace = {'IS_EASY': True, 'Path': Path, 'PROTOCOLS': {}, 're': re,
                     'panel_setting_get': settings}
        exec(compile(ast.Module(body=[function], type_ignores=[]), '<read_conf>', 'exec'), namespace)
        original = '[Peer]\nAllowedIPs = 0.0.0.0/0, ::/0\n'
        for is_easy in [True, False]:
            namespace['IS_EASY'] = is_easy
            with patch.object(Path, 'read_text', return_value=original):
                self.assertEqual(namespace['read_conf']({'config_path':'unused', 'protocol':'amneziawg'}), original)
        settings.assert_not_called()
