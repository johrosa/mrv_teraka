# -*- coding: utf-8 -*-
"""
/***************************************************************************
 MrvTeraka
                                 A QGIS plugin for the mrv team in iTeraka
 ***************************************************************************/
"""
import json
import os
import os.path
import re
from qgis.PyQt.QtCore import QSettings, QTranslator, QCoreApplication, Qt, QVariant
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMessageBox, QInputDialog, QLineEdit, QListWidgetItem

from .resources import *

from qgis.core import QgsProject, QgsVectorLayer, QgsMapLayer, QgsTask, QgsApplication, QgsMapLayerStyle, QgsEditorWidgetSetup, QgsFeature, QgsWkbTypes, QgsRasterLayer, QgsDefaultValue
from .mrv_teraka_dockwidget import MrvTerakaDockWidget
from .layer_utils import is_geojson, create_vector_layer, create_vector_layer_fast, layer_to_list_of_dicts
from .utils import Utils

from .postgrest_client import PostgREST, PostgRESTAuthenticator, PostgRESTMode, PostgRESTError
from .config_postgrest import load_layer_mapping, normalize_api_columns, _infer_pk_from_columns
from .plugin_config import CONFIG
from .auth_dialog import AuthDialog
from .token_manager import TokenManager
from .mergin_workflow_manager import MerginWorkflowManager, MerginDataMerger
from .validation_dialog import DataValidationDialog
from .project_action_dialog import MissionConfirmationDialog
from .connection_checker import ConnectionChecker
from .project_analyzer import ProjectAnalyzer
from .business_rules import BusinessRulesEngine
from .mergin_api_client import MerginAPIClient
from .mergin_plugin_bridge import MerginPluginBridge
from .dependency_manager import missing_fast_geo_packages


