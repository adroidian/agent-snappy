#!/usr/bin/env python3
"""Real local regression tests. Optional --reference DIR reads canonical STLs."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['recipes/first_snow', '', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.insert(0, _dirs[0])
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import argparse
import html
import re
import urllib.parse
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile

import cv2
import numpy as np
from PIL import Image
import trimesh
import generate

HERE = Path(__file__).resolve().parents[2] / 'recipes' / 'first_snow'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference', type=Path)
    args = parser.parse_args()
    reference = args.reference.resolve() if args.reference else None
    tests = HERE/'tests'
    tests.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix='run-', dir=tests))
    checks = []
    def check(condition, label):
        if not condition:
            raise AssertionError(label)
        checks.append(label)
    original_connect = socket.socket.connect
    def deny_network(*unused, **kwargs):
        raise AssertionError('Python attempted a network connection')
    socket.socket.connect = deny_network
    try:
        jobs = {n:generate.build(n, run/n) for n in ('Winter','Stella')}
        for name, job in jobs.items():
            folder = run/name
            for stem in generate.STEMS:
                mesh = trimesh.load_mesh(folder/(stem+'.stl'))
                check(mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0,
                      name+': '+stem+' reloaded closed positive mesh')
                check(generate.sha(folder/(stem+'.stl')) == job['parts'][stem+'.stl'],
                      name+': '+stem+' manifest hash')
            pair = trimesh.load_mesh(folder/'earrings.stl')
            components = sorted(pair.split(), key=lambda m:m.bounds[0,0])
            check(len(components)==2 and np.isclose(components[1].bounds[0,0]-components[0].bounds[1,0],5,atol=1e-4),
                  name+': two earrings with 5 mm horizontal gap')
            check(np.allclose(pair.bounds[0,[1,2]],[69,0]) and np.isclose(pair.extents[2],1.6),
                  name+': pair registered at Y=69 Z=0 thickness 1.6 mm')
            base = trimesh.load_mesh(folder/'base.stl')
            check(np.allclose(base.bounds,[[0,0,0],[88,56,1.2]]),name+': card origin and size')
            for stem in ('dark','accent'):
                m=trimesh.load_mesh(folder/(stem+'.stl'))
                check(np.allclose(m.bounds[:,2],[1.2,1.8]) and np.all(m.bounds[:,0]>=0) and
                      m.bounds[1,0]<=88 and m.bounds[1,1]<=56,
                      name+': '+stem+' relief seated on substrate')
            decoded,_,_=cv2.QRCodeDetector().detectAndDecode(cv2.imread(str(folder/'mesh-render.png')))
            check(decoded==job['song'],name+': independent exported-mesh QR decode')
            plate = Image.open(folder/'Plate.png')
            check(plate.size==(1350,1560),name+': Plate.png opens at 1350 x 1560')
            check(generate.sha(folder/'Melody.html')==generate.SOURCE_SHA256,
                  name+': offline melody bytes match pinned original')
            check(('URL='+job['song']) in (folder/'Melody.url').read_text(),name+': melody shortcut matches QR')
            match = re.search(r'href="([^"]+)"', (folder/'Play-melody.html').read_text())
            if match is None:
                raise AssertionError('Offline launcher has no link')
            href=html.unescape(match.group(1))
            check(href==job['offline_melody'] and urllib.parse.parse_qs(href.split('#')[1])['n']==[name],
                  name+': clickable offline launcher preserves name and fragment')
        check(jobs['Winter']['design']!=jobs['Stella']['design'] and
              jobs['Winter']['parts']['earrings.stl']!=jobs['Stella']['parts']['earrings.stl'] and
              jobs['Winter']['parts']['dark.stl']!=jobs['Stella']['parts']['dark.stl'],
              'Names change both snowflake geometry and QR')
        generate.build('Winter',run/'Winter-repeat')
        for p in (run/'Winter').iterdir():
            check(p.read_bytes()==(run/'Winter-repeat'/p.name).read_bytes(), 'Deterministic bytes: '+p.name)
        before={p.name:generate.sha(p) for p in (run/'Winter').iterdir()}
        try:
            generate.build('Winter',run/'Winter')
        except ValueError:
            pass
        else:
            raise AssertionError('Existing output accepted')
        check(before=={p.name:generate.sha(p) for p in (run/'Winter').iterdir()},'Existing output refused without modifications')
        for invalid in ('', 'x'*21, 'line\nbreak', '\x00', '雪'*14):
            try:
                generate.build(invalid,run/'invalid')
            except ValueError:
                pass
            else:
                raise AssertionError('Invalid name accepted')
        check(not (run/'invalid').exists(),'Invalid names rejected before output creation')
        check(generate.normalize('  Cafe\u0301  ')=='Café','NFC and outer whitespace normalization')
        # Relocate the complete source kit; no parent files or browser required.
        relocated=run/'relocated-kit'
        relocated.mkdir()
        for f in ('generate.py','geometry.cjs','card_geometry.py','requirements.txt'):
            shutil.copyfile(HERE/f,relocated/f)
        shutil.copytree(HERE/'assets',relocated/'assets')
        result=subprocess.run([sys.executable,'generate.py','--name','Winter','--out','result'],
                              cwd=relocated, env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'},
                              capture_output=True,text=True,timeout=90)
        check(result.returncode==0,'Relocated standalone CLI completes')
        for stem in generate.STEMS:
            check(generate.sha(relocated/'result'/(stem+'.stl'))==jobs['Winter']['parts'][stem+'.stl'],
                  'Relocation identical: '+stem+'.stl')
        parity={}
        if reference:
            for stem in generate.STEMS:
                filename=stem+'.stl'
                expected=generate.sha(reference/filename)
                actual=generate.sha(run/'Winter'/filename)
                check(expected==actual,'Canonical Winter-RBW byte equality: '+filename)
                parity[filename]=dict(sha256=actual,byte_identical=True)
        report=dict(passed=len(checks),checks=checks,canonical_comparison=parity,
                    python=sys.version.split()[0],node=subprocess.check_output(['node','--version'],text=True).strip(),
                    dependencies={n:importlib.metadata.version(n) for n in ('numpy','trimesh','qrcode','Pillow','opencv-python-headless','scipy')},
                    results_directory=str(run.relative_to(HERE)),
                    offline='Python socket connections denied during in-process generation; Node VM exposes no network APIs.',
                    limitations=['Same host and dependency environment for relocation; no cross-OS test.',
                                 'No slicing, printer contact, physical print, or audible playback test.'])
        (tests/'REPORT.json').write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps(report,indent=2))
    finally:
        socket.socket.connect=original_connect


if __name__=='__main__':
    main()
