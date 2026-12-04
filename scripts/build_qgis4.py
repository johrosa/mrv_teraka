"""Build an independent QGIS 4 plugin directory and installable ZIP.

Only the copy is converted; the QGIS 3 source files are left intact.
Migration reference: https://plugins.qgis.org/docs/migrate-qgis4
"""

import argparse
import ast
from configparser import ConfigParser
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_NAME = 'mrv_teraka_qgis4'
MODULES = (
    '__init__', 'auth_dialog', 'business_rules', 'config_postgrest',
    'connection_checker', 'dependency_manager', 'django_error_viewer',
    'layer_factory', 'layer_mapping_dialog', 'layer_utils', 'mergin_api_client',
    'mergin_plugin_bridge', 'mergin_workflow_manager', 'mrv_teraka',
    'mrv_teraka_dockwidget', 'plugin_config', 'postgrest_client',
    'project_action_dialog', 'project_analyzer', 'refresh_layers_dialog',
    'resources', 'table_selection_dialog', 'token_manager', 'utils',
    'validation_dialog', 'worker_thread',
)
ASSETS = ('config.ini', 'layer_table_mapping.json', 'icon.png', 'login_icon.svg',
          'mrv_teraka_dockwidget_base.ui', 'resources.qrc', 'requirements.txt')

ENUMS = {
    'Qt': {
        'CheckState': ('Checked', 'Unchecked', 'PartiallyChecked'),
        'ItemDataRole': ('UserRole',),
        'ItemFlag': ('ItemIsEditable', 'ItemIsUserCheckable', 'ItemIsEnabled'),
        'TextFormat': ('RichText', 'PlainText'),
        'ConnectionType': ('QueuedConnection',),
        'DockWidgetArea': ('RightDockWidgetArea',),
        'ScrollBarPolicy': ('ScrollBarAlwaysOff',),
        'AlignmentFlag': ('AlignCenter',),
    },
    'QMessageBox': {
        'Icon': ('Information', 'Warning', 'Critical', 'Question'),
        'StandardButton': ('Yes', 'Cancel', 'Ok', 'No'),
        'ButtonRole': ('AcceptRole', 'ActionRole', 'RejectRole'),
    },
    'QDialogButtonBox': {'StandardButton': ('Ok', 'Cancel')},
    'QAbstractItemView': {
        'SelectionBehavior': ('SelectRows',),
        'SelectionMode': ('ExtendedSelection', 'SingleSelection'),
    },
    'QHeaderView': {'ResizeMode': ('Stretch', 'ResizeToContents')},
    'QLineEdit': {'EchoMode': ('Normal', 'Password')},
    'QgsVectorFileWriter': {
        'ActionOnExistingFile': ('CreateOrOverwriteFile', 'CreateOrOverwriteLayer'),
        'WriterError': ('NoError',),
    },
}


def convert_python(source):
    """Patch AST spans, preserving comments, Unicode offsets and string values."""
    tree = ast.parse(source)
    raw = source.encode('utf-8')
    offsets = [0]
    for line in raw.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    edits = []

    def replace(node, text):
        start = offsets[node.lineno - 1] + node.col_offset
        end = offsets[node.end_lineno - 1] + node.end_col_offset
        edits.append((start, end, text.encode('utf-8')))

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names = [alias.name for alias in node.names]
            if node.module == 'qgis.PyQt.QtWidgets' and 'QAction' in names:
                others = [ast.unparse(alias) for alias in node.names if alias.name != 'QAction']
                text = 'from qgis.PyQt.QtGui import QAction'
                if others:
                    text += '\nfrom qgis.PyQt.QtWidgets import ' + ', '.join(others)
                replace(node, text)
            elif node.module == 'qgis.PyQt.QtCore' and 'QVariant' in names:
                replace(node, 'from qgis.PyQt.QtCore import ' + ', '.join(
                    'QMetaType' if alias.name == 'QVariant' else ast.unparse(alias)
                    for alias in node.names
                ))
            elif node.module == 'PyQt5':
                replace(node, 'from qgis.PyQt import ' + ', '.join(map(ast.unparse, node.names)))
        elif isinstance(node, ast.Attribute):
            owner = ast.unparse(node.value)
            cls = owner.split('.')[-1]
            scope = next((scope for scope, members in ENUMS.get(cls, {}).items()
                          if node.attr in members), None)
            if scope:
                replace(node, f'{owner}.{scope}.{node.attr}')
            elif cls == 'QVariant' and node.attr in ('String', 'Bool', 'Int', 'Double'):
                name = 'QString' if node.attr == 'String' else node.attr
                replace(node, f'QMetaType.Type.{name}')
            elif cls == 'QgsMapLayer' and node.attr.endswith('Layer'):
                replace(node, f'{owner}.LayerType.{node.attr[:-5]}')
            elif node.attr in ('Accepted', 'Rejected') and cls.endswith('Dialog'):
                replace(node, f'{owner}.DialogCode.{node.attr}')
            elif node.attr == 'exec_':
                replace(node, f'{owner}.exec')
            elif node.attr == 'stateChanged':
                # Qt6 stateChanged emits int, whereas CheckState is an Enum.
                replace(node, f'{owner}.checkStateChanged')

    for start, end, value in sorted(edits, reverse=True):
        raw = raw[:start] + value + raw[end:]
    converted = raw.decode('utf-8')
    ast.parse(converted)
    return converted