class MrvTeraka:
    """Implémentation du Plugin QGIS MrvTeraka."""

    SYSTEM_ENDPOINTS = {'spatial_ref_sys', 'geometry_columns', 'geography_columns'}
    EMPTY_FILTER_MARKER = '__mrv_empty_filter__'

    def __init__(self, iface):
        self.iface = iface

        self.postgrest_mode = PostgRESTMode.DJANGO
        self.api_base_url = None

        self.postgrest = None
        self.token_manager = TokenManager()
        self.current_username = None
        self.auth_action = None

        self.mergin_manager = None
        self.mergin_bridge = MerginPluginBridge()
        self.current_project_id = None

        self.conn_checker = ConnectionChecker(interval=CONFIG.connection_check_interval)
        self.conn_checker.connection_status_changed.connect(self.on_connection_status_changed)
        self.mergin_validation_ready = False
        self.current_collected_data = None
        self.current_original_data = None
        self.current_data_mapping = None
        self.current_validated_data = None
        self._geo_filter_cache = {}

        self.plugin_dir = os.path.dirname(__file__)
        self.default_project_file = os.path.join(self.plugin_dir, 'Q_v17_7_7_ITASY2026_WP.qgz')

        self.mergin_manager = MerginWorkflowManager(self.plugin_dir)

        locale = QSettings().value('locale/userLocale')[0:2]
        locale_path = os.path.join(self.plugin_dir, 'i18n', f'MrvTeraka_{locale}.qm')

        if os.path.exists(locale_path):
            self.translator = QTranslator()
            self.translator.load(locale_path)
            QCoreApplication.installTranslator(self.translator)

        self.actions = []
        self.menu = self.tr(u'&MRV Teraka')
        self.toolbar = self.iface.addToolBar(u'MrvTeraka')
        self.toolbar.setObjectName(u'MrvTeraka')

        self.auto_open_default_project = False
        self.auto_update_sources = False
        self.dependency_install_task = None

        self.pluginIsActive = False
        self.dockwidget = None

    # ─────────────────────────────────────────────────────────────────────
    # UTILITAIRES
    # ─────────────────────────────────────────────────────────────────────

    def _apply_field_map(self, data, field_map):
        """
        Renomme ou exclut les clés d'une liste de dicts selon le field_map.
          field_map = { 'qgis_field': 'api_column' }
          - clé absente du map  → conservée telle quelle
          - valeur vide ('')    → nom identique (conservé)
          - valeur False/None   → champ exclu
        """
        if not field_map:
            return data
        result = []
        for row in data:
            new_row = {}
            for qgis_col, value in row.items():
                if qgis_col not in field_map:
                    new_row[qgis_col] = value
                    continue

                api_col = field_map[qgis_col]
                if api_col is False or api_col is None:
                    continue

                new_row[api_col if api_col else qgis_col] = value
            result.append(new_row)
        return result

    def _extract_endpoint_and_field_map(self, mapping_result):
        """
        Supporte l'ancien format {lid: endpoint} et le nouveau {lid: {endpoint, field_map}}.
        Retourne (endpoint, field_map).
        """
        if isinstance(mapping_result, dict):
            return mapping_result.get('endpoint'), mapping_result.get('field_map', {})
        return mapping_result, {}

    # ─────────────────────────────────────────────────────────────────────
    # ERREURS ET MESSAGES
    # ─────────────────────────────────────────────────────────────────────

    def show_api_error_view(self, exc):
        """Affiche une erreur Django/PostgREST structurée si possible."""
        try:
            from .django_error_viewer import show_django_error
        except ImportError:
            return False

        if isinstance(exc, PostgRESTError):
            body = exc.error_body or exc.user_message()
            headers = {}
            if exc.error_json:
                body = json.dumps(exc.error_json, indent=2, ensure_ascii=False)
                headers['Content-Type'] = 'application/json'

            try:
                show_django_error(
                    parent=self.iface.mainWindow(),
                    error_code=exc.status_code,
                    error_reason=exc.reason,
                    html_content='',
                    error_message=MrvTeraka._format_postgrest_error(
                        exc, "Requête API", exc.endpoint, 0, 0, []
                    ),
                    url=exc.url,
                    method=exc.method,
                    headers=headers,
                    text_content=body
                )
                return True
            except Exception:
                return False

        error_text = str(exc)
        if not error_text:
            return False

        status_code = 500
        reason = 'Erreur serveur'
        body = error_text.strip()

        match = re.match(r"PostgREST HTTP (\d+) : ([^\n]+)\n(.*)$", error_text, re.S)
        if match:
            status_code = int(match.group(1))
            reason = match.group(2).strip()
            body = match.group(3).strip()
        else:
            auth_match = re.match(r"Authentification échouée: (\d+) ([^\n]+)\n(.*)$", error_text, re.S)
            if auth_match:
                status_code = int(auth_match.group(1))
                reason = auth_match.group(2).strip()
                body = auth_match.group(3).strip()

        if not body:
            return False

        is_html = 'text/html' in body.lower() or bool(re.search(r'<(?:!doctype|html|head|body|div|span|p|h1|h2|h3)', body, re.IGNORECASE))
        if not is_html:
            return False

        try:
            show_django_error(
                parent=self.iface.mainWindow(),
                error_code=status_code,
                error_reason=reason,
                html_content=body,
                error_message='',
                url='',
                method='GET',
                headers={},
                text_content=body
            )
            return True
        except Exception:
            return False

    def show_error(self, title, exc):
        """Affiche une erreur via le viewer HTML si possible, sinon en boîte critique."""
        if exc is not None and self.show_api_error_view(exc):
            return True
        self.show_message(title, str(exc), icon=QMessageBox.Critical)
        return False

    def show_warning(self, title, message):
        """Affiche un avertissement."""
        self.show_message(title, message, icon=QMessageBox.Warning)

    def show_info(self, title, message):
        """Affiche une information."""
        self.show_message(title, message, icon=QMessageBox.Information)

    def push_info(self, title, message, duration=3):
        """Pousse un message d'information dans la barre de message de QGIS."""
        self.iface.messageBar().pushMessage(title, message, level=0, duration=duration)

    def push_warning(self, title, message, duration=5):
        """Pousse un avertissement dans la barre de message de QGIS."""
        self.iface.messageBar().pushMessage(title, message, level=1, duration=duration)

    def push_error(self, title, message, duration=7):
        """Pousse une erreur dans la barre de message de QGIS."""
        self.iface.messageBar().pushMessage(title, message, level=2, duration=duration)

    def ask_confirmation(self, title, message):
        """Pose une question oui/non à l'utilisateur."""
        reply = QMessageBox.question(
            self.iface.mainWindow(),
            title,
            Utils.compact_dialog_message(message),
            QMessageBox.Yes | QMessageBox.Cancel,
            QMessageBox.Cancel
        )
        return reply == QMessageBox.Yes

    def set_progress(self, value, message=None):
        """Met à jour la barre de progression et le message de statut."""
        if self.dockwidget:
            self.dockwidget.missionProgressBar.setValue(value)
            if message:
                color = "blue" if value < 100 else "green"
                self.dockwidget.set_status_message(message, color=color)

    def show_message(self, title, message, icon=QMessageBox.Information):
        """Affiche un message en texte brut ou HTML selon le contenu."""
        display_message = Utils.compact_dialog_message(message)
        detail_message = Utils.compact_dialog_detail(message)
        msg_box = QMessageBox(self.iface.mainWindow())
        msg_box.setWindowFlags(
            msg_box.windowFlags() |
            Qt.WindowType.WindowMinimizeButtonHint |
            Qt.WindowType.WindowMaximizeButtonHint |
            Qt.WindowType.WindowCloseButtonHint
        )
        msg_box.setIcon(icon)
        msg_box.setWindowTitle(title)
        if self.is_html_content(display_message):
            msg_box.setTextFormat(Qt.RichText)
            msg_box.setText(display_message)
        else:
            msg_box.setTextFormat(Qt.PlainText)
            msg_box.setText(display_message)
        if detail_message != display_message:
            msg_box.setDetailedText(detail_message)
        msg_box.exec_()

    def is_html_content(self, text):
        if not text or not isinstance(text, str):
            return False
        return bool(re.search(r'<(?:!doctype|html|head|body|div|span|p|h[1-6]|br|strong|em|ul|ol|li|table|tr|td|th)', text, re.IGNORECASE))

    def tr(self, message):
        return QCoreApplication.translate('MrvTeraka', message)

    def add_action(self, icon_path, text, callback, enabled_flag=True,
                   add_to_menu=True, add_to_toolbar=True, status_tip=None,
                   whats_this=None, parent=None):
        icon = QIcon(icon_path)
        action = QAction(icon, text, parent)
        action.triggered.connect(callback)
        action.setEnabled(enabled_flag)
        if status_tip: action.setStatusTip(status_tip)
        if whats_this: action.setWhatsThis(whats_this)
        if add_to_toolbar: self.toolbar.addAction(action)
        if add_to_menu: self.iface.addPluginToMenu(self.menu, action)
        self.actions.append(action)
        return action

    # ─────────────────────────────────────────────────────────────────────
    # INIT / UNLOAD
    # ─────────────────────────────────────────────────────────────────────

    def initGui(self):
        self.auth_action = self.add_action(
            ':/plugins/mrv_teraka/login_icon.svg',
            text=self.tr(u'Connexion'),
            callback=self.show_auth_dialog,
            parent=self.iface.mainWindow()
        )
        self.add_action(
            ':/plugins/mrv_teraka/icon.png',
            text=self.tr(u'iTeraka'),
            callback=self.run,
            parent=self.iface.mainWindow()
        )
        self.load_saved_token()
        self.ensure_fast_geo_dependencies()
        self.conn_checker.start()
        if self.auto_open_default_project:
            self.open_default_qgis_project()

    def unload(self):
        if hasattr(self, 'conn_checker'):
            self.conn_checker.stop()
        for action in self.actions:
            self.iface.removePluginMenu(self.tr(u'&MRV Teraka'), action)
            self.iface.removeToolBarIcon(action)
        del self.toolbar

    def onClosePlugin(self):
        self.dockwidget.closingPlugin.disconnect(self.onClosePlugin)
        self.pluginIsActive = False

    def ensure_fast_geo_dependencies(self):
        missing = missing_fast_geo_packages()
        if not missing:
            return

        self.dependency_install_task = QgsTask.fromFunction(
            "Installation des dépendances pyogrio MrvTeraka",
            self._install_fast_geo_dependencies_task,
            on_finished=self._on_fast_geo_dependencies_installed
        )
        QgsApplication.taskManager().addTask(self.dependency_install_task)
        self.iface.messageBar().pushMessage(
            "MRV Teraka",
            "Installation des dépendances pyogrio en arrière-plan...",
            level=0,
            duration=5
        )

    @staticmethod
    def _install_fast_geo_dependencies_task(task):
        from .dependency_manager import install_missing_fast_geo_packages

        task.setProgress(10)
        result = install_missing_fast_geo_packages()
        task.setProgress(100)
        return result

    def _on_fast_geo_dependencies_installed(self, exception, result=None):
        self.dependency_install_task = None
        if exception:
            message = "Installation pyogrio échouée: {}".format(exception)
            success = False
        else:
            result = result or {}
            message = result.get('message', "Installation pyogrio terminée.")
            success = bool(result.get('success'))

        self.iface.messageBar().pushMessage(
            "MRV Teraka",
            message,
            level=0 if success else 1,
            duration=4 if success else 10
        )
        if self.dockwidget and hasattr(self.dockwidget, 'merginResultsTextEdit'):
            self.dockwidget.merginResultsTextEdit.append(message)

    # ─────────────────────────────────────────────────────────────────────
    # AUTHENTIFICATION
    # ─────────────────────────────────────────────────────────────────────

    def show_auth_dialog(self):
        auth_dialog = AuthDialog(
            parent=self.iface.mainWindow(),
            api_modes={
                'Django': PostgRESTMode.DJANGO,
                'PostgREST (Standalone)': PostgRESTMode.STANDALONE
            }
        )
        if auth_dialog.exec_() == AuthDialog.Accepted:
            credentials = auth_dialog.get_credentials()
            success = self.authenticate_with_credentials(credentials, auth_dialog)
            if success:
                auth_dialog.save_settings()

    def authenticate_with_credentials(self, credentials, dialog=None):
        username = credentials['username']
        password = credentials['password']
        api_base_url = credentials['url']
        postgrest_mode = self.postgrest_mode

        if credentials['mode']:
            mode_map = {
                'Django': PostgRESTMode.DJANGO,
                'PostgREST (Standalone)': PostgRESTMode.STANDALONE
            }
            postgrest_mode = mode_map.get(credentials['mode'], PostgRESTMode.DJANGO)

        try:
            authenticator = PostgRESTAuthenticator(api_base_url, mode=postgrest_mode)
            token = authenticator.authenticate(username, password)

            client = PostgREST(api_base_url, mode=postgrest_mode)
            client.set_auth_token(token)
            # A login response alone does not establish access through PostgREST.
            client.check_connection()
            self.postgrest = client
            self.api_base_url = api_base_url
            self.postgrest_mode = postgrest_mode

            if self.mergin_bridge.is_connected():
                if self.dockwidget:
                    self.dockwidget.merginResultsTextEdit.append(
                        "✓ {}".format(self.mergin_bridge.connection_label())
                    )
            elif credentials.get('mergin_username') and credentials.get('mergin_password'):
                self.mergin_api = MerginAPIClient()
                if self.mergin_api.login(credentials['mergin_username'], credentials['mergin_password']):
                    if self.dockwidget:
                        self.dockwidget.merginResultsTextEdit.append(f"✓ Connecté à Mergin Maps : {credentials['mergin_username']}")
                else:
                    if self.dockwidget:
                        self.dockwidget.merginResultsTextEdit.append("⚠️ Échec connexion Mergin Maps. Automatisation restreinte.")

            self.token_manager.save_token(token, self.api_base_url, self.postgrest_mode.value)
            self.current_username = username
            self.conn_checker.set_client(self.postgrest)

            # Note: La sauvegarde des identifiants (username, url, mergin_user) est désormais gérée
            # par auth_dialog.save_settings() dans show_auth_dialog() après succès.
            # On met à jour l'UI et on informe l'utilisateur.

            self.update_auth_ui()
            self.conn_checker.set_client(self.postgrest)

            if self.dockwidget:
                self.dockwidget.set_authenticated(username, self.api_base_url, role=self.token_manager.get_user_role())

            mode_label = "Django" if self.postgrest_mode == PostgRESTMode.DJANGO else "PostgREST"
            self.show_info(
                self.tr(u'Authentification réussie'),
                f"Connecté à {mode_label} en tant que {username}"
            )
            return True

        except Exception as exc:
            shown = self.show_error(self.tr(u"Erreur d'authentification"), exc)
            if dialog and not shown:
                dialog.show_error(str(exc))
            return False

    def load_saved_token(self):
        token, api_url, mode = self.token_manager.load_token()
        if token and api_url:
            settings = QSettings('iTeraka', 'MrvTeraka')
            selected_url = settings.value('auth/url', api_url)
            if selected_url.rstrip('/') != api_url.rstrip('/'):
                # A token from another server must not override the selected target.
                return
            self.postgrest = PostgREST(api_url, mode=PostgRESTMode[mode.upper()] if mode else PostgRESTMode.DJANGO)
            self.postgrest.set_auth_token(token)
            self.api_base_url = api_url
            self.conn_checker.set_client(self.postgrest)

            self.current_username = settings.value('auth/username', 'Utilisateur')
            self.update_auth_ui()
            # The background checker retries after network/server failures.
            # Only local expiry or an explicit logout removes the saved token.

    def open_default_qgis_project(self):
        if os.path.exists(self.default_project_file):
            if not QgsProject.instance().read(self.default_project_file):
                self.show_warning(
                    self.tr(u'Ouverture du projet'),
                    self.tr(u'Impossible de charger le projet QGIS par défaut.')
                )
        else:
            self.show_warning(
                self.tr(u'Ouverture du projet'),
                self.tr(u'Fichier de projet QGIS introuvable : {path}').format(path=self.default_project_file)
            )

    def update_auth_ui(self):
        if self.auth_action:
            try:
                self.auth_action.triggered.disconnect()
            except Exception:
                pass
            self.auth_action.setText(self.tr(u'Déconnecter'))
            self.auth_action.triggered.connect(self.logout)

        if self.dockwidget:
            username = self.current_username or "Utilisateur"
            url = self.api_base_url or "API"
            role = self.token_manager.get_user_role()
            self.dockwidget.set_authenticated(username, url, role=role)

    def on_connection_status_changed(self, is_connected, message):
        if not is_connected and self.postgrest:
            if self.dockwidget:
                self.dockwidget.set_status_message(f"⚠️ {message}", color="orange")
        elif is_connected and self.dockwidget:
            role = self.token_manager.get_user_role()
            self.dockwidget.set_authenticated(self.current_username, self.api_base_url, role=role)

    def logout(self, confirm=True):
        if confirm:
            if not self.ask_confirmation(
                self.tr(u'Confirmation'),
                self.tr(u'Êtes-vous sûr de vouloir vous déconnecter ?')
            ):
                return

        self.token_manager.clear_token()
        self.postgrest = None
        self.current_username = None

        if hasattr(self, 'conn_checker'):
            self.conn_checker.set_client(None)

        if self.auth_action:
            try:
                self.auth_action.triggered.disconnect()
            except Exception:
                pass
            self.auth_action.setText(self.tr(u'Connexion'))
            self.auth_action.triggered.connect(self.show_auth_dialog)

        if self.dockwidget:
            self.dockwidget.set_unauthenticated()

        if confirm:
            self.show_info(
                self.tr(u'Déconnexion'),
                self.tr(u'Vous avez été déconnecté.')
            )

    def check_api_auth(self):
        if not self.postgrest or not self.token_manager.is_token_valid():
            self.show_warning(
                self.tr(u'Authentification requise'),
                self.tr(u'Veuillez vous authentifier avant de continuer.')
            )
            self.show_auth_dialog()
            return False
        return True

    # ─────────────────────────────────────────────────────────────────────
    # MAPPINGS
    # ─────────────────────────────────────────────────────────────────────

    def refresh_api_mappings(self, force_api=True):
        if not self.postgrest:
            return False
        try:
            schema = self.postgrest.fetch_schema()
            if schema and 'definitions' in schema:
                new_mappings = {}
                for table_name, definition in schema['definitions'].items():
                    if self.is_system_endpoint(table_name):
                        continue
                    geom_field = None
                    props = definition.get('properties', {})
                    for p_name, p_data in props.items():
                        if p_data.get('format') == 'geojson' or p_name in ['geom', 'geometry', 'the_geom']:
                            geom_field = p_name
                            break
                    new_mappings[table_name] = {
                        'endpoint': table_name,
                        'geom_field': geom_field,
                        'pk_field': 'id',
                        'columns': list(props.keys())
                    }
                self.layer_mappings = self.filter_system_mappings(new_mappings)
                self._geo_filter_cache.clear()
                mapping_path = os.path.join(self.plugin_dir, 'layer_table_mapping.json')
                # Sanitize mappings: don't store geom_field when it's None
                save_mappings = {}
                for name, cfg in self.layer_mappings.items():
                    cfg_to_save = {k: v for k, v in cfg.items() if not (k == 'geom_field' and v is None)}
                    save_mappings[name] = cfg_to_save
                with open(mapping_path, 'w', encoding='utf-8') as f:
                    json.dump({'mappings': save_mappings}, f, indent=4)
                return True
        except Exception as e:
            print(f"Erreur refresh mappings: {e}")
        return False

    def local_mapping_path(self):
        return os.path.join(self.plugin_dir, 'layer_table_mapping.json')

    def load_local_mapping_content(self):
        mapping_path = self.local_mapping_path()
        if not os.path.exists(mapping_path):
            return {'mappings': {}}
        try:
            with open(mapping_path, 'r', encoding='utf-8') as f:
                content = json.load(f)
        except Exception:
            return {'mappings': {}}
        if not isinstance(content, dict):
            return {'mappings': {}}
        if not isinstance(content.get('mappings'), dict):
            content['mappings'] = {}
        return content

    def load_layer_mappings(self):
        if getattr(self, 'layer_mappings', None) is not None:
            self.layer_mappings = self.filter_system_mappings(self.layer_mappings)
            return self.layer_mappings

        if self.postgrest:
            try:
                schema = self.postgrest.fetch_schema()
                if schema and 'definitions' in schema:
                    mappings = {}
                    for table_name, definition in schema['definitions'].items():
                        if self.is_system_endpoint(table_name):
                            continue
                        geom_field = None
                        props = definition.get('properties', {})
                        for p_name, p_data in props.items():
                            if p_data.get('format') == 'geojson' or p_name in ['geom', 'geometry', 'the_geom']:
                                geom_field = p_name
                                break
                        mappings[table_name] = {
                            'endpoint': table_name,
                            'geom_field': geom_field,
                            'pk_field': 'id',
                            'columns': list(props.keys())
                        }
                    # Charger et fusionner avec les mappings du fichier JSON
                    # Important: le .update() va écraser avec les bonnes PK UUIDs inférées
                    json_mappings = load_layer_mapping(self.plugin_dir)
                    
                    # Pour chaque mapping du JSON, mettre à jour complètement (pas juste fusionner)
                    for mapping_name, json_mapping in json_mappings.items():
                        endpoint = json_mapping.get('endpoint', mapping_name) if isinstance(json_mapping, dict) else mapping_name
                        if self.is_system_endpoint(mapping_name) or self.is_system_endpoint(endpoint):
                            continue
                        target_name = endpoint if endpoint in mappings else mapping_name
                        if target_name in mappings:
                            # Fusionner intelligemment: garder columns du schema, utiliser pk du JSON
                            schema_columns = mappings[target_name].get('columns', [])
                            mappings[target_name].update(json_mapping)
                            # Ajouter les colonnes du schema si pas présentes dans JSON
                            if 'columns' not in json_mapping:
                                mappings[target_name]['columns'] = schema_columns
                            if mapping_name != target_name:
                                alias_mapping = dict(mappings[target_name])
                                alias_mapping.update(json_mapping)
                                alias_mapping['endpoint'] = endpoint
                                mappings[mapping_name] = alias_mapping
                        else:
                            # Mapping nouveau dans JSON seulement si son nom est le vrai endpoint.
                            if mapping_name == endpoint:
                                mappings[mapping_name] = json_mapping
                    
                    self.layer_mappings = self.filter_system_mappings(mappings)
                    return self.layer_mappings
            except Exception:
                pass

        self.layer_mappings = self.filter_system_mappings(load_layer_mapping(self.plugin_dir))
        return self.layer_mappings

    def available_api_endpoints(self):
        endpoints = set()
        for name, mapping in self.load_layer_mappings().items():
            endpoint = mapping.get('endpoint') if isinstance(mapping, dict) else None
            endpoint = endpoint or name
            if self.is_system_endpoint(name) or self.is_system_endpoint(endpoint):
                continue
            endpoints.add(str(endpoint))
        return sorted(endpoints)

    def filter_system_mappings(self, mappings):
        if not isinstance(mappings, dict):
            return {}
        return {
            name: mapping
            for name, mapping in mappings.items()
            if not self.is_system_endpoint(name)
            and not self.is_system_endpoint(mapping.get('endpoint') if isinstance(mapping, dict) else None)
        }

    @classmethod
    def is_system_endpoint(cls, name):
        return str(name or '').strip().lower() in cls.SYSTEM_ENDPOINTS

    def get_layer_mapping(self, layer_name):
        mappings = self.load_layer_mappings()
        if layer_name in mappings and mappings[layer_name].get('endpoint'):
            if self.is_system_endpoint(layer_name) or self.is_system_endpoint(mappings[layer_name].get('endpoint')):
                return None
            return mappings[layer_name]
        return None

    def update_local_layer_mapping(self, selected_mappings):
        if not selected_mappings:
            QMessageBox.warning(
                self.iface.mainWindow(),
                self.tr(u'Mapping'),
                self.tr(u'Aucune couche sélectionnée pour la mise à jour du mapping.')
            )
            return False

        reply = QMessageBox.question(
            self.iface.mainWindow(),
            self.tr(u'Confirmer la mise à jour du mapping'),
            self.tr(
                u'Les correspondances sélectionnées vont remplacer ou ajouter le mapping local '
                u'pour les couches du projet actuel.\n\nContinuer ?'
            ),
            QMessageBox.Yes | QMessageBox.Cancel,
            QMessageBox.Cancel
        )
        if reply != QMessageBox.Yes:
            return False

        content = self.load_local_mapping_content()
        mappings = content['mappings']
        updated_count = 0

        for layer_id, mapping_result in selected_mappings.items():
            endpoint, field_map = self._extract_endpoint_and_field_map(mapping_result)
            layer = QgsProject.instance().mapLayer(layer_id)
            if not layer or not endpoint:
                continue

            mapping = dict(self.get_mapping_for_endpoint(endpoint))
            mapping['endpoint'] = endpoint
            mapping.pop('field_map', None)

            # ← Persister le field_map dans le fichier local
            if field_map:
                mapping['field_map'] = field_map

            layer_name = layer.name()
            mappings[layer_name] = mapping

            layer.setCustomProperty('postgrest:endpoint', endpoint)
            geom_prop = mapping.get('geom_field')
            if geom_prop:
                layer.setCustomProperty('postgrest:geom_field', geom_prop)
            else:
                try:
                    layer.removeCustomProperty('postgrest:geom_field')
                except Exception:
                    layer.setCustomProperty('postgrest:geom_field', '')
            layer.setCustomProperty('postgrest:pk_field', mapping.get('pk_field', 'id'))
            updated_count += 1

        if updated_count == 0:
            QMessageBox.warning(
                self.iface.mainWindow(),
                self.tr(u'Mapping'),
                self.tr(u'Aucun mapping valide à enregistrer.')
            )
            return False

        # Before saving, remove geom_field keys that are None so the file only contains
        # geom_field when the layer is spatial
        sanitized = {}
        for name, cfg in mappings.items():
            cfg_to_save = {k: v for k, v in cfg.items() if not (k == 'geom_field' and v is None)}
            sanitized[name] = cfg_to_save
        content['mappings'] = sanitized
        with open(self.local_mapping_path(), 'w', encoding='utf-8') as f:
            json.dump(content, f, indent=4, ensure_ascii=False)

        self.layer_mappings = None
        self.load_layer_mappings()

        QMessageBox.information(
            self.iface.mainWindow(),
            self.tr(u'Mapping mis à jour'),
            self.tr(u'{0} correspondance(s) enregistrée(s) dans le mapping local.').format(updated_count)
        )
        if self.dockwidget:
            self.dockwidget.merginResultsTextEdit.append(
                self.tr(u'✅ {0} mapping(s) local(aux) mis à jour.').format(updated_count)
            )
        return True

    def get_project_layer_endpoints(self):
        endpoints = {}
        for layer in QgsProject.instance().mapLayers().values():
            if layer.type() != QgsMapLayer.VectorLayer:
                continue
            if layer.providerType() not in ('ogr', 'postgres', 'memory'):
                continue
            layer_name = layer.name()
            if not layer_name:
                continue
            mapping = self.get_layer_mapping(layer_name)
            if not mapping:
                endpoint = layer.customProperty('postgrest:endpoint')
                mapping = self.get_mapping_for_endpoint(endpoint, include_project=False, fallback=False) if endpoint else None
            if mapping and mapping.get('endpoint'):
                if self.is_system_endpoint(layer_name) or self.is_system_endpoint(mapping.get('endpoint')):
                    continue
                endpoints[layer_name] = mapping
        return endpoints

    def get_mapping_for_endpoint(self, endpoint, include_project=True, fallback=True):
        if not endpoint:
            return {'endpoint': endpoint, 'geom_field': None, 'pk_field': 'id'}

        mappings = self.load_layer_mappings()
        for m_name, m_data in mappings.items():
            if m_data.get('endpoint') == endpoint:
                return m_data

        if include_project:
            for mapping in self.get_project_layer_endpoints().values():
                if mapping.get('endpoint') == endpoint:
                    return mapping

        if fallback:
            return {'endpoint': endpoint, 'geom_field': 'geom', 'pk_field': 'id'}
        return None

    def mapping_columns(self, mapping):
        if not isinstance(mapping, dict):
            return set()
        return {str(col).lower() for col in mapping.get('columns', [])}

    def mapping_has_column(self, mapping, column):
        return str(column).lower() in self.mapping_columns(mapping)

    def conflict_field_for_mapping(self, mapping):
        """Choisit une clé métier stable pour les upserts, distincte des ID locaux."""
        if not isinstance(mapping, dict):
            return 'id'

        explicit_field = str(mapping.get('conflict_field') or '').strip().lower()
        if explicit_field:
            return explicit_field

        endpoint = str(mapping.get('endpoint') or '').strip('/').split('/')[-1].lower()
        columns = self.mapping_columns(mapping)
        pk_field = str(mapping.get('pk_field', 'id') or 'id').lower()

        # c_com est unique côté serveur; les id/uuid_com locaux peuvent différer.
        if endpoint in {'commune', 'communes'} and 'c_com' in columns:
            return 'c_com'

        uuid_field = _infer_pk_from_columns(endpoint, list(columns))
        if uuid_field != 'id':
            return uuid_field

        return pk_field

    def is_current_user_validator(self):
        try:
            if self.token_manager.get_is_validator():
                return True
        except Exception:
            pass

        role = self.token_manager.get_user_role()
        if isinstance(role, (list, tuple, set)):
            role_text = " ".join(str(item) for item in role)
        else:
            role_text = str(role or "")
        role_text = role_text.lower()
        return any(
            value in role_text
            for value in ['validator', 'validateur', 'admin', 'superviseur', 'mrv_l3', 'mrv']
        )

    def current_user_uuid(self):
        try:
            return self.normalize_uuid_value(self.token_manager.get_user_id())
        except Exception:
            return None

    @staticmethod
    def normalize_uuid_value(value):
        if value is None:
            return None
        text = str(value).strip().replace('{', '').replace('}', '')
        if not text:
            return None
        if re.match(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', text, re.IGNORECASE):
            return text.lower()
        return None

    @staticmethod
    def is_uuid_column(field_name):
        field = str(field_name or '').lower()
        return field.startswith('uuid') or field.endswith('_uuid')

    @staticmethod
    def today_iso_date():
        return __import__('datetime').date.today().isoformat()

    def normalize_backend_defaults(self, row, mapping, user_uuid=None):
        """Nettoie les valeurs connues avant PostgREST pour éviter les erreurs 23502/22P02."""
        if not isinstance(row, dict):
            return row

        prepared = dict(row)
        columns = self.mapping_columns(mapping)
        user_uuid = self.normalize_uuid_value(user_uuid) or self.current_user_uuid()

        if 'date_saisie' in columns and not prepared.get('date_saisie'):
            prepared['date_saisie'] = self.today_iso_date()

        for key in list(prepared.keys()):
            key_lower = str(key).lower()
            if not self.is_uuid_column(key_lower):
                continue
            value = prepared.get(key)
            if value in (None, ''):
                prepared[key] = None
                continue
            normalized = self.normalize_uuid_value(value)
            if normalized:
                prepared[key] = normalized
            elif key_lower in {'uuid_operateur', 'uuid_verificateur', 'uuid_validateur'} and user_uuid:
                prepared[key] = user_uuid
            else:
                prepared[key] = None

        if 'uuid_operateur' in columns and user_uuid and not prepared.get('uuid_operateur'):
            prepared['uuid_operateur'] = user_uuid
        if 'uuid_verificateur' in columns and user_uuid and not prepared.get('uuid_verificateur'):
            prepared['uuid_verificateur'] = user_uuid
        if 'uuid_validateur' in columns and user_uuid and not prepared.get('uuid_validateur'):
            prepared['uuid_validateur'] = user_uuid

        # Certaines bases exposent encore la colonne mal orthographiée.
        if 'uuid_verficateur' in columns and not prepared.get('uuid_verficateur'):
            verifier_uuid = prepared.get('uuid_verificateur') or user_uuid
            if verifier_uuid:
                prepared['uuid_verficateur'] = verifier_uuid

        return prepared

    def field_index_by_name(self, layer, field_name):
        if not layer:
            return -1
        target = str(field_name).lower()
        fields = layer.fields()
        for idx in range(fields.count()):
            if fields.at(idx).name().lower() == target:
                return idx
        return -1

    def prepare_rows_for_mapping(self, rows, mapping, add_user_uuid=True, add_verifier_uuid=False):
        if not isinstance(rows, list):
            return rows

        prepared_rows = []
        user_uuid = self.current_user_uuid()
        should_stamp_operator = add_user_uuid and user_uuid and self.mapping_has_column(mapping, 'uuid_operateur')
        should_stamp_verifier = add_verifier_uuid and user_uuid and self.mapping_has_column(mapping, 'uuid_verificateur')

        for row in rows:
            if not isinstance(row, dict):
                prepared_rows.append(row)
                continue

            prepared = normalize_api_columns(row, (mapping or {}).get('columns'), drop_unknown=True)
            if should_stamp_operator and not prepared.get('uuid_operateur'):
                prepared['uuid_operateur'] = user_uuid
            if should_stamp_verifier and not prepared.get('uuid_verificateur'):
                prepared['uuid_verificateur'] = user_uuid
            prepared = self.normalize_backend_defaults(prepared, mapping, user_uuid=user_uuid)
            prepared_rows.append(prepared)

        return prepared_rows

    def normalize_validation_columns(self, data, mapping=None):
        """Aligner les colonnes terrain avant comparaison et repli vers les anciennes valeurs."""
        if isinstance(data, list):
            return [normalize_api_columns(row, (mapping or {}).get('columns')) for row in data]
        if isinstance(data, dict) and not is_geojson(data):
            return {
                endpoint: self.normalize_validation_columns(rows, self.get_mapping_for_endpoint(endpoint))
                for endpoint, rows in data.items()
            }
        return data

    # ─────────────────────────────────────────────────────────────────────
    # FILTRES COMMUNES / SECTEURS
    # ─────────────────────────────────────────────────────────────────────

    def get_selected_commune_codes(self):
        if not self.dockwidget or not hasattr(self.dockwidget, 'communesListWidget'):
            return []
        codes = []
        for i in range(self.dockwidget.communesListWidget.count()):
            item = self.dockwidget.communesListWidget.item(i)
            if item.checkState() == Qt.Checked:
                code = item.data(Qt.UserRole)
                if code:
                    codes.append(str(code))
        return codes

    def get_sector_filter_value(self):
        if not self.dockwidget:
            return ""
        if hasattr(self.dockwidget, 'districtComboBox'):
            # L'entrée « Tous les districts » porte une donnée vide.
            # Son libellé ne doit jamais devenir une condition SQL.
            value = self.dockwidget.districtComboBox.currentData()
            return str(value).strip() if value is not None else ""
        return ""

    def sector_filter_column(self, mapping):
        columns = mapping.get('columns', []) if mapping else []
        for candidate in ('district', 'nom_district', 'secteur', 'nom_secteur'):
            if candidate in columns:
                return candidate
        return None

    def build_commune_filters(self):
        c_com_values = self.get_selected_commune_codes()
        sector = self.get_sector_filter_value()
        communes_resolved = False

        if not c_com_values:
            if sector and self.postgrest:
                communes_mapping = self.get_mapping_for_endpoint('communes')
                column = self.sector_filter_column(communes_mapping)
                if column:
                    try:
                        rows = self.postgrest.select(
                            'communes',
                            select='c_com',
                            filters={column: f'eq.{sector}'},
                            auto_paginate=True
                        )
                        c_com_values = [str(r.get('c_com')) for r in rows if r.get('c_com')]
                        communes_resolved = True
                    except Exception:
                        pass

        return {
            'sector': sector,
            'c_com_values': c_com_values,
            'communes_resolved': communes_resolved,
        }

    def build_sector_filters(self, mapping, commune_context=None):
        """Sans critère applicable, lire toute la table via la pagination API."""
        c_com_values = (commune_context or {}).get('c_com_values', [])
        columns = mapping.get('columns', []) if mapping else []
        has_c_com = 'c_com' in columns

        if has_c_com and c_com_values:
            return {'c_com': 'in.({})'.format(','.join(c_com_values))}

        sector = (commune_context.get('sector', '') if commune_context is not None
                  else self.get_sector_filter_value())
        if sector:
            column = self.sector_filter_column(mapping)
            if column:
                return {column: f'eq.{sector}'}
            # Un filtre résolu avec succès mais sans commune correspondante
            # ne doit pas élargir le chargement à toutes les communes.
            if has_c_com and (commune_context or {}).get('communes_resolved'):
                return {self.EMPTY_FILTER_MARKER: True}

        return {}

    def is_empty_filter(self, filters):
        return isinstance(filters, dict) and bool(filters.get(self.EMPTY_FILTER_MARKER))

    def build_reference_filters_from_rows(self, mapping, rows, commune_context=None):
        """Construit le filtre API le plus pertinent pour relire la référence BDD actuelle."""
        if not isinstance(mapping, dict):
            return {}

        columns = mapping.get('columns', []) or []
        if 'c_com' in columns:
            c_com_values = sorted({
                str(row.get('c_com'))
                for row in (rows or [])
                if isinstance(row, dict) and row.get('c_com') not in (None, "")
            })
            if c_com_values:
                return {'c_com': 'in.({})'.format(','.join(c_com_values))}

        return self.build_sector_filters(mapping, commune_context)

    def fetch_current_original_data(self, collected_data, fallback_original_data=None, raise_on_error=False):
        """Recharge depuis l'API les données de référence utilisées par la validation."""
        fallback_original_data = fallback_original_data or {}
        commune_context = self.build_commune_filters()
        errors = []

        if isinstance(collected_data, dict) and not is_geojson(collected_data):
            original_payload = {}
            for endpoint, rows in collected_data.items():
                mapping = self.get_mapping_for_endpoint(endpoint)
                try:
                    filters = self.build_reference_filters_from_rows(mapping, rows, commune_context)
                    if self.is_empty_filter(filters):
                        original_payload[endpoint] = []
                    else:
                        original_payload[endpoint] = self.postgrest.select(
                            endpoint, filters=filters,
                            page_size=min(CONFIG.page_size, CONFIG.reference_page_size),
                            show_error_ui=False,
                        )
                except Exception as exc:
                    if isinstance(fallback_original_data, dict) and endpoint in fallback_original_data:
                        original_payload[endpoint] = fallback_original_data.get(endpoint) or []
                        fallback_message = 'Snapshot local utilisé.'
                    else:
                        original_payload[endpoint] = []
                        fallback_message = 'Aucun snapshot local disponible; référence vide.'
                    errors.append(f"{endpoint}: {exc}\n{fallback_message}")

            if errors and raise_on_error:
                raise RuntimeError(
                    "Impossible de recharger la référence BDD actuelle:\n{}".format("\n".join(errors[:10]))
                )
            return original_payload, errors

        selected = self.dockwidget.get_selected_endpoints() if self.dockwidget else []
        endpoint = selected[0] if selected else ""
        mapping = self.current_data_mapping or self.get_mapping_for_endpoint(endpoint)
        endpoint = mapping.get('endpoint', endpoint) if isinstance(mapping, dict) else endpoint
        try:
            filters = self.build_reference_filters_from_rows(mapping, collected_data or [], commune_context)
            if self.is_empty_filter(filters):
                original_data = []
            else:
                original_data = self.postgrest.select(
                    endpoint, filters=filters,
                    page_size=min(CONFIG.page_size, CONFIG.reference_page_size),
                    show_error_ui=False,
                )
            return original_data, []
        except Exception as exc:
            if raise_on_error:
                raise RuntimeError(f"Impossible de recharger la référence BDD actuelle pour {endpoint}: {exc}")
            return fallback_original_data or [], [f"{endpoint}: {exc}"]

    def fetch_unique_regions(self):
        if not self.postgrest:
            return []
        cache_key = ('regions',)
        if cache_key in self._geo_filter_cache:
            return self._geo_filter_cache[cache_key]
        try:
            rows = self.postgrest.select('communes', select='region', order='region.asc', auto_paginate=True)
            values = sorted(list(set(r.get('region') for r in rows if r.get('region'))))
            self._geo_filter_cache[cache_key] = values
            return values
        except Exception as e:
            print(f"Erreur fetch regions: {e}")
            return []

    def fetch_unique_districts(self, region_name=None):
        if not self.postgrest:
            return []
        cache_key = ('districts', region_name or '')
        if cache_key in self._geo_filter_cache:
            return self._geo_filter_cache[cache_key]
        filters = {'region': f'eq.{region_name}'} if region_name else None
        try:
            rows = self.postgrest.select('communes', select='district', filters=filters, order='district.asc', auto_paginate=True)
            values = sorted(list(set(d.get('district') for d in rows if d.get('district'))))
            self._geo_filter_cache[cache_key] = values
            return values
        except Exception as e:
            print(f"Erreur fetch districts: {e}")
            return []

    def fetch_communes_by_district(self, district_name=None):
        if not self.postgrest:
            return []
        cache_key = ('communes', district_name or '')
        if cache_key in self._geo_filter_cache:
            return self._geo_filter_cache[cache_key]
        filters = {'district': f'eq.{district_name}'} if district_name else None
        try:
            rows = self.postgrest.select('communes', select='commune,c_com', filters=filters, order='commune.asc', auto_paginate=True)
            values = [(r.get('commune'), r.get('c_com')) for r in rows if r.get('commune') and r.get('c_com')]
            self._geo_filter_cache[cache_key] = values
            return values
        except Exception as e:
            print(f"Erreur fetch communes: {e}")
            return []

    def fetch_sector_values(self):
        return self.fetch_unique_districts()

    # ─────────────────────────────────────────────────────────────────────
    # PROJET / MERGIN
    # ─────────────────────────────────────────────────────────────────────

    def save_current_project_configuration(self):
        if not self.check_api_auth():
            return

        name, ok = QInputDialog.getText(self.iface.mainWindow(), self.tr(u"Nouveau Projet Mergin"), self.tr(u"Nom du projet :"))
        if not ok or not name:
            return

        endpoints = self.get_project_layer_endpoints()
        if not endpoints:
            QMessageBox.warning(self.iface.mainWindow(), self.tr(u"Erreur"), self.tr(u"Aucune couche mappée trouvée dans le projet."))
            return

        tables = list(set([m['endpoint'] for m in endpoints.values()]))
        project_dir = None
        project_file = None
        full_mergin_name = None

        try:
            project_dir, safe_name = self.mergin_bridge.new_project_dir(name)
            project_file = os.path.join(project_dir, "{}.qgz".format(safe_name))

            project = QgsProject.instance()
            if not project.write(project_file):
                QMessageBox.warning(
                    self.iface.mainWindow(),
                    self.tr(u"Erreur"),
                    self.tr(u"Impossible d'ecrire le projet QGIS dans le dossier Mergin.")
                )
                return

            project_id = self.mergin_manager.create_project(safe_name, tables)
            self.current_project_id = project_id

            if self.mergin_bridge.is_connected():
                full_mergin_name = self.mergin_bridge.create_project_and_push(safe_name, project_dir)
                message = self.tr(
                    u"Projet Mergin '{0}' cree et envoye avec {1} couches."
                ).format(full_mergin_name, len(tables))
            else:
                message = self.tr(
                    u"Projet local cree dans :\n{0}\n\n"
                    u"ℹ️ {1}. Le projet n'a pas encore ete publie."
                ).format(project_dir, self.mergin_bridge.connection_label())
        except Exception as exc:
            self.show_error(self.tr(u"Erreur creation projet Mergin"), exc)
            return

        if self.dockwidget:
            self.dockwidget.populate_project_list()
            idx = self.dockwidget.projectComboBox.findData(project_file)
            if idx >= 0:
                self.dockwidget.projectComboBox.setCurrentIndex(idx)

        self.show_info(self.tr(u"Projet Mergin cree"), message)

    def load_project_by_id(self, project_id):
        if not self.check_api_auth():
            return

        info = self.mergin_manager.get_project_info(project_id)
        if not info:
            QMessageBox.critical(self.iface.mainWindow(), self.tr(u"Erreur"), self.tr(u"Informations du projet introuvables."))
            return

        self.current_project_id = project_id
        tables = info.get('source_tables', [])

        if not tables:
            QMessageBox.warning(self.iface.mainWindow(), self.tr(u"Projet vide"), self.tr(u"Ce projet ne contient aucune table."))
            return

        project = QgsProject.instance()
        layers_to_refresh = {}
        tables_to_load = []

        for table in tables:
            existing_layers = [l for l in project.mapLayers().values() if l.customProperty('postgrest:endpoint') == table]
            if existing_layers:
                layers_to_refresh[existing_layers[0].id()] = table
            else:
                tables_to_load.append(table)

        if layers_to_refresh:
            self.refresh_layers_from_api(layers_to_refresh)

        errors = []
        commune_context = self.build_commune_filters()

        for table in tables_to_load:
            try:
                mapping = self.get_mapping_for_endpoint(table)
                filters = self.build_sector_filters(mapping, commune_context)
                db_data = [] if self.is_empty_filter(filters) else self.postgrest.select(table, filters=filters)
                display_name = f"{table} (API)"
                geom_field = mapping.get('geom_field', 'geom')

                layer = create_vector_layer(db_data, display_name, geom_field)
                if layer and layer.isValid():
                    layer.setCustomProperty('postgrest:endpoint', table)
                    layer.setCustomProperty('postgrest:geom_field', geom_field)
                    layer.setCustomProperty('postgrest:pk_field', mapping.get('pk_field', 'id'))
                    project.addMapLayer(layer)
                else:
                    errors.append(table)
            except Exception as e:
                errors.append(f"{table} ({str(e)})")

        if errors:
            self.show_message(
                self.tr(u"Chargement partiel"),
                self.tr(u"Erreur lors du chargement des tables : {0}").format(", ".join(errors)),
                icon=QMessageBox.Warning
            )
        elif tables_to_load:
            QMessageBox.information(
                self.iface.mainWindow(),
                self.tr(u"Projet chargé"),
                self.tr(u"Le projet '{0}' a été chargé avec succès.").format(info.get('name'))
            )

    def set_validation_ready(self, ready: bool):
        self.mergin_validation_ready = ready
        if self.dockwidget and hasattr(self.dockwidget, 'autoValidateButton'):
            self.dockwidget.autoValidateButton.setEnabled(ready and self.is_current_user_validator())

    def set_sync_ready(self, ready: bool):
        if self.dockwidget and hasattr(self.dockwidget, 'autoSyncButton'):
            self.dockwidget.autoSyncButton.setEnabled(ready and self.is_current_user_validator())

    def refresh_data_via_api(self, selected_endpoints=None):
        if not self.dockwidget or not self.check_api_auth():
            return
        self.current_validated_data = None
        self.set_sync_ready(False)
        self.load_database_data(selected_endpoints=selected_endpoints, update_existing_only=True)
        self.set_validation_ready(False)

    def load_project_from_mergin(self):
        if not self.dockwidget or not self.check_api_auth():
            return

        imported_file = None
        if self.current_project_id:
            imported_file = os.path.join(
                self.mergin_manager.projects_dir,
                self.current_project_id,
                'imported_data.json'
            )

        if not imported_file or not os.path.exists(imported_file):
            layers = [l for l in QgsProject.instance().mapLayers().values() if l.type() == QgsMapLayer.VectorLayer]
            msg = self.tr(u"Aucune donnée Mergin trouvée.")
            if layers:
                msg += self.tr(
                    u"\nVoulez-vous traiter les couches actuellement chargées dans QGIS ?\n\n"
                    u"Cela lancera l'analyse du projet pour mapper vos données locales."
                )
                reply = QMessageBox.question(
                    self.iface.mainWindow(),
                    self.tr(u'Analyse Projet'),
                    msg,
                    QMessageBox.Yes | QMessageBox.Cancel,
                    QMessageBox.Cancel
                )
                if reply == QMessageBox.Yes:
                    self.import_data_from_active_layers()
                    return
            else:
                QMessageBox.information(
                    self.iface.mainWindow(),
                    self.tr(u'Projet Vide'),
                    self.tr(u"Aucune donnée Mergin et aucune couche vectorielle QGIS détectée.")
                )
            return

        with open(imported_file, 'r', encoding='utf-8') as f:
            self.current_collected_data = json.load(f)

        if isinstance(self.current_collected_data, dict) and len(self.current_collected_data) == 1:
            endpoint_key = next(iter(self.current_collected_data.keys()))
            self.current_data_mapping = self.get_mapping_for_endpoint(endpoint_key)
            self.current_collected_data = self.current_collected_data[endpoint_key]
        else:
            self.current_data_mapping = None

        self.current_validated_data = None
        self.mergin_manager.import_collected_data(self.current_project_id, self.current_collected_data)
        self.set_validation_ready(True)
        self.set_sync_ready(False)
        if self.dockwidget and hasattr(self.dockwidget, 'merginResultsTextEdit'):
            self.dockwidget.merginResultsTextEdit.setPlainText(
                self.tr(u'Projet Mergin chargé. Données prêtes pour validation.')
            )

    def import_data_from_active_layers(self):
        """Importe les données directement depuis les couches QGIS actives."""
        analyzer = ProjectAnalyzer(self.load_layer_mappings())
        report = analyzer.analyze_active_project()

        from .project_action_dialog import ProjectActionDialog
        dialog = ProjectActionDialog(
            self.iface.mainWindow(),
            report['layers'],
            self.available_api_endpoints()
        )

        if dialog.exec_() == ProjectActionDialog.Accepted:
            _, selected_mappings = dialog.get_results()
            if not selected_mappings:
                return

            collected_payload = {}
            original_payload = {}
            commune_context = self.build_commune_filters()
            self.dockwidget.merginResultsTextEdit.append("📂 Lecture des couches locales...")

            for lid, mapping_result in selected_mappings.items():
                endpoint, field_map = self._extract_endpoint_and_field_map(mapping_result)

                layer = QgsProject.instance().mapLayer(lid)
                if not layer:
                    continue

                mapping = self.get_mapping_for_endpoint(endpoint)
                layer.setCustomProperty('postgrest:endpoint', endpoint)
                geom_prop = mapping.get('geom_field')
                if geom_prop:
                    layer.setCustomProperty('postgrest:geom_field', geom_prop)
                else:
                    try:
                        layer.removeCustomProperty('postgrest:geom_field')
                    except Exception:
                        layer.setCustomProperty('postgrest:geom_field', '')

                # Extraire données locales
                local_data = layer_to_list_of_dicts(layer, geom_field=(mapping.get('geom_field') or 'geom'))

                # ← Appliquer le field_map : renommer les colonnes QGIS → API
                local_data = self._apply_field_map(local_data, field_map)

                collected_payload[endpoint] = local_data

                try:
                    filters = self.build_reference_filters_from_rows(mapping, local_data, commune_context)
                    original_payload[endpoint] = [] if self.is_empty_filter(filters) else self.postgrest.select(endpoint, filters=filters)
                except Exception as exc:
                    original_payload[endpoint] = []
                    self.dockwidget.merginResultsTextEdit.append(
                        f"⚠️ Référence BDD non chargée pour {endpoint}: {exc}"
                    )

            self.current_collected_data = collected_payload
            self.current_original_data = original_payload
            self.mergin_validation_ready = True
            self.set_validation_ready(True)

            self.dockwidget.merginResultsTextEdit.append(
                f"✅ {len(collected_payload)} tables prêtes pour validation."
            )
            self.open_validation_form(collected_payload, original_payload)

    def refresh_data_via_mergin(self):
        if not self.dockwidget or not self.check_api_auth():
            return
        self.load_project_from_mergin()

    def open_validation_form(self, collected_data=None, original_data=None):
        if not self.mergin_validation_ready and collected_data is None:
            QMessageBox.warning(
                self.iface.mainWindow(),
                self.tr(u'Validation non disponible'),
                self.tr(u"Veuillez importer des données (Mergin ou locales) avant de valider.")
            )
            return

        c_data = collected_data if collected_data is not None else self.current_collected_data
        o_data = original_data if original_data is not None else self.current_original_data
        self.load_collected_data(c_data, o_data, refresh_original_from_api=True)

    # ─────────────────────────────────────────────────────────────────────
    # ACTIONS SIG
    # ─────────────────────────────────────────────────────────────────────

    def migrate_project_layers_to_api(self):
        if not self.check_api_auth():
            return

        project_endpoints = self.get_project_layer_endpoints()
        if not project_endpoints:
            QMessageBox.information(
                self.iface.mainWindow(),
                self.tr(u'No API layers'),
                self.tr(u"Aucune couche mappée au format API n'a été trouvée dans le projet.")
            )
            return

        project = QgsProject.instance()
        new_layers = []
        errors = []
        commune_context = self.build_commune_filters()

        for layer_name, mapping in project_endpoints.items():
            try:
                filters = self.build_sector_filters(mapping, commune_context)
                db_data = [] if self.is_empty_filter(filters) else self.postgrest.select(mapping['endpoint'], filters=filters)
                layer = create_vector_layer(db_data, layer_name, mapping.get('geom_field'))
                if layer and layer.isValid():
                    layer.setCustomProperty('postgrest:endpoint', mapping['endpoint'])
                    geom_prop = mapping.get('geom_field')
                    if geom_prop:
                        layer.setCustomProperty('postgrest:geom_field', geom_prop)
                    else:
                        try:
                            layer.removeCustomProperty('postgrest:geom_field')
                        except Exception:
                            layer.setCustomProperty('postgrest:geom_field', '')
                    layer.setCustomProperty('postgrest:pk_field', mapping.get('pk_field', 'id'))
                    new_layers.append((layer_name, layer))
                else:
                    errors.append(self.tr(u'Impossible de créer la couche pour {name}').format(name=layer_name))
            except Exception as exc:
                if self.show_api_error_view(exc):
                    errors.append(self.tr(u'Erreur chargement API {name}: page d\'erreur affichée').format(name=layer_name))
                else:
                    errors.append(self.tr(u'Erreur chargement API {name}: {error}').format(name=layer_name, error=str(exc)))

        for layer_name, layer in new_layers:
            for existing in project.mapLayersByName(layer_name):
                project.removeMapLayer(existing.id())
            project.addMapLayer(layer)

        message = self.tr(u'Les couches du projet ont été mises à jour pour charger les données via l\'API.')
        if errors:
            message += '\n' + '\n'.join(errors)
        self.show_message(self.tr(u'Mise à jour des sources'), message, icon=QMessageBox.Information)

    def get_requested_endpoints(self, text_endpoint):
        if text_endpoint:
            return {text_endpoint: self.get_mapping_for_endpoint(text_endpoint)}
        endpoint_map = self.get_project_layer_endpoints()
        return endpoint_map if endpoint_map else {}

    def analyze_project_layers(self, apply_suggestions=False):
        analyzer = ProjectAnalyzer(self.load_layer_mappings())
        report = analyzer.analyze_active_project()

        updated_count = 0
        if apply_suggestions:
            for l_info in report['layers']:
                if l_info['status'] != 'suggested':
                    continue
                layer = QgsProject.instance().mapLayer(l_info['id'])
                if layer:
                    mapping = self.get_mapping_for_endpoint(l_info['mapping'])
                    layer.setCustomProperty('postgrest:endpoint', l_info['mapping'])
                    layer.setCustomProperty('postgrest:geom_field', mapping.get('geom_field', 'geom'))
                    updated_count += 1

        return report, updated_count

    def mapped_layers_from_report(self, report, include_suggestions=False):
        selected_mappings = {}
        for l_info in report.get('layers', []):
            if not l_info.get('mapping'):
                continue
            if not include_suggestions and l_info.get('status') != 'mapped':
                continue
            selected_mappings[l_info['id']] = l_info['mapping']
        return selected_mappings

    def confirm_project_mappings(self, report=None):
        if report is None:
            report, _ = self.analyze_project_layers()

        from .project_action_dialog import ProjectActionDialog
        dialog = ProjectActionDialog(
            self.iface.mainWindow(),
            report['layers'],
            self.available_api_endpoints()
        )
        if dialog.exec_() != ProjectActionDialog.Accepted:
            return None, None
        return dialog.get_results()

    def get_or_confirm_terrain_mappings(self, selected_mappings=None):
        if selected_mappings:
            return selected_mappings

        report, _ = self.analyze_project_layers()
        selected_mappings = self.mapped_layers_from_report(report, include_suggestions=False)
        if selected_mappings:
            self.dockwidget.merginResultsTextEdit.append(
                f"✅ {len(selected_mappings)} couches déjà mappées réutilisées."
            )
            return selected_mappings

        _, selected_mappings = self.confirm_project_mappings(report)
        return selected_mappings

    def analyze_and_process_project(self):
        if not self.check_api_auth():
            return

        report, updated_count = self.analyze_project_layers(apply_suggestions=True)

        msg = f"Analyse terminée : {len(report['layers'])} couches détectées.\n"
        if updated_count > 0:
            msg += f"{updated_count} mappings automatiques appliqués."

        self.dockwidget.merginResultsTextEdit.setPlainText(msg)

        action, selected_mappings = self.confirm_project_mappings(report)
        if action is None:
            return
        if action == "migrate":
            self.push_project_data_to_backend(selected_mappings)
        elif action == "refresh":
            self.refresh_layers_from_api(selected_mappings)
        elif action == "update_mapping":
            self.update_local_layer_mapping(selected_mappings)
        else:
            self.auto_deploy_mission(selected_mappings)

    def refresh_layers_from_api(self, selected_mappings):
        """Met à jour les couches QGIS avec les dernières données du serveur."""
        if not self.check_api_auth():
            return

        self.dockwidget.merginResultsTextEdit.append("🔄 Rafraîchissement des couches depuis l'API...")
        commune_context = self.build_commune_filters()
        updated_count = 0
        error_count = 0

        for layer_id, mapping_result in selected_mappings.items():
            endpoint, field_map = self._extract_endpoint_and_field_map(mapping_result)

            layer = QgsProject.instance().mapLayer(layer_id)
            if not layer:
                continue

            try:
                mapping = self.get_mapping_for_endpoint(endpoint)
                filters = self.build_sector_filters(mapping, commune_context)
                db_data = [] if self.is_empty_filter(filters) else self.postgrest.select(endpoint, filters=filters)

                if not db_data:
                    layer.startEditing()
                    layer.deleteFeatures([f.id() for f in layer.getFeatures()])
                    layer.commitChanges()
                    updated_count += 1
                    continue

                new_layer = create_vector_layer(db_data, layer.name(), mapping.get('geom_field', 'geom'))
                if new_layer and new_layer.isValid():
                    pr = layer.dataProvider()
                    if pr:
                        layer.startEditing()
                        layer.deleteFeatures([f.id() for f in layer.getFeatures()])
                        layer.addFeatures(list(new_layer.getFeatures()))
                        layer.commitChanges()
                        updated_count += 1
                else:
                    error_count += 1
            except Exception as e:
                self.dockwidget.merginResultsTextEdit.append(f"❌ Erreur {endpoint} : {str(e)}")
                error_count += 1

        msg = f"Mise à jour terminée : {updated_count} couches rafraîchies."
        if error_count > 0:
            msg += f" ({error_count} erreurs)"

        self.dockwidget.merginResultsTextEdit.append(f"✅ {msg}")
        self.show_info("Mise à jour", msg)

    def auto_deploy_mission(self, selected_mappings=None):
        """Déploiement terrain automatisé (GPKG + API Mergin)."""
        if not self.check_api_auth():
            return

        active_task = getattr(self, 'active_prepare_mission_task', None)
        if active_task is not None:
            self.show_info("Préparer Terrain", "Une préparation de mission est déjà en cours.")
            return

        self.set_progress(10, "🚀 Début du déploiement automatisé...")

        selected_mappings = self.get_or_confirm_terrain_mappings(selected_mappings)
        if selected_mappings is None:
            self.dockwidget.merginResultsTextEdit.append("⚠️ Déploiement annulé par l'utilisateur.")
            self.set_progress(0)
            return

        if not selected_mappings:
            self.show_error("Erreur", "Aucune couche mappée sélectionnée pour le déploiement.")
            return

        selected_mappings, precheck_report = self.prepare_terrain_selected_mappings(selected_mappings)
        if precheck_report.get('errors'):
            self.show_error(
                "Préparer Terrain",
                "Certaines couches ne peuvent pas être préparées :\n\n{}".format(
                    "\n".join(precheck_report['errors'][:12])
                )
            )
            self.set_progress(0)
            return

        if not selected_mappings:
            skipped = "\n".join(precheck_report.get('skipped', [])[:12])
            detail = "\n\n{}".format(skipped) if skipped else ""
            self.show_error(
                "Préparer Terrain",
                "Aucune couche mappée valide n'est prête pour la mission terrain.{}".format(detail)
            )
            self.set_progress(0)
            return

        timestamp = __import__('datetime').datetime.now().strftime('%Y%m%d_%H%M%S')
        district = self.get_sector_filter_value()
        district_slug = self.mergin_bridge.safe_project_name(district) if district else ""
        suggested_name = f"mission_{district_slug}_{timestamp}" if district_slug else f"mission_{timestamp}"

        # Dialogue de confirmation et renommage
        dialog = MissionConfirmationDialog(self.iface.mainWindow(), suggested_name, len(selected_mappings))
        if not dialog.exec_():
            self.dockwidget.merginResultsTextEdit.append("⚠️ Déploiement annulé par l'utilisateur.")
            self.set_progress(0)
            return

        project_name = dialog.get_project_name()
        if not project_name:
            self.show_error("Erreur", "Le nom du projet ne peut pas être vide.")
            self.set_progress(0)
            return

        summary = self.prepare_terrain_summary(project_name, selected_mappings, precheck_report)
        if not self.ask_confirmation("Confirmer Préparer Terrain", summary):
            self.dockwidget.merginResultsTextEdit.append("⚠️ Déploiement annulé par l'utilisateur.")
            self.set_progress(0)
            return

        # Normaliser selected_mappings vers {layer_id: endpoint} pour build_mission_layer_specs
        normalized_mappings = {}
        for lid, mapping_result in selected_mappings.items():
            endpoint, _ = self._extract_endpoint_and_field_map(mapping_result)
            normalized_mappings[lid] = endpoint

        project_id = self.mergin_manager.create_project(project_name, list(normalized_mappings.values()))
        self.current_project_id = project_id

        project_dir = os.path.join(self.mergin_manager.projects_dir, project_id)
        gpkg_path = os.path.join(project_dir, f"mission_data.gpkg")

        layer_specs = self.build_mission_layer_specs(normalized_mappings)
        layers_to_export = {gpkg_name: spec['layer'] for gpkg_name, spec in layer_specs.items()}
        archive_payload = self.prepare_project_layers_archive(project_dir, set(normalized_mappings.keys()))

        self.set_progress(25, "Préparation des GeoPackages...")
        if self.dockwidget:
            self.dockwidget.merginResultsTextEdit.append(
                "⏳ Préparation des GeoPackages en arrière-plan..."
            )

        self.active_prepare_mission_context = {
            'project_name': project_name,
            'project_id': project_id,
            'project_dir': project_dir,
            'gpkg_path': gpkg_path,
            'layer_specs': layer_specs,
            'layers_to_export': layers_to_export,
        }
        self.active_prepare_mission_task = QgsTask.fromFunction(
            "Préparation des GeoPackages MrvTeraka",
            self._prepare_mission_geopackages_task,
            mission_layers=layers_to_export,
            gpkg_path=gpkg_path,
            archive_layers=archive_payload.get('layers', {}),
            archive_gpkg_path=archive_payload.get('gpkg_path'),
            archive_manifest=archive_payload.get('manifest', []),
            archive_manifest_path=archive_payload.get('manifest_path'),
            on_finished=self._on_prepare_mission_geopackages_finished
        )
        QgsApplication.taskManager().addTask(self.active_prepare_mission_task)

    @staticmethod
    def _prepare_mission_geopackages_task(
        task, mission_layers, gpkg_path, archive_layers, archive_gpkg_path,
        archive_manifest, archive_manifest_path
    ):
        from .layer_utils import export_to_geopackage

        task.setProgress(5)
        if task.isCanceled():
            return {'status': 'canceled'}
        success, export_message = export_to_geopackage(mission_layers, gpkg_path)
        if not success:
            return {'status': 'error', 'message': export_message}

        task.setProgress(55)
        if task.isCanceled():
            return {'status': 'canceled'}
        archive_success = True
        archive_error = ""
        archive_export_message = ""
        if archive_layers and archive_gpkg_path:
            archive_success, archive_export_message = export_to_geopackage(
                archive_layers,
                archive_gpkg_path,
                continue_on_error=True
            )
            if not archive_success:
                archive_error = archive_export_message

        task.setProgress(85)
        if task.isCanceled():
            return {'status': 'canceled'}
        if archive_manifest_path:
            with open(archive_manifest_path, 'w', encoding='utf-8') as fh:
                json.dump(archive_manifest, fh, ensure_ascii=False, indent=2)

        task.setProgress(100)
        return {
            'status': 'completed',
            'export_message': export_message,
            'archive_success': archive_success,
            'archive_error': archive_error,
            'archive_export_message': archive_export_message,
            'archive_report': {
                'gpkg_path': archive_gpkg_path if archive_layers else None,
                'manifest_path': archive_manifest_path,
                'vector_count': len(archive_layers or {}),
                'manifest_count': len(archive_manifest or [])
            }
        }

    def _on_prepare_mission_geopackages_finished(self, exception, result=None):
        self.active_prepare_mission_task = None
        context = getattr(self, 'active_prepare_mission_context', None)
        self.active_prepare_mission_context = None

        if exception:
            self.set_progress(0)
            self.show_error("Erreur préparation GeoPackage", exception)
            return
        if not result or result.get('status') == 'canceled':
            self.set_progress(0)
            self.show_info("Préparer Terrain", "Préparation annulée.")
            return
        if result.get('status') == 'error':
            self.set_progress(0)
            self.show_error("Erreur Export GPKG", result.get('message', 'Erreur inconnue'))
            return
        if not context:
            self.set_progress(0)
            self.show_error("Préparer Terrain", "Contexte de mission perdu après la préparation des GeoPackages.")
            return

        self.finish_prepare_mission_after_geopackages(context, result)

    def finish_prepare_mission_after_geopackages(self, context, result):
        project_name = context['project_name']
        project_id = context['project_id']
        project_dir = context['project_dir']
        gpkg_path = context['gpkg_path']
        layer_specs = context['layer_specs']
        layers_to_export = context['layers_to_export']
        archive_report = result.get('archive_report', {})
        export_message = result.get('export_message')

        if not result.get('archive_success', True) and self.dockwidget:
            self.dockwidget.merginResultsTextEdit.append(
                f"⚠️ Archive couches projet incomplète : {result.get('archive_error', '')}"
            )

        self.mergin_manager.save_exported_gpkg(project_id, gpkg_path)

        project_file = self.create_mergin_mission_project(project_name, project_dir, gpkg_path, layer_specs)
        if not project_file:
            return

        snapshot_data = {}
        for spec in layer_specs.values():
            ep = spec.get('endpoint')
            if not ep:
                continue
            layer = spec['layer']
            snapshot_data[ep] = layer_to_list_of_dicts(layer)
        self.mergin_manager.save_exported_data(project_id, snapshot_data)

        self.set_progress(50, f"📦 Projet QGIS + GeoPackage créés : {len(layers_to_export)} couches.")
        self.dockwidget.merginResultsTextEdit.append(
            f"📦 Projet QGIS + GeoPackage créés : {len(layers_to_export)} couches."
        )
        if export_message:
            self.dockwidget.merginResultsTextEdit.append(f"⚙️ {export_message}")
        if archive_report.get('vector_count'):
            self.dockwidget.merginResultsTextEdit.append(
                "🗂️ Archive du projet source : {} couche(s) vectorielle(s) conservée(s), {} couche(s) décrite(s) dans le manifeste.".format(
                    archive_report.get('vector_count', 0),
                    archive_report.get('manifest_count', 0)
                )
            )
        elif archive_report.get('manifest_count'):
            self.dockwidget.merginResultsTextEdit.append(
                "🗂️ Manifeste du projet source créé : {} couche(s) décrite(s).".format(
                    archive_report.get('manifest_count', 0)
                )
            )

        if self.mergin_bridge.is_connected():
            self.dockwidget.merginResultsTextEdit.append(
                f"☁️ Création du projet '{project_name}' via le plugin Mergin Maps connecté..."
            )
            try:
                full_project_name = self.mergin_bridge.create_project_and_push(project_name, project_dir)
                self.dockwidget.merginResultsTextEdit.append(
                    f"✅ Projet '{full_project_name}' prêt sur Mergin Maps !"
                )
            except Exception as e:
                self.dockwidget.merginResultsTextEdit.append(f"❌ Erreur plugin Mergin Maps : {str(e)}")
        elif hasattr(self, 'mergin_api') and self.mergin_api.token:
            self.dockwidget.merginResultsTextEdit.append(f"☁️ Création du projet '{project_name}' sur Mergin Maps...")
            try:
                namespace = self.mergin_api.username
                if self.mergin_api.create_project(namespace, project_name):
                    self.mergin_api.upload_file(namespace, project_name, gpkg_path, "mission_data.gpkg")
                    self.mergin_api.upload_file(namespace, project_name, project_file, os.path.basename(project_file))
                    for local_path in (
                        archive_report.get('gpkg_path'),
                        archive_report.get('manifest_path')
                    ):
                        if not local_path or not os.path.exists(local_path):
                            continue
                        remote_path = os.path.relpath(local_path, project_dir).replace(os.sep, '/')
                        if not self.mergin_api.upload_file(namespace, project_name, local_path, remote_path):
                            self.dockwidget.merginResultsTextEdit.append(
                                f"⚠️ Fichier d'archive non envoyé sur Mergin : {remote_path}"
                            )
                    self.dockwidget.merginResultsTextEdit.append(f"✅ Projet '{project_name}' prêt sur Mergin !")
                else:
                    self.dockwidget.merginResultsTextEdit.append("❌ Échec création projet Mergin.")
            except Exception as e:
                self.dockwidget.merginResultsTextEdit.append(f"❌ Erreur API Mergin : {str(e)}")
        else:
            self.dockwidget.merginResultsTextEdit.append(
                f"⚠️ {self.mergin_bridge.connection_label()}. Projet local uniquement."
            )

        self.set_progress(100, f"La mission '{project_name}' est prête.")
        self.show_info("Déploiement Réussi",
                                f"La mission '{project_name}' est prête.")

    def prepare_terrain_selected_mappings(self, selected_mappings):
        """Contrôles légers avant création de la mission terrain."""
        project = QgsProject.instance()
        clean_mappings = {}
        report = {'skipped': [], 'errors': []}

        for lid, mapping_result in selected_mappings.items():
            endpoint, _ = self._extract_endpoint_and_field_map(mapping_result)
            layer = project.mapLayer(lid)
            label = endpoint or lid

            if not endpoint or self.is_system_endpoint(endpoint):
                report['skipped'].append(f"- {label} : table système ou endpoint absent.")
                continue
            if not layer:
                report['errors'].append(f"- {label} : couche introuvable dans le projet QGIS.")
                continue
            if layer.type() != QgsMapLayer.VectorLayer:
                report['skipped'].append(f"- {layer.name()} : couche non vectorielle.")
                continue
            if not layer.isValid():
                report['errors'].append(f"- {layer.name()} : couche invalide.")
                continue

            clean_mappings[lid] = mapping_result

        return clean_mappings, report

    def prepare_terrain_summary(self, project_name, selected_mappings, precheck_report):
        project = QgsProject.instance()
        all_layers = list(project.mapLayers().values())
        vector_count = sum(
            1 for layer in all_layers
            if layer.type() == QgsMapLayer.VectorLayer and layer.isValid()
        )
        support_count = len(self.collect_form_support_layer_ids(set(selected_mappings.keys())))
        skipped_count = len(precheck_report.get('skipped', []))

        lines = [
            f"Projet : {project_name}",
            f"Couches mappées exportées dans la mission : {len(selected_mappings)}",
            f"Couches support de formulaire incluses dans la mission : {support_count}",
            f"Couches vectorielles conservées dans l'archive du dossier projet : {vector_count}",
        ]
        if skipped_count:
            lines.append(f"Couches mappées ignorées car invalides/non compatibles : {skipped_count}")
            lines.extend(precheck_report.get('skipped', [])[:6])
            if skipped_count > 6:
                lines.append(f"... et {skipped_count - 6} autre(s).")
        lines.append("")
        lines.append("Continuer ?")
        return "\n".join(lines)

    def prepare_project_layers_archive(self, project_dir, mapped_layer_ids=None):
        """Prépare l'archive complète du projet sans lancer l'export GeoPackage."""
        mapped_layer_ids = mapped_layer_ids or set()
        archive_dir = os.path.join(project_dir, "source_project_layers")
        os.makedirs(archive_dir, exist_ok=True)
        gpkg_path = os.path.join(archive_dir, "all_project_layers.gpkg")
        manifest_path = os.path.join(archive_dir, "manifest.json")

        layers_to_archive = {}
        manifest = []
        used_names = set()
        for layer in QgsProject.instance().mapLayers().values():
            entry = {
                'id': layer.id(),
                'name': layer.name(),
                'provider': layer.providerType() if hasattr(layer, 'providerType') else '',
                'source': self.safe_layer_source(layer),
                'mapped_for_mission': layer.id() in mapped_layer_ids,
                'archived_as': None,
                'archive_status': 'manifest_only'
            }

            if layer.type() == QgsMapLayer.VectorLayer and layer.isValid():
                archive_name = self.unique_gpkg_layer_name(layer.name(), used_names)
                layers_to_archive[archive_name] = layer
                entry['archived_as'] = archive_name
                entry['archive_status'] = 'geopackage'

            manifest.append(entry)

        return {
            'layers': layers_to_archive,
            'gpkg_path': gpkg_path,
            'manifest': manifest,
            'manifest_path': manifest_path
        }

    def archive_all_project_layers(self, project_dir, mapped_layer_ids=None):
        """Conserve toutes les couches du projet source dans le dossier de mission."""
        from .layer_utils import export_to_geopackage

        archive_payload = self.prepare_project_layers_archive(project_dir, mapped_layer_ids)
        layers_to_archive = archive_payload.get('layers', {})
        gpkg_path = archive_payload.get('gpkg_path')
        manifest = archive_payload.get('manifest', [])
        manifest_path = archive_payload.get('manifest_path')

        if layers_to_archive:
            success, err = export_to_geopackage(layers_to_archive, gpkg_path, continue_on_error=True)
            if not success and self.dockwidget:
                self.dockwidget.merginResultsTextEdit.append(f"⚠️ Archive couches projet incomplète : {err}")

        try:
            with open(manifest_path, 'w', encoding='utf-8') as fh:
                json.dump(manifest, fh, ensure_ascii=False, indent=2)
        except Exception as exc:
            if self.dockwidget:
                self.dockwidget.merginResultsTextEdit.append(f"⚠️ Impossible d'écrire le manifeste des couches : {exc}")

        return {
            'gpkg_path': gpkg_path if layers_to_archive else None,
            'manifest_path': manifest_path,
            'vector_count': len(layers_to_archive),
            'manifest_count': len(manifest)
        }

    def safe_layer_source(self, layer):
        try:
            source = layer.source()
        except Exception:
            return ''
        return re.sub(r'(password|passwd|pwd)=([^ ]+)', r'\1=***', str(source), flags=re.IGNORECASE)

    def build_mission_layer_specs(self, selected_mappings):
        project = QgsProject.instance()
        layer_specs = {}
        used_names = set()
        selected_layer_ids = set(selected_mappings.keys())

        for lid, endpoint in selected_mappings.items():
            layer = project.mapLayer(lid)
            if not layer:
                continue
            gpkg_name = self.unique_gpkg_layer_name(endpoint, used_names)
            layer_specs[gpkg_name] = {'layer': layer, 'endpoint': endpoint, 'mapped': True}

        support_layer_ids = self.collect_form_support_layer_ids(selected_layer_ids)
        skipped_support_count = 0

        for layer in project.mapLayers().values():
            if layer.type() != QgsMapLayer.VectorLayer:
                continue
            if layer.id() in selected_layer_ids:
                continue
            if layer.id() not in support_layer_ids:
                skipped_support_count += 1
                continue
            if not layer.isValid():
                continue
            gpkg_name = self.unique_gpkg_layer_name(layer.name(), used_names)
            layer_specs[gpkg_name] = {'layer': layer, 'endpoint': None, 'mapped': False}

        support_count = sum(1 for spec in layer_specs.values() if not spec.get('mapped'))
        if support_count and self.dockwidget:
            self.dockwidget.merginResultsTextEdit.append(
                f"🔗 {support_count} couches support non mappées conservées pour les formulaires."
            )
        if skipped_support_count and self.dockwidget:
            self.dockwidget.merginResultsTextEdit.append(
                f"⚡ {skipped_support_count} couches non utilisées ignorées pour accélérer l'export terrain."
            )

        return layer_specs

    def collect_form_support_layer_ids(self, selected_layer_ids):
        """
        Retourne les couches non mappées réellement nécessaires aux formulaires.

        QGIS stocke les couches de widgets comme ValueRelation dans la config
        des champs, souvent sous une cle "Layer". Exporter seulement ces
        couches evite de copier tout le projet dans le GeoPackage terrain.
        """
        project = QgsProject.instance()
        support_ids = set()
        visited_ids = set()
        pending_ids = list(selected_layer_ids)

        while pending_ids:
            layer_id = pending_ids.pop()
            if layer_id in visited_ids:
                continue
            visited_ids.add(layer_id)

            layer = project.mapLayer(layer_id)
            if not layer or layer.type() != QgsMapLayer.VectorLayer:
                continue

            for ref_id in self.form_referenced_layer_ids(layer):
                if ref_id in visited_ids or not project.mapLayer(ref_id):
                    continue
                if ref_id not in selected_layer_ids:
                    support_ids.add(ref_id)
                pending_ids.append(ref_id)

        return support_ids

    def form_referenced_layer_ids(self, layer):
        referenced_ids = set()
        for idx in range(layer.fields().count()):
            try:
                setup = layer.editorWidgetSetup(idx)
                self.collect_layer_ids_from_value(setup.config(), referenced_ids)
            except Exception:
                continue
        return referenced_ids

    def collect_layer_ids_from_value(self, value, referenced_ids):
        project = QgsProject.instance()

        if isinstance(value, dict):
            for key, item in value.items():
                key_text = str(key).lower()
                if key_text in ('layer', 'layerid', 'layer_id'):
                    if isinstance(item, str):
                        ref_layer = project.mapLayer(item)
                        if ref_layer:
                            referenced_ids.add(ref_layer.id())
                    continue
                self.collect_layer_ids_from_value(item, referenced_ids)
            return

        if isinstance(value, (list, tuple)):
            for item in value:
                self.collect_layer_ids_from_value(item, referenced_ids)

    def unique_gpkg_layer_name(self, name, used_names):
        base_name = self.mergin_bridge.safe_project_name(name) or "layer"
        candidate = base_name
        suffix = 2
        while candidate.lower() in used_names:
            candidate = "{}_{}".format(base_name, suffix)
            suffix += 1
        used_names.add(candidate.lower())
        return candidate

    def create_mergin_mission_project(self, project_name, project_dir, gpkg_path, layer_specs):
        project_file = os.path.join(project_dir, f"{project_name}.qgz")
        mission_project = QgsProject()
        current_project = QgsProject.instance()
        mission_project.setCrs(current_project.crs())
        mission_project.setTitle(project_name)

        added_layer_ids = set()
        errors = []
        target_layers_by_source_id = self.copy_online_basemap_layers(current_project, mission_project)
        for gpkg_name, spec in layer_specs.items():
            source_layer = spec['layer']
            uri = "{}|layername={}".format(gpkg_path, gpkg_name)
            layer = QgsVectorLayer(uri, source_layer.name(), "ogr")
            if not layer.isValid():
                errors.append(gpkg_name)
                continue

            endpoint = spec.get('endpoint')
            if endpoint:
                mapping = self.get_mapping_for_endpoint(endpoint)
                layer.setCustomProperty('postgrest:endpoint', endpoint)
                geom_prop = mapping.get('geom_field')
                if geom_prop:
                    layer.setCustomProperty('postgrest:geom_field', geom_prop)
                else:
                    try:
                        layer.removeCustomProperty('postgrest:geom_field')
                    except Exception:
                        layer.setCustomProperty('postgrest:geom_field', '')
                layer.setCustomProperty('postgrest:pk_field', mapping.get('pk_field', 'id'))
            self.copy_layer_style(source_layer, layer)
            self.copy_layer_form(source_layer, layer)
            if endpoint:
                self.configure_operator_capture_for_mergin_layer(layer, mapping)
                self.configure_capture_defaults_for_mergin_layer(layer, mapping)
            mission_project.addMapLayer(layer, False)
            target_layers_by_source_id[source_layer.id()] = layer

        self.remap_form_layer_references(target_layers_by_source_id)
        self.copy_layer_tree_structure(current_project, mission_project, target_layers_by_source_id, added_layer_ids)

        if errors:
            self.show_message(
                "Erreur Projet QGIS",
                "Impossible de créer les couches du projet Mergin : {}".format(", ".join(errors))
            )
            return None

        if not mission_project.write(project_file):
            self.show_message("Erreur Projet QGIS", "Impossible d'écrire le projet QGIS dans le dossier Mergin.")
            return None

        return project_file

    def copy_online_basemap_layers(self, source_project, target_project):
        """Recree les fonds de carte en ligne du projet source dans le projet terrain."""
        copied_layers = {}
        for source_layer in source_project.mapLayers().values():
            if not self.is_online_basemap_layer(source_layer):
                continue

            layer = QgsRasterLayer(source_layer.source(), source_layer.name(), source_layer.providerType())
            if not layer.isValid():
                if self.dockwidget:
                    self.dockwidget.merginResultsTextEdit.append(
                        f"⚠️ Fond de carte non conservé : {source_layer.name()}"
                    )
                continue

            try:
                layer.setOpacity(source_layer.opacity())
            except Exception:
                pass
            try:
                for key in source_layer.customPropertyKeys():
                    layer.setCustomProperty(key, source_layer.customProperty(key))
            except Exception:
                pass

            target_project.addMapLayer(layer, False)
            copied_layers[source_layer.id()] = layer

        if copied_layers and self.dockwidget:
            self.dockwidget.merginResultsTextEdit.append(
                f"🗺️ {len(copied_layers)} fond(s) de carte en ligne conservé(s) dans le projet terrain."
            )
        return copied_layers

    def is_online_basemap_layer(self, layer):
        if not isinstance(layer, QgsRasterLayer) or not layer.isValid():
            return False

        try:
            source = str(layer.source() or '').lower()
            provider = str(layer.providerType() or '').lower()
        except Exception:
            return False

        if 'http://' in source or 'https://' in source:
            return True
        if 'type=xyz' in source or 'xyz' in provider:
            return True
        return provider in {'wms', 'wmts', 'arcgismapserver'}

    def configure_operator_capture_for_mergin_layer(self, layer, mapping):
        """Default uuid_operateur to the logged-in user for field edits in Mergin Maps."""
        user_uuid = self.current_user_uuid()
        if not user_uuid or not self.mapping_has_column(mapping, 'uuid_operateur'):
            return

        field_idx = self.field_index_by_name(layer, 'uuid_operateur')
        if field_idx < 0:
            return

        escaped_uuid = str(user_uuid).replace("'", "''")
        try:
            layer.setDefaultValueDefinition(field_idx, QgsDefaultValue("'{}'".format(escaped_uuid), True))
        except Exception:
            pass

    def configure_capture_defaults_for_mergin_layer(self, layer, mapping):
        """Préremplit les champs usuels au moment de la saisie terrain."""
        user_uuid = self.current_user_uuid()
        if user_uuid:
            escaped_uuid = str(user_uuid).replace("'", "''")
            for field_name in ('uuid_verificateur', 'uuid_validateur'):
                if not self.mapping_has_column(mapping, field_name):
                    continue
                field_idx = self.field_index_by_name(layer, field_name)
                if field_idx < 0:
                    continue
                try:
                    layer.setDefaultValueDefinition(field_idx, QgsDefaultValue("'{}'".format(escaped_uuid), True))
                except Exception:
                    pass

        if self.mapping_has_column(mapping, 'date_saisie'):
            field_idx = self.field_index_by_name(layer, 'date_saisie')
            if field_idx >= 0:
                try:
                    layer.setDefaultValueDefinition(field_idx, QgsDefaultValue("current_date()", True))
                except Exception:
                    pass

    def copy_layer_style(self, source_layer, target_layer):
        try:
            style = QgsMapLayerStyle()
            style.readFromLayer(source_layer)
            style.writeToLayer(target_layer)
        except Exception:
            try:
                renderer = source_layer.renderer()
                if renderer:
                    target_layer.setRenderer(renderer.clone())
                labeling = source_layer.labeling()
                if labeling:
                    target_layer.setLabeling(labeling.clone())
                    target_layer.setLabelsEnabled(source_layer.labelsEnabled())
                target_layer.setOpacity(source_layer.opacity())
            except Exception:
                pass

    def copy_layer_form(self, source_layer, target_layer):
        try:
            target_layer.setEditFormConfig(source_layer.editFormConfig())
        except Exception:
            pass
        try:
            for idx in range(source_layer.fields().count()):
                target_layer.setEditorWidgetSetup(idx, source_layer.editorWidgetSetup(idx))
        except Exception:
            pass

    def remap_form_layer_references(self, target_layers_by_source_id):
        layer_id_map = {
            source_id: target_layer.id()
            for source_id, target_layer in target_layers_by_source_id.items()
        }
        if not layer_id_map:
            return

        def remap_value(value):
            if isinstance(value, str):
                return layer_id_map.get(value, value)
            if isinstance(value, list):
                return [remap_value(item) for item in value]
            if isinstance(value, tuple):
                return tuple(remap_value(item) for item in value)
            if isinstance(value, dict):
                return {key: remap_value(item) for key, item in value.items()}
            return value

        for target_layer in target_layers_by_source_id.values():
            if target_layer.type() != QgsMapLayer.VectorLayer:
                continue
            for idx in range(target_layer.fields().count()):
                try:
                    setup = target_layer.editorWidgetSetup(idx)
                    config = dict(setup.config())
                    remapped_config = remap_value(config)
                    if remapped_config != config:
                        target_layer.setEditorWidgetSetup(
                            idx,
                            QgsEditorWidgetSetup(setup.type(), remapped_config)
                        )
                except Exception:
                    continue

    def copy_layer_tree_structure(self, source_project, target_project, target_layers_by_source_id, added_layer_ids):
        target_root = target_project.layerTreeRoot()
        source_root = source_project.layerTreeRoot()

        def set_visibility(source_node, target_node):
            try:
                target_node.setItemVisibilityChecked(source_node.itemVisibilityChecked())
            except Exception:
                pass
            try:
                target_node.setExpanded(source_node.isExpanded())
            except Exception:
                pass

        def copy_children(source_group, target_group):
            for source_node in source_group.children():
                if hasattr(source_node, "layerId"):
                    target_layer = target_layers_by_source_id.get(source_node.layerId())
                    if not target_layer:
                        continue
                    target_node = target_group.addLayer(target_layer)
                    set_visibility(source_node, target_node)
                    added_layer_ids.add(target_layer.id())
                    continue
                if not hasattr(source_node, "children"):
                    continue
                child_count_before = len(added_layer_ids)
                target_child_group = target_group.addGroup(source_node.name())
                set_visibility(source_node, target_child_group)
                copy_children(source_node, target_child_group)
                if len(added_layer_ids) == child_count_before:
                    target_group.removeChildNode(target_child_group)

        copy_children(source_root, target_root)

        # S'assurer que les couches cibles qui ne sont pas dans l'arbre (non groupées) sont ajoutées.
        for target_layer in target_layers_by_source_id.values():
            if target_layer.id() not in added_layer_ids:
                target_root.insertChildNode(0, target_root.findLayer(target_layer.id()) or target_root.addLayer(target_layer))
                added_layer_ids.add(target_layer.id())

    def auto_import_mission(self, open_validation=False):
        self.dockwidget.merginResultsTextEdit.append("📥 Récupération des données terrain...")

        analyzer = ProjectAnalyzer(self.load_layer_mappings())
        report = analyzer.analyze_active_project()
        mapped_layers = [l for l in report['layers'] if l['mapping']]

        if not mapped_layers:
            self.show_warning("Importation", "Aucune couche mappée détectée dans le projet actif.")
            return

        self.set_progress(30, f"🔍 Analyse de {len(mapped_layers)} couches mappées...")
        self.dockwidget.merginResultsTextEdit.append(f"🔍 Analyse de {len(mapped_layers)} couches mappées...")

        collected_payload = {}
        original_payload = {}
        commune_context = self.build_commune_filters()

        for l_info in mapped_layers:
            layer = QgsProject.instance().mapLayer(l_info['id'])
            endpoint = l_info['mapping']
            mapping = self.get_mapping_for_endpoint(endpoint)

            # Récupérer le field_map depuis le mapping local s'il existe
            field_map = mapping.get('field_map', {})

            local_data = layer_to_list_of_dicts(layer, geom_field=mapping.get('geom_field', 'geom'))

            # ← Appliquer le field_map
            local_data = self._apply_field_map(local_data, field_map)

            collected_payload[endpoint] = local_data

            try:
                filters = self.build_reference_filters_from_rows(mapping, local_data, commune_context)
                original_payload[endpoint] = [] if self.is_empty_filter(filters) else self.postgrest.select(endpoint, filters=filters)
            except Exception as exc:
                original_payload[endpoint] = []
                self.dockwidget.merginResultsTextEdit.append(
                    f"⚠️ Référence BDD non chargée pour {endpoint}: {exc}"
                )

        self.current_collected_data = collected_payload
        self.current_original_data = original_payload
        self.mergin_validation_ready = True
        self.set_validation_ready(True)

        self.set_progress(100, f"✅ Analyse terminée. {len(collected_payload)} tables prêtes pour validation.")
        self.dockwidget.merginResultsTextEdit.append(
            f"✅ Analyse terminée. {len(collected_payload)} tables prêtes pour validation."
        )
        if open_validation:
            self.auto_validate_mission()

    def auto_validate_mission(self):
        if not self.check_api_auth():
            return

        if not self.is_current_user_validator():
            self.show_warning(
                self.tr(u'Accès refusé'),
                self.tr(u'Seul un validateur peut effectuer cette action.')
            )
            return

        if not self.mergin_validation_ready:
            self.auto_import_mission(open_validation=True)
            return
        self.open_validation_form(self.current_collected_data, self.current_original_data)

    def auto_finalize_mission(self):
        if not self.check_api_auth():
            return

        if not self.is_current_user_validator():
            self.show_warning(
                self.tr(u'Accès refusé'),
                self.tr(u'Seul un validateur peut finaliser et synchroniser la mission.')
            )
            return

        self.sync_validated_data_to_backend()
        self.set_progress(0)

    def choose_error_isolation(self, table, error, count):
        """Choisir le traitement des erreurs sur le thread de l'interface."""
        dialog = QMessageBox(self.iface.mainWindow())
        dialog.setWindowTitle(self.tr(u'Gestion des erreurs'))
        dialog.setIcon(QMessageBox.Question)
        dialog.setText(self.tr(u'Le lot de {count} ligne(s) pour {table} a été rejeté.').format(
            count=count, table=table,
        ))
        dialog.setInformativeText(self.tr(
            u'Annulation par lots : si une ligne échoue, tout son lot est rejeté ; '
            u'les autres lots continuent.\n\n'
            u'Isolation des erreurs : les lots rejetés sont divisés pour publier '
            u'les lignes valides et signaler les lignes fautives. '
            u'Ce mode peut prendre plus de temps.\n\n'
            u'Le choix sera conservé pour cette opération.'
        ))
        dialog.setDetailedText(str(error))
        batch_button = dialog.addButton(self.tr(u'Annulation par lots'), QMessageBox.AcceptRole)
        isolate_button = dialog.addButton(self.tr(u'Isolation des erreurs'), QMessageBox.ActionRole)
        dialog.setDefaultButton(batch_button)
        dialog.setEscapeButton(batch_button)
        dialog.exec_()
        return dialog.clickedButton() == isolate_button

    def push_project_data_to_backend(self, selected_mappings=None):
        """Pousse les données sélectionnées vers le backend API."""
        if not self.check_api_auth():
            return

        project_endpoints = {}
        if selected_mappings:
            for lid, mapping_result in selected_mappings.items():
                endpoint, field_map = self._extract_endpoint_and_field_map(mapping_result)
                layer = QgsProject.instance().mapLayer(lid)
                if layer and layer.name() not in ['spatial_ref_sys', 'geometry_columns']:
                    mapping = self.get_mapping_for_endpoint(endpoint)
                    mapping['_field_map'] = field_map  # transport interne
                    project_endpoints[layer.name()] = mapping
        else:
            for layer in QgsProject.instance().mapLayers().values():
                if layer.type() != QgsMapLayer.VectorLayer or layer.name() in ['spatial_ref_sys', 'geometry_columns']:
                    continue
                endpoint = layer.customProperty('postgrest:endpoint')
                if endpoint:
                    mapping = self.get_mapping_for_endpoint(endpoint)
                    mapping['_field_map'] = mapping.get('field_map', {})
                    project_endpoints[layer.name()] = mapping

        if not project_endpoints:
            self.show_info(
                self.tr(u'No mapped layers'),
                self.tr(u"Aucune couche mappée n'a été trouvée.")
            )
            return

        if QMessageBox.question(
            self.iface.mainWindow(),
            self.tr(u'Confirmer la migration'),
            self.tr(u"Voulez-vous pousser les données de {count} couches vers la base de données ?").format(count=len(project_endpoints)),
            QMessageBox.Yes | QMessageBox.Cancel,
            QMessageBox.Cancel
        ) != QMessageBox.Yes:
            return

        EXECUTION_ORDER = ["commune", "communes", "pg_infos","pg_gps", "membre", "bosquet_gps", "arbre_gps", "arbre_baseline"]

        def get_priority(pair):
            name = pair[1].get('endpoint', '').lower()
            return EXECUTION_ORDER.index(name) if name in EXECUTION_ORDER else len(EXECUTION_ORDER)

        sorted_endpoints = sorted(project_endpoints.items(), key=get_priority)
        HARD_MAPPINGS = {}

        project = QgsProject.instance()
        migration_data = []
        if self.dockwidget:
            self.dockwidget.merginResultsTextEdit.setPlainText(
                self.tr(u"Préparation des données locales pour la migration initiale...")
            )
        user_uuid = self.current_user_uuid()

        for layer_name, mapping in sorted_endpoints:
            layers = project.mapLayersByName(layer_name)
            if not layers:
                continue

            raw_data = layer_to_list_of_dicts(layers[0], geom_field=(mapping.get('geom_field') or 'geom'))
            if not raw_data:
                continue

            # ← Appliquer le field_map avant le nettoyage strict
            field_map = mapping.get('_field_map', {})
            raw_data = self._apply_field_map(raw_data, field_map)

            api_columns = [str(col).lower() for col in mapping.get('columns', [])]
            endpoint_name = mapping['endpoint'].lower()
            layer_is_spatial = bool(layers[0].isSpatial())
            geom_field = Utils.resolve_postgrest_geom_field(mapping.get('geom_field'), layer_is_spatial)
            field_override = HARD_MAPPINGS.get(endpoint_name, {})
            pk_field = mapping.get('pk_field', 'id').lower()
            data_to_push = []

            for idx, row in enumerate(raw_data, start=1):
                raw_geom = None
                if geom_field:
                    raw_geom = row.get(geom_field) or row.get('geom') or row.get('geometry')
                geom_value = None
                if raw_geom is not None:
                    geom_value = raw_geom.asWkt() if hasattr(raw_geom, 'asWkt') else (
                        raw_geom if isinstance(raw_geom, (str, dict)) else str(raw_geom) if raw_geom else None
                    )

                row_mapped = {}
                for k, v in row.items():
                    k_str = str(k).lower()
                    if k_str in [geom_field, 'geom', 'geometry']:
                        continue
                    row_mapped[field_override.get(k_str, k_str)] = v

                filtered_row = {}
                for col in api_columns:
                    val = row_mapped.get(col)
                    filtered_row[col] = None if val == "" else val
                
                # Préserver les champs UUID/ID qui ont été mappés via field_map
                # Prendre la valeur du champ ORIGINAL (avant renommage) pour les UUID
                for original_field, mapped_field in field_map.items():
                    if mapped_field:  # Champ inclus dans le mapping
                        mapped_lower = mapped_field.lower()
                        # Vérifier si c'est un UUID ou un champ d'ID qui doit être préservé
                        is_special_field = (mapped_lower.startswith('uuid') or 
                                          mapped_lower == 'id' or 
                                          mapped_lower.endswith('_id') or
                                          mapped_lower.endswith('_uuid'))
                        
                        if is_special_field and mapped_lower in [c.lower() for c in api_columns]:
                            # Prendre la valeur du champ original dans row (pas row_mapped)
                            val = row.get(original_field)
                            if val is not None:
                                filtered_row[mapped_lower] = val

                # Ne pas remplir le pk_field si c'est un UUID explicitement mappé
                is_uuid_field = pk_field.startswith('uuid') or pk_field.endswith('_uuid')
                if pk_field in api_columns and not is_uuid_field and filtered_row.get(pk_field) is None:
                    fid_val = row_mapped.get('fid') or row_mapped.get('id_0') or row_mapped.get('gid')
                    filtered_row[pk_field] = fid_val if fid_val is not None else idx

                if geom_field:
                    filtered_row[geom_field] = geom_value

                if 'uuid_operateur' in api_columns and user_uuid and not filtered_row.get('uuid_operateur'):
                    filtered_row['uuid_operateur'] = user_uuid
                if 'uuid_verificateur' in api_columns and user_uuid and not filtered_row.get('uuid_verificateur'):
                    filtered_row['uuid_verificateur'] = user_uuid
                filtered_row = self.normalize_backend_defaults(filtered_row, mapping, user_uuid=user_uuid)

                # Ne jamais réécrire ni déplacer les colonnes UUID/PK vers d'autres champs.
                # Les valeurs de uuid_pg, uuid_membre, uuid_arbre_gps, etc. doivent rester
                # dans la colonne qui a été explicitement mappée dans le payload.
                for key in list(filtered_row.keys()):
                    key_lower = str(key).lower()
                    if key_lower == 'c_com':
                        continue
                    if key_lower in {'uuid_operateur', 'uuid_verificateur'}:
                        continue
                    if key_lower.startswith('uuid') or key_lower == 'id' or key_lower.endswith('_id'):
                        continue

                data_to_push.append(filtered_row)

            conflict_field = self.conflict_field_for_mapping(mapping)
            migration_data.append((layer_name, mapping['endpoint'], conflict_field, data_to_push))


        if not migration_data:
            self.show_message(self.tr(u'Migration'), self.tr(u"Aucune donnée valide à migrer."))
            return

        total_rows = sum(len(data) for _, _, _, data in migration_data)
        self.show_info(
            self.tr(u'Migration'),
            self.tr(
                u"Les données de {count} couche(s), soit {rows} ligne(s), vont être migrées vers la base de données."
            ).format(count=len(migration_data), rows=total_rows)
        )

        from .worker_thread import ErrorIsolationPrompt
        error_prompt = ErrorIsolationPrompt(self.choose_error_isolation)
        self.active_migration_task = QgsTask.fromFunction(
            self.tr(u'Migration des données MrvTeraka'), self._do_migration_task,
            migration_data=migration_data, postgrest_client=self.postgrest,
            on_batch_error=error_prompt,
            on_finished=self._on_migration_finished
        )
        error_prompt.is_cancelled = self.active_migration_task.isCanceled
        QgsApplication.taskManager().addTask(self.active_migration_task)
        if self.dockwidget:
            self.dockwidget.merginResultsTextEdit.setPlainText(self.tr(u"Migration en cours..."))

    @staticmethod
    def _postgres_error_explanation(code):
        explanations = {
            '23503': "Clé étrangère manquante: une donnée liée n'existe pas encore dans la table parente.",
            '23505': "Doublon: une valeur unique existe déjà.",
            '21000': "Plusieurs lignes du même lot ont la même clé d'upsert. Corriger les doublons dans la couche source.",
            '23502': "Champ obligatoire manquant: une colonne NOT NULL reçoit une valeur vide.",
            '22P02': "Format invalide: souvent un UUID, nombre ou date mal formé.",
            '42804': "Type de donnée incompatible avec la colonne cible.",
            '42703': "Colonne introuvable dans la table ou la vue PostgREST.",
            '42P01': "Table ou vue introuvable dans le schéma exposé.",
            'PGRST204': "Colonne introuvable dans le cache de schéma PostgREST. Recharger le cache ou vérifier le mapping.",
            'PGRST102': "Batch invalide: toutes les lignes envoyées doivent avoir les mêmes colonnes.",
        }
        return explanations.get(str(code or ''), "")

    @staticmethod
    def _extract_constraint_name(*texts):
        for text in texts:
            if not text:
                continue
            match = re.search(r'constraint "([^"]+)"', str(text), re.IGNORECASE)
            if match:
                return match.group(1)
        return None

    @staticmethod
    def _sample_row_identifier(rows):
        if not rows:
            return None
        row = rows[0]
        if not isinstance(row, dict):
            return None
        for key in ('c_com', 'id', 'uuid_com', 'uuid_bosquet_gps', 'uuid_pg_gps', 'uuid_pg', 'uuid_membre', 'uuid_arbre_gps'):
            value = row.get(key)
            if value not in (None, ""):
                return f"{key}={value}"
        return None

    @staticmethod
    def _format_postgrest_error(exc, layer_name, endpoint, start_idx, end_idx, rows):
        if isinstance(exc, PostgRESTError):
            code = exc.code or "Inconnu"
            if not rows:
                packet_label = "Requête"
            elif len(rows) == 1:
                packet_label = f"Ligne {start_idx + 1}"
            else:
                packet_label = f"Paquet {start_idx + 1}-{end_idx}"
            lines = [
                f"{layer_name} -> {endpoint} [{packet_label}]",
                f"HTTP {exc.status_code} {exc.reason}",
                f"Code: {code}",
            ]
            if exc.message:
                lines.append(f"Message: {exc.message}")
            if exc.details:
                lines.append(f"Détails: {exc.details}")
            if exc.hint:
                lines.append(f"Indice: {exc.hint}")

            constraint = MrvTeraka._extract_constraint_name(exc.message, exc.details)
            if constraint:
                lines.append(f"Contrainte: {constraint}")

            explanation = MrvTeraka._postgres_error_explanation(code)
            if explanation:
                lines.append(f"Diagnostic: {explanation}")

            sample_id = MrvTeraka._sample_row_identifier(rows)
            if sample_id:
                row_label = "Ligne concernée" if len(rows) == 1 else "Première ligne du paquet"
                lines.append(f"{row_label}: {sample_id}")
            if rows and len(rows) > 1:
                lines.append(
                    "La requête entière a été rejetée; cela ne signifie pas que toutes "
                    "les lignes du paquet sont invalides."
                )
            return "\n".join(lines)

        return f"{layer_name} -> {endpoint} [Paquet {start_idx + 1}-{end_idx}]\n{str(exc)}"

    @staticmethod
    def _migration_error_signature(exc):
        text = str(exc)
        for prefix in ('Details:', 'Détails:'):
            if prefix in text:
                text = text.split(prefix, 1)[0]
        text = re.sub(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', '<uuid>', text, flags=re.IGNORECASE)
        text = re.sub(r'\([^)]{30,}\)', '(<row>)', text)
        text = re.sub(r'\s+', ' ', text).strip()
        return text[:500]

    @staticmethod
    def _prepare_api_write_rows(rows, conflict_field=None):
        conflict_field = str(conflict_field or '').lower()
        prepared_rows = []
        for row in rows:
            if not isinstance(row, dict):
                prepared_rows.append(row)
                continue
            prepared = dict(row)
            # Un ID local ne doit pas remplacer l'ID serveur lors d'un upsert
            # utilisant une autre clé (code commune, UUID métier, etc.).
            conflict_columns = {column.strip() for column in conflict_field.split(',')}
            if conflict_field and 'id' not in conflict_columns:
                prepared.pop('id', None)
            prepared_rows.append(prepared)
        return prepared_rows

    @staticmethod
    def _validate_migration_conflict_keys(rows, conflict_field):
        """Refuser les clés répétées avant toute écriture de la couche."""
        columns = [column.strip() for column in str(conflict_field or '').split(',') if column.strip()]
        if not columns:
            return
        seen, examples, duplicate_count = {}, [], 0
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                continue
            values = [row.get(column) for column in columns]
            # Les clés absentes/NULL restent soumises à la validation du serveur.
            if any(value is None or value == '' for value in values):
                continue
            key = tuple(str(value) for value in values)
            if key in seen:
                duplicate_count += 1
                if len(examples) < 5:
                    label = ', '.join(f'{column}={str(value)[:80]}' for column, value in zip(columns, values))
                    examples.append(f'{label} (lignes {seen[key]} et {index})')
            else:
                seen[key] = index
        if duplicate_count:
            raise ValueError(
                f"Doublons dans la clé d'upsert ({', '.join(columns)}): "
                f"{duplicate_count} ligne(s) répètent une clé déjà présente. "
                f"Exemples: {'; '.join(examples)}. "
                "Corriger les doublons dans la couche QGIS avant de relancer la migration."
            )

    @staticmethod
    def _prepare_migration_rows(postgrest_client, endpoint, rows, conflict_field):
        prepared = MrvTeraka._prepare_api_write_rows(rows, conflict_field)
        MrvTeraka._validate_migration_conflict_keys(prepared, conflict_field)
        endpoint_name = str(endpoint).strip('/').split('/')[-1].lower()
        if endpoint_name == 'membre':
            missing_commune = [
                index for index, row in enumerate(prepared, start=1)
                if isinstance(row, dict)
                and (row.get('c_com') is None or str(row['c_com']).strip() == '')
            ]
            if missing_commune:
                examples = ', '.join(map(str, missing_commune[:5]))
                raise ValueError(
                    f"Code commune (c_com) absent pour {len(missing_commune)} ligne(s) "
                    f"de membre (premières lignes : {examples}). "
                    "Vérifier le mapping et renseigner la commune dans la couche QGIS."
                )
        if endpoint_name in {'commune', 'communes'} and conflict_field == 'c_com':
            # Garder également les UUID des communes déjà présentes. Les nouvelles
            # communes conservent leur UUID local, nécessaire à leur insertion.
            if any(isinstance(row, dict) and 'uuid_com' in row for row in prepared):
                existing = postgrest_client.select(
                    endpoint, select='c_com,uuid_com', show_error_ui=False,
                )
                server_uuids = {
                    str(row['c_com']): row['uuid_com'] for row in existing
                    if row.get('c_com') is not None and row.get('uuid_com')
                }
                for row in prepared:
                    if isinstance(row, dict) and str(row.get('c_com')) in server_uuids:
                        row['uuid_com'] = server_uuids[str(row['c_com'])]
        return prepared

    @staticmethod
    def _insert_rows_with_diagnostics(
        postgrest_client, endpoint, rows, conflict_field, layer_name, start_idx, results,
        error_state=None, repeated_error_limit=None, isolate_errors=False, is_cancelled=None,
        on_batch_error=None
    ):
        """Publier un lot, avec isolation des erreurs de données si demandée."""
        if repeated_error_limit is None:
            repeated_error_limit = CONFIG.migration_repeated_error_limit
        if not rows:
            return 0, 0
        if is_cancelled is not None and is_cancelled():
            return 0, 0

        error_state = error_state if error_state is not None else {}

        try:
            postgrest_client.insert(
                endpoint,
                MrvTeraka._prepare_api_write_rows(rows, conflict_field),
                upsert=True,
                on_conflict=conflict_field,
                show_error_ui=False,
            )
            results.append(f"✅ {layer_name} -> {endpoint}: batch de {len(rows)} ligne(s) publié.")
            return len(rows), 0
        except Exception as exc:
            if (not isinstance(exc, PostgRESTError)
                    or (exc.status_code >= 500 and not exc.code)):
                # Après un timeout, le serveur peut avoir validé l'écriture.
                # Ne pas découper/rejouer automatiquement un résultat inconnu.
                error_state['_unconfirmed_rows'] = error_state.get('_unconfirmed_rows', 0) + len(rows)
                results.append(
                    f"⚠️ {layer_name} -> {endpoint} [Paquet {start_idx + 1}-{start_idx + len(rows)}]: "
                    f"résultat non confirmé pour {len(rows)} ligne(s).\n{exc}\n"
                    "Le serveur peut avoir appliqué la requête; vérifier son état avant de relancer."
                )
                return 0, len(rows)

            signature = MrvTeraka._migration_error_signature(exc)
            if error_state.get(signature, 0) >= repeated_error_limit:
                error_state[signature] = error_state.get(signature, 0) + 1
                error_msg = MrvTeraka._format_postgrest_error(
                    exc, layer_name, endpoint, start_idx, start_idx + len(rows), rows
                )
                results.append(
                    f"⏭️ {layer_name} -> {endpoint}: lot de {len(rows)} ligne(s) non publié, "
                    f"diagnostic limité après {error_state[signature]} requêtes rejetées avec la même erreur.\n{error_msg}"
                )
                return 0, len(rows)

            error_state[signature] = error_state.get(signature, 0) + 1
            row_error = str(exc.code or '') in {
                '23503', '23505', '23502', '22P02', '22007', '22008', '22003', '23514',
            }
            if row_error and len(rows) > 1 and on_batch_error is not None:
                isolate_errors = on_batch_error(endpoint, exc, len(rows))
            if isolate_errors and row_error and len(rows) > 1:
                middle = len(rows) // 2
                results.append(
                    f"🔎 {layer_name} -> {endpoint}: isolation des erreurs, "
                    f"découpage du paquet {start_idx + 1}-{start_idx + len(rows)} en deux."
                )
                inserted, errors = 0, 0
                for offset, subset in ((0, rows[:middle]), (middle, rows[middle:])):
                    subset_inserted, subset_errors = MrvTeraka._insert_rows_with_diagnostics(
                        postgrest_client, endpoint, subset, conflict_field, layer_name,
                        start_idx + offset, results, error_state=error_state,
                        repeated_error_limit=repeated_error_limit, isolate_errors=True,
                        is_cancelled=is_cancelled,
                    )
                    inserted += subset_inserted
                    errors += subset_errors
                return inserted, errors

            error_msg = MrvTeraka._format_postgrest_error(
                exc, layer_name, endpoint, start_idx, start_idx + len(rows), rows
            )
            results.append(
                f"❌ Lot entier rejeté ({len(rows)} ligne(s)), sans reprise partielle.\n{error_msg}"
            )
            return 0, len(rows)

    @staticmethod
    def _do_migration_task(task, migration_data, postgrest_client, isolate_errors=False, on_batch_error=None):
        results, errors_count = [], 0
        chunk_size = CONFIG.migration_batch_size
        repeated_error_limit = CONFIG.migration_repeated_error_limit
        for i, (layer_name, endpoint, conflict_field, data) in enumerate(migration_data):
            if task.isCanceled():
                return {'results': results, 'status': 'canceled'}
            layer_errors, migrated_count = 0, 0
            error_state = {}
            results.append(
                f"🚀 {layer_name} -> {endpoint}: publication de {len(data)} ligne(s), "
                f"conflit={conflict_field}."
            )

            try:
                data = MrvTeraka._prepare_migration_rows(postgrest_client, endpoint, data, conflict_field)
            except Exception as exc:
                errors_count += len(data)
                results.append(
                    f"❌ {layer_name} -> {endpoint}: préparation impossible, aucune écriture tentée "
                    f"pour {len(data)} ligne(s).\n{exc}"
                )
                task.setProgress((i + 1) / len(migration_data) * 100)
                continue

            for start_idx in range(0, len(data), chunk_size):
                if task.isCanceled():
                    return {'results': results, 'status': 'canceled'}
                end_idx = min(start_idx + chunk_size, len(data))
                chunk_data = data[start_idx:end_idx]
                results.append(f"📦 {layer_name} -> {endpoint}: tentative batch {start_idx + 1}-{end_idx}.")
                inserted, row_errors = MrvTeraka._insert_rows_with_diagnostics(
                    postgrest_client,
                    endpoint,
                    chunk_data,
                    conflict_field,
                    layer_name,
                    start_idx,
                    results,
                    error_state=error_state,
                    repeated_error_limit=repeated_error_limit,
                    isolate_errors=isolate_errors,
                    is_cancelled=task.isCanceled,
                    on_batch_error=on_batch_error,
                )
                if task.isCanceled():
                    return {'results': results, 'status': 'canceled'}
                migrated_count += inserted
                layer_errors += row_errors
                errors_count += row_errors

            if layer_errors:
                unconfirmed = error_state.get('_unconfirmed_rows', 0)
                results.append(
                    f"⚠️ {layer_name} -> {endpoint}: {migrated_count}/{len(data)} ligne(s) confirmée(s) migrée(s), "
                    f"{layer_errors - unconfirmed} ligne(s) non publiée(s), "
                    f"{unconfirmed} ligne(s) au résultat non confirmé."
                )
            else:
                results.append(f"✅ {layer_name} -> {endpoint}: {migrated_count} ligne(s) migrée(s).")

            task.setProgress((i + 1) / len(migration_data) * 100)
        return {'results': results, 'errors_count': errors_count, 'status': 'completed'}

    def _on_migration_finished(self, exception, result=None):
        self.active_migration_task = None
        if exception:
            self.show_error(self.tr(u'Erreur critique'), exception)
            return
        if not result or result.get('status') == 'canceled':
            self.show_info(self.tr(u'Migration'), self.tr(u"Migration annulée."))
            return
        report = "\n".join(result['results'])
        if self.dockwidget:
            self.dockwidget.merginResultsTextEdit.setPlainText(report)
        if result['errors_count'] > 0:
            self.show_warning(self.tr(u'Migration terminée avec erreurs'), report)
        else:
            self.show_info(self.tr(u'Migration réussie'), report)

    def _requested_api_mappings(self, selected_endpoints=None, fallback_to_project=False):
        if selected_endpoints:
            if isinstance(selected_endpoints, dict):
                requested = {}
                for layer_name, mapping in selected_endpoints.items():
                    if isinstance(mapping, dict):
                        endpoint = mapping.get('endpoint')
                        if endpoint and not self.is_system_endpoint(endpoint) and not self.is_system_endpoint(layer_name):
                            requested[layer_name] = mapping
                    elif mapping:
                        if not self.is_system_endpoint(mapping):
                            requested[layer_name] = self.get_mapping_for_endpoint(mapping)
                return requested

            return {
                name: mapping
                for name in selected_endpoints
                for mapping in [self.get_layer_mapping(name)]
                if mapping and mapping.get('endpoint') and not self.is_system_endpoint(mapping.get('endpoint'))
            }

        selected = self.dockwidget.get_selected_endpoints() if self.dockwidget else []
        if selected:
            return {
                name: mapping
                for name in selected
                for mapping in [self.get_layer_mapping(name)]
                if mapping and mapping.get('endpoint') and not self.is_system_endpoint(mapping.get('endpoint'))
            }

        return self.get_project_layer_endpoints() if fallback_to_project else {}

    def _find_existing_api_layer(self, layer_name, endpoint_value):
        for layer in QgsProject.instance().mapLayers().values():
            if layer.type() != QgsMapLayer.VectorLayer:
                continue
            if layer.customProperty('postgrest:endpoint') == endpoint_value:
                return layer

        for layer in QgsProject.instance().mapLayersByName(layer_name):
            if layer.type() == QgsMapLayer.VectorLayer:
                return layer
        return None

    def _create_api_layer_from_data(self, db_data, display_name, geom_field, endpoint_value):
        fast_layer = create_vector_layer_fast(db_data, display_name, geom_field)
        if fast_layer:
            return fast_layer

        if is_geojson(db_data):
            import tempfile
            temp_file = None
            with tempfile.NamedTemporaryFile(mode='w', suffix='.geojson', delete=False, encoding='utf-8') as f:
                json.dump(db_data, f)
                temp_file = f.name

            new_layer = QgsVectorLayer(temp_file, display_name, 'ogr')
            if not new_layer.isValid():
                if temp_file and os.path.exists(temp_file):
                    os.unlink(temp_file)
                QMessageBox.critical(
                    self.iface.mainWindow(),
                    "Erreur",
                    f"GéoJSON invalide pour {endpoint_value}."
                )
                return None
            new_layer.setCustomProperty('mrv:temp_geojson_path', temp_file)
            return new_layer

        return create_vector_layer(db_data, display_name, geom_field)

    def _replace_or_add_api_layer(self, new_layer, existing_layer, endpoint_value, geom_field, mapping):
        preserved_style = None
        preserved_visibility = True
        preserved_opacity = 1.0
        layer_tree_index = None
        had_existing_layer = existing_layer is not None
        old_temp_paths = []

        if had_existing_layer:
            existing_layer_id = existing_layer.id()
            old_temp_paths = [
                existing_layer.customProperty('mrv:temp_geojson_path'),
                existing_layer.customProperty('mrv:temp_gpkg_path')
            ]
            style_doc = QgsMapLayerStyle()
            style_doc.readFromLayer(existing_layer)
            preserved_style = style_doc
            preserved_opacity = existing_layer.opacity()

            root = QgsProject.instance().layerTreeRoot()
            existing_node = root.findLayer(existing_layer_id)
            if existing_node:
                preserved_visibility = existing_node.itemVisibilityChecked()
            for i, child in enumerate(root.children()):
                if hasattr(child, 'layer') and child.layer() and child.layer().id() == existing_layer_id:
                    layer_tree_index = i
                    break

            QgsProject.instance().removeMapLayer(existing_layer_id)
            existing_layer = None
            for old_temp_path in old_temp_paths:
                if not old_temp_path or not os.path.exists(old_temp_path):
                    continue
                try:
                    os.unlink(old_temp_path)
                except OSError:
                    pass

        new_layer.setCustomProperty('postgrest:endpoint', endpoint_value)
        new_layer.setCustomProperty('postgrest:geom_field', geom_field)
        new_layer.setCustomProperty('postgrest:pk_field', mapping.get('pk_field', 'id'))

        if had_existing_layer and layer_tree_index is not None:
            root = QgsProject.instance().layerTreeRoot()
            QgsProject.instance().addMapLayer(new_layer, False)
            new_node = root.insertLayer(layer_tree_index, new_layer)
        else:
            QgsProject.instance().addMapLayer(new_layer)
            new_node = QgsProject.instance().layerTreeRoot().findLayer(new_layer.id())

        if preserved_style:
            preserved_style.writeToLayer(new_layer)
        if new_node:
            new_node.setItemVisibilityChecked(preserved_visibility)
        new_layer.setOpacity(preserved_opacity)

    def load_database_data(self, selected_endpoints=None, update_existing_only=False):
        if not self.dockwidget or not self.check_api_auth():
            return

        commune_context = self.build_commune_filters()
        requested_endpoints = self._requested_api_mappings(
            selected_endpoints=selected_endpoints,
            fallback_to_project=update_existing_only
        )

        if not requested_endpoints:
            message = (
                self.tr(u'Aucune couche QGIS mappée à actualiser.')
                if update_existing_only else
                self.tr(u'Aucune table sélectionnée à charger depuis l\'API.')
            )
            self.show_warning(
                self.tr(u'Erreur'),
                message
            )
            return

        request_items = []
        skipped_before_fetch = 0
        for layer_name, mapping in requested_endpoints.items():
            endpoint_value = mapping['endpoint']
            if self.is_system_endpoint(layer_name) or self.is_system_endpoint(endpoint_value):
                skipped_before_fetch += 1
                continue
            if update_existing_only and not self._find_existing_api_layer(layer_name, endpoint_value):
                skipped_before_fetch += 1
                continue
            request_items.append({
                'layer_name': layer_name,
                'mapping': mapping,
                'filters': self.build_sector_filters(mapping, commune_context),
            })

        if not request_items:
            self.show_warning(self.tr(u'Erreur'), self.tr(u'Aucune table exploitable dans la sélection.'))
            return

        action_label = self.tr(u'Actualisation') if update_existing_only else self.tr(u'Chargement')
        self.dockwidget.set_status_message(f"{action_label} API en cours...", color="blue")
        if hasattr(self.dockwidget, 'loadDbButton'):
            self.dockwidget.loadDbButton.setEnabled(False)
        if hasattr(self.dockwidget, 'refreshFromApiButton'):
            self.dockwidget.refreshFromApiButton.setEnabled(False)

        def fetch_task(worker):
            fetched = []
            skipped = skipped_before_fetch
            total = len(request_items)
            for i, item in enumerate(request_items):
                if worker.is_cancelled:
                    return None
                mapping = item['mapping']
                endpoint_value = mapping['endpoint']
                worker.update_progress(int((i / total) * 90), f"{action_label} {endpoint_value}...")
                filters = item['filters']
                db_data = [] if self.is_empty_filter(filters) else self.postgrest.select(
                    endpoint_value,
                    filters=filters,
                    show_error_ui=False
                )
                if db_data:
                    fetched.append(dict(item, db_data=db_data))
                else:
                    skipped += 1
            worker.update_progress(100, f"{action_label} API terminé.")
            return {'fetched': fetched, 'skipped': skipped}

        def on_finished(result):
            if hasattr(self.dockwidget, 'loadDbButton'):
                self.dockwidget.loadDbButton.setEnabled(True)
            if hasattr(self.dockwidget, 'refreshFromApiButton'):
                self.dockwidget.refreshFromApiButton.setEnabled(True)
            if not result:
                return

            updated_count = 0
            skipped_count = int(result.get('skipped') or 0)
            for item in result.get('fetched', []):
                layer_name = item['layer_name']
                mapping = item['mapping']
                endpoint_value = mapping['endpoint']
                display_name = f"{layer_name} ({endpoint_value})"
                geom_field = mapping.get('geom_field', 'geom')
                existing_layer = self._find_existing_api_layer(layer_name, endpoint_value)
                if update_existing_only and not existing_layer:
                    skipped_count += 1
                    continue
                new_layer = self._create_api_layer_from_data(item['db_data'], display_name, geom_field, endpoint_value)
                if not new_layer or not new_layer.isValid():
                    skipped_count += 1
                    continue
                self._replace_or_add_api_layer(new_layer, existing_layer, endpoint_value, geom_field, mapping)
                updated_count += 1

            title = self.tr(u'Actualisation terminée') if update_existing_only else self.tr(u'Chargement terminé')
            action = self.tr(u'mise(s) à jour') if update_existing_only else self.tr(u'chargée(s)')
            message = self.tr(u'{0} couche(s) {1} depuis l\'API.').format(updated_count, action)
            if skipped_count:
                message += self.tr(u'\n{0} table(s) ignorée(s): aucune couche existante ou aucune donnée disponible.').format(skipped_count)
            self.dockwidget.set_status_message(message.split('\n', 1)[0], color="green")
            self.show_info(title, message)

        def on_error(exc, tb):
            if hasattr(self.dockwidget, 'loadDbButton'):
                self.dockwidget.loadDbButton.setEnabled(True)
            if hasattr(self.dockwidget, 'refreshFromApiButton'):
                self.dockwidget.refreshFromApiButton.setEnabled(True)
            self.dockwidget.set_status_message("Erreur de chargement API", color="red")
            details = exc.user_message() if isinstance(exc, PostgRESTError) else str(exc)
            self.dockwidget.merginResultsTextEdit.insertPlainText(f"\n{details}\n\n{tb}\n")
            # Garder l'exception structurée pour le viewer HTTP (statut, URL, corps).
            self.show_error(self.tr(u'Erreur'), exc)

        def on_progress(value, message):
            self.set_progress(value, message)

        from .worker_thread import Worker
        self.api_load_worker = Worker(fetch_task)
        self.api_load_worker.signals.finished.connect(on_finished)
        self.api_load_worker.signals.error.connect(on_error)
        self.api_load_worker.signals.progress.connect(on_progress)
        self.api_load_worker.start()

    def compare_project_with_db(self, selected_endpoints=None):
        if not self.dockwidget or not self.check_api_auth():
            return

        commune_context = self.build_commune_filters()
        requested_endpoints = self._requested_api_mappings(
            selected_endpoints=selected_endpoints,
            fallback_to_project=True
        )

        if not requested_endpoints:
            self.show_warning(
                self.tr(u'Erreur'),
                self.tr(u'Aucun endpoint configuré ou aucune couche vectorielle détectée dans le projet.')
            )
            return

        request_items = []
        for layer_name, mapping in requested_endpoints.items():
            endpoint_value = mapping['endpoint']
            if self.is_system_endpoint(layer_name) or self.is_system_endpoint(endpoint_value):
                continue
            request_items.append({
                'layer_name': layer_name,
                'mapping': mapping,
                'filters': self.build_sector_filters(mapping, commune_context),
            })

        if not request_items:
            self.show_warning(self.tr(u'Erreur'), self.tr(u'Aucun endpoint exploitable dans la sélection.'))
            return

        self.dockwidget.set_status_message("Vérification API en cours...", color="blue")
        if hasattr(self.dockwidget, 'compareButton'):
            self.dockwidget.compareButton.setEnabled(False)

        sector = self.get_sector_filter_value()
        commune_codes = self.get_selected_commune_codes()
        qgis_layer_count = len([
            layer
            for layer in QgsProject.instance().mapLayers().values()
            if layer.type() == QgsMapLayer.VectorLayer
        ])

        def compare_task(worker):
            rows = []
            total = len(request_items)
            for i, item in enumerate(request_items):
                if worker.is_cancelled:
                    return None
                endpoint_value = item['mapping']['endpoint']
                worker.update_progress(int((i / total) * 90), f"Vérification {endpoint_value}...")
                filters = item['filters']
                count = 0 if self.is_empty_filter(filters) else len(
                    self.postgrest.select(
                        endpoint_value,
                        select="id",
                        filters=filters,
                        show_error_ui=False
                    )
                )
                rows.append(f"{item['layer_name']} -> {endpoint_value} : {count} enregistrements")
            worker.update_progress(100, "Vérification terminée.")
            return rows

        def on_compare_finished(rows):
            if hasattr(self.dockwidget, 'compareButton'):
                self.dockwidget.compareButton.setEnabled(True)
            if rows is None:
                return
            report = [f"Statut : Connecté à {self.api_base_url}"]
            if sector:
                report.append(f"Filtre Secteur : {sector}")
            if commune_codes:
                report.append(f"Communes sélectionnées : {len(commune_codes)}")
            report.extend(rows)
            report.append(f"Couches locales vectorielles détectées : {qgis_layer_count}")
            self.dockwidget.comparisonResultsTextEdit.setPlainText("\n".join(report))
            self.dockwidget.set_status_message("Vérification terminée", color="green")

        def on_compare_error(exc, tb):
            if hasattr(self.dockwidget, 'compareButton'):
                self.dockwidget.compareButton.setEnabled(True)
            self.dockwidget.set_status_message("Erreur de vérification", color="red")
            self.show_error("Erreur", f"{exc}\n\n{tb}")

        from .worker_thread import Worker
        self.api_compare_worker = Worker(compare_task)
        self.api_compare_worker.signals.finished.connect(on_compare_finished)
        self.api_compare_worker.signals.error.connect(on_compare_error)
        self.api_compare_worker.signals.progress.connect(lambda value, message: self.set_progress(value, message))
        self.api_compare_worker.start()

    def load_collected_data(self, collected_data=None, original_data=None, refresh_original_from_api=True):
        if not self.dockwidget or not self.check_api_auth():
            return

        if not self.is_current_user_validator():
            self.show_warning(
                self.tr(u'Accès refusé'),
                self.tr(u'Seul un validateur peut charger et valider les données collectées.')
            )
            return

        selected = self.dockwidget.get_selected_endpoints()
        endpoint = selected[0] if selected else ""
        if not endpoint and collected_data is None:
            self.show_warning(
                self.tr(u'Erreur'),
                self.tr(u'Veuillez spécifier un endpoint.')
            )
            return

        try:
            provided_original_data = original_data
            if collected_data is None:
                mapping = self.get_mapping_for_endpoint(endpoint)
                commune_context = self.build_commune_filters()
                filters = self.build_sector_filters(mapping, commune_context)
                collected_data = [] if self.is_empty_filter(filters) else self.postgrest.select(mapping['endpoint'], filters=filters)
                self.current_data_mapping = mapping
            else:
                if isinstance(collected_data, dict) and len(collected_data) == 1:
                    endpoint_key = next(iter(collected_data.keys()))
                    collected_data = collected_data[endpoint_key]
                    self.current_data_mapping = self.get_mapping_for_endpoint(endpoint_key)
                else:
                    self.current_data_mapping = self.get_mapping_for_endpoint(endpoint)

            collected_data = self.normalize_validation_columns(collected_data, self.current_data_mapping)
            self.current_collected_data = collected_data

            original_data = provided_original_data if provided_original_data is not None else []
            if provided_original_data is None and self.current_project_id:
                metadata_file = os.path.join(
                    self.mergin_manager.projects_dir,
                    self.current_project_id,
                    'exported_data.json'
                )
                if os.path.exists(metadata_file):
                    with open(metadata_file, 'r', encoding='utf-8') as f:
                        original_data = json.load(f)

            if refresh_original_from_api:
                if self.dockwidget and hasattr(self.dockwidget, 'merginResultsTextEdit'):
                    self.dockwidget.merginResultsTextEdit.append(
                        "🔄 Rechargement de la référence BDD actuelle avant validation..."
                    )
                fresh_original_data, reference_errors = self.fetch_current_original_data(
                    collected_data,
                    fallback_original_data=original_data,
                    raise_on_error=False
                )
                original_data = fresh_original_data
                self.current_original_data = fresh_original_data
                if reference_errors:
                    visible_errors = "\n".join(reference_errors[:5])
                    if len(reference_errors) > 5:
                        visible_errors += f"\n... et {len(reference_errors) - 5} autre(s)."
                    warning = (
                        "La référence BDD actuelle n'a pas pu être rechargée pour certaines tables. "
                        "Le plugin utilise les snapshots disponibles; les références sans snapshot restent vides:\n"
                        f"{visible_errors}"
                    )
                    if self.dockwidget and hasattr(self.dockwidget, 'merginResultsTextEdit'):
                        self.dockwidget.merginResultsTextEdit.append(f"⚠️ {warning}")
                    self.show_warning(self.tr(u'Référence BDD partielle'), warning)

            original_data = self.normalize_validation_columns(original_data, self.current_data_mapping)
            self.current_original_data = original_data
            if self.current_project_id:
                self.mergin_manager.import_collected_data(self.current_project_id, collected_data)

            validation_dialog = DataValidationDialog(
                parent=self.iface.mainWindow(),
                collected_data=collected_data,
                original_data=original_data if original_data is not None else []
            )

            if validation_dialog.exec_() == DataValidationDialog.Accepted:
                validated_data = validation_dialog.validated_data
                
                if isinstance(validated_data, dict) and not is_geojson(validated_data):
                    validated_data = {
                        endpoint: self.prepare_rows_for_mapping(
                            table_data,
                            self.get_mapping_for_endpoint(endpoint),
                            add_user_uuid=False,
                            add_verifier_uuid=True
                        )
                        for endpoint, table_data in validated_data.items()
                    }
                elif isinstance(validated_data, list):
                    selected = self.dockwidget.get_selected_endpoints()
                    endpoint = selected[0] if selected else ""
                    mapping = self.current_data_mapping or self.get_mapping_for_endpoint(endpoint)
                    validated_data = self.prepare_rows_for_mapping(
                        validated_data,
                        mapping,
                        add_user_uuid=False,
                        add_verifier_uuid=True
                    )

                validation_results = {
                    'status': 'approved',
                    'data_count': sum(len(rows) for rows in validated_data.values())
                    if isinstance(validated_data, dict) and not is_geojson(validated_data)
                    else len(validated_data),
                    'timestamp': str(__import__('datetime').datetime.now())
                }

                self.current_validated_data = validated_data
                self.set_sync_ready(True)

                if self.current_project_id:
                    self.mergin_manager.validate_data(self.current_project_id, validation_results)

                self.show_info(
                    self.tr(u'Validation terminée'),
                    self.tr(u'Les données validées sont prêtes pour la synchronisation backend.')
                )
        except Exception as exc:
            self.show_error(self.tr(u'Erreur'), exc)

    def sync_validated_data_to_backend(self):
        if not self.dockwidget or not self.check_api_auth():
            return

        if not self.current_validated_data:
            self.show_warning(
                self.tr(u'Synchronisation impossible'),
                self.tr(u"Aucune donnée validée n'a été trouvée. Veuillez d'abord valider des données.")
            )
            return

        from .worker_thread import ErrorIsolationPrompt
        error_prompt = ErrorIsolationPrompt(self.choose_error_isolation)

        sync_payloads = []
        if isinstance(self.current_validated_data, dict) and not is_geojson(self.current_validated_data):
            for endpoint, data in self.current_validated_data.items():
                sync_payloads.append((self.get_mapping_for_endpoint(endpoint), data))
        else:
            selected = self.dockwidget.get_selected_endpoints()
            endpoint = selected[0] if selected else ""
            mapping = self.current_data_mapping or self.get_mapping_for_endpoint(endpoint)
            sync_payloads.append((mapping, self.current_validated_data))

        # Utiliser un worker thread pour ne pas bloquer l'interface
        self.dockwidget.set_status_message("🚀 Synchronisation en cours...", color="blue")
        self.dockwidget.autoSyncButton.setEnabled(False)
        
        def on_sync_finished(results):
            self.dockwidget.autoSyncButton.setEnabled(True)
            if results is None:
                self.set_sync_ready(True)
                return
            total_actions = sum(len(r.get('actions', [])) for r in (results or []))
            sync_steps = [
                step
                for result in (results or [])
                for step in result.get('steps', [])
            ]
            if self.dockwidget and hasattr(self.dockwidget, 'merginResultsTextEdit') and sync_steps:
                visible_steps = sync_steps[:80]
                steps_report = "\n".join(f"• {step}" for step in visible_steps)
                if len(sync_steps) > len(visible_steps):
                    steps_report += f"\n• ... {len(sync_steps) - len(visible_steps)} étape(s) supplémentaire(s) masquée(s)."
                self.dockwidget.merginResultsTextEdit.append(
                    "📌 Étapes de publication API :\n{}".format(steps_report)
                )
            error_actions = [
                action
                for result in (results or [])
                for action in result.get('actions', [])
                if action.get('type') == 'error'
            ]
            if error_actions:
                self.set_sync_ready(True)
                self.set_progress(100, "⚠️ Synchronisation terminée avec erreurs")
                self.dockwidget.set_status_message("Synchronisation partielle", color="orange")
                error_row_count = sum(int(action.get('count') or 1) for action in error_actions)
                report = "\n".join(
                    "{}{}".format(
                        f"{action.get('table')} : " if action.get('table') else "",
                        str(action.get('msg') or action.get('error') or action)
                    )
                    for action in error_actions[:10]
                )
                if len(error_actions) > 10:
                    report += f"\n... et {len(error_actions) - 10} autre(s)."
                if self.dockwidget and hasattr(self.dockwidget, 'merginResultsTextEdit'):
                    self.dockwidget.merginResultsTextEdit.append(
                        "❌ Erreur(s) de synchronisation backend :\n{}".format(report)
                    )
                self.show_warning(
                    self.tr(u'Synchronisation terminée avec erreurs'),
                    self.tr(f"{total_actions} action(s) traitée(s), {error_row_count} ligne(s) en erreur.\n\n{report}")
                )
            else:
                self.set_progress(100, "✅ Synchronisation terminée")
                self.set_sync_ready(False)
                self.current_validated_data = None
                self.show_info(
                    self.tr(u'Synchronisation terminée'),
                    self.tr(f"{total_actions} action(s) effectuée(s) vers le backend.")
                )
            
        def on_sync_error(exc, tb):
            self.dockwidget.autoSyncButton.setEnabled(True)
            self.dockwidget.set_status_message("❌ Erreur de synchronisation", color="red")
            self.show_error("Erreur de synchronisation", f"{exc}\n\n{tb}")

        def on_sync_cancelled():
            self.dockwidget.autoSyncButton.setEnabled(True)
            self.set_sync_ready(True)
            self.dockwidget.set_status_message("Synchronisation annulée", color="orange")

        def on_sync_progress(value, message):
            self.set_progress(value, message)
            if (
                message
                and self.dockwidget
                and hasattr(self.dockwidget, 'merginResultsTextEdit')
                and (
                    message.startswith("Préparation")
                    or message.startswith("Chargement")
                    or message.startswith("Publication")
                    or message.startswith("Synchronisation")
                )
            ):
                self.dockwidget.merginResultsTextEdit.append(f"🔄 {message}")

        # On traite les payloads l'un après l'autre ou on adapte le worker
        # Pour simplifier on garde la logique séquentielle mais dans le worker
        def multi_sync_task(worker):
            all_merge_results = []
            full_original_data = {}

            if self.current_project_id:
                metadata_file = os.path.join(
                    self.mergin_manager.projects_dir,
                    self.current_project_id,
                    'exported_data.json'
                )
                if os.path.exists(metadata_file):
                    with open(metadata_file, 'r', encoding='utf-8') as f:
                        full_original_data = json.load(f)

            total = len(sync_payloads)
            for i, (mapping, validated_data) in enumerate(sync_payloads):
                if worker.is_cancelled:
                    return None
                if not isinstance(mapping, dict):
                    continue

                endpoint = mapping.get('endpoint')
                if not endpoint:
                    continue
                validated_data = self.prepare_rows_for_mapping(
                    validated_data,
                    mapping,
                    add_user_uuid=False,
                    add_verifier_uuid=True
                )
                
                worker.update_progress(int((i/total)*100), f"Préparation {endpoint}: {len(validated_data)} ligne(s) validée(s).")

                worker.update_progress(int((i/total)*100), f"Chargement {endpoint}: référence BDD actuelle pour comparaison.")
                try:
                    filters = self.build_reference_filters_from_rows(mapping, validated_data)
                    if self.is_empty_filter(filters):
                        original_data = []
                    else:
                        original_data = self.postgrest.select(endpoint, filters=filters, show_error_ui=False)
                except Exception as exc:
                    original_data = full_original_data.get(endpoint) if isinstance(full_original_data, dict) else []
                    worker.update_progress(
                        int((i/total)*100),
                        f"Chargement {endpoint}: API indisponible, snapshot local utilisé ({exc})."
                    )

                worker.update_progress(int((i/total)*100), f"Publication {endpoint}: envoi des lots API.")
                merge_results = self.merge_validated_data_no_ui(
                    mapping, original_data, validated_data, on_batch_error=error_prompt,
                    is_cancelled=lambda: worker.is_cancelled,
                )
                if merge_results:
                    all_merge_results.append(merge_results)

            if worker.is_cancelled:
                return None
            if all_merge_results and self.current_project_id:
                total_actions = sum(len(r.get('actions', [])) for r in all_merge_results)
                has_errors = any(
                    action.get('type') == 'error'
                    for result in all_merge_results for action in result.get('actions', [])
                )
                self.mergin_manager.sync_to_api(self.current_project_id, {
                    'status': 'partial' if has_errors else 'synced',
                    'merged_actions': total_actions,
                    'timestamp': str(__import__('datetime').datetime.now())
                })
            return all_merge_results

        from .worker_thread import Worker
        self.sync_worker = Worker(multi_sync_task)
        error_prompt.is_cancelled = lambda: self.sync_worker.is_cancelled
        self.sync_worker.signals.finished.connect(on_sync_finished)
        self.sync_worker.signals.error.connect(on_sync_error)
        self.sync_worker.signals.cancelled.connect(on_sync_cancelled)
        self.sync_worker.signals.progress.connect(on_sync_progress)
        self.sync_worker.start()

    def merge_validated_data_no_ui(self, mapping, original, validated, on_batch_error=None, is_cancelled=None):
        """Fusionne les données validées sans ouvrir de widget depuis un worker."""
        table = mapping.get('endpoint') if isinstance(mapping, dict) else str(mapping)
        pk_field = mapping.get('pk_field', 'id') if isinstance(mapping, dict) else 'id'
        merger = MerginDataMerger(self.postgrest, on_batch_error=on_batch_error, is_cancelled=is_cancelled)
        merge_results = merger.merge(table, original or [], validated or [], strategy='merge', pk_field=pk_field)
        if self.current_project_id:
            self.mergin_manager.merge_data(self.current_project_id, merge_results)
        return merge_results

    def merge_validated_data(self, mapping, original, validated):
        try:
            table = mapping.get('endpoint') if isinstance(mapping, dict) else str(mapping)
            pk_field = mapping.get('pk_field', 'id') if isinstance(mapping, dict) else 'id'
            merger = MerginDataMerger(self.postgrest)

            conflicts = merger.detect_conflicts(original, validated, pk_field=pk_field)
            summary = self.generate_merge_summary(conflicts)

            reply = QMessageBox.question(
                self.iface.mainWindow(),
                self.tr(u'Confirmation Fusion'),
                Utils.compact_dialog_message(f"Résumé des changements:\n{summary}\n\nProcéder?"),
                QMessageBox.Yes | QMessageBox.Cancel,
                QMessageBox.Cancel
            )

            if reply == QMessageBox.Yes:
                from .worker_thread import ErrorIsolationPrompt
                error_prompt = ErrorIsolationPrompt(self.choose_error_isolation)
                merger = MerginDataMerger(self.postgrest, on_batch_error=error_prompt)
                merge_results = merger.merge(table, original, validated, strategy='merge', pk_field=pk_field)
                if self.current_project_id:
                    self.mergin_manager.merge_data(self.current_project_id, merge_results)

                QMessageBox.information(
                    self.iface.mainWindow(),
                    self.tr(u'Fusion Réussie'),
                    f"Fusion complétée!\n{len(merge_results['actions'])} actions effectuées"
                )
                return merge_results
        except Exception as exc:
            self.show_error(self.tr(u'Erreur Fusion'), exc)

    def generate_merge_summary(self, conflicts):
        summary_lines = []
        for conflict in conflicts:
            if conflict['type'] == 'deleted':
                summary_lines.append(f"🗑️ Supprimés: {conflict['count']}")
            elif conflict['type'] == 'added':
                summary_lines.append(f"🆕 Ajoutés: {conflict['count']}")
            elif conflict['type'] == 'modified':
                summary_lines.append(f"✏️ Modifié: ID {conflict['id']}")
        return "\n".join(summary_lines) if summary_lines else "Aucun changement détecté"

    # ─────────────────────────────────────────────────────────────────────
    # RUN
    # ─────────────────────────────────────────────────────────────────────

    def run(self):
        if not self.pluginIsActive:
            self.pluginIsActive = True
            if self.dockwidget is None:
                self.dockwidget = MrvTerakaDockWidget(self)
                self.dockwidget.closingPlugin.connect(self.onClosePlugin)
                self.dockwidget.logout_requested.connect(self.logout)

            if self.token_manager.is_token_valid():
                role = self.token_manager.get_user_role()
                self.dockwidget.set_authenticated(self.current_username, self.api_base_url, role=role)
            else:
                self.dockwidget.set_unauthenticated()

            self.iface.addDockWidget(Qt.RightDockWidgetArea, self.dockwidget)
            self.dockwidget.show()

            if self.postgrest and self.auto_update_sources:
                self.migrate_project_layers_to_api()
