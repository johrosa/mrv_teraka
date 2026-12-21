"""Linux host acceptance against a disposable database, never the live tables."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import time
from urllib.parse import quote
from uuid import uuid4

ROOT = Path('/home/teraka/mrv_backend/teraka_backend')
STAMP = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
IDENT = STAMP.lower()+'_'+uuid4().hex[:6]
WORK = ROOT/('.deployment-test-'+IDENT)
WORK.mkdir(mode=0o700)
DB = '_teraka_recette_'+IDENT
PGR = 'teraka-recette-postgrest-'+IDENT.replace('_','-')
TEST_IMAGE = os.environ.get('TERAKA_ACCEPTANCE_IMAGE','teraka-recette-documentation:20261207')
os.umask(0o077)
RESULTS = []
probe = 'import os,json,django; os.environ.setdefault("DJANGO_SETTINGS_MODULE","config.settings"); django.setup(); from django.conf import settings; print(json.dumps(settings.DATABASES["default"]))'
cfg = json.loads(subprocess.check_output(['docker','exec','teraka_backend','python','-c',probe],text=True))


def record(ident, ok, detail):
    item = dict(id=ident,status='PASS' if ok else 'FAIL',detail=detail)
    RESULTS.append(item)
    (WORK/'results.json').write_text(json.dumps(RESULTS,indent=2))
    print(json.dumps(item),flush=True)


def pg(args, suffix=b'', timeout=120, output=None):
    command = 'IFS= read -r PGPASSWORD; export PGPASSWORD; exec '+shlex.join(args)
    result = subprocess.run(['docker','exec','-i','postgresql','sh','-c',command],
                            input=(cfg['PASSWORD']+'\n').encode()+suffix,
                            stdout=output or subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    if result.returncode:
        (WORK/'postgres-error.txt').write_bytes(result.stderr)
        raise RuntimeError('PostgreSQL test operation failed; details retained in private test directory.')
    return result


def backend(ident, args, script=None):
    cmd = ['docker','run','--rm','-i','--network','teraka_network','--read-only','--tmpfs','/tmp',
           '--env-file',str(WORK/'test.env'),'-v',str(ROOT)+':/app:ro',
           '-v',str(WORK)+':/preuves','--entrypoint','python',TEST_IMAGE]+args
    result = subprocess.run(cmd,input=script.encode() if script else None,capture_output=True,timeout=180)
    log = result.stdout+result.stderr
    for secret in [cfg['PASSWORD'], test_secret]:
        log=log.replace(secret.encode(),b'[REDACTED]')
    (WORK/(ident+'.txt')).write_bytes(log)
    record(ident,result.returncode==0,dict(exit=result.returncode))
    return result.returncode==0


created=False
test_secret=secrets.token_urlsafe(64)
try:
    # The source dump was created and verified with pg_dump/pg_restore 18.
    dumps=sorted(ROOT.glob('.production-backup-*/avant_production_*.dump'))
    if not dumps: raise RuntimeError('A verified pre-change dump is required.')
    dump=Path(os.environ['TERAKA_ACCEPTANCE_DUMP']) if os.environ.get('TERAKA_ACCEPTANCE_DUMP') else dumps[-1]
    dump.resolve().relative_to(ROOT.resolve())
    pg(['createdb','-h','127.0.0.1','-U',cfg['USER'],DB])
    created=True
    try:
        dump_bytes=dump.read_bytes()
    except PermissionError:
        if dump.parent!=ROOT/'backups': raise
        dump_bytes=subprocess.check_output(['docker','exec','teraka_postgres_backup','cat','/backups/'+dump.name])
    pg(['pg_restore','-h','127.0.0.1','-U',cfg['USER'],'--exit-on-error','-d',DB],suffix=dump_bytes)
    record('RESTORE-PRODUCTION-COPY',True,dict(source_dump=dump.name,database=DB))
    values=dict(ENV='production',DEBUG='False',DJANGO_SETTINGS_MODULE='config.settings',BASELINE_UUID_SCHEMA='campaign',
                DJANGO_SECRET_KEY=test_secret,ALLOWED_HOSTS='testserver,localhost,127.0.0.1',
                DB_HOST=cfg['HOST'],DB_PORT=str(cfg['PORT']),DB_NAME=DB,DB_USER=cfg['USER'],
                DB_PASSWORD=cfg['PASSWORD'],POSTGREST_UPSTREAM='http://'+PGR+':3000',
                PGRST_DB_URI='postgres://'+quote(cfg['USER'],safe='')+':'+quote(cfg['PASSWORD'],safe='')+'@'+cfg['HOST']+':'+str(cfg['PORT'])+'/'+DB,
                PGRST_DB_SCHEMAS='public',PGRST_DB_ANON_ROLE='web_anon',
                PGRST_DB_PRE_REQUEST='public.enforce_api_identity',PGRST_JWT_SECRET=test_secret,
                PGRST_SERVER_HOST='0.0.0.0',PGRST_SERVER_PORT='3000',
                TERAKA_ISOLATED_ACCEPTANCE='1',TERAKA_RECETTE_OUTPUT='/preuves/API-SECURITY.json',
                TERAKA_TEST_POSTGRES='1')
    (WORK/'test.env').write_text(''.join(k+'='+v+'\n' for k,v in values.items()))
    if not backend('MIGRATIONS-COPY',['manage.py','migrate','--noinput']):
        raise RuntimeError('Migration rehearsal failed; live migration must not proceed.')
    backend('CHECK-COPY',['manage.py','check'])
    backend('MIGRATION-DRIFT-COPY',['manage.py','makemigrations','--check','--dry-run'])
    subprocess.run(['docker','run','-d','--name',PGR,'--network','teraka_network',
                    '--env-file',str(WORK/'test.env'),'postgrest/postgrest:latest'],
                   check=True,capture_output=True)
    time.sleep(3)
    backend('API-COPY',['scripts/controle_recette_api.py'])
    unit = '''import os,unittest,django
os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings'); django.setup()
s=unittest.TestSuite(); l=unittest.TestLoader()
for f in ['test_settings_configuration.py','test_server_launcher.py','test_postgrest_proxy_timeout.py','test_rbac_import_atomic.py','test_bosquet_history.py','test_write_safety.py','test_user_admin_passwords.py','test_jwt_role_claims.py']:
 s.addTests(l.discover('/app/tests',pattern=f))
s.addTests(l.discover('/app',pattern='test_rbac_sync.py'))
r=unittest.TextTestRunner(verbosity=2).run(s)
raise SystemExit(0 if r.wasSuccessful() else 1)
'''
    backend('UNIT-POSTGRES-COPY',['-'],script=unit)
finally:
    subprocess.run(['docker','rm','-f',PGR],capture_output=True)
    if created:
        assert DB.startswith('_teraka_recette_') and DB!=cfg['NAME']
        try:
            pg(['dropdb','-h','127.0.0.1','-U',cfg['USER'],'--if-exists',DB],timeout=20)
            record('TEST-DATABASE-CLEANUP',True,'Only the generated acceptance database was dropped.')
        except Exception:
            record('TEST-DATABASE-CLEANUP',False,'Manual cleanup of generated acceptance DB required.')
    (WORK/'test.env').unlink(missing_ok=True)
    print('RESULT_DIRECTORY',WORK,flush=True)
