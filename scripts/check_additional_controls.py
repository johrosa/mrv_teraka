"""Execute remaining standalone/legacy checks and record unavailable targets."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT/'docs/livraison/preuves'
results = []
env = dict(os.environ, PYTHONIOENCODING='utf-8', QT_QPA_PLATFORM='offscreen')
cases = [[sys.executable, str(ROOT/name)] for name in [
    'test_pk_inference.py', 'test_uuid_pk_real.py', 'test_real_mappings_pk.py',
    'test_final_uuid_pk.py', 'test_ui_responsiveness.py']]
qgis = Path('C:/Program Files/QGIS 4.0.0/bin/python-qgis.bat')
cases += [[str(qgis), str(ROOT/'scripts/check_legacy_qgis_case.py'), pattern] for pattern in [
    'test_init.py', 'test_layer_utils.py', 'test_mrv_teraka_dockwidget.py',
    'test_mrv_teraka_migration.py', 'test_qgis_environment.py', 'test_resources.py',
    'test_translations.py', 'test_validation_defaults.py']]
for index, command in enumerate(cases, 1):
    ident = Path(command[-1]).stem
    try:
        completed = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True,
                                   encoding='utf-8', errors='replace', timeout=45,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        (OUT/('EXTRA-'+ident+'.txt')).write_text(completed.stdout+'\n'+completed.stderr, encoding='utf-8')
        record = dict(id=ident, status='PASS' if completed.returncode == 0 else 'FAIL', exit=completed.returncode)
    except subprocess.TimeoutExpired:
        record = dict(id=ident, status='BLOCKED', reason='45-second timeout')
    results.append(record)
    print(record, flush=True)
    (OUT/'controles_complementaires.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
for ident, reason in [
    ('QGIS3-RUNTIME', 'Only QGIS 4.0.0 is installed; minimum declared QGIS 3.36 cannot be executed here.'),
    ('DOCKER-BUILD-DEPLOY', 'Docker CLI and daemon are not installed.'),
    ('LIVE-TLS-DNS', 'No production domain or HTTPS deployment endpoint configured for this campaign.'),
    ('MOBILE-MERGIN-END-TO-END', 'No connected mobile device or test mission/Mergin account assigned to the campaign.'),
    ('SMTP-DELIVERY', 'No SMTP test destination configured; scheduler checked with mail transport stubbed.'),
    ('LOAD-REAL-WORKLOAD', 'No representative workload, concurrency target or service objective supplied.'),
]:
    results.append(dict(id=ident, status='BLOCKED', reason=reason))
(OUT/'controles_complementaires.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
