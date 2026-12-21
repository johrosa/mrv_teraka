"""Build the Teraka delivery documents with Pandoc, python-docx and LibreOffice.

Run from mrv_teraka: python scripts/export_documentation.py
Dependencies: pandoc, python-docx, Pillow, LibreOffice; Poppler for verification.
Only document files are generated. No application or database command is run.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import zipfile

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT.parent / 'backend_django'
BUILD = ROOT / 'dist' / 'documentation'
GREEN = '24543D'
LIGHT = 'EEF4EF'
DOCS = [
    (ROOT / 'docs/MANUEL_UTILISATEUR_PLATEFORME.md',
     'Manuel_Utilisateur_Plateforme_Teraka_v1_4', 'Manuel utilisateur',
     'Installation · Parcours utilisateur · Collecte · Validation', '1.4'),
    (BACKEND / 'docs/RAPPORT_DEVELOPPEMENT_PLATEFORME.md',
     'Rapport_Developpement_Plateforme_Teraka', 'Rapport de développement',
     'Périmètre livré · Développements · Vérifications · Maintenance', '1.1'),
    (BACKEND / 'docs/GUIDE_MIGRATIONS_BASE_DONNEES.md',
     'Guide_Migrations_Base_Donnees_Teraka', 'Guide des migrations et bases de données',
     'Sauvegarder · Migrer · Restaurer · Changer de base', '1.1'),
    (ROOT / 'docs/RAPPORT_LIVRAISON_PLUGIN_MRV_TERAKA.md',
     'Rapport_Livraison_Plugin_MRV_Teraka', 'Rapport de livraison du plugin',
     'Structure · Parcours · Vérifications · Réserves', '1.1'),
    (BACKEND / 'docs/DAT_PLATEFORME_TERAKA.md',
     'DAT_Plateforme_Teraka', 'Dossier d’architecture technique',
     'Composants · Flux · Données · Déploiement', '1.1'),
    (BACKEND / 'docs/MANUEL_DEPLOIEMENT_TERAKA.md',
     'Manuel_Deploiement_Teraka', 'Manuel de déploiement',
     'Préparer · Installer · Migrer · Vérifier · Revenir en arrière', '1.1'),
    (BACKEND / 'docs/MANUEL_EXPLOITATION_ADMINISTRATION_TERAKA.md',
     'Manuel_Exploitation_Administration_Teraka', 'Manuel d’exploitation et d’administration',
     'Services · Comptes · Sauvegardes · Incidents', '1.1'),
    (BACKEND / 'docs/DOSSIER_FONCTIONNEL_TERAKA.md',
     'Dossier_Fonctionnel_Teraka', 'Dossier fonctionnel',
     'Acteurs · Parcours · Règles · Réception', '1.1'),
    (BACKEND / 'docs/DOSSIER_SECURITE_TERAKA.md',
     'Dossier_Securite_Teraka', 'Dossier de sécurité',
     'Accès · Risques · Contrôles exécutés · Mesures', '1.1'),
    (BACKEND / 'docs/CAHIER_RECETTE_TERAKA.md',
     'Cahier_Recette_Teraka', 'Cahier de recette et résultats',
     'Essais exécutés · Preuves · Anomalies · Réserves', '1.1'),
    (BACKEND / 'docs/DOSSIER_LIVRAISON_CLIENT_TERAKA.md',
     'Dossier_Livraison_Client_Teraka', 'Dossier de livraison client',
     'Bordereau · État livré · Responsabilités · Réception', '1.0'),
]

DOC_IDS = ['TER-MU-01', 'TER-DEV-01', 'TER-MIG-01', 'TER-PLG-01',
           'TER-DAT-01', 'TER-DEP-01', 'TER-EXP-01', 'TER-FON-01',
           'TER-SEC-01', 'TER-REC-01', 'TER-LIV-01']


def run(args, timeout=180):
    result = subprocess.run([str(a) for a in args], capture_output=True,
                            text=True, encoding='utf-8', errors='replace',
                            timeout=timeout,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError(f'{args[0]} exited {result.returncode}: '
                           f'{result.stdout}\n{result.stderr}')
    return result.stdout.strip()


def field(paragraph, instruction):
    element = OxmlElement('w:fldSimple')
    element.set(qn('w:instr'), instruction)
    paragraph._p.append(element)


def shade(cell, fill):
    shd = OxmlElement('w:shd')
    shd.set(qn('w:fill'), fill)
    cell._tc.get_or_add_tcPr().append(shd)


def reference(path):
    # Keep Pandoc's full style/numbering definitions: a blank python-docx
    # template drops the list and table styles used by the DOCX writer.
    result = subprocess.run(['pandoc', '--print-default-data-file', 'reference.docx'],
                            capture_output=True, check=True)
    path.write_bytes(result.stdout)
    doc = Document(path)
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.top_margin, section.bottom_margin = Cm(1.9), Cm(1.8)
    section.left_margin, section.right_margin = Cm(1.8), Cm(1.8)
    section.header_distance, section.footer_distance = Cm(0.8), Cm(0.8)
    normal = doc.styles['Normal']
    normal.font.name, normal.font.size = 'Calibri', Pt(10)
    normal.font.color.rgb = RGBColor.from_string('25312C')
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.1
    for name in ['Body Text', 'First Paragraph']:
        if name not in doc.styles:
            doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        doc.styles[name].base_style = normal
    for level, size in [(1, 18), (2, 13), (3, 11)]:
        style = doc.styles[f'Heading {level}']
        style.font.name, style.font.size = 'Calibri', Pt(size)
        style.font.color.rgb = RGBColor.from_string(GREEN)
        style.paragraph_format.space_before = Pt(16 if level == 1 else 10)
        style.paragraph_format.space_after = Pt(6)
        style.paragraph_format.keep_with_next = True
    for name in ['Source Code', 'Code Block']:
        if name not in doc.styles:
            doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        style = doc.styles[name]
        style.font.name, style.font.size = 'Consolas', Pt(7.5)
        style.paragraph_format.line_spacing = 1.0
        style.paragraph_format.space_before = Pt(4)
        style.paragraph_format.space_after = Pt(6)
        style.paragraph_format.keep_together = False
        shd = OxmlElement('w:shd')
        shd.set(qn('w:fill'), 'F1F3F2')
        style.element.get_or_add_pPr().append(shd)
    for name in ['Caption', 'Image Caption']:
        if name not in doc.styles:
            doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        style = doc.styles[name]
        style.font.name, style.font.size = 'Calibri', Pt(9)
        style.font.italic = True
        style.font.color.rgb = RGBColor.from_string('55645B')
        style.paragraph_format.space_after = Pt(10)
    doc.save(path)


def architecture(path):
    canvas = Image.new('RGB', (1560, 660), 'white')
    draw = ImageDraw.Draw(canvas)
    font_path = Path('C:/Windows/Fonts/calibri.ttf')
    font = ImageFont.truetype(str(font_path), 27) if font_path.exists() else ImageFont.load_default()
    boxes = {
        'web': (40, 60, 430, 165, 'Navigateur\nProfil et administration'),
        'qgis': (40, 270, 430, 375, 'QGIS\nPlugin MRV Teraka'),
        'mergin': (40, 500, 430, 605, 'Mergin Maps\nProjet terrain et mobile'),
        'django': (600, 160, 975, 280, 'Django\nConnexion, web et proxy'),
        'pgrst': (600, 365, 975, 475, 'PostgREST\nAPI et rôles du JWT'),
        'db': (1160, 250, 1520, 405, 'PostgreSQL / PostGIS\nDonnées, droits et audit'),
    }
    for x0, y0, x1, y1, text in boxes.values():
        draw.rounded_rectangle((x0, y0, x1, y1), radius=18, fill='#eef4ef', outline='#24543d', width=3)
        bb = draw.multiline_textbbox((0, 0), text, font=font, align='center')
        draw.multiline_text(((x0+x1-bb[2])/2, (y0+y1-(bb[3]-bb[1]))/2-5), text,
                            font=font, fill='#24543d', align='center')
    def arrow(points):
        draw.line(points, fill='#61856b', width=5)
        x,y=points[-1]; px,py=points[-2]
        if x != px:
            sign=1 if x>px else -1
            draw.polygon([(x,y),(x-sign*17,y-10),(x-sign*17,y+10)],fill='#61856b')
        else:
            sign=1 if y>py else -1
            draw.polygon([(x,y),(x-10,y-sign*17),(x+10,y-sign*17)],fill='#61856b')
    arrow([(430,112),(520,112),(520,210),(600,210)])
    arrow([(430,320),(515,320),(515,250),(600,250)])
    arrow([(230,500),(230,375)])
    arrow([(790,280),(790,365)])
    arrow([(975,420),(1070,420),(1070,370),(1160,370)])
    arrow([(975,210),(1070,210),(1070,285),(1160,285)])
    canvas.save(path)


def rewrite_link_target(target):
    for source, stem, *_ in DOCS:
        if target.split('#')[0].endswith(source.name):
            return stem + '.pdf'
    if target.endswith('MANUEL_UTILISATION_COMPLET.md'):
        return 'Sources/mrv_teraka/docs/MANUEL_UTILISATION_COMPLET.md'
    if target.startswith('livraison/preuves/'):
        return target.removeprefix('livraison/')
    if target=='assets/interface_actuelle/captures.json':
        return 'preuves/captures.json'
    if target=='assets/interface_actuelle/README.md':
        return 'preuves/CAPTURES_README.md'
    return target


def prepare(source, temp):
    text = source.read_text(encoding='utf-8')
    text = re.sub(r'^# .+\n+', '', text, count=1)
    text = re.sub(r'^## ', '# ', text, flags=re.M)
    text = re.sub(r'^### ', '## ', text, flags=re.M)
    text = re.sub(r'^#### ', '### ', text, flags=re.M)
    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)',
                  lambda m: '['+m[1]+']('+rewrite_link_target(m[2])+')', text)
    text = re.sub(r'```mermaid\n.*?```',
                  '![Architecture générale de la plateforme Teraka](architecture.png){width=16.8cm}',
                  text, flags=re.S)
    # The reference manual has one schema diagram, rendered instead of exposing Mermaid code.
    text = re.sub(r'!\[([^\]]+)\]\((assets/[^)]+)\)',
                  lambda m: '!['+m[1]+']('+str((source.parent/m[2]).resolve()).replace('\\','/')+')', text)
    # Every example is preserved verbatim; only typographic task boxes change.
    text = re.sub(r'^- \[ \] ', '- ☐ ', text, flags=re.M)
    temp.write_text(text, encoding='utf-8')


def finish_docx(path, title, subtitle, version, client=False, reference_id=''):
    doc = Document(path)
    doc.core_properties.title = title + ' — Plateforme Teraka'
    doc.core_properties.author = 'iTeraka'
    doc.core_properties.subject = subtitle
    doc.core_properties.language = 'fr-FR'
    headings = [p for p in doc.paragraphs if p.style.name == 'Heading 1']
    for i,p in enumerate(headings,1):
        start=OxmlElement('w:bookmarkStart')
        start.set(qn('w:id'),str(20000+i))
        start.set(qn('w:name'),f'teraka_section_{i}')
        end=OxmlElement('w:bookmarkEnd')
        end.set(qn('w:id'),str(20000+i))
        p._p.insert(0,start)
        p._p.append(end)
    first = doc.element.body[0]
    def before(text='', style=None):
        p = doc.add_paragraph(text, style)
        first.addprevious(p._p)
        return p
    before('TERAKA').runs[0].font.size = Pt(26)
    p=before('PLATEFORME DE SUIVI ET DE COLLECTE')
    p.runs[0].font.color.rgb=RGBColor.from_string(GREEN)
    p.runs[0].font.size=Pt(10)
    p=before()
    p.paragraph_format.space_after=Pt(50)
    p=before(title)
    p.paragraph_format.space_after=Pt(20)
    for run_ in p.runs:
        run_.font.size=Pt(30)
        run_.bold=True
        run_.font.color.rgb=RGBColor.from_string(GREEN)
    p=before(subtitle)
    p.runs[0].font.size=Pt(14)
    p.paragraph_format.space_after=Pt(60)
    before('QGIS · Mergin Maps · Espace Teraka' if title == 'Manuel utilisateur'
           else 'QGIS · Mergin Maps · Django · PostgreSQL / PostGIS')
    before(f'Édition du 7 décembre 2026  |  Version {version}')
    before('iTeraka — Documentation de la plateforme')
    if client:
        before(f'Référence : {reference_id}  |  Édition client')
        before('Émetteur : iTeraka  |  Destinataire : équipe cliente Teraka')
        before('Statut : remis pour examen et réception')
        before('Diffusion : client et équipes habilitées')
    if title == 'Manuel utilisateur':
        before('Édition destinée aux utilisateurs finaux — parcours pas à pas.')
        before('Captures des écrans actuels avec données de démonstration.')
    before().add_run().add_break(WD_BREAK.PAGE)

    # An explicit linked contents page with native PAGEREF fields works both
    # in Word and headless LibreOffice, which does not populate an empty TOC.
    p=before('Sommaire')
    p.runs[0].font.size=Pt(20)
    p.runs[0].font.color.rgb=RGBColor.from_string(GREEN)
    for i,heading in enumerate(headings,1):
        p=before()
        p.paragraph_format.space_after=Pt(10)
        p.paragraph_format.tab_stops.add_tab_stop(Cm(16.8),WD_TAB_ALIGNMENT.RIGHT)
        link=OxmlElement('w:hyperlink')
        link.set(qn('w:anchor'),f'teraka_section_{i}')
        r=OxmlElement('w:r')
        t=OxmlElement('w:t')
        t.text=heading.text
        r.append(t)
        link.append(r)
        p._p.append(link)
        p.add_run('\t')
        field(p,f'PAGEREF teraka_section_{i} \\h')
    before().add_run().add_break(WD_BREAK.PAGE)
    update=OxmlElement('w:updateFields')
    update.set(qn('w:val'),'true')
    doc.settings.element.append(update)

    for section in doc.sections:
        section.different_first_page_header_footer=True
        p=section.header.paragraphs[0]
        p.text='TERAKA  |  '+title
        for run_ in p.runs:
            run_.font.size=Pt(8)
            run_.font.color.rgb=RGBColor.from_string('6B7D70')
        p=section.footer.paragraphs[0]
        p.alignment=WD_ALIGN_PARAGRAPH.RIGHT
        p.add_run('iTeraka  •  7 décembre 2026     |     ')
        field(p,'PAGE')
        p.add_run(' / ')
        field(p,'NUMPAGES')
        for run_ in p.runs:
            run_.font.size=Pt(8)
    for table in doc.tables:
        table.alignment=WD_TABLE_ALIGNMENT.CENTER
        table.autofit=False
        widths=[17.4/len(table.columns)]*len(table.columns)
        headers=[cell.text.strip() for cell in table.rows[0].cells]
        if client and len(headers)>=3 and headers[0] in {'ID','Référence'}:
            weights={'ID':0.6,'Référence':1.1,'Document':3.7,
                     'Destinataire principal':2.7,'Version':0.7,
                     'État et réserve':2.5,'Critère de clôture':3.4,
                     'Fonction concernée':2.4}
            values=[weights.get(h,2.8) for h in headers]
            widths=[17.4*v/sum(values) for v in values]
        for col,width in zip(table.columns,widths):
            col.width=Cm(width)
        for n,row in enumerate(table.rows):
            if n==0:
                header=OxmlElement('w:tblHeader')
                row._tr.get_or_add_trPr().append(header)
            for cell,width in zip(row.cells,widths):
                cell.width=Cm(width)
                cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
                if n==0:
                    shade(cell,GREEN)
                elif n%2:
                    shade(cell,'F2F6F3')
                for p in cell.paragraphs:
                    p.paragraph_format.space_after=Pt(4)
                    p.paragraph_format.space_before=Pt(4)
                    p.paragraph_format.keep_with_next=False
                    for run_ in p.runs:
                        run_.font.size=Pt(8.5)
                        if n==0:
                            run_.bold=True
                            run_.font.color.rgb=RGBColor(255,255,255)
    for p in doc.paragraphs:
        if p._p.xpath('.//w:drawing'):
            p.alignment=WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.keep_with_next=True
    doc.save(path)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT/'docs/livraison')
    parser.add_argument('--manual-only', action='store_true',
                        help='Refresh the end-user manual and archive, preserving the technical documents.')
    parser.add_argument('--delivery-update', action='store_true',
                        help='Refresh the current manual and plugin delivery report; preserve the platform documents.')
    parser.add_argument('--dossier-update', action='store_true',
                        help='Generate the six technical, functional, security and acceptance documents.')
    parser.add_argument('--archive-only', action='store_true',
                        help='Rebuild the manifest and archive from existing exports without touching open Word files.')
    parser.add_argument('--client', action='store_true',
                        help='Build the complete client edition with curated acceptance evidence.')
    parser.add_argument('--soffice', type=Path,
                        default=Path('C:/Program Files/LibreOffice/program/soffice.com'))
    args=parser.parse_args()
    out=(args.output/'client' if args.client and args.output==ROOT/'docs/livraison'
         else args.output).resolve()
    out.mkdir(parents=True,exist_ok=True)
    BUILD.mkdir(parents=True,exist_ok=True)
    if not shutil.which('pandoc'):
        raise RuntimeError('Pandoc is required.')
    if not args.soffice.exists():
        raise RuntimeError('LibreOffice is required; set --soffice.')
    ref=BUILD/'reference.docx'
    reference(ref)
    architecture(BUILD/'architecture.png')
    outputs=[]
    selected=[] if args.archive_only else [DOCS[-1],*DOCS[:-1]] if args.client else DOCS[4:10] if args.dossier_update else [DOCS[0],DOCS[3]] if args.delivery_update else DOCS[:1] if args.manual_only else DOCS
    for source,stem,title,subtitle,version in selected:
        md=BUILD/(stem+'.md')
        prepare(source,md)
        docx=out/(stem+'.docx')
        run(['pandoc',md,'--from=markdown+implicit_figures','--to=docx',
             '--reference-doc',ref,'--resource-path',BUILD,'--metadata=lang:fr-FR',
             '--standalone','--output',docx])
        finish_docx(docx,title,subtitle,version,args.client,DOC_IDS[DOCS.index((source,stem,title,subtitle,version))])
        outputs.append(docx)
        print('Word:',docx.name,flush=True)
    profile=(BUILD/'libreoffice-profile').as_uri()
    if outputs:
        result=run([args.soffice,f'-env:UserInstallation={profile}','--headless',
                    '--convert-to','pdf:writer_pdf_Export','--outdir',out,*outputs],timeout=240)
        print(result,flush=True)
    for path in outputs:
        if not path.with_suffix('.pdf').is_file():
            raise RuntimeError('Missing PDF: '+path.stem)
    all_outputs=[out/(stem+'.docx') for _,stem,*_ in DOCS
                 if (out/(stem+'.docx')).is_file() and (out/(stem+'.pdf')).is_file()]
    if args.client:
        all_outputs.sort(key=lambda p: p.stem!='Dossier_Livraison_Client_Teraka')
        if len(all_outputs)!=len(DOCS):
            raise RuntimeError('Client handover requires all eleven Word/PDF pairs.')
    manifest={'edition':'2026-12-07','audience':'client' if args.client else 'internal',
              'acceptance_status':'submitted_for_review','files':[]}
    for path in all_outputs:
        pdf=path.with_suffix('.pdf')
        summary=run(['pdfinfo',pdf]) if shutil.which('pdfinfo') else ''
        pages=re.search(r'^Pages:\s+(\d+)',summary,re.M)
        entry=next(d for d in DOCS if d[1]==path.stem)
        manifest['files'].append({'reference':DOC_IDS[DOCS.index(entry)],
                                  'version':entry[-1],'word':path.name,'pdf':pdf.name,
                                  'pages':int(pages[1]) if pages else None})
    (out/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    client_proofs=[]
    if args.client:
        from preparer_livraison_client import prepare_client_package
        client_proofs=prepare_client_package(out,DOCS,manifest)
    archive=out/('Dossier_Livraison_Client_Teraka_Word_PDF.zip' if args.client
                 else 'Documentation_Plateforme_Teraka_Word_PDF.zip')
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
        for path in all_outputs:
            z.write(path,path.name)
            z.write(path.with_suffix('.pdf'),path.with_suffix('.pdf').name)
        z.write(out/'manifest.json','manifest.json')
        for source,*_ in DOCS:
            target='Sources/'+source.relative_to(ROOT.parent).as_posix()
            if args.client:
                body=source.read_text(encoding='utf-8-sig')
                body=body.replace('](livraison/preuves/','](../../../preuves/')
                z.writestr(target,body)
            else:
                z.write(source,target)
        if not args.client:
            detail=ROOT/'docs/MANUEL_UTILISATION_COMPLET.md'
            z.write(detail,'Sources/mrv_teraka/docs/'+detail.name)
        for extra in ['README.md', 'PRODUCTION_SANS_HTTPS.md']:
            if args.client and extra=='README.md':
                continue
            path=BACKEND/'docs'/extra
            if path.is_file():
                z.write(path,'Sources/backend_django/docs/'+extra)
        asset_root=ROOT/'docs/assets/interface_actuelle' if args.client else ROOT/'docs/assets'
        for asset in asset_root.rglob('*'):
            if asset.is_file() and asset.suffix.lower() in {'.png','.json','.md'}:
                target='Sources/'+asset.relative_to(ROOT.parent).as_posix()
                if args.client and asset.suffix.lower() in {'.json','.md'}:
                    from preparer_livraison_client import expurgate
                    z.writestr(target,expurgate(asset.read_text(encoding='utf-8-sig')))
                else:
                    z.write(asset,target)
        for proof in client_proofs if args.client else (out/'preuves').glob('*'):
            if proof.is_file():
                z.write(proof,'preuves/'+proof.name)
        readme=out/'README.md'
        if readme.exists():
            z.write(readme,'README.md')
    print(json.dumps(manifest,ensure_ascii=False),flush=True)
    print('Archive:',archive,flush=True)


if __name__=='__main__':
    main()
