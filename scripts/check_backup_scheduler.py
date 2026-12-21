"""Run the real shell scheduler with fake clock/dump/mail, never sending email."""
import json
import os
from pathlib import Path
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT.parent/'backend_django'
BUILD = ROOT/'dist/documentation/scheduler-test'
BUILD.mkdir(parents=True, exist_ok=True)
BASH = Path('C:/Program Files/Git/bin/bash.exe')
results = []
if not BASH.exists():
    results.append(dict(id='SCHEDULER-RUNTIME', status='BLOCKED', detail='Git Bash not installed'))
else:
    syntax = subprocess.run([str(BASH), '-n', str(BACKEND/'scripts/backup_scheduler.sh')], capture_output=True)
    results.append(dict(id='SCHEDULER-SYNTAX', status='PASS' if syntax.returncode == 0 else 'FAIL'))
    for setting in ['1', '01']:
        work = BUILD / ('case_'+setting+'_'+str(time.time_ns()))
        fake = work/'bin'
        fake.mkdir(parents=True)
        scripts = {
            'date': '#!/bin/sh\ncase "$1" in +%u) echo 7;; +%d) echo 01;; +%Y-%m) echo 2026-12;; *) echo 2026-12-01;; esac\n',
            'pg_dump': '#!/bin/sh\nprintf "fixture dump" > "$3"\nprintf "DUMP\\n" >> "$TRACE_FILE"\n',
            'python3': '#!/bin/sh\nprintf "MAIL\\n" >> "$TRACE_FILE"\n',
            'pg_restore': '#!/bin/sh\nexit 0\n',
            'sleep': '#!/bin/sh\nkill -TERM "$PPID"\n',
        }
        for name, source in scripts.items():
            (fake/name).write_text(source, encoding='utf-8', newline='\n')
        runner = work/'run.sh'
        runner.write_text('''#!/bin/bash
set -eu
test_area="$(cygpath -u "$TEST_AREA")"
chmod +x "$test_area/bin/"*
export PATH="$test_area/bin:$PATH"
export BACKUP_DIR="$test_area/backups"
export TRACE_FILE="$test_area/trace.txt"
export BACKUP_NOTIFY_EMAIL=recette@example.invalid
export BACKUP_WEEKDAY=7
exec sh "$(cygpath -u "$SCHEDULER_SOURCE")"
''', encoding='utf-8', newline='\n')
        env = dict(os.environ, TEST_AREA=str(work), MONTHLY_REMINDER_DAY=setting,
                   SCHEDULER_SOURCE=str(BACKEND/'scripts/backup_scheduler.sh'))
        completed = subprocess.run([str(BASH), str(runner)], env=env, capture_output=True,
                                   text=True, encoding='utf-8', errors='replace', timeout=15)
        trace = (work/'trace.txt').read_text() if (work/'trace.txt').exists() else ''
        result = dict(id='SCHEDULER-DAY-'+setting,
                      status='PASS' if 'DUMP' in trace and 'MAIL' in trace else 'FAIL',
                      weekly_dump='DUMP' in trace, monthly_email='MAIL' in trace,
                      exit=completed.returncode, log=completed.stdout+completed.stderr,
                      scope='Real scheduler, simulated date/dump/SMTP; no real message sent.')
        results.append(result)
    for failure in ['dump-error', 'empty-archive', 'invalid-archive']:
        work = BUILD / (failure+'_'+str(time.time_ns()))
        fake = work/'bin'
        fake.mkdir(parents=True)
        dump = '#!/bin/sh\nprintf fixture > "$3"\n'
        if failure == 'dump-error':
            dump += 'exit 1\n'
        elif failure == 'empty-archive':
            dump = '#!/bin/sh\n: > "$3"\n'
        scripts = {
            'pg_dump': dump,
            'pg_restore': '#!/bin/sh\nexit '+('1' if failure == 'invalid-archive' else '0')+'\n',
            'date': '#!/bin/sh\necho 2026-12-07_00-00-00\n',
        }
        for name, source in scripts.items():
            (fake/name).write_text(source, encoding='utf-8', newline='\n')
        runner = work/'run.sh'
        runner.write_text('''#!/bin/bash
set -eu
test_area="$(cygpath -u "$TEST_AREA")"
chmod +x "$test_area/bin/"*
export PATH="$test_area/bin:$PATH"
export BACKUP_DIR="$test_area/backups"
exec sh "$(cygpath -u "$SCHEDULER_SOURCE")" --once
''', encoding='utf-8', newline='\n')
        env = dict(os.environ, TEST_AREA=str(work),
                   SCHEDULER_SOURCE=str(BACKEND/'scripts/backup_scheduler.sh'))
        completed = subprocess.run([str(BASH), str(runner)], env=env, capture_output=True,
                                   text=True, encoding='utf-8', errors='replace', timeout=15)
        artifacts = [str(p.relative_to(work)) for p in work.rglob('*')
                     if p.is_file() and p.parent.name != 'bin' and p.name != 'run.sh']
        results.append(dict(id='SCHEDULER-REJECT-'+failure,
                            status='PASS' if completed.returncode != 0 and not artifacts else 'FAIL',
                            exit=completed.returncode, remaining_artifacts=artifacts,
                            log=completed.stdout+completed.stderr,
                            scope='Real scheduler, fake pg_dump/pg_restore; failure must publish no archive.'))
path = ROOT/'docs/livraison/preuves/planificateur_sauvegarde.json'
path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps(results, ensure_ascii=True))
