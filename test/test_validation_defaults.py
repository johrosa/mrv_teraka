"""Repli vers les valeurs de la base et choix manuels dans le vrai dialogue QGIS."""

import importlib
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import patch

from qgis.core import QgsApplication
from qgis.PyQt import sip
from qgis.PyQt.QtCore import Qt


ROOT = Path(__file__).resolve().parents[1]
package = ModuleType('_validation_test_plugin')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
module = importlib.import_module('_validation_test_plugin.validation_dialog')
DataValidationDialog = module.DataValidationDialog
normalize_api_columns = importlib.import_module('_validation_test_plugin.config_postgrest').normalize_api_columns


class ValidationDefaultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qgs = QgsApplication([], False)
        cls.qgs.initQgis()

    @classmethod
    def tearDownClass(cls):
        cls.qgs.exitQgis()

    def dialog(self, collected, original, with_ui=False):
        if with_ui:
            dialog = DataValidationDialog(collected_data=collected, original_data=original)
        else:
            with patch.object(DataValidationDialog, 'initUI'):
                dialog = DataValidationDialog(collected_data=collected, original_data=original)
        self.addCleanup(sip.delete, dialog)
        return dialog

    def field_row(self, dialog, field):
        return next(row for row in range(dialog.table_diff.rowCount())
                    if dialog.table_diff.item(row, 0).text() == field)

    def test_missing_or_empty_values_keep_old_values_without_overwriting_false_or_zero(self):
        old = {'id': 1, 'missing': 'base', 'null': 'base', 'empty': 'base', 'spaces': 'base',
               'null_text': 'base', 'zero': 8, 'flag': True, 'changed': 'ancien'}
        new = {'id': 1, 'null': None, 'empty': '', 'spaces': '  ', 'null_text': 'NULL',
               'zero': 0, 'flag': False, 'changed': 'nouveau'}
        dialog = self.dialog([new], [old])
        row = dialog._build_validated_payload()[0]
        for key in ('missing', 'null', 'empty', 'spaces', 'null_text'):
            self.assertEqual(row[key], 'base')
        self.assertEqual(row['zero'], 0)
        self.assertIs(row['flag'], False)
        self.assertEqual(row['changed'], 'nouveau')
        self.assertNotIn('missing', new)
        self.assertIsNone(new['null'])
        self.assertEqual(old['changed'], 'ancien')

    def test_normalized_terrain_date_is_kept_instead_of_old_default(self):
        incoming = normalize_api_columns({'id': 1, 'Date_statut': '2026-11-26'}, ['id', 'date_statut'])
        dialog = self.dialog({'records': [incoming]},
                             {'records': [{'id': 1, 'date_statut': '2025-01-01'}]}, with_ui=True)
        dialog.show_comparison(0)
        row = self.field_row(dialog, 'date_statut')
        self.assertEqual(dialog._build_validated_payload()['records'][0]['date_statut'], '2026-11-26')
        self.assertEqual(dialog.table_diff.item(row, 2).checkState(), Qt.Checked)
        self.assertEqual(dialog.table_diff.item(row, 1).checkState(), Qt.Unchecked)

    def test_defaults_apply_to_all_tables_and_unvisited_pages(self):
        originals = {
            'records': [{'id': i, 'name': f'Nom {i}'} for i in range(520)],
            'other': [{'id': 1, 'geom': {'type': 'Point', 'coordinates': [47, -19]}, 'tags': ['a', 'b']}],
        }
        collected = {'records': [{'id': i} for i in range(520)], 'other': [{'id': 1, 'geom': None}]}
        dialog = self.dialog(collected, originals)
        payload = dialog._build_validated_payload()
        self.assertEqual(payload, originals)
        self.assertIsInstance(payload['other'][0]['geom'], dict)
        self.assertIsInstance(payload['other'][0]['tags'], list)

    def test_rows_match_uuid_after_reordering_and_new_rows_do_not_inherit_old_values(self):
        first = '00000000-0000-0000-0000-000000000001'
        second = '00000000-0000-0000-0000-000000000002'
        third = '00000000-0000-0000-0000-000000000003'
        originals = {'records': [{'uuid': first, 'name': 'Alice'}, {'uuid': second, 'name': 'Bob'}]}
        collected = {'records': [{'uuid': third}, {'uuid': '{' + second + '}'}, {'uuid': first}]}
        dialog = self.dialog(collected, originals)
        payload = dialog._build_validated_payload()['records']
        self.assertNotIn('name', payload[0])
        self.assertEqual(payload[1]['name'], 'Bob')
        self.assertEqual(payload[2]['name'], 'Alice')

    def test_base_is_preselected_and_rules_receive_completed_values(self):
        with patch.object(module.BusinessRulesEngine, 'validate_dataset', return_value={}) as validate:
            dialog = self.dialog({'records': [{'id': 1}]}, {'records': [{'id': 1, 'name': 'Alice'}]}, with_ui=True)
        self.assertEqual(validate.call_args.args[0]['records'][0]['name'], 'Alice')
        dialog.show_comparison(0)
        row = self.field_row(dialog, 'name')
        self.assertEqual(dialog.table_diff.item(row, 1).checkState(), Qt.Checked)
        self.assertEqual(dialog.table_diff.item(row, 2).checkState(), Qt.Unchecked)
        self.assertEqual(dialog.table_diff.item(row, 2).text(), '[absent]')
        self.assertEqual(dialog.table_diff.item(row, 3).text(), 'Alice')

    def test_manual_terrain_null_choice_survives_reopening_comparison(self):
        dialog = self.dialog({'records': [{'id': 1, 'name': None}]},
                             {'records': [{'id': 1, 'name': 'Alice'}]}, with_ui=True)
        dialog.show_comparison(0)
        row = self.field_row(dialog, 'name')
        dialog.table_diff.item(row, 2).setCheckState(Qt.Checked)
        dialog.show_comparison(0)
        row = self.field_row(dialog, 'name')
        self.assertIsNone(dialog._build_validated_payload()['records'][0]['name'])
        self.assertEqual(dialog.table_diff.item(row, 1).checkState(), Qt.Unchecked)
        self.assertEqual(dialog.table_diff.item(row, 2).checkState(), Qt.Checked)

    def test_manual_value_survives_reopening_without_signal_recursion(self):
        dialog = self.dialog({'records': [{'id': 1}]}, {'records': [{'id': 1, 'name': 'Alice'}]}, with_ui=True)
        dialog.show_comparison(0)
        row = self.field_row(dialog, 'name')
        dialog.table_diff.item(row, 3).setText('Correction manuelle')
        dialog.show_comparison(0)
        row = self.field_row(dialog, 'name')
        self.assertEqual(dialog.table_diff.item(row, 3).text(), 'Correction manuelle')
        self.assertEqual(dialog._build_validated_payload()['records'][0]['name'], 'Correction manuelle')
        self.assertEqual(dialog.table_diff.item(row, 1).checkState(), Qt.Unchecked)
        self.assertEqual(dialog.table_diff.item(row, 2).checkState(), Qt.Unchecked)

    def test_selecting_absent_terrain_does_not_publish_display_placeholder(self):
        dialog = self.dialog({'records': [{'id': 1}]}, {'records': [{'id': 1, 'name': 'Alice'}]}, with_ui=True)
        dialog.show_comparison(0)
        row = self.field_row(dialog, 'name')
        dialog.table_diff.item(row, 2).setCheckState(Qt.Checked)
        self.assertNotIn('name', dialog._build_validated_payload()['records'][0])


if __name__ == '__main__':
    unittest.main()
