"""Régression Date_statut et arrêt des erreurs globales sans publication réelle."""

import ast
import re
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from config_postgrest import normalize_api_columns
from plugin_config import PluginConfig
import mergin_workflow_manager as workflow
from test_connection_session import client_module


def plugin_methods(dialog_type=None, *, normalize_defaults=False):
    source = Path(__file__).resolve().parents[1] / 'mrv_teraka.py'
    tree = ast.parse(source.read_text(encoding='utf-8'))
    plugin = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'MrvTeraka')
    names = {'prepare_rows_for_mapping', 'normalize_validation_columns', 'load_collected_data'}
    if normalize_defaults:
        names.update({'normalize_backend_defaults', 'normalize_uuid_value', 'is_uuid_column', 'mapping_columns'})
    plugin.body = [node for node in plugin.body if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {'re': re, 'normalize_api_columns': normalize_api_columns, 'is_geojson': lambda data: False,
                 'DataValidationDialog': dialog_type}
    exec(compile(ast.Module(body=[plugin], type_ignores=[]), str(source), 'exec'), namespace)
    instance = namespace['MrvTeraka']()
    instance.current_user_uuid = lambda: None
    if not normalize_defaults:
        instance.normalize_backend_defaults = lambda row, mapping, **kwargs: row
    return instance


class ApiWriteMappingTests(unittest.TestCase):
    mapping = {'endpoint': 'bosquet_gps', 'pk_field': 'uuid_bosquet_gps',
               'columns': ['id', 'uuid_bosquet_gps', 'date_statut', 'nom']}

    def test_verifier_defaults_follow_the_member_schema(self):
        plugin = plugin_methods(normalize_defaults=True)
        user_uuid = '10000000-0000-4000-8000-000000000001'
        verifier = '20000000-0000-4000-8000-000000000002'
        legacy_verifier = '30000000-0000-4000-8000-000000000003'
        for row, columns, expected in (
            ({}, ['uuid_verificateur'], {'uuid_verificateur': user_uuid}),
            ({'uuid_verificateur': verifier, 'uuid_verficateur': None},
             ['uuid_verificateur', 'uuid_verficateur'],
             {'uuid_verificateur': verifier, 'uuid_verficateur': verifier}),
            ({'uuid_verficateur': legacy_verifier}, ['uuid_verificateur', 'uuid_verficateur'],
             {'uuid_verificateur': user_uuid, 'uuid_verficateur': legacy_verifier}),
            ({}, ['uuid_verficateur'], {'uuid_verficateur': user_uuid}),
        ):
            with self.subTest(row=row, columns=columns):
                self.assertEqual(plugin.normalize_backend_defaults(row, {'columns': columns}, user_uuid), expected)

    def test_preparation_sends_exact_schema_column_and_keeps_date_value(self):
        plugin = plugin_methods()
        row = {'UUID_BOSQUET_GPS': 'bosquet-1', 'Date_statut': '2026-11-26T10:00:00', 'local_only': 42}
        result = plugin.prepare_rows_for_mapping([row], self.mapping, add_user_uuid=False)
        self.assertEqual(result, [{'uuid_bosquet_gps': 'bosquet-1', 'date_statut': '2026-11-26T10:00:00'}])
        self.assertIn('Date_statut', row)

    def test_normalization_preserves_quoted_schema_case_and_unknown_fields_before_validation(self):
        self.assertEqual(normalize_api_columns({'displayname': 'Alice', 'local': 1}, ['DisplayName']),
                         {'DisplayName': 'Alice', 'local': 1})
        self.assertEqual(normalize_api_columns({'Date_statut': 'today'}, []), {'Date_statut': 'today'})

    def test_collisions_do_not_silently_overwrite_a_value(self):
        for row in ({'Date_statut': 'new', 'date_statut': 'old'},
                    {'date_statut': 'old', 'Date_statut': 'new'}):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, 'valeurs différentes'):
                normalize_api_columns(row, ['date_statut'])
        self.assertEqual(normalize_api_columns({'Date_statut': 'new', 'date_statut': None}, ['date_statut']),
                         {'date_statut': 'new'})
        self.assertEqual(normalize_api_columns({'Date_statut': 'same', 'date_statut': 'same'}, ['date_statut']),
                         {'date_statut': 'same'})

    def test_validation_receives_normalized_columns_before_old_value_defaults(self):
        captured = {}

        class CaptureDialog:
            Accepted = 1

            def __init__(self, **kwargs):
                captured.update(kwargs)

            def exec_(self):
                return 0

        plugin = plugin_methods(CaptureDialog)
        plugin.dockwidget = SimpleNamespace(get_selected_endpoints=lambda: [])
        plugin.iface = Mock()
        plugin.check_api_auth = lambda: True
        plugin.is_current_user_validator = lambda: True
        plugin.get_mapping_for_endpoint = lambda endpoint: self.mapping
        plugin.current_project_id = None
        plugin.show_error = Mock()
        plugin.tr = lambda text: text
        plugin.load_collected_data(
            {'bosquet_gps': [{'uuid_bosquet_gps': 'one', 'Date_statut': 'new'}]},
            [{'uuid_bosquet_gps': 'one', 'date_statut': 'old'}],
            refresh_original_from_api=False,
        )
        plugin.show_error.assert_not_called()
        self.assertEqual(captured['collected_data'][0]['date_statut'], 'new')
        self.assertNotIn('Date_statut', captured['collected_data'][0])

    def test_116_updates_publish_in_one_batch_with_canonical_columns(self):
        plugin = plugin_methods()
        client = SimpleNamespace(insert=Mock(), delete=Mock())
        original = [{'uuid_bosquet_gps': str(i), 'date_statut': 'old'} for i in range(116)]
        collected = [{'uuid_bosquet_gps': str(i), 'Date_statut': 'new'} for i in range(116)]
        prepared = plugin.prepare_rows_for_mapping(collected, self.mapping, add_user_uuid=False)
        result = workflow.MerginDataMerger(client).merge(
            'bosquet_gps', original, prepared, pk_field='uuid_bosquet_gps',
        )
        client.insert.assert_called_once()
        self.assertEqual(len(client.insert.call_args.args[1]), 116)
        self.assertTrue(all(row['date_statut'] == 'new' and 'Date_statut' not in row
                            for row in client.insert.call_args.args[1]))
        self.assertEqual(sum(action['type'] == 'updated' for action in result['actions']), 116)


