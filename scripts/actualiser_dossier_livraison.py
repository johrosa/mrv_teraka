"""Update delivery sources after the real production acceptance campaign."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT.parent / 'backend_django/docs'


def replace_file(name, pairs):
    path = DOC / name
    text = path.read_text(encoding='utf-8')
    for old, new in pairs:
        if old not in text:
            if new in text:
                continue
            raise ValueError(f'{name}: missing expected passage: {old[:70]}')
        text = text.replace(old, new)
    path.write_text(text, encoding='utf-8')


replace_file('DAT_PLATEFORME_TERAKA.md', [
    ('et services de déploiement. Un fichier de configuration présent ne prouve pas\nson activation sur un serveur.',
     'et services de déploiement. Le serveur Docker a été contrôlé et mis en production\nle 7 décembre 2026 ; HTTPS est différé sur décision du propriétaire. Un fichier\nprésent ne prouve pas à lui seul son activation.'),
    ('| `/api/postgrest-info/`, `/test/` | Diagnostic et page de test | Pas de restriction explicite dans leur déclaration |',
     '| `/api/postgrest-info/`, `/test/` | Diagnostic et page de test | Diagnostic réservé au staff ; page de test masquée en production |\n| `/logout/` | Déconnexion web | POST et protection CSRF |'),
    ('Le modèle introspecté n’est pas une preuve\ncomplète des contraintes réellement installées.',
     'Le modèle introspecté n’est pas une preuve\ncomplète des contraintes réellement installées. `BASELINE_UUID_SCHEMA=legacy`\nutilise les colonnes `uuid_bosquet_baseline` et `uuid_arbre_baseline` ;\n`campaign` utilise `uuid_bosquet` et `uuid_arbre`. Le serveur contrôlé emploie\n`campaign`. Ce réglage adapte le modèle sans renommer les données métier.'),
    ('de sept jours. Django et PostgREST partagent le secret configuré. Le proxy\nstateless exige de vérifier le sort des jetons existants après désactivation\nou changement de rôle.',
     'de sept jours. Django et PostgREST partagent le secret configuré. Le proxy\nrecharge désormais le compte et compare le rôle du JWT à l’affectation actuelle.\nLa fonction SQL `public.enforce_api_identity`, appelée par le paramètre\n`PGRST_DB_PRE_REQUEST`, contrôle aussi les accès directs PostgREST. Les anciens\nJWT sont refusés après désactivation ou changement de rôle ; se reconnecter\naprès une modification d’habilitation. Les lectures par session transmettent\nun JWT signé avec le rôle courant, sans repli sur le rôle anonyme.\n\nLa migration 0024 retire les lectures anonymes des tables d’identité,\nd’authentification, de session et d’audit, ainsi que les privilèges de lecture\nanonyme par défaut pour les futures tables. Elle ne restaure pas ces droits\nà son annulation : tout retour arrière exige une revue explicite des privilèges.'),
    ('Le réseau `teraka_network` est externe.',
     'L’image backend utilise Python 3.12 sur Debian Trixie ; les versions constatées\nsont Django 6.1.4, Gunicorn 27.0.1 et GDAL 3.10.3. Une image séparée\n`Dockerfile.backup`, fondée sur PostgreSQL 18, fournit un client `pg_dump`\ncompatible avec le serveur 18.6. Le dump est validé avant publication atomique.\n\nLe réseau `teraka_network` est externe.'),
    ('## 9. Capacité et disponibilité',
     'En production, `DEBUG` et CORS global sont forcés à faux ; un secret faible\nempêche le démarrage. L’installation observée conserve Nginx HTTP sur 8081 et\nun backend sur 8050. Les indicateurs TLS restent désactivés et HSTS vaut zéro\nselon la décision consignée dans `PRODUCTION_SANS_HTTPS.md`. Les quatre\navertissements de transport de `check --deploy` sont conservés dans la recette.\n\n## 9. Capacité et disponibilité'),
])

# Keep commands short enough to fit the printable width in Word and PDF.
for name in ['MANUEL_DEPLOIEMENT_TERAKA.md', 'MANUEL_EXPLOITATION_ADMINISTRATION_TERAKA.md']:
    replace_file(name, [('docker compose --env-file .env -f docker-compose.prod.yml -f docker-compose.https.yml',
                         'docker compose @terakaCompose')])

replace_file('MANUEL_DEPLOIEMENT_TERAKA.md', [
    ('Les commandes ci-dessous sont les procédures de déploiement ; leur présence\nne prouve pas leur exécution sur le serveur de production.',
     'Les commandes ci-dessous sont les procédures réutilisables de déploiement.\nLa mise en production réellement exécutée le 7 décembre 2026, les versions\nobservées et les réserves sont consignées séparément.'),
    ('Le Dockerfile emploie Python 3.12 et GDAL : les tests du Python local ne\nremplacent pas la construction de cette image.',
     'Le Dockerfile backend emploie Python 3.12 sur Debian Trixie et GDAL ;\n`Dockerfile.backup` emploie PostgreSQL 18 et Python pour la notification.\nLe client de sauvegarde doit être de la même version majeure que le serveur\nou d’une version compatible plus récente ; un client 15 ne sauvegarde pas\nun serveur 18. Les tests locaux ne remplacent pas la construction des images.'),
    ('Copy-Item -LiteralPath .env.example -Destination .env',
     "if (-not (Test-Path -LiteralPath .env)) {\n    Copy-Item -LiteralPath .env.example -Destination .env\n}"),
    ('| `DJANGO_SECRET_KEY` | Secret robuste propre à l’environnement, partagé avec PostgREST |',
     '| `DJANGO_SECRET_KEY` | Secret aléatoire, au moins 50 caractères, partagé avec PostgREST ; ne jamais réutiliser une valeur de démonstration |\n| `BASELINE_UUID_SCHEMA` | `legacy` ou `campaign`, selon les colonnes physiques inspectées |\n| `SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE` | `False` tant que TLS est différé ; `True` après validation HTTPS |\n| `SECURE_HSTS_SECONDS` | `0` avant qualification TLS ; politique à fixer ensuite |'),
    ('La configuration commune maintient `CORS_ALLOW_ALL_ORIGINS=True`. Définir la\nliste d’origines ne suffit pas à désactiver ce réglage : utiliser la surcharge\nHTTPS qui active `https_settings` et limite CORS.',
     'Avec `ENV=production`, le backend force `DEBUG=False` et\n`CORS_ALLOW_ALL_ORIGINS=False` ; la liste d’origines autorisées s’applique.\nUn secret faible ou un choix de schéma UUID invalide bloque le démarrage.\nSur le serveur livré, HTTPS est explicitement différé : conserver le fichier\n`PRODUCTION_SANS_HTTPS.md` à la racine du backend et les accès sur le réseau\nautorisé. Ne pas activer redirection, cookies sécurisés ou HSTS avant TLS.'),
    ('La validation silencieuse évite d’imprimer des secrets interpolés.',
     'Les exemples suivants utilisent PowerShell depuis le dépôt backend. Définir\nune seule fois le tableau des options, puis conserver le même choix pendant\nl’intervention. La cible actuelle utilise HTTP :\n\n```powershell\n$terakaCompose = @(\n    \'--env-file\', \'.env\',\n    \'-f\', \'docker-compose.prod.yml\'\n)\n```\n\nPour une installation HTTPS déjà qualifiée, ajouter la surcharge avant les\nautres commandes ; ne pas le faire sur la cible actuelle :\n\n```powershell\n$terakaCompose += @(\n    \'-f\', \'docker-compose.https.yml\'\n)\n```\n\nSur le serveur Linux, employer les options équivalentes du shell :\n\n```bash\ncd /home/teraka/mrv_backend/teraka_backend\ndc() { docker compose --env-file .env -f docker-compose.prod.yml "$@"; }\ndc config --quiet\n```\n\nLa validation silencieuse évite d’imprimer des secrets interpolés.'),
    ('docker compose @terakaCompose build backend',
     'docker compose @terakaCompose --profile backups build backend postgres_backup'),
    ('0023 restaure l’unicité utilisateur-rôle. Ces migrations peuvent refuser une',
     '0023 restaure l’unicité utilisateur-rôle ; 0024 protège les tables sensibles\net ajoute le contrôle SQL d’identité. Appliquer les migrations avant de démarrer\nle nouveau PostgREST qui exige `public.enforce_api_identity`. La révocation\ndes droits de 0024 n’est pas annulée automatiquement. Ces migrations peuvent refuser une'),
    ('Depuis un poste client, vérifier certificat, redirection HTTP/HTTPS, login,',
     'Depuis un poste client, vérifier login, et certificat/redirection si TLS est actif,'),
    ('docker compose --env-file .env -f docker-compose.prod.yml --profile backups up -d postgres_backup\ndocker compose --env-file .env -f docker-compose.prod.yml logs --tail 100 postgres_backup',
     'docker compose @terakaCompose --profile backups up -d postgres_backup\ndocker compose @terakaCompose logs --tail 100 postgres_backup\n# Une exécution ponctuelle, sans notification :\ndocker compose @terakaCompose run --rm --no-deps postgres_backup sh scripts/backup_scheduler.sh --once'),
    ('Le planificateur produit un dump hebdomadaire et un rappel mensuel facultatif.',
     'Le planificateur produit un dump hebdomadaire et un rappel mensuel facultatif.\nIl écrit d’abord un fichier `.partial`, refuse les archives vides/illisibles,\npuis renomme le dump et applique la rétention. Un échec ne crée pas de marqueur\nde réussite. Vérifier taille, `pg_restore --list`, SHA-256 et restauration réelle\nsur une autre base ; une simple présence de fichier ne suffit pas.'),
])

replace_file('MANUEL_EXPLOITATION_ADMINISTRATION_TERAKA.md', [
    ('l’installation. La variante HTTPS est employée ci-dessous.',
     "l’installation. La cible actuelle utilise HTTP, HTTPS étant différé :\n\n```powershell\n$terakaCompose = @(\n    '--env-file', '.env',\n    '-f', 'docker-compose.prod.yml'\n)\n```\n\nAjouter la surcharge HTTPS seulement sur une installation TLS qualifiée.\nSur le serveur Linux actuel :\n\n```bash\ncd /home/teraka/mrv_backend/teraka_backend\ndc() { docker compose --env-file .env -f docker-compose.prod.yml \"$@\"; }\ndc ps\n```"),
    ('les jetons déjà émis. La désactivation du compte n’établit pas à elle seule\nla révocation immédiate des JWT stateless. Appliquer les mesures du\n[dossier sécurité](DOSSIER_SECURITE_TERAKA.md) selon le résultat de recette.',
     'les postes et missions existants. Dans la version corrigée, le proxy Django\net la fonction de prérequête PostgREST refusent les requêtes suivantes des\nJWT d’un compte désactivé ou dont le rôle SQL a changé. Les requêtes déjà\nen cours et les copies locales ne sont pas annulées. Après modification de\nrôle, demander une reconnexion ; après perte de poste, traiter aussi les\naccès Mergin et les fichiers. Voir le [dossier sécurité](DOSSIER_SECURITE_TERAKA.md).'),
    ('préparés par des variables `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER` et un',
     'préparés par des variables `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER` et un'),
    ('mécanisme de mot de passe protégé. Vérifier l’identité avant le dump :',
     'mécanisme de mot de passe protégé. Pour le serveur PostgreSQL 18, utiliser\nles outils 18 de l’image de sauvegarde, et non un ancien client local.\nLes exemples natifs ci-dessous supposent ces outils compatibles.\nVérifier l’identité avant le dump :'),
    ('Point à qualifier : `date +%d` produit un jour à deux chiffres tandis que la\nvaleur par défaut `MONTHLY_REMINDER_DAY` est `1`. Le calendrier doit être éprouvé\navec la valeur effectivement configurée. Un rappel envoyé ou ignoré ne prouve\npas qu’une copie externe existe. Contrôler les relances et le contenu avant de\npurger les anciennes sauvegardes.',
     'La comparaison numérique accepte désormais `1` et `01` pour le premier jour ;\nles deux cas ont été testés avec horloge et SMTP simulés. L’envoi SMTP réel\nreste à qualifier avec le destinataire prévu. Un rappel envoyé ou ignoré\nne prouve pas qu’une copie externe existe.\n\nL’image dédiée PostgreSQL 18 a réellement produit un dump valide de\n77 240 202 octets, restauré ensuite sur une base de recette. L’ancien fichier\nvide a été renommé avec un suffixe `.invalid-…` et conservé comme preuve.\nNe jamais restaurer ce fichier ni le compter comme une sauvegarde valide.\nLe mode ponctuel termine après le dump et n’envoie pas d’e-mail :\n\n```powershell\ndocker compose @terakaCompose run --rm --no-deps postgres_backup sh scripts/backup_scheduler.sh --once\n```\n\nAvant purge, confirmer l’existence de copies indépendantes restaurables.\nLe planificateur ne sauvegarde pas les médias, les configurations, les objets\nglobaux SQL et les missions des postes : organiser leurs copies séparément.'),
    ('[pg_dumpall 17](https://www.postgresql.org/docs/17/app-pg-dumpall.html) et\n[pg_restore 17](https://www.postgresql.org/docs/17/app-pgrestore.html).',
     '[pg_dumpall 18](https://www.postgresql.org/docs/18/app-pg-dumpall.html) et\n[pg_restore 18](https://www.postgresql.org/docs/18/app-pgrestore.html).'),
])

print('Technical sources updated.')
