"""Black-box test: independent CAD model, two revisions, recipe, no hardware."""

# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import asyncio
import base64
import io
import json
import os
from pathlib import Path
from mcp.types import ImageContent, TextContent
import sys
import tempfile

import trimesh
from PIL import Image
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[2]


async def exercise(home):
    work = home/'assets'
    work.mkdir()
    env = dict(PATH=os.environ['PATH'], SNAPPY_OUTPUT=str(work))
    for height in (8,12):
        mesh = trimesh.creation.box(extents=(32,20,height))
        mesh.apply_translation((16,10,height/2))
        mesh.export(work/f'box-{height}.stl')
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT/'snappy_mcp.py')], env=env)
    async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
        await client.initialize()

        async def tool(op, fail=False, image=False, **kwargs):
            result = await client.call_tool(op, kwargs)
            text = result.content[0]
            assert isinstance(text, TextContent), op
            assert bool(result.model_dump(by_alias=True)['isError']) == fail, (op, text.text[:200])
            if fail:
                return {}
            if image:
                preview = result.content[1]
                assert isinstance(preview, ImageContent) and preview.model_dump(by_alias=True)['mimeType'] == 'image/png'
                pic = Image.open(io.BytesIO(base64.b64decode(preview.data, validate=True)))
                assert pic.format == 'PNG' and min(pic.size)>120
                pic.verify()
            return json.loads(text.text)

        names = set((await tool('get_capabilities'))['tools'])
        assert 'start_print' not in names and 'get_printer_status' not in names
        assert (await tool('list_printers'))['printers'] == []
        assert 'first_rain' in await tool('list_recipes')
        outside = home/'other.stl'
        outside.write_bytes((work/'box-8.stl').read_bytes())
        await tool('inspect_model', file='../other.stl', fail=True)
        if os.name == 'posix':
            (work/'linked.stl').symlink_to(outside)
            await tool('render_model', file='linked.stl', fail=True)
        originals = []
        for file in ('box-8.stl','box-12.stl'):
            report = await tool('inspect_model', file=file)
            preview = await tool('render_model', file=file, image=True)
            assert preview['sha256'] == report['sha256']
            originals.append(Path(preview['preview']))
        assert originals[0].read_bytes() != originals[1].read_bytes()
        await tool('slice_model', file=file, execute=True, fail=True)
        await tool('slice_model', file=file, execute='false', fail=True)
        await tool('slice_model', file=file, slot=True, fail=True)
        prepared = await tool('slice_model', file=file)
        assert not prepared['printer_contact'] and Path(prepared['output']).is_dir()
        g = work/'fixture.gcode'
        g.write_text('PRINT_START\nT0\nG1 X1\nPRINT_END\n')
        assert (await tool('inspect_slice', file=g.name))['explicit_tools']==[0]
        ornament = await tool('design_ornament', name='Stella', initial='S', bold=True, image=True)
        assert not ornament['printer_contact'] and ornament['initial'] == 'S'
        await tool('design_ornament', name='Stella', initial='SS', fail=True)
        rain = await tool('run_recipe', recipe='first_rain', name='Ripple', image=True)
        assert not rain['printer_contact'] and Path(rain['files'][0]).exists()
        print('PASS: two independent STL revisions, previews, workspace boundary, dry slice, inventory, First Rain, no printer')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as home:
        asyncio.run(exercise(Path(home)))
