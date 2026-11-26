"""Chargement complet sans filtre applicable, sans initialiser les widgets QGIS."""

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_connection_session import client_module


SOURCE = Path(__file__).resolve().parents[1] / 'mrv_teraka.py'


def load_filter_methods():
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    plugin = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'MrvTeraka')
    names = {'get_sector_filter_value', 'sector_filter_column', 'build_commune_filters',
             'build_sector_filters', 'is_empty_filter'}
    plugin.body = [node for node in plugin.body if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {}
    exec(compile(ast.Module(body=[plugin], type_ignores=[]), str(SOURCE), 'exec'), namespace)
    plugin_type = namespace['MrvTeraka']
    plugin_type.EMPTY_FILTER_MARKER = '__mrv_empty_filter__'
    return plugin_type


class ApiLoadFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plugin_type = load_filter_methods()

    def setUp(self):
        self.plugin = self.plugin_type()
        self.combo = Mock()
        self.combo.currentData.return_value = ''
        self.combo.currentText.return_value = 'Tous les districts'
        self.plugin.dockwidget = SimpleNamespace(districtComboBox=self.combo)
        self.plugin.get_selected_commune_codes = Mock(return_value=[])
        self.plugin.get_mapping_for_endpoint = Mock(return_value={
            'endpoint': 'communes', 'columns': ['c_com', 'district'],
        })
        self.plugin.postgrest = Mock()

    def test_all_districts_placeholder_does_not_query_communes(self):
        self.assertEqual(self.plugin.get_sector_filter_value(), '')
        context = self.plugin.build_commune_filters()
        self.assertEqual(context['c_com_values'], [])
        self.plugin.postgrest.select.assert_not_called()

    def test_without_any_filter_all_tables_are_unrestricted(self):
        context = self.plugin.build_commune_filters()
        for mapping in (
            {'endpoint': 'membre', 'columns': ['id', 'c_com']},
            {'endpoint': 'communes', 'columns': ['c_com', 'district']},
            {'endpoint': 'reference', 'columns': ['id', 'nom']},
            {'endpoint': 'inconnu'}, None,
        ):
            with self.subTest(mapping=mapping):
                self.assertEqual(self.plugin.build_sector_filters(mapping, context), {})
                self.assertEqual(self.plugin.build_sector_filters(mapping), {})

    def test_incompatible_filters_do_not_restrict_table(self):
        context = {'sector': 'District A', 'c_com_values': ['101', '102']}
        for mapping in (
            {'endpoint': 'reference', 'columns': ['id', 'nom']},
            {'endpoint': 'communes', 'columns': ['id']},
            {'endpoint': 'village', 'columns': ['id', 'commune']},
            {'endpoint': 'inconnu'},
        ):
            with self.subTest(mapping=mapping):
                self.assertEqual(self.plugin.build_sector_filters(mapping, context), {})

    def test_explicit_commune_selection_still_applies(self):
        self.plugin.get_selected_commune_codes.return_value = ['101', '102']
        context = self.plugin.build_commune_filters()
        self.assertEqual(self.plugin.build_sector_filters(
            {'endpoint': 'membre', 'columns': ['c_com']}, context,
        ), {'c_com': 'in.(101,102)'})
        self.plugin.postgrest.select.assert_not_called()

    def test_district_can_filter_table_directly_without_commune_column(self):
        context = {'sector': 'District A', 'c_com_values': []}
        self.assertEqual(self.plugin.build_sector_filters(
            {'endpoint': 'rapport', 'columns': ['district']}, context,
        ), {'district': 'eq.District A'})

    def test_district_is_resolved_to_communes_when_applicable(self):
        self.combo.currentData.return_value = 'District A'
        self.plugin.postgrest.select.return_value = [{'c_com': 101}, {'c_com': 102}]
        context = self.plugin.build_commune_filters()
        self.assertEqual(self.plugin.build_sector_filters(
            {'endpoint': 'membre', 'columns': ['c_com']}, context,
        ), {'c_com': 'in.(101,102)'})
        self.plugin.postgrest.select.assert_called_once_with(
            'communes', select='c_com', filters={'district': 'eq.District A'}, auto_paginate=True,
        )

    def test_applicable_district_without_matching_communes_remains_empty(self):
        self.combo.currentData.return_value = 'District vide'
        self.plugin.postgrest.select.return_value = []
        context = self.plugin.build_commune_filters()
        filters = self.plugin.build_sector_filters({'endpoint': 'membre', 'columns': ['c_com']}, context)
        self.assertTrue(self.plugin.is_empty_filter(filters))
        self.assertEqual(self.plugin.build_sector_filters({'endpoint': 'reference', 'columns': ['id']}, context), {})

    def test_missing_district_selection_is_empty(self):
        self.combo.currentData.return_value = None
        self.assertEqual(self.plugin.get_sector_filter_value(), '')
        self.plugin.dockwidget = None
        self.assertEqual(self.plugin.get_sector_filter_value(), '')

    def test_loader_fetches_all_pages_without_geographic_filter(self):
        context = self.plugin.build_commune_filters()
        mapping = {'endpoint': 'membre', 'columns': ['id', 'c_com']}
        filters = self.plugin.build_sector_filters(mapping, context)
        rows = [{'id': i, 'c_com': str(100 + i)} for i in range(5)]
        self.plugin.postgrest = client_module.PostgREST('http://localhost')

        tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
        plugin_node = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'MrvTeraka')
        loader = next(node for node in plugin_node.body if isinstance(node, ast.FunctionDef) and node.name == 'load_database_data')
        task = next(node for node in loader.body if isinstance(node, ast.FunctionDef) and node.name == 'fetch_task')
        namespace = {
            'self': self.plugin, 'skipped_before_fetch': 0, 'action_label': 'Chargement',
            'request_items': [{'layer_name': 'Membres', 'mapping': mapping, 'filters': filters}],
        }
        exec(compile(ast.Module(body=[task], type_ignores=[]), str(SOURCE), 'exec'), namespace)

        def read(method, endpoint, params, **kwargs):
            self.assertEqual(endpoint, 'membre')
            self.assertNotIn('c_com', params)
            start, size = int(params['offset']), int(params['limit'])
            return rows[start:start + size]

        worker = Mock(is_cancelled=False)
        with patch.object(client_module, 'CONFIG', SimpleNamespace(page_size=2)), \
                patch.object(self.plugin.postgrest, '_make_request', side_effect=read) as request:
            result = namespace['fetch_task'](worker)
        self.assertEqual(result['skipped'], 0)
        self.assertEqual(result['fetched'][0]['db_data'], rows)
        self.assertEqual(request.call_count, 3)


if __name__ == '__main__':
    unittest.main()
