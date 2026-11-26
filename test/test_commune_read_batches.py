"""Régression des chargements QGIS refusés par Nginx avec HTTP 414."""

import unittest
from unittest.mock import patch

from test_connection_session import client_module
from plugin_config import PluginConfig


class CommuneReadBatchTests(unittest.TestCase):
    def setUp(self):
        self.client = client_module.PostgREST('http://100.102.9.89:8081')

    def test_large_selection_is_paginated_in_short_urls_without_losing_rows(self):
        codes = list(range(100000, 102000))
        rows = [
            {'id': index * 2 + part, 'c_com': code}
            for index, code in enumerate(codes) for part in range(2)
        ]
        filters = {'c_com': 'in.({})'.format(','.join(map(str, codes))), 'active': 'eq.true'}
        original_filters = dict(filters)

        def request(method, endpoint, params, **kwargs):
            self.assertLessEqual(len(self.client._build_url(endpoint, params)), self.client.MAX_READ_URL_LENGTH)
            self.assertEqual(params['active'], 'eq.true')
            self.assertEqual(params['select'], 'id,c_com')
            self.assertFalse(kwargs['show_error_ui'])
            selected = {int(code) for code in params['c_com'][4:-1].split(',')}
            matching = [row for row in rows if row['c_com'] in selected]
            offset, limit = int(params['offset']), int(params['limit'])
            return matching[offset:offset + limit]

        for endpoint in ('commune', 'communes', 'users'):
            with self.subTest(endpoint=endpoint), patch.object(self.client, '_make_request', side_effect=request) as mocked:
                result = self.client.select(endpoint, select='id,c_com', filters=filters, page_size=100, show_error_ui=False)
                self.assertEqual(result, rows)
                self.assertGreater(mocked.call_count, 1)
                self.assertTrue(any(int(call.kwargs['params']['offset']) > 0 for call in mocked.call_args_list))
        self.assertEqual(filters, original_filters)

    def test_repeated_numeric_codes_do_not_duplicate_results(self):
        filters = {'c_com': 'in.({})'.format(','.join(['1', '01', '2'] * 1000))}
        with patch.object(self.client, '_make_request', return_value=[{'c_com': 1}, {'c_com': 2}]) as request:
            result = self.client.select('commune', filters=filters)
        self.assertEqual(result, [{'c_com': 1}, {'c_com': 2}])
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs['params']['c_com'], 'in.(1,2)')

    def test_small_filter_keeps_existing_request(self):
        filters = {'c_com': 'in.(1,2)', 'active': 'eq.true'}
        with patch.object(self.client, '_make_request', return_value=[]) as request:
            self.client.select('commune', filters=filters)
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs['params']['c_com'], filters['c_com'])

    def test_global_query_options_are_not_applied_separately_to_each_batch(self):
        filters = {'c_com': 'in.({})'.format(','.join(map(str, range(2000))))}
        for options in ({'order': 'commune.asc'}, {'limit': 1}, {'offset': 10},
                        {'auto_paginate': False}, {'select': 'count()'}):
            with self.subTest(options=options), patch.object(self.client, '_make_request', return_value=[]) as request:
                self.client.select('commune', filters=filters, **options)
            request.assert_called_once()
            self.assertEqual(request.call_args.kwargs['params']['c_com'], filters['c_com'])

    def test_negated_membership_filter_is_not_split_into_a_union(self):
        filters = {'c_com': 'not.in.({})'.format(','.join(map(str, range(2000))))}
        with patch.object(self.client, '_make_request', return_value=[]) as request:
            self.client.select('commune', filters=filters)
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs['params']['c_com'], filters['c_com'])

    def test_quoted_membership_values_are_preserved(self):
        filters = {'c_com': 'in.({})'.format(','.join(['"code,with,commas"'] * 500))}
        with patch.object(self.client, '_make_request', return_value=[]) as request:
            self.client.select('commune', filters=filters)
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs['params']['c_com'], 'in.("code,with,commas")')

    def test_read_failure_is_propagated_without_returning_partial_data(self):
        filters = {'c_com': 'in.({})'.format(','.join(map(str, range(2000))))}
        error = client_module.PostgRESTError(502, 'Bad Gateway', '', 'GET', 'commune', 'upstream unavailable')
        calls = 0

        def read(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return [{'id': 1}]
            raise error

        with patch.object(client_module, 'CONFIG', PluginConfig(read_retries=2)), \
                patch.object(client_module.time, 'sleep'), \
                patch.object(self.client, '_make_request', side_effect=read) as request:
            with self.assertRaises(client_module.PostgRESTError) as raised:
                self.client.select('commune', filters=filters)
        self.assertIs(raised.exception, error)
        self.assertEqual(request.call_count, 4)


if __name__ == '__main__':
    unittest.main()
