"""Inventory plugin structure and visible controls without importing plugin code."""
import ast
from collections import Counter
from configparser import ConfigParser
import hashlib
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'docs/livraison/preuves'


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    records=[]
    controls=[]
    duplicates=[]
    bindings=[]
    for path in sorted(ROOT.glob('*.py')):
        text=path.read_text(encoding='utf-8-sig')
        tree=ast.parse(text)
        classes=[n for n in tree.body if isinstance(n,ast.ClassDef)]
        methods=[n for c in classes for n in c.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))]
        imports=[]
        for n in ast.walk(tree):
            if isinstance(n,ast.ImportFrom): imports.append('.'*n.level+(n.module or ''))
            elif isinstance(n,ast.Import): imports.extend(a.name for a in n.names)
            if isinstance(n,ast.Call) and isinstance(n.func,(ast.Attribute,ast.Name)):
                method=n.func.attr if isinstance(n.func,ast.Attribute) else n.func.id
                if method in {'QPushButton','QRadioButton','QCheckBox','addTab','setWindowTitle'}:
                    strings=[a.value for a in n.args if isinstance(a,ast.Constant) and isinstance(a.value,str)]
                    for value in strings:
                        controls.append({'file':path.name,'line':n.lineno,'kind':method,'text':value})
                if method=='connect' and isinstance(n.func,ast.Attribute):
                    bindings.append({'file':path.name,'line':n.lineno,
                                     'signal':ast.unparse(n.func.value),
                                     'handler':ast.unparse(n.args[0]) if n.args else ''})
        for name,count in Counter(c.name for c in classes).items():
            if count>1: duplicates.append({'file':path.name,'class':name,'definitions':count})
        records.append({'file':path.name,'lines':len(text.splitlines()),'classes':[c.name for c in classes],
                        'methods':len(methods),'functions':len([n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))]),
                        'imports':sorted(set(imports)),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
    ui=ET.parse(ROOT/'mrv_teraka_dockwidget_base.ui')
    for widget in ui.findall('.//widget'):
        if widget.get('class')=='QPushButton':
            label=widget.find('./property[@name="text"]/string')
            controls.append({'file':'mrv_teraka_dockwidget_base.ui','kind':'QPushButton','id':widget.get('name'),
                             'text':label.text if label is not None else ''})
    mappings=json.loads((ROOT/'layer_table_mapping.json').read_text(encoding='utf-8-sig'))
    mappings=mappings.get('mappings',mappings)
    build_tree=ast.parse((ROOT/'scripts/build_qgis4.py').read_text(encoding='utf-8'))
    runtime_modules=ast.literal_eval(next(n.value for n in build_tree.body
                                        if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='MODULES' for t in n.targets)))
    runtime=[r for r in records if Path(r['file']).stem in runtime_modules]
    meta=ConfigParser(interpolation=None)
    meta.read(ROOT/'metadata.txt',encoding='utf-8-sig')
    commit=subprocess.run(['git','rev-parse','HEAD'],cwd=ROOT,capture_output=True,text=True).stdout.strip()
    result={'edition':'2026-12-07','commit':commit,'metadata':{'name':meta['general']['name'],'version':meta['general']['version'],
             'qgis_minimum':meta['general']['qgisMinimumVersion']},'top_level_python_files':len(records),
            'python_lines':sum(r['lines'] for r in records),'classes':sum(len(r['classes']) for r in records),
            'methods':sum(r['methods'] for r in records),'mapping_entries':len(mappings),
            'runtime_modules':len(runtime),'runtime_lines':sum(r['lines'] for r in runtime),
            'test_files':len(list((ROOT/'test').glob('test_*.py'))),
            'files':records,'duplicate_classes':duplicates,'controls':controls,'signal_bindings':bindings}
    (OUT/'structure_plugin.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    summary={k:v for k,v in result.items() if k not in {'files','controls','signal_bindings'}}
    print(json.dumps(summary,ensure_ascii=True,indent=2))


if __name__=='__main__':
    main()
