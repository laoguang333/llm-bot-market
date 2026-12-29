"""Create a read-only public quote history in an isolated source export of the calibration build."""
import argparse
import io
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import zipfile

from script.dividend.league_admit import prepare, RUN
from script.dividend.league import EXE, parallel

HOOK = r"""
            thread_local! {
                static TAPE: std::cell::RefCell<(u32,std::io::BufWriter<std::fs::File>)> = {
                    let f=std::fs::File::create(std::env::var("PUBLIC_TAPE").unwrap()).unwrap();
                    std::cell::RefCell::new((u32::MAX,std::io::BufWriter::new(f)))
                };
            }
            TAPE.with(|x| {
                let (last,w)=&mut *x.borrow_mut();
                if *last==t {return}
                *last=t;
                use std::io::Write;
                for (i,b) in o.books.iter().enumerate() {
                    let (mut lo,mut hi,mut buy,mut sell,mut value)=(0i64,0i64,0i64,0i64,0i64);
                    for q in &o.trades[i]{
                        if lo==0||q.price<lo {lo=q.price;}
                        hi=hi.max(q.price);
                        if q.aggressor==Side::Buy {buy+=q.qty}else{sell+=q.qty}
                        value+=q.qty*q.price;
                    }
                    for v in [t as i64,i as i64,b.mark,b.last,b.bids.first().map_or(0,|v|v.price),
                            b.asks.first().map_or(0,|v|v.price),b.bids.first().map_or(0,|v|v.qty),
                            b.asks.first().map_or(0,|v|v.qty),b.bids.get(1).map_or(0,|v|v.qty),
                            b.asks.get(1).map_or(0,|v|v.qty),lo,hi,value/(buy+sell).max(1),buy,sell]{
                        w.write_all(&v.to_le_bytes()).unwrap();
                    }
                }
            });
"""


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--round",type=int,default=20)
    parser.add_argument("--revision",default="61b6b4e967694569150b9a97ddcf58c3b9723218")
    parser.add_argument("--center",type=int,default=40)
    parser.add_argument("--amplitude",type=int,default=58)
    parser.add_argument("--root",type=Path,default=RUN/"probe")
    args=parser.parse_args()
    prepare()
    home=args.root
    home.mkdir(parents=True)
    revision=sp.check_output(["git","rev-parse","--verify","--end-of-options",
                              args.revision+"^{commit}"],text=True).strip()
    settings=dict(round=args.round,revision=revision,center=args.center,amplitude=args.amplitude)
    (home/"source.json").write_text(json.dumps(settings,indent=2)+"\n",encoding="utf8")
    data=sp.check_output(["git","archive","--format=zip",revision,"crates","scenarios","Cargo.lock","Cargo.toml"])
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(home)
    p=home/"crates/cli/src/bin/dividend_lab/contest_metrics.rs"
    src=p.read_text(encoding="utf8")
    target="self.record(a.idx, &o.fills);"
    if src.count(target)!=1:
        raise ValueError("public recording hook absent")
    p.write_text(src.replace(target,target+HOOK),encoding="utf8")
    os.environ["CARGO_TARGET_DIR"]=str(Path("target/aris").resolve())
    shutil.copy2(home/"crates/cli/src/bin/dividend-lab.rs",home/"crates/cli/src/bin/public-lab.rs")
    sp.run(["cargo","build","--release","--locked","--bin","public-lab"],cwd=home,check=True)
    exe=home/("public.exe" if os.name=="nt" else "public")
    shutil.copy2(EXE.with_name("public-lab"+exe.suffix),exe)

    def run(seed):
        out=home/str(seed)
        env=os.environ.copy()
        env["PUBLIC_TAPE"]=str(home/f"{seed}.bin")
        with (home/f"{seed}.log").open("xb") as f:
            sp.run([str(exe),"--league",str(args.round),"--league-center",str(args.center),
                    "--league-amplitude",str(args.amplitude),
                    "--threads","1","--ticks","36000","--output","summary","--seed",str(seed),
                    "--out",str(out)],stdout=f,stderr=f,check=True,env=env)
    parallel([811,812,813],3,run)


if __name__=="__main__":
    main()
