"""Inventory declared Python dependencies and query the public OSV API.

Only public package names/versions are sent. No repository or business data.
The inventory describes the local interpreter, not unbuilt Docker images.
"""
from datetime import datetime, timezone
from importlib import metadata
import json
from pathlib import Path
import sys

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
import requests

ROOT = Path(__file__).resolve().parents[1]
requirements = [ROOT/'requirements.txt', ROOT.parent/'backend_django/requirements.txt']
pending, packages, missing, incompatible = [], {}, [], []
for file in requirements:
    for line in file.read_text(encoding='utf-8-sig').splitlines():
        if line.strip() and not line.lstrip().startswith('#'):
            pending.append((Requirement(line), file.parent.name))
while pending:
    req, source = pending.pop(0)
    if req.marker and not req.marker.evaluate({'extra': ''}):
        continue
    name = canonicalize_name(req.name)
    try:
        dist = metadata.distribution(req.name)
    except metadata.PackageNotFoundError:
        missing.append({'name': name, 'required_by': source})
        continue
    if req.specifier and dist.version not in req.specifier:
        incompatible.append({'name': name, 'installed': dist.version,
                             'required': str(req.specifier), 'required_by': source})
    if name in packages:
        continue
    packages[name] = {'name': name, 'version': dist.version, 'required_by': source}
    pending.extend((Requirement(item), name) for item in dist.requires or [])
items = sorted(packages.values(), key=lambda p: p['name'])
payload = {'executed_at': datetime.now(timezone.utc).isoformat(),
           'python': sys.version, 'scope': 'Installed declared packages and dependency closure; Docker/QGIS native libraries excluded.',
           'missing': missing, 'incompatible': incompatible, 'packages': items,
           'provider': 'https://api.osv.dev/v1/querybatch'}
try:
    queries = [{'package': {'ecosystem': 'PyPI', 'name': p['name']}, 'version': p['version']} for p in items]
    pending_queries = list(enumerate(queries))
    for p in items:
        p['vulnerabilities'] = []
    while pending_queries:
        response = requests.post(payload['provider'], json={'queries': [q for _,q in pending_queries]}, timeout=(5,45))
        response.raise_for_status()
        results = response.json()['results']
        if len(results) != len(pending_queries):
            raise ValueError('OSV returned incomplete result count')
        next_queries = []
        for (index,query), result in zip(pending_queries, results):
            items[index]['vulnerabilities'].extend(v['id'] for v in result.get('vulns', []))
            if result.get('next_page_token'):
                next_queries.append((index, dict(query, page_token=result['next_page_token'])))
        pending_queries = next_queries
    payload['status'] = 'FAIL' if any(p['vulnerabilities'] for p in items) else 'PASS'
except Exception as exc:
    payload.update(status='BLOCKED', reason=type(exc).__name__)
path = ROOT/'docs/livraison/preuves/dependances_osv.json'
path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({'status': payload['status'], 'packages': len(items), 'missing': missing,
                  'incompatible': incompatible, 'findings': [p for p in items if p.get('vulnerabilities')]}, ensure_ascii=True))
