"""Local stdio only. No slicer configuration or hardware capabilities."""
import json, os, re, subprocess, sys, tempfile, unicodedata
from pathlib import Path
from mcp.server.fastmcp import FastMCP, Image

server = FastMCP("Agent Snappy")
root = Path(__file__).resolve().parent

from pydantic import BaseModel, ConfigDict

class Design(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: str

@server.tool()
def design_first_snow(design: Design) -> list:
    """Create four STL parts and return a plate render. Name appears in QR; use a demo name unless sharing is authorized. Never prints."""
    name = unicodedata.normalize('NFC', design.name.strip())
    if not re.fullmatch(r"[\w][\w '’-]{0,19}", name) or len(name.encode()) > 40:
        raise ValueError('Use a short name, letters, numbers, spaces, apostrophes or hyphens.')
    base = Path(os.environ.get('SNAPPY_OUTPUT', Path.home() / 'SnappyDesigns')).expanduser().resolve()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    job = Path(tempfile.mkdtemp(prefix='snow-', dir=base)) / 'job'
    result = subprocess.run([sys.executable, str(root/'snappy.py'), '--name',name,'--out',str(job)], cwd=root, capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError('Design failed. Check recipe dependencies and Node locally.')
    receipt = json.loads((job/'Result.json').read_text())
    folder = job/'design'
    parts = [folder/(s+'.stl') for s in ('base','accent','dark','earrings')]
    if receipt['stage'] != 'designed' or receipt['printer_contact'] is not False or receipt['print_authorized'] is not False or not all(p.stat().st_size > 84 for p in parts):
        raise RuntimeError('Incomplete design')
    return [json.dumps(dict(receipt, files=list(map(str,parts)))), Image(path=str(folder/'Plate.png'))]

if __name__ == '__main__':
    server.run(transport='stdio')
