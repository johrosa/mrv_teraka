"""Run the offline regression suite with standard Python (no QGIS required)."""

from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
PATTERNS = (
    'test_api_load_filters.py', 'test_api_read_batches.py', 'test_api_write_mapping.py',
    'test_commune_read_batches.py', 'test_connection_session.py',
    'test_error_isolation_prompt.py', 'test_plugin_config.py', 'test_reference_reload.py',
    'test_qgis4_build.py', 'test_sync_completion.py',
)


if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    suite = unittest.TestSuite(loader.discover(str(ROOT / 'test'), pattern=pattern)
                               for pattern in PATTERNS)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
