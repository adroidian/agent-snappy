
# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import asyncio, base64, io, json, os, sys, tempfile
from pathlib import Path
from PIL import Image
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ImageContent, TextContent, CallToolResult


def text(result: CallToolResult) -> str:
    item = result.content[0]
    assert isinstance(item, TextContent)
    return item.text


async def test():
    with tempfile.TemporaryDirectory() as folder:
        params=StdioServerParameters(command=sys.executable,args=[str((Path(__file__).resolve().parents[2] / 'snappy_mcp.py'))],env={'PATH':os.environ['PATH'],'SNAPPY_OUTPUT':folder})
        async with stdio_client(params) as (r,w), ClientSession(r,w) as client:
            await client.initialize()
            names = {t.name for t in (await client.list_tools()).tools}
            caps = json.loads(text(await client.call_tool('get_capabilities',{})))
            assert set(caps['tools']) == names and 'design_first_snow' in names
            assert not names.intersection({'start_print','stage_print','preflight_print'})
            for bad in ({'name':'../Winter'},{'name':'Winter','print':True}):
                res=await client.call_tool('design_first_snow',{'design':bad})
                assert res.model_dump(by_alias=True)['isError'] and not list(Path(folder).iterdir()), text(res)[:80]
            res=await client.call_tool('design_first_snow',{'design':{'name':'Winter'}})
            assert not res.model_dump(by_alias=True)['isError'], text(res)[:130]
            data = json.loads(text(res))
            preview = res.content[1]
            assert isinstance(preview, ImageContent) and preview.model_dump(by_alias=True)['mimeType'] == 'image/png'
            im = Image.open(io.BytesIO(base64.b64decode(preview.data, validate=True)))
            assert im.format == 'PNG'
            im.verify()
            assert len(data['files'])==4 and all(Path(p).is_file() for p in data['files']) and not data['printer_contact'] and not data['print_authorized']
            print('PASS: handshake, discovery, invalid name, forbidden print flag, Winter, 4 STLs, PNG',im.size,'no printer')

if __name__=='__main__': asyncio.run(test())
