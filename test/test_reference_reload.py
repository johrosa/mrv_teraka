"""Rechargement de référence réel avec passerelle simulée et snapshot de secours."""

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from plugin_config import PluginConfig
from test_connection_session import client_module


class ReferenceReloadTests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[1] / 'mrv_teraka.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        plugin = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'MrvTeraka')
        names = {'fetch_current_original_data', 'build_reference_filters_from_rows'}
        plugin.body = [node for node in plugin.body if isinstance(node, ast.FunctionDef) and node.name in names]
        self.config = PluginConfig(page_size=10, reference_page_size=4, read_retries=2)
        namespace = {'CONFIG': self.config, 'is_geojson': lambda value: False}
        exec(compile(ast.Module(body=[plugin], type_ignores=[]), str(source), 'exec'), namespace)
        self.plugin = namespace['MrvTeraka']()
        self.client = client_module.PostgREST('http://localhost')
        self.plugin.postgrest = self.client
        self.plugin.build_commune_filters = Mock(return_value={})
        self.plugin.build_sector_filters = Mock(return_value={})
        self.plugin.is_empty_filter = lambda filters: False
        self.plugin.get_mapping_for_endpoint = lambda endpoint: {'endpoint': endpoint, 'columns': ['c_com']}
        self.error = client_module.PostgRESTError(502, 'Bad Gateway', '', 'GET', 'communes', '<html>nginx</html>')
        self.config_patch = patch.object(client_module, 'CONFIG', self.config)
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        sleep_patch = patch.object(client_module.time, 'sleep')
        self.sleep = sleep_patch.start()
        self.addCleanup(sleep_patch.stop)

    def test_temporary_502_recovers_fresh_reference_without_using_snapshot(self):
        fresh = [{'id': 1, 'c_com': 101, 'nom': 'Actuel'}]
        with patch.object(self.client, '_make_request', side_effect=[self.error, fresh]) as request:
            reference, errors = self.plugin.fetch_current_original_data(
                {'communes': [{'c_com': 101}]}, {'communes': [{'id': 1, 'nom': 'Ancien'}]},
            )
        self.assertEqual(reference, {'communes': fresh})
        self.assertEqual(errors, [])
        self.assertEqual([c.kwargs['params']['limit'] for c in request.call_args_list], ['4', '2'])
        self.assertEqual([c.kwargs['params']['offset'] for c in request.call_args_list], ['0', '0'])
        self.assertEqual(request.call_args.kwargs['params']['c_com'], 'in.(101)')
        self.assertTrue(all(not c.kwargs['show_error_ui'] for c in request.call_args_list))

    def test_persistent_502_uses_snapshot_only_for_failed_table_after_bounded_retries(self):
        snapshot = [{'id': 1, 'c_com': 101, 'nom': 'Ancien'}]
        fresh_members = [{'id': 2, 'c_com': 101}]

        def read(method, endpoint, **kwargs):
            if endpoint == 'communes':
                raise self.error
            return fresh_members

        with patch.object(self.client, '_make_request', side_effect=read) as request, \
                patch.object(self.client, '_show_django_error') as show:
            reference, errors = self.plugin.fetch_current_original_data(
                {'communes': [{'c_com': 101}], 'membre': [{'c_com': 101}]},
                {'communes': snapshot},
            )
        self.assertIs(reference['communes'], snapshot)
        self.assertEqual(reference['membre'], fresh_members)
        self.assertEqual(len(errors), 1)
        self.assertIn('HTTP 502', errors[0])
        self.assertIn('Snapshot local utilisé', errors[0])
        self.assertNotIn('<html>', errors[0])
        self.assertEqual(request.call_count, 4)
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [1, 2])
        show.assert_not_called()

    def test_missing_snapshot_is_identified_in_warning(self):
        with patch.object(self.client, '_make_request', side_effect=self.error):
            reference, errors = self.plugin.fetch_current_original_data({'communes': []})
        self.assertEqual(reference, {'communes': []})
        self.assertIn('Aucun snapshot local disponible', errors[0])

    def test_single_table_reference_respects_smaller_general_page_size(self):
        self.plugin.current_data_mapping = {'endpoint': 'communes', 'columns': ['c_com']}
        self.plugin.dockwidget = SimpleNamespace(get_selected_endpoints=lambda: ['communes'])
        # Le plafond de la référence ne doit pas augmenter une page déjà petite.
        self.config = PluginConfig(page_size=2, reference_page_size=100)
        self.plugin.fetch_current_original_data.__func__.__globals__['CONFIG'] = self.config
        with patch.object(self.client, '_make_request', return_value=[{'c_com': 101}]) as request:
            reference, errors = self.plugin.fetch_current_original_data([{'c_com': 101}])
        self.assertEqual(reference, [{'c_com': 101}])
        self.assertEqual(errors, [])
        self.assertEqual(request.call_args.kwargs['params']['limit'], '2')


if __name__ == '__main__':
    unittest.main()
