"""First Snow build pipeline. Never connects to a printer."""
import argparse, json, subprocess, sys, hashlib
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def run(script,*args):
    return subprocess.run([sys.executable,str(ROOT/script),*map(str,args)],check=True,stdout=subprocess.PIPE,text=True).stdout

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--name',required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--slicer-config',type=Path)
    p.add_argument('--execute-slice',action='store_true',help='Run the configured remote Windows slicer via SSH. No printing.')
    p.add_argument('--slots',type=int,nargs=4,default=[3,2,1,3])
    a=p.parse_args()
    if a.execute_slice and not a.slicer_config:p.error('Missing operator slicer configuration')
    d=a.out.resolve();d.mkdir(mode=0o700,parents=True,exist_ok=False)
    m=d/'design'; n=d/'native'; audit=d/'audit'
    run('recipes/first_snow/generate.py','--name',a.name,'--out',m)
    job=json.loads((m/'Job.json').read_text());result={'stage':'designed','song':job['song'],'printer_contact':False,'print_authorized':False}
    if a.slicer_config:
        args=['--config',a.slicer_config,'--out',n,'--slots',*a.slots]
        for role in ['base','dark','accent','earrings']:
            args.extend(['--'+role,m/(role+'.stl')])
        if a.execute_slice:args.append('--execute')
        run('slicer/slice.py',*args);result['stage']='prepared'
    if a.execute_slice:
        g=n/'remote/out/plate_1.gcode'
        before=hashlib.sha256(g.read_bytes()).hexdigest()
        run('slicer/audit.py','--gcode',g,'--receipt',n/'remote/receipt.json','--expected-qr',job['song'],'--slots',*a.slots,'--out',audit)
        report=json.loads((audit/'Slice.json').read_text());inventory=json.loads(run('printer/snappy_u1.py','inspect',g))
        if inventory['sha256']!=before or report['decoded']!=job['song']:raise RuntimeError('Changed file or mismatched melody')
        result.update(stage='audited',sha256=before,required_tools=inventory['required_tools'],estimate=report['estimate'],grams=report['grams'])
    text=json.dumps(result,indent=2);(d/'Result.json').write_text(text+'\n');print(text)
if __name__=='__main__':main()
