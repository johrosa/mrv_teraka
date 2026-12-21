"""Prepare a reviewable remote patch job; never includes .env or credentials."""
import base64
import json
from pathlib import Path
import subprocess
import zlib

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT.parent/'backend_django'
tracked = ['.gitignore', '.dockerignore', '.env.example', 'Dockerfile', 'requirements.txt', 'config/settings.py',
           'config/urls.py', 'core/serializers.py', 'core/views.py', 'core/models.py',
           'scripts/backup_scheduler.sh',
           'docker-compose.prod.yml', 'docker-compose.yml']
patch = subprocess.check_output(['git', 'diff', '--binary', '--', *tracked], cwd=BACKEND)
patch += subprocess.check_output(['git', 'diff', '2533260e227a1a2023e2f35826e88c289579ea37',
                                  'HEAD', '--', 'core/admin.py'], cwd=BACKEND)
new_files = ['Dockerfile.backup', 'scripts/backup_notification.py', 'scripts/controle_recette_api.py',
             'core/forms.py', 'core/write_safety.py', 'core/bosquet_history.py',
             'core/management/commands/diagnose_write_safety.py',
             'core/management/commands/diagnose_bosquet_history.py']
new_files += ['tests/'+name for name in ['test_settings_configuration.py', 'test_server_launcher.py',
              'test_postgrest_proxy_timeout.py', 'test_rbac_import_atomic.py', 'test_bosquet_history.py',
              'test_write_safety.py', 'test_user_admin_passwords.py', 'test_jwt_role_claims.py']]
new_files += [str(p.relative_to(BACKEND)).replace('\\','/') for p in sorted((BACKEND/'core/migrations').glob('002[1-5]_*.py'))]
payload = dict(patch=base64.b64encode(patch).decode(), files={
    name: base64.b64encode((BACKEND/name).read_bytes()).decode() for name in new_files})
payload['files']['scripts/recette_serveur_isolee.py']=base64.b64encode((ROOT/'scripts/recette_serveur_isolee.py').read_bytes()).decode()
views=(BACKEND/'core/views.py').read_text(encoding='utf-8-sig')
start=views.index('        except requests.Timeout as exc:')
end=views.index('        except requests.RequestException as exc:', start)
payload['timeout_handler']=views[start:end]
encoded = base64.b64encode(zlib.compress(json.dumps(payload).encode(), 9)).decode()
command = '''docker run --rm -i --network none --user 0:0 --entrypoint python -v /home/teraka/mrv_backend/teraka_backend:/home/teraka/mrv_backend/teraka_backend -w /home/teraka/mrv_backend/teraka_backend teraka-recette-documentation:20261207 - <<'PY'
import base64,zlib,json,pathlib,subprocess,shutil,datetime,hashlib,os,re
root=pathlib.Path('/home/teraka/mrv_backend/teraka_backend')
payload=json.loads(zlib.decompress(base64.b64decode('''+repr(encoded)+''')))
patch=base64.b64decode(payload['patch'])
git=['git','-c','safe.directory='+str(root),'apply']
chunks=[]
for raw in patch.split(b'diff --git ')[1:]:
 chunk=b'diff --git '+raw
 parts=re.split(rb'(?m)(?=^@@ )',chunk)
 chunks.extend([parts[0]+hunk for hunk in parts[1:]] or [chunk])
pending=[]
for chunk in chunks:
 checked=subprocess.run(git+['--check','-'],input=chunk,cwd=root,capture_output=True)
 if checked.returncode==0:
  pending.append(chunk)
 else:
  reverse=subprocess.run(git+['--reverse','--check','-'],input=chunk,cwd=root,capture_output=True)
  if reverse.returncode:
   print(checked.stderr.decode(errors='replace')); raise SystemExit(checked.returncode)
safety=root/('.deployment-source-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
safety.mkdir(mode=0o700)
paths='''+repr(tracked)+'''
for name in paths:
 p=root/name
 if p.is_file():
  out=safety/name; out.parent.mkdir(parents=True,exist_ok=True); shutil.copy2(p,out)
for name,data in payload['files'].items():
 p=root/name; raw=base64.b64decode(data)
 if p.exists() and p.read_bytes()!=raw:
  out=safety/name; out.parent.mkdir(parents=True,exist_ok=True); shutil.copy2(p,out)
for chunk in pending:
 subprocess.run(git+['-'],input=chunk,cwd=root,check=True)
for name,data in payload['files'].items():
 p=root/name; p.parent.mkdir(parents=True,exist_ok=True); p.write_bytes(base64.b64decode(data))
views=root/'core/views.py'; text=views.read_text()
if '        except requests.Timeout as exc:' not in text:
 anchor='        except requests.RequestException as exc:'
 if text.count(anchor)!=1: raise RuntimeError('Unexpected proxy source; review timeout handler manually.')
 views.write_text(text.replace(anchor,payload['timeout_handler']+anchor))
profile=root/'core/templates/profile.html'
if profile.is_file():
 text=profile.read_text()
 old='<a href="/logout/">Deconnexion</a>'
 if old in text:
  out=safety/'core/templates/profile.html'; out.parent.mkdir(parents=True,exist_ok=True); shutil.copy2(profile,out)
  profile.write_text(text.replace(old, '<form method="post" action="/logout/">{% csrf_token %}<button type="submit">Deconnexion</button></form>'))
print(json.dumps({'patched_files':paths,'added_or_updated_files':list(payload['files']),'source_backup':str(safety)}))
PY'''
path = ROOT/'dist/documentation/remote_apply_corrections.json'
path.write_text(json.dumps([dict(id='PROD-SOURCE-CORRECTIONS', command=command, timeout=45)], ensure_ascii=False), encoding='utf-8')
print('Prepared source patch:', len(patch), 'bytes; remote command:', len(command), 'characters')
