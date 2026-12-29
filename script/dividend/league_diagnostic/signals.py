"""Look forward in development data for diagnosis only. No signal feeds a participant."""
import argparse
from pathlib import Path
import numpy as np


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path("runs/evo/probe"))
    root=parser.parse_args().root
    arr=[np.fromfile(p,dtype='<i8') for p in [root/f'{seed}.bin' for seed in (811,812,813)]]
    length=min(len(a)//75 for a in arr)
    if length!=32400:
        raise ValueError("Need three complete 30-day public tapes")
    a=np.stack([v[:length*75].reshape(length,5,15) for v in arr],axis=1)
    t,i,m,last,bid,ask,bq,aq,b2,a2,lo,hi,vwap,buy,sell=np.moveaxis(a,-1,0)
    valid=(bid>0)&(ask>bid)&(ask-bid<=3)&(t>50)
    mid=(ask+bid)*.5
    print("Columns: 1 3 10 30 100 300 900 tick, cents per share after fees")
    print('samples',length,'normal',round(valid.mean(),3))
    for name,cond in [
        ('all',valid),('buy80',buy>sell*4),('sell80',sell>buy*4),
        ('db',bq>aq*5),('da',aq>bq*5),
        ('dbbuy',(bq>aq*4)&(buy>sell*2)),('dbsell',(bq>aq*4)&(sell>buy*2)),
        ('fastdrop',mid<m-8),('fastup',mid>m+8),
        ('dbfastup',(bq>aq*4)&(mid>m+4)),('dbfastdown',(bq>aq*4)&(mid<m-4)),
        ('dbwide',(bq>aq*4)&(ask-bid>=2)),
        ('bidunder',bid<850),('above',bid>1550),
        *[(f'{h}mom',(t-np.roll(t,h,axis=0)==h)&(mid-np.roll(mid,h,axis=0)>12)) for h in [10,30,90,300]],
        *[(f'{h}rev',(t-np.roll(t,h,axis=0)==h)&(mid-np.roll(mid,h,axis=0)<-12)) for h in [10,30,90,300]]
    ]:
        res=[]
        for dt in [1,3,10,30,100,300,900]:
            q=(cond&valid)[:-dt]&valid[dt:]&(t[dt:]-t[:-dt]==dt)
            res.append(round(float(np.mean((bid[dt:]-ask[:-dt]-2)[q])),2) if q.any() else None)
        print(name,int((cond&valid).sum()),res)


if __name__=="__main__":
    main()
