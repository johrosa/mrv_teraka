"""Exercise the generated plugin in a real QGIS 4 / Qt 6 runtime, offline."""

import argparse
import importlib
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def run(plugin_path):
    from qgis.core import Qgis, QgsApplication, QgsProject, QgsVectorLayer
    from qgis.PyQt import sip
    from qgis.PyQt.QtCore import QSettings, QThread, QTimer, Qt, QT_VERSION_STR
    from qgis.PyQt.QtGui import QIcon
    from qgis.PyQt.QtWidgets import QApplication, QMainWindow, QListWidgetItem, QTextEdit

    if Qgis.QGIS_VERSION_INT < 40000 or not QT_VERSION_STR.startswith('6.'):
        raise RuntimeError('This check requires QGIS 4 and Qt 6')
    plugin_path = Path(plugin_path).resolve()
    sys.path.insert(0, str(plugin_path.parent))
    package_name = plugin_path.name

    def module(name):
        return importlib.import_module(f'{package_name}.{name}')

    print(f'QGIS {Qgis.QGIS_VERSION}, Qt {QT_VERSION_STR}', flush=True)
    package = importlib.import_module(package_name)
    main = module('mrv_teraka')
    workers = module('worker_thread')
    merger_module = module('mergin_workflow_manager')
    client_module = module('postgrest_client')
    layers = module('layer_utils')
    factory = module('layer_factory').LayerFactory

    class Qgis4Tests(unittest.TestCase):
        def setUp(self):
            self.widgets = []
            self.window = self.keep(QMainWindow())
            iface = Mock()
            iface.mainWindow.return_value = self.window
            iface.addToolBar.side_effect = self.window.addToolBar
            self.plugin = package.classFactory(iface)
            self.plugin.mergin_bridge.list_local_projects = Mock(return_value=[])
            self.plugin.mergin_manager.list_external_mergin_projects = Mock(return_value=[])

        def tearDown(self):
            self.plugin.conn_checker.stop()
            QgsProject.instance().clear()
            for widget in reversed(self.widgets):
                if not sip.isdeleted(widget):
                    sip.delete(widget)
            app.processEvents()

        def keep(self, widget):
            self.widgets.append(widget)
            return widget

        def wait_for(self, predicate):
            deadline = time.monotonic() + 10
            while not predicate() and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.005)
            self.assertTrue(predicate(), 'Worker/event loop did not finish within 10 seconds')

        def run_worker(self, task):
            results, failures = [], []
            worker = workers.Worker(task)
            worker.signals.finished.connect(results.append)
            worker.signals.error.connect(lambda exc, tb: failures.append(tb))
            worker.start()
            try:
                self.wait_for(lambda: bool(results or failures))
            finally:
                worker.cancel()
                worker.wait(2000)
            self.assertEqual(failures, [])
            return results[0]

        def data_error(self):
            return client_module.PostgRESTError(
                409, 'Conflict', '', 'POST', 'test', '', {'code': '23505', 'message': 'duplicate'},
            )

        def test_all_runtime_modules_import_and_icons_load(self):
            for path in plugin_path.glob('*.py'):
                if path.stem != '__init__':
                    module(path.stem)
            self.assertFalse(QIcon(':/plugins/mrv_teraka/icon.png').isNull())
            self.assertFalse(QIcon(':/plugins/mrv_teraka/login_icon.svg').isNull())

        def test_toolbar_loads_and_unloads_without_network_or_install(self):
            with patch.object(self.plugin, 'load_saved_token'), \
                    patch.object(self.plugin, 'ensure_fast_geo_dependencies'), \
                    patch.object(self.plugin.conn_checker, 'start'):
                self.plugin.initGui()
            self.assertEqual(len(self.plugin.actions), 2)
            self.plugin.unload()

        def test_dockwidget_and_commune_selection(self):
            self.plugin.load_layer_mappings = lambda: {'Test': {'endpoint': 'test'}}
            self.plugin.fetch_unique_regions = lambda: []
            dock = self.keep(main.MrvTerakaDockWidget(self.plugin))
            item = QListWidgetItem('Test commune')
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            dock.communesListWidget.addItem(item)
            dock.selectAllCommunesCheckBox.setChecked(True)
            self.assertEqual(item.checkState(), Qt.CheckState.Checked)
            dock.selectAllCommunesCheckBox.setChecked(False)
            self.assertEqual(item.checkState(), Qt.CheckState.Unchecked)
            dock.set_authenticated('Test', 'http://offline', role='validateur')
            self.assertTrue(dock.autoSyncButton.isEnabled())
            dock.set_unauthenticated()
            self.assertFalse(dock.groupBoxDB.isEnabled())

        def test_table_selection_signal_uses_checkstate_enum(self):
            dialog = self.keep(module('table_selection_dialog').TableSelectionDialog(['one', 'two']))
            dialog.select_all_checkbox.setChecked(True)
            self.assertTrue(all(box.isChecked() for box in dialog.checkboxes.values()))
            dialog.select_all_checkbox.setChecked(False)
            self.assertTrue(all(not box.isChecked() for box in dialog.checkboxes.values()))

        def test_mapping_and_authentication_dialogs(self):
            layer = QgsVectorLayer('Point?crs=EPSG:4326&field=id:integer', 'test', 'memory')
            mapping = module('layer_mapping_dialog')
            self.keep(mapping.FieldMappingDialog(layer=layer))
            self.keep(mapping.LayerMappingDialog(layers=[layer], endpoints=['test']))
            refresh = module('refresh_layers_dialog')
            self.keep(refresh.RefreshLayersDialog(layer_mappings={'Test': {'endpoint': 'test'}}))
            self.keep(refresh.EditMappingDialog(layer_name='Test', mapping={'endpoint': 'test'}))
            self.keep(module('auth_dialog').AuthDialog())
            actions = module('project_action_dialog')
            self.keep(actions.FieldMappingDialog(layer=layer, api_columns=['id']))
            self.keep(actions.MissionConfirmationDialog(suggested_name='test', layers_count=1))
            self.keep(actions.ProjectActionDialog(layer_info=[], endpoints=['test']))

        def test_table_and_geometry_layers_keep_fields_and_features(self):
            rows = [{'id': 1, 'name': 'Alice', 'active': True, 'value': 2.5}]
            for create in (layers.create_vector_layer, factory.create_table_layer_from_json):
                layer = create(rows, 'Test')
                self.assertTrue(layer.isValid())
                self.assertFalse(layer.isSpatial())
                self.assertEqual(layer.featureCount(), 1)
                self.assertEqual(next(layer.getFeatures())['name'], 'Alice')
            layer = layers.create_vector_layer([
                {'id': 1, 'geom': {'type': 'Point', 'coordinates': [47.5, -18.9]}},
                {'id': 2, 'geom': None},
            ], 'Points')
            self.assertTrue(layer.isValid())
            self.assertEqual(layer.featureCount(), 2)
            self.assertTrue(layer.isSpatial())

        def test_validation_keeps_base_defaults_and_manual_choices(self):
            dialog = self.keep(main.DataValidationDialog(
                collected_data={'test': [{'id': 1, 'name': None, 'date_statut': '2026-12-04'}]},
                original_data={'test': [{'id': 1, 'name': 'Alice', 'date_statut': '2025-01-01'}]},
            ))
            self.assertEqual(dialog._build_validated_payload()['test'][0]['name'], 'Alice')
            dialog.show_comparison(0)
            row = next(row for row in range(dialog.table_diff.rowCount())
                       if dialog.table_diff.item(row, 0).text() == 'name')
            dialog.table_diff.item(row, 3).setText('Manual')
            dialog.show_comparison(0)
            self.assertEqual(dialog._build_validated_payload()['test'][0]['name'], 'Manual')

        def test_error_viewer_works_without_webengine(self):
            viewer = module('django_error_viewer')
            with patch.object(viewer, 'QWebEngineView', None):
                dialog = self.keep(viewer.DjangoErrorViewer(error_data={
                    'status_code': 500, 'reason': 'Error', 'html': '<html><body>Test</body></html>',
                }))
            self.assertTrue(dialog.findChildren(QTextEdit))

        def test_real_error_dialog_offers_both_modes(self):
            for label, expected in (('Annulation par lots', False), ('Isolation des erreurs', True)):
                def click_choice(label=label):
                    dialog = QApplication.activeModalWidget()
                    button = next(button for button in dialog.buttons() if button.text() == label)
                    button.click()

                QTimer.singleShot(0, click_choice)
                self.assertEqual(self.plugin.choose_error_isolation('test', self.data_error(), 4), expected)

        def test_prompt_crosses_real_qt_threads_and_remembers_choice(self):
            calls = []

            def choose(*args):
                self.assertEqual(QThread.currentThread(), app.thread())
                calls.append(args)
                return True

            prompt = workers.ErrorIsolationPrompt(choose)
            self.assertEqual(calls, [])
            result = self.run_worker(lambda worker: [prompt('test', self.data_error(), 4),
                                                    prompt('other', self.data_error(), 2)])
            self.assertEqual(result, [True, True])
            self.assertEqual(len(calls), 1)

        def test_qgs_task_pauses_for_choice_then_isolates_one_bad_row(self):
            successful, finished, calls = [], [], []

            def insert(endpoint, rows, **kwargs):
                if any(row['id'] == 2 for row in rows):
                    raise self.data_error()
                successful.extend(row['id'] for row in rows)

            def choose(*args):
                self.assertEqual(QThread.currentThread(), app.thread())
                calls.append(args)
                return True

            prompt = workers.ErrorIsolationPrompt(choose)
            from qgis.core import QgsTask
            task = QgsTask.fromFunction(
                'Offline migration test', main.MrvTeraka._do_migration_task,
                migration_data=[('Test', 'test', 'id', [{'id': i} for i in range(4)])],
                postgrest_client=SimpleNamespace(insert=insert), on_batch_error=prompt,
                on_finished=lambda exc, result=None: finished.append((exc, result)),
            )
            prompt.is_cancelled = task.isCanceled
            QgsApplication.taskManager().addTask(task)
            self.wait_for(lambda: bool(finished))
            self.assertIsNone(finished[0][0])
            self.assertEqual(finished[0][1]['errors_count'], 1)
            self.assertEqual(successful, [0, 1, 3])
            self.assertEqual(len(calls), 1)

        def test_repeated_worker_runs_keep_batch_or_isolation_choices(self):
            for isolate in (False, True) * 5:
                choose = Mock(return_value=isolate)
                prompt = workers.ErrorIsolationPrompt(choose)
                client = SimpleNamespace(insert=Mock(side_effect=self.data_error()))
                merger = merger_module.MerginDataMerger(client, on_batch_error=prompt)
                result = self.run_worker(lambda worker: merger.merge(
                    'test', [], [{'id': 1}, {'id': 2}],
                ))
                choose.assert_called_once()
                self.assertEqual(client.insert.call_count, 3 if isolate else 1)
                self.assertEqual(sum(a.get('count', 0) for a in result['actions']), 2)

    with TemporaryDirectory(prefix='teraka-qgis4-settings-') as settings_dir:
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, settings_dir)
        app = QgsApplication([], False)
        app.initQgis()
        QSettings().setValue('locale/userLocale', 'en_US')
        try:
            suite = unittest.defaultTestLoader.loadTestsFromTestCase(Qgis4Tests)
            result = unittest.TextTestRunner(verbosity=2).run(suite)
        finally:
            QgsProject.instance().clear()
            app.exitQgis()
        return result.wasSuccessful()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plugin', type=Path, default=Path(__file__).resolve().parents[1]
                        / 'dist' / 'qgis4' / 'mrv_teraka_qgis4')
    arguments = parser.parse_args()
    sys.exit(0 if run(arguments.plugin) else 1)
