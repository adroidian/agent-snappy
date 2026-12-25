"""Host-fed camera evidence. No URLs, paths, printer commands or retention changes from agents."""
import base64, hashlib, io, json, os, re, stat, tempfile, time
from contextlib import contextmanager
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageOps


def require(ok):
    if not ok:
        raise ValueError('Invalid or unavailable camera evidence')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def decode(data):
    require(0 < len(data) <= 4000000)
    with Image.open(io.BytesIO(data), formats=['JPEG','PNG']) as im:
        require(64 <= im.width <= 4096 and 64 <= im.height <= 4096 and im.width*im.height <= 10000000 and not getattr(im,'is_animated',False))
        image = ImageOps.exif_transpose(im).convert('RGB')
        image.info.clear()
        return image


def jpeg(im):
    out = io.BytesIO()
    im.save(out, 'JPEG', quality=91)
    return out.getvalue()


def root():
    from fabrication import workspace
    d = Path(os.environ['SNAPPY_VISION_DIR'])
    require(d.is_absolute() and d.resolve(strict=True)==d and d.is_dir() and d.stat().st_uid==os.getuid() and not d.stat().st_mode & 0o077)
    stores = [workspace(), Path(__file__).resolve().parent]
    if os.getenv('SNAPPY_HISTORY_DIR'):
        stores.append(Path(os.environ['SNAPPY_HISTORY_DIR']).resolve())
    require(not any(d.is_relative_to(p) or p.is_relative_to(d) for p in stores))
    require(not any((p / '.git').exists() for p in (d, *d.parents)))
    return d


def put(d, name, data):
    with tempfile.NamedTemporaryFile(dir=d, delete=False) as f:
        f.write(data)
    os.replace(f.name, d/name)


def read(d, name, limit):
    require(re.fullmatch(r'[a-z0-9_.-]+',name))
    p = d/name
    require(stat.S_ISREG(p.lstat().st_mode) and p.stat().st_size<=limit)
    with p.open('rb') as f:
        data = f.read(limit+1)
    require(len(data)<=limit)
    return data


