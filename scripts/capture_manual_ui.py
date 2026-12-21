"""Capture the current plugin widgets offline with fictitious documentation data.

Run with QGIS Python after scripts/build_qgis4.py --output dist/documentation/runtime-qgis4.
No plugin session is loaded, no dependency is installed and all HTTP calls are blocked.
The user's QGIS settings are isolated in a temporary directory.
"""
import argparse
import importlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('QTWEBENGINE_DISABLE_SANDBOX', '1')

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plugin', type=Path, default=ROOT/'dist/documentation/runtime-qgis4/mrv_teraka_qgis4')
    parser.add_argument('--output', type=Path, default=ROOT/'docs/assets/interface_actuelle')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(args.plugin.resolve().parent))
    package = args.plugin.name
    def module(name):
        return importlib.import_module(f'{package}.{name}')

    import requests
    def deny_http(*args, **kwargs):
        raise RuntimeError('HTTP disabled for offline documentation capture')
    requests.sessions.Session.request = deny_http
    from qgis.core import Qgis, QgsApplication, QgsProject, QgsVectorLayer
    from qgis.PyQt import sip
    from qgis.PyQt.QtCore import QSettings, Qt, QT_VERSION_STR
    from qgis.PyQt.QtGui import QFont, QFontDatabase
    from qgis.PyQt.QtWidgets import QPushButton, QMessageBox

    with TemporaryDirectory(prefix='teraka-manual-settings-') as settings:
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, settings)
        QSettings().setValue('locale/userLocale', 'fr_FR')
        app = QgsApplication([], False)
        for filename in ('segoeui.ttf','segoeuib.ttf','seguisym.ttf','seguiemj.ttf','calibri.ttf','calibrib.ttf','arial.ttf'):
            font_path=Path('C:/Windows/Fonts')/filename
            if font_path.exists():
                QFontDatabase.addApplicationFont(str(font_path))
        app.setFont(QFont('Segoe UI',10))
        app.initQgis()
        app.setStyle('Fusion')
        widgets = []
        captures = []
        def keep(widget):
            widgets.append(widget)
            return widget
        def capture(widget, name, width=None, height=None):
            if width and height:
                widget.resize(width, height)
            widget.show()
            app.processEvents()
            target = args.output/(name+'.png')
            if not widget.grab().save(str(target)):
                raise RuntimeError(f'Could not save {target}')
            captures.append({'file': target.name, 'title': widget.windowTitle(),
                             'width': widget.width(), 'height': widget.height()})
            widget.hide()

        mappings = {
            'Communes': {'endpoint':'communes','pk_field':'uuid_com','geom_field':None,
                         'columns':['uuid_com','c_com','nom','region','district']},
            'Observations de démonstration': {'endpoint':'observations_demo','pk_field':'id','geom_field':None,
                                             'columns':['id','nom','date_statut']},
        }
        class DemoPlugin:
            def __init__(self):
                self.mergin_manager=SimpleNamespace(list_external_mergin_projects=lambda path: [])
                self.mergin_bridge=SimpleNamespace(list_local_projects=lambda:[{
                    'name':'Mission_Demonstration_20261207','project_file':'mission_demonstration.qgz'}])
            def load_layer_mappings(self): return mappings
            def fetch_unique_regions(self): return ['Région de démonstration']
            def fetch_unique_districts(self, region): return ['District de démonstration']
            def fetch_communes_by_district(self, district):
                return [('Commune Démo Nord',313001),('Commune Démo Sud',313002)]
            def __getattr__(self, name): return lambda *args,**kwargs: None

        auth=keep(module('auth_dialog').AuthDialog(api_modes={'Django':'DJANGO','PostgREST (Standalone)':'STANDALONE'}))
        auth.url_input.setText('https://teraka.exemple.invalid')
        auth.username_input.setText('utilisateur.demonstration@exemple.invalid')
        auth.password_input.clear()
        capture(auth,'01_connexion',610,400)

        dock=keep(module('mrv_teraka_dockwidget').MrvTerakaDockWidget(DemoPlugin()))
        dock.set_authenticated('Utilisateur de démonstration','https://teraka.exemple.invalid',role='MRV_L3')
        dock.regionComboBox.setCurrentIndex(1)
        dock.districtComboBox.setCurrentIndex(1)
        dock.selectAllCommunesCheckBox.setChecked(True)
        dock.merginResultsTextEdit.setPlainText('Démonstration hors ligne — aucune donnée envoyée.\nMission prête pour la revue des couches.')
        capture(dock,'02_panneau_missions',620,950)
        tabs=dock.findChildren(module('mrv_teraka_dockwidget').QtWidgets.QTabWidget)[0]
        tabs.setCurrentIndex(1)
        capture(dock,'03_reglages',620,560)

        refresh=module('refresh_layers_dialog')
        selection=keep(refresh.RefreshLayersDialog(layer_mappings=mappings,
                       title='Sélectionner les données à charger',
                       intro="Sélectionnez les endpoints à charger depuis l'API vers QGIS :",item_label='Donnée'))
        capture(selection,'04_selection_donnees',1000,450)
        edit=keep(refresh.EditMappingDialog(layer_name='Communes',mapping=mappings['Communes']))
        capture(edit,'05_modifier_correspondance',620,320)

        layer=QgsVectorLayer('None?field=uuid_com:string&field=c_com:integer&field=nom:string&field=region:string&field=district:string','Communes','memory')
        QgsProject.instance().addMapLayer(layer)
        layer_info=[{'id':layer.id(),'name':layer.name(),'endpoint':'communes','type':'Alphanumérique','mapping':'communes','is_spatial':False}]
        actions=module('project_action_dialog')
        assistant=keep(actions.ProjectActionDialog(layer_info=layer_info,endpoints=['communes','observations_demo']))
        capture(assistant,'06_assistant_projet',1050,520)
        fields=keep(actions.FieldMappingDialog(layer=layer,api_columns=mappings['Communes']['columns']))
        capture(fields,'07_correspondance_champs',760,430)
        mission=keep(actions.MissionConfirmationDialog(suggested_name='Mission_Demonstration_20261207',layers_count=2))
        capture(mission,'08_confirmation_mission',610,245)

        base={'communes':[
            {'uuid_com':'00000000-0000-4000-8000-000000000001','c_com':313001,'nom':'Commune Démo Nord','region':'Région Démo','district':'District Démo'},
            {'uuid_com':'00000000-0000-4000-8000-000000000002','c_com':313002,'nom':'Commune Démo Sud','region':'Région Démo','district':'District Démo'}],
            'observations_demo':[{'id':1,'nom':'Observation initiale','date_statut':'2026-12-01'}]}
        terrain={'communes':[
            dict(base['communes'][0],nom='Commune Démo Nord corrigée'),
            dict(base['communes'][1],nom=''),
            {'uuid_com':'00000000-0000-4000-8000-000000000003','c_com':'à vérifier','nom':'Nouvelle commune Démo','region':'Région Démo','district':'District Démo'}],
            'observations_demo':[{'id':1,'nom':'Observation contrôlée','date_statut':'2026-12-07'},
                                 {'id':2,'nom':'Nouvelle observation','date_statut':'2026-12-07'}]}
        validation=keep(module('validation_dialog').DataValidationDialog(collected_data=terrain,original_data=base))
        validation.run_validation_rules(show_messages=False)
        for index,name in [(0,'09_validation'),(1,'10_problemes'),(2,'11_comparaison'),
                           (3,'12_donnees_base'),(4,'14_resume')]:
            validation.tabs.setCurrentIndex(index)
            if index==2:
                validation.show_comparison(0)
            capture(validation,name,1280,850)
        validation.tabs.setCurrentIndex(3)
        validation.data_subtabs.setCurrentIndex(1)
        capture(validation,'13_donnees_terrain',1280,850)

        confirm=keep(QMessageBox(QMessageBox.Icon.Question,'Confirmer validation multi-tables',validation.validation_final_summary(),
                                 QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel))
        capture(confirm,'15_confirmation_validation',700,320)
        error=keep(QMessageBox(QMessageBox.Icon.Question,'Gestion des erreurs',
                   'Le lot de 3 ligne(s) pour communes a été rejeté.'))
        error.setInformativeText('Annulation par lots : le lot rejeté est écarté ; les autres lots continuent.\n\n'
                                 'Isolation des erreurs : les lots sont divisés pour publier les lignes valides.\n\n'
                                 'Le choix est conservé pour cette opération.')
        error.addButton('Annulation par lots',QMessageBox.ButtonRole.AcceptRole)
        error.addButton('Isolation des erreurs',QMessageBox.ButtonRole.ActionRole)
        capture(error,'16_gestion_erreurs',720,340)
        summary=module('mrv_teraka').MrvTeraka.prepare_terrain_summary(
            SimpleNamespace(collect_form_support_layer_ids=lambda ids:set()),
            'Mission_Demonstration_20261207',{layer.id():'communes'},{'skipped':[],'errors':[]})
        terrain_confirm=keep(QMessageBox(QMessageBox.Icon.Question,'Confirmer Préparer Terrain',summary,
                                         QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel))
        capture(terrain_confirm,'17_recapitulatif_terrain',780,320)
        viewer=module('django_error_viewer')
        viewer.QWebEngineView=None
        details=keep(viewer.DjangoErrorViewer(error_data={
            'status_code':503,'reason':'Service indisponible — démonstration',
            'html':'<html><body><h2>Exemple de message</h2><p>Aucune requête réelle envoyée.</p></body></html>',
            'url':'https://teraka.exemple.invalid','method':'GET','error_message':'Exemple fictif pour le manuel utilisateur.'}))
        capture(details,'18_erreur_detaillee',1050,670)
        metadata={'qgis':Qgis.QGIS_VERSION,'qt':QT_VERSION_STR,'mode':'offscreen; fictitious data; no HTTP',
                  'plugin':str(args.plugin.resolve()),'captures':captures}
        (args.output/'captures.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({'qgis':metadata['qgis'],'qt':metadata['qt'],'captures':len(captures)}),flush=True)
        for widget in reversed(widgets):
            if not sip.isdeleted(widget):
                widget.close()
                sip.delete(widget)
        QgsProject.instance().clear()
        app.processEvents()
        app.exitQgis()


if __name__=='__main__':
    main()
