"""Check the QGIS 4 copy and ZIP without requiring QGIS or network access."""

import ast
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('build_qgis4', ROOT / 'scripts' / 'build_qgis4.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class Qgis4BuildTests(unittest.TestCase):
    def test_conversion_preserves_unicode_comments_and_literal_values(self):
        source = (
            '# Vérification Qt.Checked\n'
            'label = "Été Qt.Checked et dialog.exec_()"; value = Qt.Checked\n'
            'QtCore.Qt.Unchecked\n'
            'dialog.exec_()\n'
            'checkbox.stateChanged.connect(callback)\n'
        )
        converted = builder.convert_python(source)
        self.assertIn('# Vérification Qt.Checked', converted)
        self.assertIn('"Été Qt.Checked et dialog.exec_()"', converted)
        self.assertIn('value = Qt.CheckState.Checked', converted)
        self.assertIn('QtCore.Qt.CheckState.Unchecked', converted)
        self.assertIn('dialog.exec()', converted)
        self.assertIn('checkbox.checkStateChanged.connect(callback)', converted)

    def test_conversion_moves_action_and_uses_qmetatype(self):
        source = ('from qgis.PyQt.QtWidgets import QAction, QMessageBox\n'
                  'from qgis.PyQt.QtCore import QVariant, Qt\n'
                  'kind = QVariant.String\n'
                  'answer = AuthDialog.Accepted\n')
        converted = builder.convert_python(source)
        self.assertIn('from qgis.PyQt.QtGui import QAction', converted)
        self.assertIn('from qgis.PyQt.QtWidgets import QMessageBox', converted)
        self.assertIn('QMetaType.Type.QString', converted)
        self.assertIn('AuthDialog.DialogCode.Accepted', converted)
        self.assertNotIn('QVariant', converted)

    def test_build_contains_runtime_and_assets_but_no_profiles_or_user_data(self):
        with TemporaryDirectory() as directory:
            plugin, archive = builder.build(directory)
            metadata = (plugin / 'metadata.txt').read_text(encoding='utf-8')
            self.assertIn('qgisMinimumVersion = 4.0', metadata)
            self.assertIn('qgisMaximumVersion = 4.99', metadata)
            self.assertTrue((plugin / 'worker_thread.py').is_file())
            for path in plugin.glob('*.py'):
                source = path.read_text(encoding='utf-8')
                ast.parse(source)
                self.assertNotIn('from PyQt5', source)
            with ZipFile(archive) as bundle:
                self.assertIsNone(bundle.testzip())
                names = bundle.namelist()
            self.assertTrue(all(name.startswith(builder.PLUGIN_NAME + '/') for name in names))
            self.assertFalse(any(part in name for name in names
                                 for part in ('__pycache__', '.git/', '.env', 'mergin_workflows/projects')))
            manifest = json.loads((plugin / 'qgis4-build.json').read_text(encoding='utf-8'))
            self.assertIn('layer_table_mapping.json', manifest['sources_sha256'])
            # Rebuilding removes stale generated files, not source files.
            (plugin / 'stale.py').touch()
            builder.build(directory)
            self.assertFalse((plugin / 'stale.py').exists())

    def test_build_does_not_overwrite_an_unrelated_directory(self):
        with TemporaryDirectory() as directory:
            plugin = Path(directory) / builder.PLUGIN_NAME
            plugin.mkdir()
            original = plugin / 'keep.txt'
            original.write_text('keep', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'unrecognised'):
                builder.build(directory)
            self.assertEqual(original.read_text(encoding='utf-8'), 'keep')


if __name__ == '__main__':
    unittest.main()
