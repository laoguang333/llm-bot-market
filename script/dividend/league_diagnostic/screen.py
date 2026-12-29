"""Optional pre-screen with public observations, never an admission test."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

import numpy as np

from script.dividend.league_admit import RUN, prepare, audit, e, receipt


def replay(r, body, root, variants):
    audit(body)
    sdk=(e.BASE/"desk.rs").read_text(encoding="utf8")
    view=sdk[sdk.index("#[derive(Default)]"):sdk.index("pub(super) struct Desk")].replace("pub(super)","")
    harness=Path(__file__).with_name("shadow.rs").read_text(encoding="utf8")
    src=view+"\nfn decide(x:&View,s:&mut[i64;16])->(i64,i64,i64){\n"+body+"\n}\n"+harness
    prepare()
    with tempfile.TemporaryDirectory(dir=RUN) as temp:
        p=Path(temp)/"screen.rs"
        dst=Path(temp)/"days.bin"
        p.write_text(src,encoding="utf8")
        exe=p.with_suffix(".exe" if os.name=="nt" else "")
        args=["rustc","--edition","2021","-O","-C","overflow-checks=yes",str(p),"-o",str(exe)]
        cfg=Path.home()/".cargo/config.toml"
        if os.name=="nt" and cfg.exists():
            import tomllib
            linker=tomllib.loads(cfg.read_text()).get("target",{}).get("x86_64-pc-windows-gnu",{}).get("linker")
            if linker:
                args.extend(["-C","linker="+linker])
        subprocess.run(args,check=True)
        subprocess.run([str(exe),"20" if r%4==0 else "100",str(root),str(dst)],check=True)
        exposure=np.fromfile(dst,dtype="<f8").reshape(3,-1)
    peers=[]
    for i in range(21,r):
        fp=root/f"exposure-{i}.npy"
        if fp.exists() and receipt(i).exists():
            peers.append((i,np.load(fp,allow_pickle=False)[e.read(receipt(i))["variant"]]))
    if peers:
        for v in range(3):
            corrs=[(round(float(np.corrcoef(exposure[v],y)[0,1]),3),i) for i,y in peers
                   if np.ptp(y)>0 and np.ptp(exposure[v])>0]
            print(v,sorted(corrs,reverse=True)[:3])
    if variants:
        np.save(root/f"exposure-{r}.npy",exposure)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("r",type=int)
    p.add_argument("source",type=Path,nargs="?")
    p.add_argument("--root",type=Path,default=RUN/"probe")
    a=p.parse_args()
    if a.source:
        body=a.source.read_text(encoding="utf8").strip()
    else:
        checkfile=e.policy(a.r)
        e.check(e.digest(checkfile)==e.read(receipt(a.r))["source_sha256"],"unexpected source")
        content=checkfile.read_text(encoding="utf8")
        body=content.split("{",1)[1].rsplit("}",1)[0].strip()
    replay(a.r,body,a.root,True)


if __name__=="__main__":
    main()