@contextmanager
def lock(d, exclusive=False):
    import fcntl
    fd = os.open(d, os.O_DIRECTORY|os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def setup(run, *, gcode=None, projection=None, capacity=24, recorder=None):
    """Host only. One fresh private directory per printer, attempt and camera viewpoint."""
    d = root()
    with lock(d, True):
        require(not any(d.iterdir()) and re.fullmatch('[A-Za-z0-9_-]{1,80}',run) and type(capacity) is int and 3<=capacity<=96)
        if projection is not None:
            require(len(projection)==12 and all(type(x) in (float,int) and np.isfinite(x) for x in projection))
        if gcode is not None:
            require(0<len(gcode)<=64*1024*1024)
            put(d,'slice.gcode',gcode)
        meta=dict(run=run, capacity=capacity, projection=projection, slice_sha256=digest(gcode) if gcode else None, frames=[])
        if recorder is not None:
            meta['recorder']=recorder
        put(d,'index.json',json.dumps(meta,allow_nan=False).encode())


def index(d):
    return json.loads(read(d,'index.json',131072))


def ingest(run, data, *, captured, layer, state, source='archive', view=None, producer=None):
    """Host only. Supply capture time, never archive transfer time. Returns the stable frame ID."""
    require(type(captured) in (float,int) and 0<captured<=time.time()+1 and type(layer) is int and 0<=layer<1000000)
    require(state in ('before','printing','paused','failed','cancelled','complete','unknown') and source in ('archive','camera'))
    try:
        im = decode(data)
    except OSError as exc:
        raise ValueError('Invalid frame') from exc
    raw = jpeg(im)
    require(len(raw)<=4000000)
    d=root()
    with lock(d,True):
        m=index(d)
        require(run==m['run'])
        fs=m['frames']
        binding=m.get('recorder',{})
        require(producer==binding.get('producer'))
        if producer:
            require(captured>=binding['start'] and (not fs or fs[-1]['state'] not in ('failed','cancelled','complete')))
            require(not binding.get('end') or captured<=binding['end'] or state in ('failed','cancelled','complete'))
            if source=='camera':
                require(0<=time.time()-captured<=10)
        if fs:
            require(captured>fs[-1]['captured'] and list(im.size)==fs[-1]['size'])
        n=fs[-1]['id']+1 if fs else 1
        gray=np.asarray(im.convert('L').resize((160,90)))
        warnings=[]
        if (gray<32).mean()>.40:
            warnings.append('large_dark_area')
        if (gray>245).mean()>.04:
            warnings.append('possible_glare')
        if float(gray.std())<12:
            warnings.append('low_contrast')
        if fs and fs[-1]['sha256']==digest(raw):
            warnings.append('identical_to_previous')
        rec=dict(id=n,captured=captured,layer=layer,state=state,source=source,sha256=digest(raw),size=list(im.size),warnings=warnings)
        if view is not None:
            require(type(view) is dict and view.keys() <= {'bed_z_mm','coverage'})
            z=view.get('bed_z_mm')
            require(z is None or (type(z) in (int,float) and -1000<=z<=1000))
            coverage=view.get('coverage','unknown')
            require(coverage in ('unknown','visible','partial','out_of_view'))
            rec.update(bed_z_mm=z, coverage=coverage)
            if coverage in ('partial','out_of_view'):
                warnings.append('limited_bed_view')
        if producer:
            rec['original_sha256']=digest(data)
            if state in ('failed','cancelled','complete'):
                require(not fs or fs[-1]['sha256']!=rec['sha256'])
                machine='completed' if state=='complete' else state
                require(binding['machine'] in ('unknown',machine))
                binding['machine']=machine
        put(d,f'{n}.jpg',raw)
        fs.append(rec)
        old=fs.pop(0) if len(fs)>m['capacity'] else None
        put(d,'index.json',json.dumps(m,allow_nan=False).encode())
        if old:
            (d/f"{old['id']}.jpg").unlink(missing_ok=True)
        return n


def available():
    if os.name!='posix' or not os.getenv('SNAPPY_VISION_DIR'):
        return False
    try:
        return bool(index(root())['run'])
    except (KeyError,OSError,ValueError,TypeError):
        return False


@contextmanager
def session(run):
    d=root()
    with lock(d):
        m=index(d)
        require(run==m['run'])
        yield d,m


def frame(d,r):
    raw=read(d,f"{r['id']}.jpg",4000000)
    require(digest(raw)==r['sha256'])
    im=decode(raw)
    im.thumbnail((960,540))
    return im


def result(m,images=(),**fields):
    return dict(run=m['run'],slice_sha256=m['slice_sha256'],review_only=True,
                images_jpeg=[base64.b64encode(jpeg(im)).decode('ascii') for im in images],**fields)


def get_camera_snapshot(run: str) -> dict:
    """Latest host-fed camera image only if fresh (<=10s). Never wakes or operates hardware."""
    with session(run) as (d,m):
        if not m['frames']:
            return result(m,status='empty')
        r=m['frames'][-1]
        age=time.time()-r['captured']
        if r['source']!='camera' or not 0<=age<=10:
            return result(m,status='not_live',age_s=age)
        return result(m,[frame(d,r)],status='fresh',age_s=age,frame=r)


def get_print_frames(run: str, ids: list[int] | None=None) -> dict:
    """List retained frame IDs or retrieve up to four specific historical frames."""
    with session(run) as (d,m):
        fs={r['id']:r for r in m['frames']}
        if ids is None:
            return result(m,frames=list(fs.values()))
        require(1<=len(ids)<=4 and all(i in fs for i in ids))
        return result(m,[frame(d,fs[i]) for i in ids],frames=[fs[i] for i in ids])


def get_layer_reference(run: str, layer: int, frame_id: int | None=None) -> dict:
    """Expected paths through requested layer, NOT proof of deposition. Optional calibrated projection."""
    from layer_reference import render_reference
    with session(run) as (d,m):
        require(layer>0 and m['slice_sha256'])
        data=read(d,'slice.gcode',64*1024*1024)
        require(digest(data)==m['slice_sha256'])
        im,meta=render_reference(data,layer,projection=m['projection'],size=(960,540))
        images=[im.convert('RGB')]
        if frame_id is not None:
            r=next((r for r in m['frames'] if r['id']==frame_id),None)
            if not r or r['layer']!=layer:
                raise ValueError('Mismatched layer')
            actual=frame(d,r)
            images.append(actual)
            if m['projection'] is not None:
                require(actual.size==images[0].size)
                images.append(Image.blend(actual,images[0],.38))
        return result(m,images,reference=meta,layer=layer,frame_id=frame_id)


def compare_print_frames(run: str, before: int, after: int) -> dict:
    """Return before, after and highlighted change. Motion, normal growth and shadows also count."""
    with session(run) as (d,m):
        fs={r['id']:r for r in m['frames']}
        require(before<after and before in fs and after in fs)
        a,b=[frame(d,fs[i]) for i in (before,after)]
        diff=np.asarray(b,dtype=np.int16)-np.asarray(a,dtype=np.int16)
        shift=np.median(diff,axis=(0,1))
        mask=np.max(np.abs(diff-shift),axis=2)>40
        highlight=b.copy()
        highlight.paste((255,35,100),mask=Image.fromarray((mask*150).astype('uint8')))
        return result(m,[a,b,highlight],frames=[fs[before],fs[after]],changed_fraction=float(mask.mean()),
                      global_rgb_shift=shift.tolist(),large_lighting_change=bool(max(abs(shift))>25),
                      interpretation='Change only, not a defect verdict. Check for occlusion and normal tool motion.')


def overview(d,m,fs):
    require(fs)
    chosen=[fs[int(i)] for i in np.linspace(0,len(fs)-1,min(6,len(fs)))]
    sheet=Image.new('RGB',(960,300*((len(chosen)+1)//2)),'#101820')
    draw=ImageDraw.Draw(sheet)
    for i,r in enumerate(chosen):
        im=frame(d,r)
        im.thumbnail((480,270))
        x,y=(i%2)*480,(i//2)*300
        sheet.paste(im,(x,y))
        draw.text((x+10,y+275),f"Frame {r['id']}   Layer {r['layer'] or '?'}   {r['state']}",fill='white',font_size=16)
    return result(m,[sheet],sampled=chosen,retained_in_window=len(fs),verdict='unreviewed')


def get_failure_timeline(run: str, incident: int | None=None) -> dict:
    """Sample retained history up to an incident ID or latest frame. Never infers cause."""
    with session(run) as (d,m):
        fs=m['frames']
        if incident is not None:
            require(any(r['id']==incident for r in fs))
            fs=[r for r in fs if r['id']<=incident]
        return overview(d,m,fs)


def get_completed_print_evidence(run: str) -> dict:
    """Final contact sheet only if a host-confirmed complete frame exists. Quality remains unknown."""
    with session(run) as (d,m):
        fs=m['frames']
        if not fs or fs[-1]['state']!='complete':
            return result(m,status='no_completed_frame')
        return overview(d,m,fs[-6:])


def get_review_bundle(run: str) -> dict:
    """Private recorder contact sheet and per-piece review draft. No history write or inferred verdict."""
    from recorder_bridge import bundle
    with session(run) as (d,m):
        return bundle(d,m)


OPERATIONS=(get_camera_snapshot,get_print_frames,get_layer_reference,compare_print_frames,get_failure_timeline,get_completed_print_evidence,get_review_bundle)
