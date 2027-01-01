
# Locate the kit and shared test fixtures after moving into tests/.
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parents[2]
_dirs = [str(_root / _d) for _d in ['', 'printer', 'slicer', 'tests/printer', 'tests/slicer', 'tests/cad', 'tests/agent', 'tests/kit']]
_sys.path.extend(_d for _d in _dirs if _d not in _sys.path)
del _sys, _Path, _root, _dirs
import os, sys, io, base64, json, tempfile, time, unittest, subprocess
from unittest.mock import patch
from pathlib import Path
from PIL import Image, ImageDraw
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent, ImageContent
import print_vision as v
import u1_camera as camera
import fabrication

G=b'G90\nM83\nT0\n;LAYER_CHANGE\nG1 X50 Y50 Z0.2\nG1 X180 Y50 E3\nG1 Y180 E2\n'

def picture(offset):
    im=Image.new('RGB',(960,540),'gray')
    ImageDraw.Draw(im).rectangle((100+offset,100,200+offset,200),fill='white')
    buf=io.BytesIO(); im.save(buf,'JPEG');return buf.getvalue()

class Vision(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name).resolve()
        env=patch.dict(os.environ,{'SNAPPY_VISION_DIR':str(self.d)})
        env.start();self.addCleanup(env.stop)
        self.assertNotIn('get_camera_snapshot',fabrication.tools())
        v.setup('demo',capacity=3,gcode=G,projection=[3,0,0,0,0,2,0,0,0,0,0,1])
        self.now=time.time()
    def add(self,n,state='printing',source='archive'):
        return v.ingest('demo',picture(20*n),captured=self.now+n-5,layer=1,state=state,source=source)
    def test_private_boundary(self):
        for key in ('SNAPPY_OUTPUT', 'SNAPPY_HISTORY_DIR'):
            for path in (self.d, self.d.parent, self.d/'nested'):
                with patch.dict(os.environ, {key: str(path)}):
                    self.assertNotIn('get_camera_snapshot', fabrication.tools())
        (self.d/'.git').mkdir()
        self.assertNotIn('get_camera_snapshot', fabrication.tools())

    def test_window(self):
        for n in range(4): self.add(n)
        self.assertFalse((self.d/'1.jpg').exists())
        self.assertEqual(len(v.get_print_frames('demo')['frames']),3)
        with self.assertRaises(ValueError):v.get_print_frames('demo',[1])
        with self.assertRaises(ValueError):v.get_print_frames('other')
        with self.assertRaises(ValueError):v.get_layer_reference('demo',2,3)
        self.assertEqual(v.get_completed_print_evidence('demo')['status'],'no_completed_frame')
        self.assertEqual(v.get_camera_snapshot('demo')['status'],'not_live')
        self.assertGreater(v.compare_print_frames('demo',2,4)['changed_fraction'],0)
        self.assertEqual(len(v.get_failure_timeline('demo',3)['sampled']),2)
        (self.d/'4.jpg').write_bytes(picture(0))
        with self.assertRaises(ValueError):v.get_print_frames('demo',[4])
    def test_freshness(self):
        self.add(2,source='camera')
        self.assertEqual(v.get_camera_snapshot('demo')['status'],'fresh')
        with patch.object(v.time,'time',return_value=self.now+20):
            self.assertFalse(v.get_camera_snapshot('demo')['images_jpeg'])
        with self.assertRaises(ValueError): self.add(1)
        with self.assertRaises(ValueError): v.ingest('demo',b'bad',captured=self.now,layer=1,state='paused')
    def test_run_change(self):
        with patch.object(camera,'address',return_value='demo'),patch.object(camera,'_job',side_effect=[('demo','printing',1),('other','printing',1)]),patch.object(camera,'_shot',return_value=(picture(0),self.now)):
            with self.assertRaises(ValueError):camera.capture()
        self.assertFalse(v.get_print_frames('demo')['frames'])
    async def test_stdio(self):
        self.add(0);self.add(1,'complete')
        server=StdioServerParameters(command=sys.executable,args=[str((Path(__file__).resolve().parents[2] / 'snappy_mcp.py'))],env={'SNAPPY_VISION_DIR':str(self.d),'PATH':os.environ['PATH']})
        async with stdio_client(server) as (r,w),ClientSession(r,w) as c:
            await c.initialize()
            names={t.name for t in (await c.list_tools()).tools}
            self.assertTrue({fn.__name__ for fn in v.OPERATIONS}<=names)
            for name,args,count in [('get_camera_snapshot',{},0),('get_print_frames',{'ids':[1,2]},2),('get_failure_timeline',{'incident':1},1),('get_completed_print_evidence',{},1),('compare_print_frames',{'before':1,'after':2},3),('get_layer_reference',{'layer':1,'frame_id':1},3)]:
                args={**args,'run':'demo'}
                raw=json.loads(subprocess.check_output([sys.executable,'fabrication.py',name,json.dumps(args)]))
                images=raw.pop('images_jpeg');self.assertEqual(len(images),count)
                parts=(await c.call_tool(name,args)).content
                assert isinstance(parts[0],TextContent)
                got=json.loads(parts[0].text)
                raw.pop('age_s',None);got.pop('age_s',None)
                self.assertEqual(raw,got)
                for img,encoded in zip(parts[1:],images,strict=True):
                    assert isinstance(img,ImageContent)
                    self.assertEqual(img.data,encoded)
                    Image.open(io.BytesIO(base64.b64decode(encoded))).verify()
            for args in [{'run':'other'},{'run':'demo','url':'bad'},{'run':'demo','ids':['1']}]:
                self.assertTrue((await c.call_tool('get_print_frames',args)).model_dump(by_alias=True)['isError'])
