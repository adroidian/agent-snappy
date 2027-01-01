"""Local dependency checks. Does not contact a device or read operator files."""
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def diagnose():
    here = Path(__file__).resolve().parent
    packages = {}
    for source in (here/'requirements.txt', here/'recipes/first_snow/requirements.txt'):
        for line in source.read_text().splitlines():
            if '==' not in line:
                continue
            name, pin = line.split('==')
            try:
                actual = metadata.version(name)
            except metadata.PackageNotFoundError:
                actual = None
            packages[name] = {'expected':pin, 'found':actual, 'ok':actual == pin}
    version = None
    if shutil.which('node'):
        try:
            version = subprocess.check_output(['node','--version'], text=True, timeout=4).strip()
        except (OSError, subprocess.SubprocessError):
            pass
    ready = all(x['ok'] for x in packages.values()) and bool(version and version.startswith('v22.')) and sys.version_info[:2] == (3,11)
    return {'matches_reference_environment':ready, 'python':sys.version.split()[0], 'node':version,
            'packages':packages,'printer_contact':False,
            'next':'Run tests/agent/test_mcp_roundtrip.py' if ready else 'Check Python 3.11, Node 22 and requirements.txt against agent.md'}


if __name__ == '__main__':
    report = diagnose()
    print(json.dumps(report, indent=2))
    sys.exit(0 if report['matches_reference_environment'] else 1)
