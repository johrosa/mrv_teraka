"""Recheck API fixtures in a previously created isolated acceptance cluster."""
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import time

import psycopg2
from psycopg2 import sql
import requests

from run_delivery_controls import ROOT, BACKEND, PROOFS, PG, HIDDEN

work = Path(sys.argv[1]).resolve()
work.relative_to((ROOT/'dist/documentation/recette').resolve())
data = work/'pgdata'
assert data.is_dir()
opts = (data/'postmaster.opts').read_text()
port_match = re.search(r'"-p"\s+"?(\d+)', opts)
port = int(port_match[1]) if port_match else int(re.findall(
    r'listening on IPv4 address .* port (\d+)', (work/'postgres.log').read_text())[-1])
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    api_port = sock.getsockname()[1]
password, secret = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
env = dict(os.environ, PGHOST='127.0.0.1', PGPORT=str(port), PGUSER='teraka_recette_admin',
           PGDATABASE='teraka_recette', PGPASSWORD=password, PGCONNECT_TIMEOUT='4')
hba = data/'pg_hba.conf'
original_hba = hba.read_text()
# This rule applies only to the independent loopback test cluster. It is removed
# immediately after replacing the generated test role password, before API work.
hba.write_text('host all teraka_recette_admin 127.0.0.1/32 trust\n'+original_hba)
postgrest = None
started = False
def pg_ctl(action):
    with (work/'recheck-pgctl.log').open('a') as stream:
        args = [str(PG/'pg_ctl.exe'), '-D', str(data), '-w']
        args += ['-l', str(work/'postgres.log'), '-o', f'-h 127.0.0.1 -p {port}'] if action == 'start' else ['-m', 'fast']
        return subprocess.run(args+[action], env=env, stdout=stream, stderr=stream,
                              timeout=30, creationflags=HIDDEN).returncode
try:
    if pg_ctl('start'):
        raise RuntimeError('Isolated cluster startup failed')
    started = True
    c = psycopg2.connect(host='127.0.0.1', port=port, dbname='teraka_recette', user='teraka_recette_admin')
    c.autocommit = True
    with c.cursor() as cursor:
        cursor.execute(sql.SQL('ALTER ROLE teraka_recette_admin PASSWORD {}').format(sql.Literal(password)))
        hba.write_text(original_hba)
        cursor.execute('SELECT pg_reload_conf()')
    c.close()
    env.update(CONDA_PREFIX=str(Path(sys.executable).parent), PYTHONIOENCODING='utf-8',
               DJANGO_SETTINGS_MODULE='config.settings', DB_HOST='127.0.0.1', DB_PORT=str(port),
               DB_USER='teraka_recette_admin', DB_PASSWORD=password, DB_NAME='teraka_recette',
               DJANGO_SECRET_KEY=secret, ALLOWED_HOSTS='testserver,localhost,127.0.0.1', DEBUG='False', ENV='production',
               POSTGREST_UPSTREAM=f'http://127.0.0.1:{api_port}',
               PGRST_DB_URI=f'postgres://teraka_recette_admin:{password}@127.0.0.1:{port}/teraka_recette',
               PGRST_DB_ANON_ROLE='web_anon', PGRST_DB_SCHEMAS='public',
               PGRST_DB_PRE_REQUEST='public.enforce_api_identity',
               PGRST_SERVER_HOST='127.0.0.1', PGRST_SERVER_PORT=str(api_port), PGRST_JWT_SECRET=secret)
    env.pop('DATABASE_URL', None)
    # Apply the corrected code only to this independent test cluster first.
    migration = subprocess.run([sys.executable, 'manage.py', 'migrate', '--noinput'],
                               cwd=BACKEND, env=env, capture_output=True, text=True,
                               encoding='utf-8', errors='replace', timeout=90, creationflags=HIDDEN)
    (PROOFS/'MIGRATION-CORRECTIONS.txt').write_text(migration.stdout+'\n'+migration.stderr, encoding='utf-8')
    if migration.returncode:
        raise RuntimeError('Isolated migration failed; see MIGRATION-CORRECTIONS.txt')
    with (work/'recheck-postgrest.log').open('w') as stream:
        postgrest = subprocess.Popen([str(BACKEND/'api/postgrest.exe')], env=env, cwd=work,
                                     stdout=stream, stderr=stream, creationflags=HIDDEN)
    for _ in range(100):
        try:
            if requests.get(f'http://127.0.0.1:{api_port}/', timeout=1).status_code == 200:
                break
        except requests.RequestException:
            pass
        time.sleep(.1)
    old = PROOFS/'API-SECURITY.json'
    if old.exists():
        (work/'API-SECURITY-initial.json').write_bytes(old.read_bytes())
    result = subprocess.run([sys.executable, str(BACKEND/'scripts/controle_recette_api.py')],
                            cwd=BACKEND, env=env, capture_output=True, text=True,
                            encoding='utf-8', errors='replace', timeout=180, creationflags=HIDDEN)
    log = result.stdout+'\n'+result.stderr
    for value in [password, secret]:
        log = log.replace(value, '[REDACTED]')
    (PROOFS/'API-SECURITY.txt').write_text(log, encoding='utf-8')
    print(log[-3500:])
finally:
    hba.write_text(original_hba)
    if postgrest is not None:
        postgrest.terminate()
        postgrest.wait(timeout=10)
    if started:
        print('ISOLATED_CLUSTER_STOP', pg_ctl('stop'))
