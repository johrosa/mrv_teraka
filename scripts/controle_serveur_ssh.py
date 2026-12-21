"""Read-only remote inventory/controls through SSH; password read from stdin.

Never exports docker inspect environment or rendered Compose secrets.
Unknown host keys use a task-local TOFU store; known key mismatches fail.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import getpass
import json
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT/'dist/documentation'
sys.path.insert(0, str(PRIVATE/'ssh-tools'))
import paramiko

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--host', default='100.102.9.89')
parser.add_argument('--user', default='tearaka')
parser.add_argument('--phase', default='inventory', choices=['inventory', 'checks', 'production'])
parser.add_argument('--interactive', action='store_true', help='Keep SSH open to execute task-local JSON jobs.')
parser.add_argument('--skip-inventory', action='store_true')
parser.add_argument('--job', type=Path)
args = parser.parse_args()
print('SSH credential expected on stdin; no credential will be logged.', flush=True)
password = getpass.getpass('Mot de passe SSH : ') if sys.stdin.isatty() else sys.stdin.readline().rstrip('\r\n')
client = paramiko.SSHClient()
client.load_system_host_keys()
user_known = Path.home()/'.ssh/known_hosts'
if user_known.is_file():
    client.load_host_keys(str(user_known))
task_known = PRIVATE/'ssh-known-hosts'
if task_known.is_file():
    client.load_host_keys(str(task_known))
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
results = []
previous = ROOT/'docs/livraison/preuves'/('serveur_ssh_'+args.phase+'.json')
if previous.is_file():
    results.extend(json.loads(previous.read_text(encoding='utf-8')).get('controls', []))
def sanitize(text):
    text = text.replace(password, '[REDACTED]') if password else text
    text = re.sub(r'(?i)(postgres(?:ql)?://[^:\s]+:)[^@\s]+@', r'\1[REDACTED]@', text)
    return re.sub(r'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', '[JWT_REDACTED]', text)
def execute(ident, command, timeout=35):
    started = time.monotonic()
    stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    channel = stdout.channel
    out_parts, err_parts = [], []
    while not channel.exit_status_ready() or channel.recv_ready() or channel.recv_stderr_ready():
        if channel.recv_ready():
            out_parts.append(channel.recv(65536))
        if channel.recv_stderr_ready():
            err_parts.append(channel.recv_stderr(65536))
        if time.monotonic()-started > timeout:
            channel.close()
            raise TimeoutError('Remote command exceeded its deadline; inspect state before retrying.')
        time.sleep(.03)
    out, err = b''.join(out_parts).decode('utf-8','replace'), b''.join(err_parts).decode('utf-8','replace')
    code = stdout.channel.recv_exit_status()
    result = dict(id=ident, exit=code, stdout=sanitize(out), stderr=sanitize(err),
                  seconds=round(time.monotonic()-started, 3))
    results.append(result)
    previous.write_text(json.dumps(dict(executed_at=datetime.now(timezone.utc).isoformat(),
                       host=args.host,user=args.user,phase=args.phase,controls=results),
                       ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result, ensure_ascii=True), flush=True)
    return result
try:
    client.connect(args.host, username=args.user, password=password, look_for_keys=False,
                   allow_agent=False, timeout=10, auth_timeout=10, banner_timeout=10)
    client.save_host_keys(str(task_known))
    key = client.get_transport().get_remote_server_key()
    fingerprint = hashlib.sha256(key.asbytes()).hexdigest()
    print('CONNECTED', args.host, args.user, key.get_name(), 'SHA256(hex)', fingerprint, flush=True)
    if not args.skip_inventory:
        execute('HOST', 'id; uname -a; hostname; date -u +%FT%TZ; df -h /; free -m')
        execute('DOCKER-VERSION', 'docker version --format "{{.Server.Version}}"; docker compose version')
        execute('DOCKER-PS', 'docker ps --format \'{{json .}}\'')
        execute('PROJECT-LOCATIONS', 'find /home /opt /srv -maxdepth 4 -type f \\( -name docker-compose.prod.yml -o -name docker-compose.https.yml -o -name manage.py \\) 2>/dev/null | head -60')
        execute('LISTENERS', 'ss -ltn | head -45')
    if args.job:
        for job in json.loads(args.job.read_text(encoding='utf-8')):
            execute(job['id'],job['command'],timeout=job.get('timeout',60))
    if args.interactive:
        while True:
            job_name = input('Task-local job path, or quit: ').strip()
            if job_name == 'quit':
                break
            job_path = Path(job_name).resolve()
            job_path.relative_to(PRIVATE.resolve())
            for job in json.loads(job_path.read_text(encoding='utf-8')):
                execute(job['id'], job['command'], timeout=job.get('timeout', 60))
            (ROOT/'docs/livraison/preuves/serveur_ssh_checks.json').write_text(
                json.dumps(dict(executed_at=datetime.now(timezone.utc).isoformat(), host=args.host,
                                user=args.user, phase='checks', controls=results),
                           ensure_ascii=False, indent=2), encoding='utf-8')
except paramiko.AuthenticationException:
    results.append(dict(id='SSH-AUTH', exit=1, stdout='', stderr='Authentication refused for provided account.'))
    print('SSH authentication refused.', flush=True)
finally:
    payload = dict(executed_at=datetime.now(timezone.utc).isoformat(), host=args.host,
                   user=args.user, phase=args.phase, controls=results)
    (ROOT/'docs/livraison/preuves'/('serveur_ssh_'+args.phase+'.json')).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    client.close()
