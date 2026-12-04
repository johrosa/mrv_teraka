"""Choix différé et attente du worker, avec un dispatcher Qt simulé."""

import ast
from pathlib import Path
from queue import Queue
from threading import Event, Thread, current_thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


class ErrorIsolationPromptTests(unittest.TestCase):
    def setUp(self):
        self.pending = Queue()
        main_thread = current_thread()
        pending = self.pending

        class Object:
            def __init__(self):
                self.requested = SimpleNamespace(connect=self.connect, emit=self.emit)

            def connect(self, callback, connection_type):
                self.callback = callback

            def emit(self, request):
                pending.put((self.callback, request))

            def thread(self):
                return main_thread

        source = Path(__file__).resolve().parents[1] / 'worker_thread.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        node = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                    and node.name == 'ErrorIsolationPrompt')
        namespace = {
            'QObject': Object, 'QThread': SimpleNamespace(currentThread=current_thread),
            'Qt': SimpleNamespace(QueuedConnection=1), 'Event': Event,
            'pyqtSignal': lambda *args: None, 'pyqtSlot': lambda *args: lambda method: method,
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'), namespace)
        self.prompt_type = namespace['ErrorIsolationPrompt']

    def test_no_dialog_at_construction_and_choice_is_reused(self):
        choose = Mock(return_value=True)
        prompt = self.prompt_type(choose)
        choose.assert_not_called()
        error = ValueError('bad row')
        self.assertTrue(prompt('test', error, 4))
        self.assertTrue(prompt('other', error, 2))
        choose.assert_called_once_with('test', error, 4)

    def test_batch_choice_is_cached_and_new_operation_asks_again(self):
        choose = Mock(return_value=False)
        prompt = self.prompt_type(choose)
        self.assertFalse(prompt('test', ValueError(), 4))
        self.assertFalse(prompt('test', ValueError(), 4))
        choose.assert_called_once()
        self.assertFalse(self.prompt_type(choose)('test', ValueError(), 4))
        self.assertEqual(choose.call_count, 2)

    def test_worker_waits_for_choice_on_main_thread(self):
        callback_threads = []
        result = []

        def choose(*args):
            callback_threads.append(current_thread())
            return True

        prompt = self.prompt_type(choose)
        worker = Thread(target=lambda: result.append(prompt('test', ValueError(), 4)), daemon=True)
        worker.start()
        callback, request = self.pending.get(timeout=2)
        self.assertEqual(callback_threads, [])
        self.assertTrue(worker.is_alive())
        callback(request)
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result, [True])
        self.assertEqual(callback_threads, [current_thread()])

    def test_cancelled_worker_does_not_wait_for_or_show_dialog(self):
        choose = Mock(return_value=True)
        prompt = self.prompt_type(choose)
        prompt.is_cancelled = lambda: True
        result = []
        worker = Thread(target=lambda: result.append(prompt('test', ValueError(), 4)), daemon=True)
        worker.start()
        callback, request = self.pending.get(timeout=2)
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        callback(request)
        choose.assert_not_called()
        self.assertEqual(result, [False])

    def test_dialog_failure_releases_worker_and_propagates_error(self):
        prompt = self.prompt_type(Mock(side_effect=RuntimeError('dialog failed')))
        failures = []

        def run():
            try:
                prompt('test', ValueError(), 4)
            except RuntimeError as exc:
                failures.append(str(exc))

        worker = Thread(target=run, daemon=True)
        worker.start()
        callback, request = self.pending.get(timeout=2)
        callback(request)
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, ['dialog failed'])


if __name__ == '__main__':
    unittest.main()
