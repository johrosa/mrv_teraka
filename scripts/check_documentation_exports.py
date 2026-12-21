"""Check delivery document integrity, required headings and PDF page bounds."""
import importlib.util
import argparse
import json
from pathlib import Path
import re
import subprocess
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('export_docs', ROOT/'scripts/export_documentation.py')
export = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export)
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--client', action='store_true')
args = parser.parse_args()
OUT = ROOT/'docs/livraison'/('client' if args.client else '')
WORK = ROOT/'dist/documentation/qa-final'
WORK.mkdir(parents=True, exist_ok=True)


def normalized(value):
    value = unicodedata.normalize('NFKC', value).replace('’', "'").replace('‘', "'")
    return re.sub(r'\s+', ' ', value).strip()


results = []
for source, stem, *_ in export.DOCS:
    docx, pdf = OUT/(stem+'.docx'), OUT/(stem+'.pdf')
    with zipfile.ZipFile(docx) as archive:
        integrity = archive.testzip() is None
        has_document = 'word/document.xml' in archive.namelist()
        title_xml = archive.read('word/document.xml').decode('utf-8')
        client_cover = not args.client or ('Édition client' in title_xml and
                                          'remis pour examen et réception' in title_xml)
    text = subprocess.check_output(['pdftotext', '-layout', str(pdf), '-'], encoding='utf-8')
    (WORK/(stem+'.txt')).write_text(text, encoding='utf-8')
    headings = [line[3:] for line in source.read_text(encoding='utf-8-sig').splitlines()
                if line.startswith('## ')]
    missing = [h for h in headings if normalized(h) not in normalized(text)]
    bbox = subprocess.check_output(['pdftotext', '-bbox', str(pdf), '-'])
    tree = ET.fromstring(bbox)
    overflow = []
    for n, page in enumerate(tree.findall('.//{*}page'), 1):
        width, height = float(page.attrib['width']), float(page.attrib['height'])
        for word in page.findall('.//{*}word'):
            box = {k: float(word.attrib[k]) for k in ['xMin', 'yMin', 'xMax', 'yMax']}
            if box['xMin'] < 10 or box['xMax'] > width-10 or box['yMin'] < 8 or box['yMax'] > height-8:
                overflow.append(dict(page=n, text=word.text, box=box))
    results.append(dict(document=stem, status='PASS' if integrity and has_document and client_cover and not missing and not overflow else 'FAIL',
                        word_integrity=integrity and has_document,
                        client_cover=client_cover,
                        headings_checked=len(headings), missing_headings=missing,
                        overflow=overflow))
(OUT/'preuves/qualite_documents.json').write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding='utf-8')
print(json.dumps(results, ensure_ascii=True))
raise SystemExit(0 if all(r['status']=='PASS' for r in results) else 1)
