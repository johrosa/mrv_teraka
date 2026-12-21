"""Run one existing QGIS test module in a separate, offline settings profile."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'test'))
sys.path.insert(0, str(ROOT.parent))
from qgis.PyQt.QtCore import QSettings
with TemporaryDirectory(prefix='teraka-legacy-qgis-') as profile:
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, profile)
    with patch('requests.sessions.Session.request', side_effect=RuntimeError('Network disabled for legacy UI checks')):
        suite = unittest.defaultTestLoader.discover(str(ROOT/'test'), pattern=sys.argv[1], top_level_dir=str(ROOT))
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
