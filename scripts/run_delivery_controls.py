"""Execute delivery controls against an isolated local PostgreSQL cluster.

The source database is only read (catalog SELECT and pg_dump). Restores,
migrations, test accounts and writes use a separate cluster and random ports.
Private dumps and generated credentials stay under ignored dist/documentation.
Only sanitized logs and results are copied to docs/livraison/preuves.
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import runpy
import secrets
import shutil
import socket
import subprocess
import sys
import time
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT.parent / 'backend_django'
PROOFS = ROOT / 'docs/livraison/preuves'
PG = Path('C:/Program Files/PostgreSQL/17/bin')
PRIVATE = ROOT / 'dist/documentation/recette' / datetime.now().strftime('%Y%m%d_%H%M%S')
RESUME = '--resume' in sys.argv
if RESUME:
    PRIVATE = Path(sys.argv[sys.argv.index('--resume')+1]).resolve()
    PRIVATE.relative_to((ROOT/'dist/documentation/recette').resolve())
RESULTS = []
HIDDEN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
REDACT = []


def clean(text):
    for value in REDACT:
        if value:
            text = text.replace(str(value), '[REDACTED]')
    return text


def save():
    PROOFS.mkdir(parents=True, exist_ok=True)
    payload = {'executed_at': datetime.now(timezone.utc).isoformat(),
               'scope': 'Local source read-only; independent disposable PostgreSQL cluster for writes.',
               'controls': RESULTS}
    (PROOFS / 'controles_livraison.json').write_text(
        clean(json.dumps(payload, ensure_ascii=False, indent=2)), encoding='utf-8')


def record(ident, status, detail, **more):
    RESULTS.append(dict(id=ident, status=status, detail=detail, **more))
    save()
    print(f'{ident}: {status}: {clean(str(detail))[:250]}', flush=True)


def command(ident, args, env=None, cwd=BACKEND, timeout=180, expected=0):
    started = time.monotonic()
    try:
        result = subprocess.run([str(x) for x in args], cwd=cwd, env=env,
                                capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=timeout, creationflags=HIDDEN)
        log = clean(result.stdout + '\n' + result.stderr)
        (PROOFS / (ident + '.txt')).write_text(log, encoding='utf-8')
        accepted = result.returncode == expected
        extra = ''
        if ident.startswith('DJANGO-DEPLOY') and 'security.W' in log:
            accepted, extra = False, '; deployment security warnings remain'
        if ident in {'DB-WRITE-SAFETY', 'DB-HISTORY'}:
            try:
                report = json.loads(result.stdout)
                if report.get('issues'):
                    accepted, extra = False, f'; {len(report["issues"])} diagnostic issue(s)'
            except ValueError:
                accepted, extra = False, '; diagnostic output is not valid JSON'
        record(ident, 'PASS' if accepted else 'FAIL',
               f'exit={result.returncode}{extra}; see {ident}.txt',
               seconds=round(time.monotonic()-started, 3))
        return result.returncode == expected
    except (OSError, subprocess.TimeoutExpired) as exc:
        record(ident, 'BLOCKED', type(exc).__name__ + ': ' + clean(str(exc)))
        return False


def pg_command(args, env, timeout=180):
    # A Windows postmaster can inherit a captured pipe and keep communicate()
    # waiting after pg_ctl exits. Use an ordinary file for this one command.
    if Path(args[0]).stem == 'pg_ctl':
        with (PRIVATE/'pg_ctl.log').open('a', encoding='utf-8') as log:
            result = subprocess.run([str(x) for x in args], env=env, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=timeout, creationflags=HIDDEN)
        if result.returncode:
            raise RuntimeError('pg_ctl failed; see private pg_ctl.log')
        return ''
    result = subprocess.run([str(x) for x in args], env=env,
                            capture_output=True, text=True, encoding='utf-8',
                            errors='replace', timeout=timeout, creationflags=HIDDEN)
    if result.returncode:
        raise RuntimeError(clean(result.stderr[-2500:]))
    return result.stdout


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def backend_unit():
    sys.path.insert(0, str(BACKEND))
    import django
    django.setup()
    suite = unittest.TestSuite()
    loader = unittest.TestLoader()
    for filename in ['test_settings_configuration.py', 'test_server_launcher.py',
                     'test_postgrest_proxy_timeout.py', 'test_rbac_import_atomic.py',
                     'test_bosquet_history.py', 'test_write_safety.py',
                     'test_user_admin_passwords.py', 'test_jwt_role_claims.py']:
        suite.addTests(loader.discover(str(BACKEND/'tests'), pattern=filename))
    suite.addTests(loader.discover(str(BACKEND), pattern='test_rbac_sync.py'))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def syntax_checks():
    errors, counts = [], {}
    for repo in [ROOT, BACKEND]:
        files = [p for p in repo.rglob('*.py') if not any(
            part in {'.git', 'dist', '__pycache__', '.venv', 'venv', 'env'} for part in p.relative_to(repo).parts)]
        for path in files:
            try:
                ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
            except Exception as exc:
                errors.append(f'{path.relative_to(repo)}: {type(exc).__name__}: {exc}')
        counts[repo.name] = len(files)
    for path in ROOT.glob('*.ui'):
        ET.parse(path)
    for name in ['layer_table_mapping.json']:
        json.loads((ROOT/name).read_text(encoding='utf-8-sig'))
    record('SRC-SYNTAX', 'FAIL' if errors else 'PASS', {'files': counts, 'errors': errors})


def main():
    import psycopg2
    from psycopg2 import sql
    PROOFS.mkdir(parents=True, exist_ok=True)
    PRIVATE.mkdir(parents=True, exist_ok=RESUME)
    if RESUME and (PROOFS/'controles_livraison.json').exists():
        RESULTS.extend(json.loads((PROOFS/'controles_livraison.json').read_text(encoding='utf-8'))['controls'])
    syntax_checks()
    cfg = runpy.run_path(str(BACKEND/'config/settings.py'))
    database = cfg['DATABASES']['default']
    REDACT.extend([database.get('PASSWORD'), cfg.get('SECRET_KEY')])
    env = os.environ.copy()
    env.update(CONDA_PREFIX=str(Path(sys.executable).parent),
               DJANGO_SETTINGS_MODULE='config.settings', PYTHONIOENCODING='utf-8',
               TERAKA_TEST_POSTGRES='0')
    command('BACKEND-UNIT', [sys.executable, __file__, '--backend-unit'], env=env)
    command('PYTHON-PIP-CHECK', [sys.executable, '-m', 'pip', 'check'], env=env)
    docker = shutil.which('docker')
    record('DOCKER-RUNTIME', 'PASS' if docker else 'BLOCKED',
           'Docker CLI available' if docker else 'Docker CLI is not installed; image build, Compose and container checks unavailable.')
    if docker:
        command('DOCKER-VERSION', [docker, 'version'], env=env)
    source = psycopg2.connect(host=database['HOST'], port=database['PORT'],
                              dbname=database['NAME'], user=database['USER'],
                              password=database['PASSWORD'], connect_timeout=5)
    source.set_session(readonly=True)
    with source.cursor() as cursor:
        cursor.execute("SET LOCAL statement_timeout='20s'")
        cursor.execute("SELECT version(), (SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind='r')")
        version, table_count = cursor.fetchone()
        cursor.execute("SELECT name FROM django_migrations WHERE app='core' ORDER BY name")
        migrations = [row[0] for row in cursor.fetchall()]
        cursor.execute("SELECT count(*) FROM public.users")
        users = cursor.fetchone()[0]
        cursor.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' ORDER BY table_name")
        table_names = [row[0] for row in cursor.fetchall()]
    source.rollback()
    source.close()
    record('DB-SOURCE-READ', 'PASS', dict(version=version, public_tables=table_count,
                                       user_count=users, core_migrations=migrations))
    source_env = env.copy()
    source_env.update(PGHOST=str(database['HOST']), PGPORT=str(database['PORT']),
                      PGDATABASE=database['NAME'], PGUSER=database['USER'],
                      PGPASSWORD=database['PASSWORD'], PGCONNECT_TIMEOUT='5')
    if not RESUME:
        if '--reuse-backup' in sys.argv:
            previous = Path(sys.argv[sys.argv.index('--reuse-backup')+1]).resolve()
            previous.relative_to((ROOT/'dist/documentation/recette').resolve())
            shutil.copy2(previous/'source.dump', PRIVATE/'source.dump')
            shutil.copy2(previous/'globals.sql', PRIVATE/'globals.sql')
        else:
            pg_command([PG/'pg_dump.exe', '-Fc', '--lock-wait-timeout=10s', '-f', PRIVATE/'source.dump'], source_env)
            pg_command([PG/'pg_dumpall.exe', '--globals-only', '--no-role-passwords', '-f', PRIVATE/'globals.sql'], source_env)
    record('BACKUP-DUMP', 'PASS', 'Custom-format database dump and globals without role passwords created in ignored private working directory.',
           bytes=(PRIVATE/'source.dump').stat().st_size)
    port, api_port = free_port(), free_port()
    password, jwt_secret = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    if RESUME:
        port = int((PRIVATE/'pgdata/postmaster.pid').read_text().splitlines()[3])
        password = (PRIVATE/'init-password.txt').read_text(encoding='utf-8')
    REDACT.extend([password, jwt_secret])
    password_file = PRIVATE/'init-password.txt'
    password_file.write_text(password, encoding='utf-8')
    pg_env = env.copy()
    pg_env.update(PGHOST='127.0.0.1', PGPORT=str(port), PGUSER='teraka_recette_admin',
                  PGPASSWORD=password, PGDATABASE='postgres', PGCONNECT_TIMEOUT='5')
    data = PRIVATE/'pgdata'
    started, postgrest = False, None
    try:
        if not RESUME:
            pg_command([PG/'initdb.exe', '-D', data, '-U', 'postgres',
                        '--pwfile', password_file, '--auth=scram-sha-256', '--encoding=UTF8', '--locale=C'], pg_env)
            pg_command([PG/'pg_ctl.exe', '-D', data, '-l', PRIVATE/'postgres.log',
                        '-o', f'-h 127.0.0.1 -p {port}', '-w', 'start'], pg_env)
        started = True
        record('DB-ISOLATION', 'PASS', 'Independent local cluster; different port and generated credentials. No source database writes.')
        # Keep the original grantor for PostgreSQL 17 role membership restores.
        # The bootstrap postgres role already exists; its CREATE is the only
        # statement removed. No source role password is copied.
        globals_sql = (PRIVATE/'globals.sql').read_text(encoding='utf-8')
        globals_sql = globals_sql.replace('CREATE ROLE postgres;', '-- bootstrap role postgres already exists')
        (PRIVATE/'globals-reviewed.sql').write_text(globals_sql, encoding='utf-8')
        bootstrap_env = dict(pg_env, PGUSER='postgres')
        pg_command([PG/'psql.exe', '-X', '-v', 'ON_ERROR_STOP=1', '-f', PRIVATE/'globals-reviewed.sql'], bootstrap_env)
        bootstrap = psycopg2.connect(host='127.0.0.1', port=port, dbname='postgres', user='postgres', password=password)
        bootstrap.autocommit = True
        with bootstrap.cursor() as cursor:
            cursor.execute(sql.SQL('CREATE ROLE teraka_recette_admin LOGIN SUPERUSER PASSWORD {}').format(sql.Literal(password)))
        bootstrap.close()
        pg_command([PG/'createdb.exe', 'teraka_recette'], pg_env)
        pg_env['PGDATABASE'] = 'teraka_recette'
        pg_command([PG/'pg_restore.exe', '--exit-on-error', '-d', 'teraka_recette', PRIVATE/'source.dump'], pg_env, timeout=300)
        record('BACKUP-RESTORE', 'PASS', 'Globals and complete database restored into independent cluster with owners and grants.')
        restored = psycopg2.connect(host='127.0.0.1', port=port, dbname='teraka_recette',
                                    user='teraka_recette_admin', password=password)
        with restored.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind='r'")
            restored_tables = cursor.fetchone()[0]
            cursor.execute('SELECT count(*) FROM public.users')
            restored_users = cursor.fetchone()[0]
        restored.close()
        record('BACKUP-CONSISTENCY', 'PASS' if (restored_tables, restored_users) == (table_count, users) else 'FAIL',
               dict(public_tables=restored_tables, user_count=restored_users,
                    note='Sample counts and complete pg_restore success; not a row-by-row business reconciliation.'))
        test_env = env.copy()
        test_env.update(DB_HOST='127.0.0.1', DB_PORT=str(port), DB_NAME='teraka_recette',
                        DB_USER='teraka_recette_admin', DB_PASSWORD=password, DEBUG='False',
                        DJANGO_SECRET_KEY=jwt_secret, ALLOWED_HOSTS='testserver,localhost,127.0.0.1',
                        POSTGREST_UPSTREAM=f'http://127.0.0.1:{api_port}')
        test_env.pop('DATABASE_URL', None)
        for ident, args in [
            ('DJANGO-CHECK', ['check']), ('DJANGO-DEPLOY', ['check', '--deploy']),
            ('MIGRATION-DRIFT', ['makemigrations', '--check', '--dry-run']),
            ('MIGRATION-PLAN', ['migrate', '--plan']), ('MIGRATION-APPLY', ['migrate', '--noinput']),
            ('MIGRATION-AFTER', ['migrate', '--check']),
            ('DB-WRITE-SAFETY', ['diagnose_write_safety', '--json']),
            ('DB-HISTORY', ['diagnose_bosquet_history', '--json']),
            ('RBAC-DRY-RUN', ['sync_rbac_permissions', '--dry-run']),
            ('STATIC-COLLECT', ['collectstatic', '--dry-run', '--noinput']),
        ]:
            command(ident, [sys.executable, 'manage.py', *args], env=test_env, timeout=180)
        test_env['TERAKA_TEST_POSTGRES'] = '1'
        command('BACKEND-POSTGRES', [sys.executable, __file__, '--backend-unit'], env=test_env, timeout=180)
        binary = BACKEND/'api/postgrest.exe'
        if binary.is_file():
            pgr_env = test_env.copy()
            pgr_env.update(PGRST_DB_URI=f'postgres://teraka_recette_admin:{password}@127.0.0.1:{port}/teraka_recette',
                          PGRST_DB_ANON_ROLE='web_anon', PGRST_DB_SCHEMAS='public',
                          PGRST_SERVER_HOST='127.0.0.1', PGRST_SERVER_PORT=str(api_port), PGRST_JWT_SECRET=jwt_secret)
            stream = (PRIVATE/'postgrest.log').open('w', encoding='utf-8')
            postgrest = subprocess.Popen([str(binary)], env=pgr_env, cwd=PRIVATE, stdout=stream,
                                         stderr=subprocess.STDOUT, creationflags=HIDDEN)
            import requests
            ready = False
            for _ in range(60):
                if postgrest.poll() is not None:
                    break
                try:
                    ready = requests.get(f'http://127.0.0.1:{api_port}/', timeout=1).status_code == 200
                except requests.RequestException:
                    pass
                if ready:
                    break
                time.sleep(.2)
            record('POSTGREST-START', 'PASS' if ready else 'FAIL', 'Real PostgREST process on isolated restored database.')
            if ready:
                command('API-SECURITY', [sys.executable, BACKEND/'scripts/controle_recette_api.py'], env=test_env)
        else:
            record('POSTGREST-START', 'BLOCKED', 'No local PostgREST binary.')
        secure_env = test_env.copy()
        secure_env.update(DJANGO_SETTINGS_MODULE='https_settings', HTTPS_DOMAIN='teraka.example.invalid')
        command('DJANGO-DEPLOY-HTTPS', [sys.executable, 'manage.py', 'check', '--deploy'], env=secure_env)
    except Exception as exc:
        record('ISOLATED-CAMPAIGN', 'FAIL', type(exc).__name__ + ': ' + clean(str(exc)))
    finally:
        if postgrest is not None:
            postgrest.terminate()
            postgrest.wait(timeout=10)
        if started:
            try:
                pg_command([PG/'pg_ctl.exe', '-D', data, '-m', 'fast', '-w', 'stop'], pg_env)
                record('DB-CLEANUP', 'PASS', 'Isolated PostgreSQL cluster stopped; private files retained under ignored dist for reproducibility.')
            except Exception as exc:
                record('DB-CLEANUP', 'FAIL', clean(str(exc)))
        password_file.unlink(missing_ok=True)
    save()


if __name__ == '__main__':
    if '--backend-unit' in sys.argv:
        sys.exit(backend_unit())
    try:
        main()
    except Exception as exc:
        record('CAMPAIGN-ERROR', 'BLOCKED', type(exc).__name__ + ': ' + clean(str(exc)))
        raise SystemExit(1)
