"""Review the plain-text submission first. Only a human/lead can advance a passing round."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import secrets
from statistics import mean
import subprocess
from . import league as e

REG = e.BASE / "independent.rs"
RUN = Path("runs/evo")
BRANCH = "experiment/dividend-150-Aris"
HEADER = """//! Registration order is permanent; the last column is the frozen development choice.
use super::desk::Decision;
"""
FROZEN = [
    Path("script/dividend/league.py"),
    Path("script/dividend/league_regime.py"),
    Path("script/dividend/league_admit.py"),
    Path("script/dividend/league_kit.py"),
    Path("script/dividend/contest_charts.py"),
]


def git(*args):
    return subprocess.check_output(["git", *map(str, args)], encoding="utf8").strip()


def prepare():
    bins = [Path.home()/".cargo/bin",Path.home()/"AppData/Local/Programs/w64devkit/bin"]
    os.environ["PATH"] = os.pathsep.join([*(str(p) for p in bins if p.is_dir()),os.environ["PATH"]])
    os.environ.update(CARGO_PROFILE_RELEASE_LTO="off", CARGO_PROFILE_RELEASE_CODEGEN_UNITS="32",
                      CARGO_PROFILE_RELEASE_DEBUG="0", CARGO_PROFILE_RELEASE_INCREMENTAL="true",
                      CARGO_TARGET_DIR="target/aris", PYTHONUTF8="1")


def build():
    subprocess.run(["cargo","build","--release","--locked","--bin","dividend-lab"],check=True)


def name(r):
    return f"a{r:03}"


def receipt(r):
    return e.DOC/f"{name(r)}.json"


def registry(variants):
    modules = "".join(f"mod {name(i)};\n" for i in range(21,21+len(variants)))
    decisions = "".join(f"    ({name(i)}::decide, {v}),\n" for i,v in enumerate(variants,21))
    return HEADER + modules + "\npub(super) const POLICIES: &[(Decision, i64)] = " + (
        "&[\n"+decisions+"];\n" if variants else "&[];\n")


def freeze(r):
    e.check(git("branch","--show-current")==BRANCH and 21<=r<=150, "wrong branch or round")
    e.check(not receipt(r).exists(), "round already documented")
    tracked = git("diff","--name-only","HEAD").splitlines()
    e.check(not set(tracked)-{REG.as_posix()},f"unfrozen changes: {tracked}")
    e.check(not git("diff","--cached","--name-only"),"index not clean")
    old = [e.read(receipt(i)) for i in range(21,r)]
    base = git("show",f"HEAD:{REG.as_posix()}")
    e.check(base==registry([d["variant"] for d in old]).strip(),"prior registry changed")
    for d in old:
        e.check(d["passed"] and e.digest(e.policy(d["round"]))==d["source_sha256"], "old strategy edited")
    return [d["variant"] for d in old]


def register(old,v):
    REG.write_text(registry([*old,v]),encoding="utf8",newline="\n")


def audit(body):
    e.check(body.startswith("//") and len(body)<18000,"missing name or oversize")
    clean = re.sub("//[^\n]*","",body)
    e.check(not re.search(r'::|/\*|#|["'+"'"+r']|!\s*[\[\(\{]|[^\x00-\x7f]|'
                          r'\b(?:loop|while|for|mod|fn|move|use|unsafe|extern|pub|std|crate|super|static|'
                          r'trait|struct|enum|impl|type|union|dyn|async|await|include|const|macro_rules|'
                          r'panic|transmute|as|self|Self|drop|Vec|Box|String|seed|clock)\b',clean),
            "submission outside the public arithmetic subset")
    e.check("variant" in clean and "return" in clean,"no dev variants or no early return")
    e.check(not re.search(r"\bs\[(?![0-9]{1,2}\])",clean),"only fixed state indices")
    for i in re.findall(r"\bs\[(\d+)\]",clean):
        e.check(0<=int(i)<16, "out-of-range state")
    return hashlib.sha256("".join(clean.split()).encode()).hexdigest()


def install(r,src,old):
    body = src.read_text(encoding="utf8").strip()
    signature = audit(body)
    e.check(all(signature!=e.read(receipt(i))["signature"] for i in range(21,r)),"duplicate")
    p = e.policy(r)
    p.parent.mkdir(parents=True,exist_ok=True)
    if p.exists():
        e.check(not git("ls-files","--",p), "tracked submission")
    p.write_text("use super::super::desk::View;\n\npub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {\n"
                 + body + "\n}\n",encoding="utf8",newline="\n")
    subprocess.run(["rustfmt","--edition","2021",str(p)],check=True)
    register(old,0)
    build()
    return dict(signature=signature,source_sha256=e.digest(p),strategy=body.splitlines()[0][2:].strip(),
                base=git("rev-parse","HEAD"),protocol={p.name:e.digest(p) for p in FROZEN})


def develop(r,root,old,src,jobs):
    data=install(r,src,old)
    out = root/"dev"
    tasks=[(v,s) for v in range(3) for s in e.DEV]
    ms=e.parallel(tasks,jobs,lambda a:e.game(e.EXE,out/str(a[0]),r,a[1],e.SHORT,a[0]))
    results=[]
    for v in range(3):
        rows=[m["groups"][f"A{r}"] for (t,_),m in zip(tasks,ms) if t==v]
        stats=e.overview(rows)
        stats.update(nets=list(map(e.outcome,rows)), trades=mean(g["trades"] for g in rows),
                     volume=mean(g["volume"] for g in rows),fees=mean(g["fees"]/g["start"] for g in rows),
                     cash=mean(g["cash"]/g["marked"] for g in rows))
        stats["score"]=stats["net"]-.22*stats["mean_dd"]+.10*min(0,stats["stressed"])
        results.append(stats)
        print(v,{k:round(x,5) if isinstance(x,float) else x for k,x in stats.items()},flush=True)
    v=max(range(3),key=lambda i:results[i]["score"])
    data.update(variant=v,development=dict(seeds=e.DEV,days=e.SHORT,variants=results))
    e.write(root/"development.json",data)
    register(old,v)
    return data


def holdout(r,root,old,jobs):
    data=e.read(root/"development.json")
    v=data["variant"]
    e.check(data["base"]==git("rev-parse","HEAD") and e.digest(e.policy(r))==data["source_sha256"]
            and REG.read_text(encoding="utf8")==registry([*old,v]),"submission changed")
    e.check(not (root/"freeze.json").exists(), "do not reroll a holdout")
    build()
    seeds=secrets.SystemRandom().sample(range(10**12,2**52),e.N)
    e.write(root/"freeze.json",dict(**data,seeds=seeds,rules=e.RULES))
    print("Frozen",r,data["strategy"],"variant",v,"new seeds",seeds,flush=True)
    return e.verify(root,r,seeds,e.RULES,jobs,e.EXE)


def finish(r,root,old,note):
    data=e.read(root/"freeze.json")
    v=data["variant"]
    e.check(data["base"]==git("rev-parse","HEAD") and e.digest(e.policy(r))==data["source_sha256"]
            and REG.read_text(encoding="utf8")==registry([*old,v]),"submission changed")
    scores=e.read(root/"scores.json")
    e.check(scores["passed"] and scores["round"]==r and scores["seeds"]==data["seeds"]
            and data["rules"]==scores["rules"]==e.RULES,"failed or incomplete")
    pairs=[[e.load(root,i,s,e.DAYS) for i in (r-1,r)] for s in data["seeds"]]
    recomputed=e.score(r,data["seeds"],pairs)
    e.check(all(scores[k]==v for k,v in recomputed.items()),"score mismatch")
    e.check((root/"comparison.png").exists() and len(scores["candles"])==4 and note,"chart review")
    failures=[]
    for other in sorted(root.parent.glob("*/freeze.json")):
        if other.parent==root:
            continue
        prev=e.read(other)
        if "source_sha256" in prev:
            item={k:prev[k] for k in ("source_sha256","variant","seeds","strategy")}
            if (other.parent/"scores.json").exists():
                prior=e.read(other.parent/"scores.json")
                item.update(stats=prior["stats"],problems=prior["problems"])
            failures.append(item)
    e.write(receipt(r),{**data,**scores,"review":note,"previous_attempts":failures})
    from .league_report import export
    export(e.DOC)
    paths=[REG,e.policy(r),receipt(r),*(e.DOC/k for k in ("admissions.csv","returns.csv","results.md"))]
    subprocess.run(["git","add","--",*paths],check=True)
    e.check(set(git("diff","--cached","--name-only").splitlines())=={p.as_posix() for p in paths},"unexpected stage")
    subprocess.run(["git","diff","--cached","--check"],check=True)
    subprocess.run(["git","commit","-m",f"League A{r} {data['strategy']} · five paired holdouts"],check=True)
    subprocess.run(["git","push","origin",f"HEAD:refs/heads/{BRANCH}"],check=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase",choices=["dev","run","hold","finish"])
    parser.add_argument("r",type=int)
    parser.add_argument("attempt",nargs="?",default="a")
    parser.add_argument("--jobs",type=int,default=10)
    parser.add_argument("--note")
    a=parser.parse_args()
    r=a.r
    e.check(re.fullmatch("[a-z]+",a.attempt),"letter suffix only")
    prepare()
    old=freeze(r)
    root=RUN/name(r)/a.attempt
    if a.phase in ("dev","run"):
        e.check(not root.exists(),"existing run, choose fresh suffix")
        src=RUN/"inbox"/f"a{r}{'' if a.attempt=='a' else a.attempt}.txt"
        data=develop(r,root,old,src,a.jobs)
        stats=data["development"]["variants"][data["variant"]]
        if a.phase=="run" and (stats["net"]<-.002 or stats["trades"]<12):
            print("Stop after weak development",flush=True)
            return
    if a.phase in ("run","hold"):
        holdout(r,root,old,a.jobs)
    if a.phase=="finish":
        finish(r,root,old,a.note)


if __name__=="__main__":
    main()
