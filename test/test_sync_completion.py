"""Partial publication and cancellation keep data available for retry."""

import ast
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from mergin_workflow_manager import MerginDataMerger, MerginWorkflowManager


class SyncCompletionTests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[1] / 'mrv_teraka.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        plugin_class = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                            and node.name == 'MrvTeraka')
        sync = next(node for node in plugin_class.body if isinstance(node, ast.FunctionDef)
                    and node.name == 'sync_validated_data_to_backend')
        callbacks = [node for node in sync.body if isinstance(node, ast.FunctionDef)
                     and node.name in ('on_sync_finished', 'on_sync_cancelled')]
        self.plugin = Mock()
        self.plugin.tr = lambda text: text
        self.validated = {'test': [{'id': 1}, {'id': 2}]}
        self.plugin.current_validated_data = self.validated
        namespace = {'self': self.plugin}
        exec(compile(ast.Module(body=callbacks, type_ignores=[]), str(source), 'exec'), namespace)
        self.finished = namespace['on_sync_finished']
        self.cancelled = namespace['on_sync_cancelled']

    def test_partial_success_keeps_validated_data_and_retry_available(self):
        self.finished([{'actions': [{'type': 'inserted', 'id': 1},
                                   {'type': 'error', 'count': 1, 'msg': 'rejected'}]}])
        self.assertIs(self.plugin.current_validated_data, self.validated)
        self.plugin.set_sync_ready.assert_called_once_with(True)
        self.plugin.show_warning.assert_called_once()
        self.plugin.show_info.assert_not_called()

    def test_complete_success_clears_validated_data(self):
        self.finished([{'actions': [{'type': 'inserted', 'id': 1}]}])
        self.assertIsNone(self.plugin.current_validated_data)
        self.plugin.set_sync_ready.assert_called_once_with(False)
        self.plugin.show_info.assert_called_once()

    def test_cancellation_preserves_data_and_reenables_button(self):
        self.cancelled()
        self.assertIs(self.plugin.current_validated_data, self.validated)
        self.plugin.dockwidget.autoSyncButton.setEnabled.assert_called_once_with(True)
        self.plugin.set_sync_ready.assert_called_once_with(True)

    def test_empty_worker_result_does_not_claim_success(self):
        self.finished(None)
        self.assertIs(self.plugin.current_validated_data, self.validated)
        self.plugin.show_info.assert_not_called()

    def test_partial_sync_is_saved_without_completing_project(self):
        with TemporaryDirectory() as directory:
            manager = MerginWorkflowManager(directory)
            project_id = manager.create_project('Test', ['test'])
            manager.update_stage = Mock()
            manager.sync_to_api(project_id, {'status': 'partial'})
            manager.update_stage.assert_not_called()
            saved = json.loads((Path(manager.projects_dir) / project_id / 'sync_results.json')
                               .read_text(encoding='utf-8'))
            self.assertEqual(saved['status'], 'partial')
            self.assertNotIn('synced_at', saved)
            manager.sync_to_api(project_id, {'status': 'synced'})
            manager.update_stage.assert_called_once_with(project_id, 7)

    def test_cancelled_merge_sends_no_new_writes(self):
        client = SimpleNamespace(insert=Mock(), delete=Mock())
        merger = MerginDataMerger(client, isolate_errors=True, is_cancelled=lambda: True)
        merger.merge('test', [{'id': 1}], [{'id': 2}])
        client.insert.assert_not_called()
        client.delete.assert_not_called()


if __name__ == '__main__':
    unittest.main()
