#!/usr/bin/env python3
"""Static sanity checks for a source package when Android SDK isn't installed."""
from pathlib import Path
import re, sys, xml.etree.ElementTree as ET
base=Path(__file__).resolve().parents[1]
res=base/'app/src/main/res'
manifest=base/'app/src/main/AndroidManifest.xml'
files=list(res.rglob('*.xml'))+[manifest]
errors=[]
ids=set(); names={'drawable':set(), 'layout':set(), 'color':set(), 'style':set(), 'string':set(), 'xml':set()}
for f in files:
    try: tree=ET.parse(f)
    except ET.ParseError as e: errors.append(f'INVALID_XML {f}: {e}'); continue
    if f.parent.name == 'layout': names['layout'].add(f.stem)
    elif f.parent.name.startswith('drawable'): names['drawable'].add(f.stem)
    elif f.parent.name.startswith('color'): names['color'].add(f.stem)
    elif f.parent.name == 'xml': names['xml'].add(f.stem)
    if f.parent.name.startswith('values'):
        for item in tree.getroot():
            if item.attrib.get('name'):
                k=item.tag.split('}')[-1]
                if k in names: names[k].add(item.attrib['name'])
    for elem in tree.iter():
        for k,value in elem.attrib.items():
            if value.startswith('@+id/'): ids.add(value[5:])
for f in (res/'drawable-nodpi').glob('*.png'):names['drawable'].add(f.stem)
for f in (res/'drawable').glob('*.xml'):names['drawable'].add(f.stem)
for f in files:
    text=f.read_text(encoding='utf8')
    for tp,key in re.findall(r'@(?:\+)?(drawable|layout|color|style|string|xml|id)/([a-zA-Z0-9_.]+)',text):
        if tp=='id':valid=key in ids
        else:valid=key in names[tp]
        if not valid:errors.append(f'UNKNOWN_REF {tp}/{key} in {f.relative_to(base)}')
java=(base/'app/src/main/java/kr/ac/cbnu/senseloop/MainActivity.java').read_text(encoding='utf8')
for tp,key in re.findall(r'(?<!android\.)R\.(id|layout|drawable)\.([a-zA-Z0-9_]+)',java):
    if (key not in ids) if tp=='id' else (key not in names[tp]):
        errors.append(f'UNKNOWN_JAVA_REF R.{tp}.{key}')
if errors:
    print('\n'.join(errors));sys.exit(1)
print(f'PASS: {len(files)} XML parsed; {len(ids)} view IDs and all referenced resources resolve')
