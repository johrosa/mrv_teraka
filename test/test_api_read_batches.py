"""Lectures paginées et reprises bornées, sans serveur ni environnement QGIS."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

import requests

from plugin_config import PluginConfig
import mergin_workflow_manager as workflow
from test_connection_session import client_module


class ApiReadBatchTests(unittest.TestCase):
    def setUp(self):
        self.client = client_module.PostgREST('http://localhost')

    def timeout(self):
        return client_module.PostgRESTError(504, 'Gateway Timeout', '', 'GET', 'membre', 'nginx timeout')

    def test_timeout_reduces_pages_without_skipping_or_repeating_rows(self):
        rows = [{'id': i} for i in range(15)]
        network_failed = False

        def read(method, endpoint, params, **kwargs):
            nonlocal network_failed
            start, size = int(params['offset']), int(params['limit'])
            if size > 2:
                raise self.timeout()
            if start == 7 and not network_failed:
                network_failed = True
                try:
                    raise requests.ReadTimeout('slow page')
                except requests.ReadTimeout as cause:
                    raise RuntimeError('Erreur PostgREST') from cause
            return rows[start:start + size]

        with patch.object(self.client, '_make_request', side_effect=read) as request:
            result = self.client.select('membre', page_size=8, offset=5, limit=9)
        self.assertEqual(result, rows[5:14])
        self.assertEqual([int(c.kwargs['params']['offset']) for c in request.call_args_list[:4]], [5, 5, 5, 7])
        self.assertEqual([int(c.kwargs['params']['limit']) for c in request.call_args_list[:3]], [8, 4, 2])

    def test_persistent_timeout_stops_at_one_row_and_preserves_final_error(self):
        error = self.timeout()
        with patch.object(self.client, '_make_request', side_effect=error) as request, \
                patch.object(self.client, '_show_django_error') as show:
            with self.assertRaises(client_module.PostgRESTError) as raised:
                self.client.select('membre', page_size=8)
        self.assertIs(raised.exception, error)
        self.assertEqual([c.kwargs['params']['limit'] for c in request.call_args_list], ['8', '4', '2', '1'])
        show.assert_called_once()

    def test_permission_error_is_not_retried(self):
        error = client_module.PostgRESTError(403, 'Forbidden', '', 'GET', 'membre', 'denied')
        with patch.object(self.client, '_make_request', side_effect=error) as request:
            with self.assertRaises(client_module.PostgRESTError):
                self.client.select('membre', show_error_ui=False)
        request.assert_called_once()

    def test_gateway_failure_after_a_successful_page_resumes_at_same_offset(self):
        rows = [{'id': i} for i in range(7)]
        failed = False

        def read(method, endpoint, params, **kwargs):
            nonlocal failed
            start, size = int(params['offset']), int(params['limit'])
            if start == 4 and not failed:
                failed = True
                raise client_module.PostgRESTError(502, 'Bad Gateway', '', 'GET', 'communes', '<html>nginx</html>')
            return rows[start:start + size]

        with patch.object(client_module, 'CONFIG', PluginConfig(read_retries=2)), \
                patch.object(client_module.time, 'sleep') as sleep, \
                patch.object(self.client, '_show_django_error') as show, \
                patch.object(self.client, '_make_request', side_effect=read) as request:
            self.assertEqual(self.client.select('communes', page_size=4), rows)
        self.assertEqual([c.kwargs['params']['offset'] for c in request.call_args_list], ['0', '4', '4', '6'])
        self.assertEqual([c.kwargs['params']['limit'] for c in request.call_args_list], ['4', '4', '2', '2'])
        sleep.assert_called_once_with(1)
        show.assert_not_called()

    def test_gateway_retry_budget_resets_after_each_successful_page(self):
        attempts = {}

        def read(method, endpoint, params, **kwargs):
            offset = int(params['offset'])
            attempts[offset] = attempts.get(offset, 0) + 1
            if attempts[offset] == 1:
                raise client_module.PostgRESTError(503, 'Unavailable', '', 'GET', endpoint, 'unavailable')
            return [{'id': offset}] if offset < 3 else []

        with patch.object(client_module, 'CONFIG', PluginConfig(read_retries=1)), \
                patch.object(client_module.time, 'sleep'), \
                patch.object(self.client, '_make_request', side_effect=read):
            self.assertEqual(self.client.select('test', page_size=1), [{'id': i} for i in range(3)])
        self.assertEqual(attempts, {0: 2, 1: 2, 2: 2, 3: 2})

    def test_connection_failure_is_retried_only_for_reads(self):
        try:
            raise requests.ConnectionError('connection reset')
        except requests.ConnectionError as cause:
            error = RuntimeError('Erreur PostgREST')
            error.__cause__ = cause
        with patch.object(client_module.time, 'sleep'), \
                patch.object(self.client, '_make_request', side_effect=[error, [{'id': 1}]]):
            self.assertEqual(self.client.select('test', page_size=4), [{'id': 1}])
        with patch.object(client_module.time, 'sleep') as sleep, \
                patch.object(self.client, '_make_request', side_effect=error) as request:
            with self.assertRaises(RuntimeError):
                self.client.insert('test', [{'id': 1}])
        request.assert_called_once()
        sleep.assert_not_called()

    def test_single_page_reads_retry_without_reducing_requested_size(self):
        error = client_module.PostgRESTError(502, 'Bad Gateway', '', 'GET', 'test', 'gateway error')
        with patch.object(client_module.time, 'sleep'), \
                patch.object(self.client, '_make_request', side_effect=[error, [{'id': 1}]]) as request:
            self.client.select('test', page_size=5, auto_paginate=False)
        self.assertEqual([c.kwargs['params']['limit'] for c in request.call_args_list], ['5', '5'])

    def test_gateway_html_is_kept_for_diagnostics_but_not_in_user_message(self):
        html = '<html><body><h1>502 Bad Gateway</h1><hr>nginx/1.30.6</body></html>'
        error = client_module.PostgRESTError(502, 'Bad Gateway', '', 'GET', 'communes', html)
        self.assertEqual(error.error_body, html)
        self.assertNotIn('<html>', str(error))
        self.assertIn('HTTP 502', error.user_message())
        self.assertIn('journaux Nginx', str(error))

    def test_ui_reads_keep_global_limit_and_offset_across_pages(self):
        rows = [{'id': i} for i in range(10)]

        def read(method, endpoint, params, **kwargs):
            start, size = int(params['offset']), int(params['limit'])
            return rows[start:start + size]

        with patch.object(client_module, 'CONFIG', PluginConfig(page_size=2)), \
                patch.object(self.client, '_make_request', side_effect=read) as request:
            result = self.client.select_with_ui('membre', limit=3, offset=5)
        self.assertEqual(result, rows[5:8])
        self.assertEqual(request.call_count, 2)

    def test_uuid_filters_are_split_into_short_urls_and_paginated(self):
        identifiers = [str(UUID(int=i)) for i in range(1, 600)]
        rows = [{'uuid_membre': value} for value in identifiers]
        filters = {'uuid_membre': 'in.({})'.format(','.join(identifiers)), 'active': 'eq.true'}

        def read(method, endpoint, params, **kwargs):
            self.assertLessEqual(len(self.client._build_url(endpoint, params).encode('utf-8')), 4000)
            self.assertEqual(params['active'], 'eq.true')
            chosen = set(params['uuid_membre'][4:-1].split(','))
            matching = [row for row in rows if row['uuid_membre'] in chosen]
            start, size = int(params['offset']), int(params['limit'])
            return matching[start:start + size]

        with patch.object(self.client, '_make_request', side_effect=read):
            self.assertEqual(self.client.select('membre', filters=filters, page_size=13), rows)

    def test_quoted_text_filters_preserve_commas_quotes_and_backslashes(self):
        values = [f'code,{i}' for i in range(500)] + ['say "hello"', 'path\\folder']
        quoted = ['"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"' for value in values]
        filters = {'name': 'in.({})'.format(','.join(quoted))}
        import csv

        def read(method, endpoint, params, **kwargs):
            self.assertLessEqual(len(self.client._build_url(endpoint, params).encode('utf-8')), 4000)
            names = next(csv.reader([params['name'][4:-1]], escapechar='\\'))
            start, size = int(params['offset']), int(params['limit'])
            return [{'name': name} for name in names[start:start + size]]

        with patch.object(self.client, '_make_request', side_effect=read):
            self.assertEqual(self.client.select('membre', filters=filters), [{'name': value} for value in values])

    def test_zero_limit_does_not_send_a_request(self):
        with patch.object(self.client, '_make_request') as request:
            self.assertEqual(self.client.select('membre', limit=0), [])
        request.assert_not_called()

    def test_mergin_merge_and_replace_use_configured_write_batches(self):
        rows = [{'id': i} for i in range(5)]
        for strategy in ('merge', 'replace'):
            with self.subTest(strategy=strategy):
                client = SimpleNamespace(insert=Mock(), delete=Mock())
                with patch.object(workflow, 'CONFIG', PluginConfig(migration_batch_size=2)):
                    result = workflow.MerginDataMerger(client).merge('membre', [], rows, strategy=strategy)
                self.assertEqual([len(c.args[1]) for c in client.insert.call_args_list], [2, 2, 1])
                self.assertEqual([row for c in client.insert.call_args_list for row in c.args[1]], rows)
                self.assertFalse(any(action['type'] == 'error' for action in result['actions']))


if __name__ == '__main__':
    unittest.main()
