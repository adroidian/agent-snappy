"""Optional trusted host producer. No camera URL, wake or controls exposed over MCP."""
import hashlib, ipaddress, json, os, time
from email.utils import parsedate_to_datetime
from http.client import HTTPConnection
from print_vision import require, ingest, index, root


def _get(ip, path, cap):
    c=HTTPConnection(ip,timeout=5)
    try:
        c.request('GET','/'+path,headers={'Cache-Control':'no-cache'})
        r=c.getresponse()
        require(r.status==200)
        b=r.read(cap+1)
        require(len(b)<=cap)
        return r.headers,b
    finally:
        c.close()


def run_key(ip, j):
    key=json.dumps([ip,j['job_id'],j['start_time'],j['filename']]).encode()
    return hashlib.sha256(key).hexdigest()


def _job(ip):
    def read(path):
        return json.loads(_get(ip,path,256000)[1])['result']
    j=read('server/history/list?limit=1')['jobs'][0]
    s=read('printer/objects/query?print_stats')['status']['print_stats']
    require(j['filename']==s['filename'] and j['job_id'] and j['start_time'])
    state=s['state']
    require((j['status'],state) in [('in_progress','printing'),('printing','printing'),('in_progress','paused'),('paused','paused'),('completed','complete'),('cancelled','cancelled'),('error','error')])
    return run_key(ip,j), ('failed' if state=='error' else state), (s.get('info') or {}).get('current_layer') or 0


def _shot(ip):
    start=time.time()
    h,data=_get(ip,'server/files/camera/monitor.jpg',4000000)
    age=(parsedate_to_datetime(h['Date'])-parsedate_to_datetime(h['Last-Modified'])).total_seconds()
    require(h.get_content_type()=='image/jpeg' and -1<=age<=4 and time.time()-start<=5)
    return data,start-max(0,age)


def _wake(ip):
    import importlib
    websocket=importlib.import_module('websocket')  # optional websocket-client for host wake
    ws=websocket.create_connection('ws://'+ip+'/websocket',timeout=5,http_no_proxy=[ip],redirect_limit=0)
    try:
        ws.send(json.dumps(dict(jsonrpc='2.0',method='camera.start_monitor',params=dict(req_id=1,domain='lan',interval=1),id=1)))
        require(json.loads(ws.recv()).get('result',{}).get('state')=='success')
    finally:
        ws.close(timeout=1)


def address():
    ip=ipaddress.IPv4Address(os.environ['SNAPPY_CAMERA_IPV4'])
    require(any(ip in ipaddress.ip_network(n) for n in ('192.168.0.0/16','10.0.0.0/8','172.16.0.0/12')))
    return str(ip)


def capture(*, bench=False, wake=False, expected=None, view=None):
    ip=address()
    run=index(root())['run']
    require(expected is None or expected==run)
    before=('bench','unknown',0) if bench else _job(ip)
    require(before[0]==run)
    observed=time.time()
    terminal=not bench and before[1] in ('failed','cancelled','complete')
    if terminal:
        # HTTP dates have only second precision. Allow a fresh monitor update.
        time.sleep(1.1)
    try:
        data,t=_shot(ip)
    except (ValueError,TypeError,KeyError):
        if not wake:
            raise
        _wake(ip)
        for _ in range(5):
            time.sleep(1)
            try:
                data,t=_shot(ip)
                break
            except (ValueError,TypeError,KeyError):
                continue
        else:
            raise ValueError('No fresh camera evidence')
    after=before if bench else _job(ip)
    require(before[0]==after[0])
    if before!=after:
        raise InterruptedError('Layer or state changed during capture; discard')
    if terminal:
        fs=index(root())['frames']
        # A cached in-print JPEG is not a terminal observation.
        require(t>=observed+1)
        require(fs and fs[-1]['state'] in ('paused','printing') and 0<t-fs[-1]['captured']<=45)
    return ingest(run,data,captured=t,layer=before[2],state=before[1],source='camera',view=view,producer='stock' if expected else None)


if __name__=='__main__':
    import argparse
    from print_vision import setup
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bench',action='store_true',help='isolated unassigned frame, never job evidence')
    p.add_argument('--init',action='store_true',help='provision empty directory for current active job')
    p.add_argument('--watch',action='store_true',help='sample the same active attempt every 8 seconds until terminal or interrupted')
    p.add_argument('--wake',action='store_true',help='allow stock camera monitor wake if JPEG stale')
    a=p.parse_args()
    require(not (a.bench and a.watch))
    if a.init:
        if a.bench:
            setup('bench')
        else:
            run,state,_=_job(address())
            require(state in ('printing','paused'))
            setup(run)
    while True:
        try:
            n=capture(bench=a.bench,wake=a.wake)
        except InterruptedError:
            if not a.watch:
                raise
            time.sleep(1)
            continue
        m=index(root())
        print(json.dumps(dict(run=m['run'],frame=n)),flush=True)
        if not a.watch or m['frames'][-1]['state'] not in ('printing','paused'):
            break
        time.sleep(8)