class MergerFailureTests(unittest.TestCase):
    def setUp(self):
        self.client = SimpleNamespace(insert=Mock(), delete=Mock())
        self.merger = workflow.MerginDataMerger(self.client)
        self.rows = [{'uuid_bosquet_gps': str(i)} for i in range(116)]

    def error(self, code, status=400):
        return client_module.PostgRESTError(status, 'Bad Request', '', 'POST', 'bosquet_gps', '', {
            'code': code, 'message': "Could not find the 'Date_statut' column" if code == 'PGRST204' else 'rejected',
        })

    def test_pg_infos_merges_by_uuid_without_sending_local_ids(self):
        client = client_module.PostgREST('http://localhost')
        original = [{'id': 112, 'uuid_pg': 'existing-pg', 'nom_pg': 'Old'}]
        collected = [
            {'id': 999, 'uuid_pg': 'existing-pg', 'nom_pg': 'Updated'},
            {'id': 112, 'uuid_pg': 'new-pg', 'nom_pg': 'New'},
        ]
        with patch.object(client, '_make_request', return_value=[]) as request:
            result = workflow.MerginDataMerger(client).merge('pg_infos', original, collected)
        self.assertEqual(result['pk_field_used'], 'uuid_pg')
        self.assertEqual({(action['type'], action['id']) for action in result['actions']},
                         {('inserted', 'new-pg'), ('updated', 'existing-pg')})
        self.assertEqual(request.call_count, 2)
        for call in request.call_args_list:
            self.assertNotIn('id', call.kwargs['data'][0])
        self.assertEqual(request.call_args_list[1].kwargs['params'], {'on_conflict': 'uuid_pg'})
        self.assertEqual(collected[1]['id'], 112)

    def test_merger_keeps_ids_when_they_are_part_of_the_conflict_key(self):
        row = {'id': 112, 'uuid_pg': 'pg-1'}
        for conflict_key in ('id', 'id, uuid_pg'):
            with self.subTest(conflict_key=conflict_key):
                self.assertEqual(self.merger._prepare_payload_rows([row], conflict_key), [row])

    def publish(self, rows=None, state=None):
        results = {'actions': [], 'steps': []}
        self.merger._insert_with_fallback('bosquet_gps', self.rows if rows is None else rows, results,
                                          'updated', 'uuid_bosquet_gps', True, state)
        return results

    def test_unknown_column_rejects_one_batch_without_116_row_retries(self):
        self.client.insert.side_effect = self.error('PGRST204')
        result = self.publish()
        self.client.insert.assert_called_once()
        self.assertEqual(len(result['actions']), 1)
        self.assertEqual(result['actions'][0]['count'], 116)
        self.assertFalse(result['actions'][0]['unconfirmed'])
        self.assertIn('PGRST204', result['actions'][0]['msg'])
        self.assertFalse(any('découpage en' in step for step in result['steps']))

    def test_global_error_stops_later_chunks_and_deletions(self):
        original = [{'id': i, 'value': 'old'} for i in range(6)]
        collected = [{'id': i, 'value': 'new'} for i in range(5)]
        self.client.insert.side_effect = self.error('PGRST204')
        with patch.object(workflow, 'CONFIG', PluginConfig(migration_batch_size=2)):
            result = self.merger.merge('bosquet_gps', original, collected)
        self.client.insert.assert_called_once()
        self.client.delete.assert_not_called()
        self.assertEqual(sum(action.get('count', 0) for action in result['actions']), 6)

    def test_permission_and_cardinality_errors_are_not_split(self):
        for code, status in (('42501', 403), ('21000', 500)):
            with self.subTest(code=code):
                self.client.insert.reset_mock()
                self.client.insert.side_effect = self.error(code, status)
                self.publish()
                self.client.insert.assert_called_once()

    def test_write_timeout_is_not_replayed_and_is_reported_as_unconfirmed(self):
        self.client.insert.side_effect = RuntimeError('Read timed out')
        result = self.publish()
        self.client.insert.assert_called_once()
        self.assertTrue(result['actions'][0]['unconfirmed'])
        self.assertEqual(result['actions'][0]['count'], 116)

    def test_bad_row_rejects_the_whole_batch_without_partial_replay(self):
        successful = []

        def insert(table, rows, **kwargs):
            if any(row['uuid_bosquet_gps'] == '2' for row in rows):
                raise self.error('23505', 409)
            successful.extend(row['uuid_bosquet_gps'] for row in rows)

        self.client.insert.side_effect = insert
        result = self.publish(self.rows[:4])
        self.client.insert.assert_called_once()
        self.assertEqual(successful, [])
        self.assertEqual(sum(action.get('count', 0) for action in result['actions'] if action['type'] == 'error'), 4)
        self.assertIn('lot entier rejeté', result['actions'][0]['msg'])
        self.assertFalse(result['actions'][0]['unconfirmed'])

    def test_repeated_error_counter_counts_failed_requests(self):
        self.client.insert.side_effect = self.error('23502')
        state = {}
        result = self.publish(self.rows[:4], state)
        signature = self.merger._error_signature(self.client.insert.side_effect)
        self.assertEqual(state[signature], self.client.insert.call_count)
        self.assertEqual(state[signature], 1)
        self.assertEqual(sum(action['count'] for action in result['actions']), 4)

    def test_isolation_publishes_valid_rows_and_reports_only_the_bad_row(self):
        choose = Mock(return_value=True)
        self.merger = workflow.MerginDataMerger(self.client, on_batch_error=choose)
        error = self.error('23505', 409)
        successful = []

        def insert(table, rows, **kwargs):
            if any(row['uuid_bosquet_gps'] == '2' for row in rows):
                raise error
            successful.extend(row['uuid_bosquet_gps'] for row in rows)

        self.client.insert.side_effect = insert
        result = self.publish(self.rows[:4])
        choose.assert_called_once_with('bosquet_gps', error, 4)
        self.assertEqual(successful, ['0', '1', '3'])
        failures = [action for action in result['actions'] if action['type'] == 'error']
        self.assertEqual(sum(action['count'] for action in failures), 1)
        self.assertIn('uuid_bosquet_gps=2', failures[0]['msg'])

    def test_question_is_delayed_until_a_rejection_and_answer_is_reused(self):
        choose = Mock(return_value=False)
        self.merger = workflow.MerginDataMerger(self.client, on_batch_error=choose)
        self.publish(self.rows[:4])
        choose.assert_not_called()
        self.client.insert.reset_mock()
        self.client.insert.side_effect = self.error('23505', 409)
        self.publish(self.rows[:4])
        self.publish(self.rows[4:8])
        choose.assert_called_once()
        self.assertEqual(self.client.insert.call_count, 2)

    def test_delete_isolation_keeps_successful_deletions(self):
        choose = Mock(return_value=True)
        merger = workflow.MerginDataMerger(self.client, on_batch_error=choose)
        successful = []

        def delete(table, filters, **kwargs):
            ids = filters['id'][4:-1].split(',')
            if '2' in ids:
                raise self.error('23503', 409)
            successful.extend(ids)

        self.client.delete.side_effect = delete
        result = {'actions': [], 'steps': []}
        merger._delete_with_fallback('test', [1, 2, 3, 4], result)
        choose.assert_called_once()
        self.assertEqual(successful, ['1', '3', '4'])
        self.assertEqual(sum(a.get('count', 0) for a in result['actions'] if a['type'] == 'error'), 1)

    def test_isolation_stops_splitting_repeated_errors_at_configured_limit(self):
        self.merger = workflow.MerginDataMerger(self.client, isolate_errors=True)
        self.client.insert.side_effect = self.error('23502')
        with patch.object(workflow, 'CONFIG', PluginConfig(migration_repeated_error_limit=1)):
            result = self.publish(self.rows[:4])
        self.assertEqual(self.client.insert.call_count, 3)
        self.assertEqual(sum(a['count'] for a in result['actions']), 4)

    def test_global_and_uncertain_errors_never_offer_partial_replay(self):
        for error in (self.error('PGRST204'), self.error('42501', 403),
                      self.error('21000', 500), RuntimeError('Read timed out')):
            with self.subTest(error=error):
                choose = Mock(return_value=True)
                self.merger = workflow.MerginDataMerger(self.client, on_batch_error=choose)
                self.client.insert.reset_mock()
                self.client.insert.side_effect = error
                self.publish(self.rows[:4])
                choose.assert_not_called()
                self.client.insert.assert_called_once()

    def test_failed_delete_does_not_retry_subsets(self):
        self.client.delete.side_effect = self.error('23503', 409)
        result = {'actions': [], 'steps': []}
        self.merger._delete_with_fallback('bosquet_gps', ['one', 'two'], result,
                                          pk_field='uuid_bosquet_gps')
        self.client.delete.assert_called_once()
        self.assertEqual(result['actions'][0]['count'], 2)
        self.assertIn('lot entier rejeté', result['actions'][0]['msg'])

    def test_nginx_timeout_is_unconfirmed_for_the_whole_batch(self):
        self.client.insert.side_effect = client_module.PostgRESTError(
            504, 'Gateway Timeout', '', 'POST', 'bosquet_gps', '<html>nginx timeout</html>',
        )
        result = self.publish()
        self.client.insert.assert_called_once()
        self.assertTrue(result['actions'][0]['unconfirmed'])
        self.assertEqual(result['actions'][0]['count'], 116)

    def test_delete_schema_error_does_not_split_or_claim_replace_success(self):
        self.client.delete.side_effect = self.error('PGRST204')
        result = self.merger.merge('test', [{'id': 1}, {'id': 2}], [{'id': 3}], strategy='replace')
        self.client.delete.assert_called_once()
        self.client.insert.assert_not_called()
        self.assertFalse(any(action['type'] == 'replace_all' for action in result['actions']))


if __name__ == '__main__':
    unittest.main()
