"""Prepare a client handover with final evidence, without operational transcripts."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
INTERNAL = ROOT/'docs/livraison/preuves'

EVIDENCE = {
    'tests_hors_qgis.txt': 'Tests de logique du plugin : 107 réussis',
    'tests_qgis4.txt': 'Tests de la copie QGIS4/Qt6 : 12 réussis',
    'structure_plugin.json': 'Inventaire et empreintes des modules du plugin',
    'qgis4-build.json': 'Sources de la copie QGIS4 contrôlée',
    'captures.json': 'Inventaire des 18 captures de démonstration',
    'CAPTURES_README.md': 'Provenance des captures de démonstration',
    'FINAL_SERVEUR_UNIT-POSTGRES-COPY.txt': 'Tests backend sur PostgreSQL : 53 réussis',
    'FINAL_SERVEUR_API-SECURITY.json': 'Résultats détaillés des 87 contrôles API',
    'FINAL_SERVEUR_API-COPY.txt': 'Journal de la recette API finale',
    'FINAL_SERVEUR_CHECK-COPY.txt': 'Configuration Django de la copie restaurée',
    'FINAL_SERVEUR_MIGRATION-DRIFT-COPY.txt': 'Cohérence des modèles et des migrations',
    'FINAL_SERVEUR_MIGRATIONS-COPY.txt': 'État des migrations après restauration finale',
    'SERVEUR_MIGRATIONS-COPY.txt': 'Répétition des migrations avant bascule',
    'FINAL_SERVEUR_results.json': 'Restauration, contrôles et nettoyage de la base de recette',
    'planificateur_sauvegarde.json': 'Calendrier et refus des sauvegardes invalides',
    'paquets_image_production.json': 'Versions PyPI de l’image déployée',
    'dependances_image_production_osv.json': 'Résultat de l’audit OSV de cette image',
    'avis_gdal_osv_details.json': 'Détail des avis de sécurité GDAL restant à qualifier',
    'controles_complementaires.json': 'Contrôles complémentaires et six modules en échec',
}
for name in ['test_final_uuid_pk', 'test_mrv_teraka_dockwidget',
             'test_qgis_environment', 'test_resources', 'test_translations',
             'test_validation_defaults']:
    EVIDENCE[f'EXTRA-{name}.txt'] = f'Écart complémentaire conservé : {name}'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def expurgate(text):
    # Preserve test values and statuses; remove only workstation path prefixes.
    prefixes = {
        str(ROOT): '<DEPOT_PLUGIN>',
        str(ROOT.parent/'backend_django'): '<DEPOT_BACKEND>',
        'C:\\Users\\johro': '<PROFIL_PREPARATION>',
        '/home/teraka/mrv_backend/teraka_backend/.deployment-test-': '<BASE_RECETTE>/',
    }
    for old, new in prefixes.items():
        for variant in {old, old.replace('\\', '/'), old.replace('\\', '\\\\')}:
            text = text.replace(variant, new)
    return re.sub(r'(?i)(set-cookie:\s*[^=\r\n]+)=([^;\r\n]+)',
                  r'\1=[EXPURGE]', text)


def environment_record():
    source = INTERNAL/'serveur_ssh_production.json'
    payload = json.loads(source.read_text(encoding='utf-8'))
    controls = payload['controls']

    def last(ident):
        matches = [c for c in controls if c['id'] == ident]
        if not matches:
            raise ValueError(f'Missing executed production control: {ident}')
        return matches[-1]

    def json_lines(text):
        return [json.loads(line) for line in text.splitlines() if line.startswith('{')]

    migration = last('PROD-MIGRATE-AND-RECREATE')
    migration_check = last('PROD-LIVE-MIGRATIONS')
    states = json_lines(last('PROD-LIVE-STATE')['stdout'])
    return {
        'reference': 'TER-REC-01',
        'record_kind': 'Extrait structuré des contrôles exécutés, sans transcription SSH',
        'campaign_recorded_at': payload['executed_at'],
        'source_record_sha256': sha(source.read_bytes()),
        'runtime': json.loads(last('PROD-LIVE-RUNTIME')['stdout']),
        'migrations': {
            'execution_exit': migration['exit'],
            'applied': re.findall(r'Applying core\.(\S+)\.\.\. OK', migration['stdout']),
            'pending_check_exit': migration_check['exit'],
            'deployment_warning_codes': sorted(set(re.findall(r'security\.(W\d+)', migration_check['stderr']))),
            'warning_disposition': 'R01 : HTTPS différé, avertissements conservés',
        },
        'configuration_check': {
            k: last('PROD-READY-IMAGE-CHECK')[k] for k in ['exit', 'stdout']
        },
        'http_and_access_checks': json_lines(last('PROD-LIVE-HTTP-AND-PRIVACY')['stdout']),
        'services': [{k: c.get(k) for k in ['Name', 'Image', 'State', 'Health', 'Ports']}
                     for c in states],
        'backup_verification': json.loads(last('PROD-BACKUP-VERIFY-AND-QUARANTINE')['stdout']),
        'backup_once_exit': last('PROD-FIXED-BACKUP-ONCE')['exit'],
        'backup_client': 'PostgreSQL 18.6',
        'https_notice_present': 'HTTPS_NOTICE_PRESENT' in last('PROD-LIVE-STATE')['stdout'],
        'requirements_consistent': 'No broken requirements found.' in last('PROD-LIVE-STATE')['stdout'],
        'scope': 'État constaté pendant la campagne du 7 décembre 2026 ; pas une supervision continue.',
    }


def prepare_client_package(out, docs, manifest):
    proofs = out/'preuves'
    proofs.mkdir(parents=True, exist_ok=True)
    records = []
    for name, purpose in EVIDENCE.items():
        src = INTERNAL/name
        if not src.is_file():
            raise FileNotFoundError(src)
        original = src.read_bytes()
        text = expurgate(original.decode('utf-8-sig'))
        # JSON remains valid after expurgation, including Windows path escapes.
        if src.suffix == '.json':
            json.loads(text)
        data = text.encode('utf-8')
        (proofs/name).write_bytes(data)
        records.append(dict(file=name, purpose=purpose,
                            source_sha256=sha(original), delivered_sha256=sha(data),
                            workstation_paths_redacted=data != original))
    state = environment_record()
    (proofs/'ETAT_ENVIRONNEMENT_LIVRE.json').write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    records.append(dict(file='ETAT_ENVIRONNEMENT_LIVRE.json',
                        purpose='Extrait de l’état livré : runtime, migrations, accès, services, sauvegarde',
                        source_sha256=state['source_record_sha256'],
                        delivered_sha256=sha((proofs/'ETAT_ENVIRONNEMENT_LIVRE.json').read_bytes()),
                        transformation='Sélection de champs, sans commandes ni transcription SSH'))
    (proofs/'INDEX_PREUVES.json').write_text(
        json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# Pièces justificatives de la livraison client', '',
             'Référence : TER-REC-01 · Campagne du 7 décembre 2026.', '',
             'Les pièces ci-dessous étayent les résultats et les réserves du cahier de recette.',
             'Les chemins du poste de préparation sont expurgés ; les critères, nombres et',
             'statuts des tests sont conservés. Les empreintes des originaux et des copies',
             'remises sont dans `INDEX_PREUVES.json`. Les originaux restent archivés',
             'dans le dossier technique de maintenance.', '',
             '| Pièce | Objet |', '|---|---|']
    lines.extend(f'| [{r["file"]}]({r["file"]}) | {r["purpose"]} |' for r in records)
    lines += ['', 'Les fichiers `EXTRA-*` et `controles_complementaires.json` conservent les',
              'écarts de R08. L’audit OSV conserve les avis GDAL de R02. Les résultats',
              'favorables ne doivent pas être étendus aux missions mobiles, SMTP réel,',
              'charge ou runtime QGIS3 non exécutés.', '',
              'Les secrets, dumps métier, commandes SSH et essais intermédiaires ne font',
              'pas partie de cette sélection. Le fichier de cohérence des migrations peut',
              'contenir seulement « No changes detected » : sa portée est décrite au cahier.', '']
    (proofs/'README.md').write_text('\n'.join(lines), encoding='utf-8')
    hashes = []
    for entry in manifest['files']:
        for kind in ['word', 'pdf']:
            path = out/entry[kind]
            hashes.append(dict(reference=entry['reference'], version=entry['version'],
                               file=path.name, bytes=path.stat().st_size,
                               sha256=sha(path.read_bytes())))
    (proofs/'EMPREINTES_DOCUMENTS.json').write_text(
        json.dumps(hashes, ensure_ascii=False, indent=2), encoding='utf-8')
    rows = []
    ordered = [docs[-1], *docs[:-1]]
    for source, stem, title, _, version in ordered:
        entry = next(e for e in manifest['files'] if e['word'] == stem+'.docx')
        rows.append(f'| {entry["reference"]} | {title} | {version} | [Word]({stem}.docx) | [PDF]({stem}.pdf) |')
    readme = '\n'.join([
        '# Dossier de livraison client — Plateforme Teraka', '',
        'Édition du 7 décembre 2026 · Remis pour examen et réception.', '',
        'Commencer par le **Dossier de livraison client TER-LIV-01**, qui présente',
        'le périmètre, le bordereau, les responsabilités et le procès-verbal.', '',
        '| Référence | Document | Version | Word modifiable | PDF |',
        '|---|---|---|---|---|', *rows, '',
        '[Télécharger le dossier complet](Dossier_Livraison_Client_Teraka_Word_PDF.zip).', '',
        'Le manuel utilisateur est destiné aux utilisateurs finaux. Les guides techniques',
        'sont réservés aux équipes habilitées. Conserver les PDF dans le même dossier',
        'pour leurs liens croisés. Les sommaires sont cliquables ; les champs Word',
        'peuvent être actualisés avec Ctrl+A puis F9.', '',
        'La campagne de référence compte 107 tests plugin, 12 tests QGIS4, 53 tests',
        'backend et 87 contrôles API réussis. Une sauvegarde de 77 240 202 octets a',
        'été restaurée avant la recette finale. Ces résultats ne valent pas réception',
        'métier complète. Les réserves R01 à R08 restent présentées à la décision du client :',
        'HTTPS différé, avis GDAL, qualifications QGIS3/mobile/SMTP/charge, habilitations,',
        'reprise et conditionnement du plugin.', '',
        '[Index des preuves sélectionnées](preuves/README.md) ·',
        '[Inventaire documentaire](manifest.json) ·',
        '[Empreintes SHA-256 des documents](preuves/EMPREINTES_DOCUMENTS.json).', '',
        'Les sources éditables et les illustrations de démonstration sont dans `Sources/`',
        'dans l’archive. Aucun fichier `.env`, mot de passe, jeton, dump de base ou',
        'journal de connexion SSH n’est remis. L’archive documentaire est distincte',
        'du paquet d’installation applicatif. Les coordonnées de support, engagements',
        'de service, responsables et échéances des réserves restent à convenir lors',
        'du transfert et de la réception.', '',
    ])
    (out/'README.md').write_text(readme, encoding='utf-8')
    delivered = [proofs/r['file'] for r in records]
    delivered += [proofs/name for name in ['README.md', 'INDEX_PREUVES.json',
                                          'EMPREINTES_DOCUMENTS.json']]
    quality = proofs/'qualite_documents.json'
    if quality.is_file():
        delivered.append(quality)
    return delivered