def build(destination=ROOT / 'dist' / 'qgis4'):
    destination = Path(destination).resolve()
    # Rebuild only a directory produced by this tool, never an arbitrary tree.
    plugin_dir = destination / PLUGIN_NAME
    if plugin_dir.is_symlink() or plugin_dir.resolve().parent != destination:
        raise ValueError('Build directory must be a direct child of the output directory')
    marker = plugin_dir / 'qgis4-build.json'
    if plugin_dir.exists() and not marker.is_file():
        raise ValueError(f'Refusing to replace an unrecognised directory: {plugin_dir}')
    if destination == ROOT or ROOT.is_relative_to(plugin_dir):
        raise ValueError('Build output must not contain the source directory')
    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='qgis4-build-', dir=destination) as temporary:
        staged = Path(temporary) / PLUGIN_NAME
        staged.mkdir()
        sources = {}
        for name in MODULES:
            path = ROOT / f'{name}.py'
            sources[path.name] = sha256(path.read_bytes()).hexdigest()
            text = convert_python(path.read_text(encoding='utf-8-sig'))
            (staged / path.name).write_text(text, encoding='utf-8')
        for name in ASSETS:
            path = ROOT / name
            sources[name] = sha256(path.read_bytes()).hexdigest()
            shutil.copy2(path, staged / name)
        ui_path = staged / 'mrv_teraka_dockwidget_base.ui'
        ui = ui_path.read_text(encoding='utf-8')
        for old, new in (
            ('QFrame::StyledPanel', 'QFrame::Shape::StyledPanel'),
            ('QAbstractItemView::ExtendedSelection', 'QAbstractItemView::SelectionMode::ExtendedSelection'),
            ('Qt::Horizontal', 'Qt::Orientation::Horizontal'),
            ('Qt::Vertical', 'Qt::Orientation::Vertical'),
        ):
            ui = ui.replace(old, new)
        ui_path.write_text(ui, encoding='utf-8')
        parser = ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read(ROOT / 'metadata.txt', encoding='utf-8')
        parser['general'].update({
            'name': 'MRV Teraka (QGIS 4)', 'qgisMinimumVersion': '4.0',
            'qgisMaximumVersion': '4.99', 'experimental': 'True',
        })
        with (staged / 'metadata.txt').open('w', encoding='utf-8') as output:
            parser.write(output)
        sources['metadata.txt'] = sha256((ROOT / 'metadata.txt').read_bytes()).hexdigest()
        translations = ROOT / 'i18n'
        if translations.is_dir():
            for path in sorted(translations.glob('*.qm')):
                (staged / 'i18n').mkdir(exist_ok=True)
                shutil.copy2(path, staged / 'i18n' / path.name)
                sources[f'i18n/{path.name}'] = sha256(path.read_bytes()).hexdigest()
        marker_data = {'target': 'QGIS 4 / Qt 6', 'sources_sha256': sources}
        (staged / marker.name).write_text(json.dumps(marker_data, indent=2) + '\n', encoding='utf-8')
        if plugin_dir.exists():
            shutil.rmtree(plugin_dir)
        shutil.copytree(staged, plugin_dir)
    archive = destination / f'{PLUGIN_NAME}.zip'
    with ZipFile(archive, 'w', ZIP_DEFLATED) as bundle:
        for path in sorted(plugin_dir.rglob('*')):
            if path.is_file():
                bundle.write(path, path.relative_to(destination).as_posix())
    return plugin_dir, archive


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--output', type=Path, default=ROOT / 'dist' / 'qgis4')
    arguments = cli.parse_args()
    directory, archive = build(arguments.output)
    print(f'Plugin: {directory}\nZIP: {archive}')
