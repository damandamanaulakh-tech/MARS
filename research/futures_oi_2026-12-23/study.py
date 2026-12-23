"""Does the futures-OI reading (trading/signals/futures_oi.py, as written) say anything about the next 5/20/60 sessions?"""
import sys, zipfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import pandas as pd, numpy as np
from trading import modes, scoring
from trading.signals import futures_oi as F
print({m:w.get("short_interest") for m,w in modes.WEIGHTS.items()}, {m:modes.PRESETS[m].min_score_to_enter for m in modes.WEIGHTS})
oi=pd.read_csv(ROOT / "data/fo_oi_daily_2024_2026.csv",parse_dates=["date"]); O=oi.pivot_table(index="date",columns="symbol",values="fut_oi").replace(0,np.nan)
z=zipfile.ZipFile(ROOT / "data/history_upstox_export_2026-07-19.zip"); C={}
for n in z.namelist():
    if n.endswith(".NS.csv"):
        d=pd.read_csv(z.open(n)); d.columns=[c.lower() for c in d.columns]; k=[c for c in d.columns if c in("date","timestamp","datetime")][0]
        C[n.split("/")[-1][:-7]]=pd.Series(d["close"].values,index=pd.to_datetime(d[k].astype(str).str[:10]))
P=pd.DataFrame(C).sort_index(); both=sorted(set(P)&set(O)); days=O.index.intersection(P.index); O=O.loc[days,both]; Pd=P.loc[days,both]
o=O/O.shift(F.WINDOW)-1; p=Pd/Pd.shift(F.WINDOW)-1; t=(o/F.FULL_TILT_OI_PCT).clip(-1,1).abs()*25
r=50+np.where(p<0, np.where(o>0,-t,-t/3), np.where(o<0,t,t/3)); R=pd.DataFrame(r,index=days,columns=both).where(o.notna()&p.notna())
print("stocks",len(both),"days",len(days),days[0].date(),days[-1].date(),"readings",int(R.notna().sum().sum()))
half=days[len(days)//2]
for h in (5,20,60):
    f=P[both].shift(-h)/P[both]-1; f=f.loc[days]; f=f.sub(f.median(axis=1),axis=0)      # against that day's median stock
    for lab,m in (("first half",days<half),("second half",days>=half)):
        x=pd.DataFrame({"r":R[m].stack(),"f":f[m].stack()}).dropna(); b=pd.cut(x.r,[0,30,45,55,70,100],labels=["<=30","30-45","45-55","55-70",">70"])
        ic=np.mean([a.rank().corr(c.rank()) for a,c in ((R.loc[d],f.loc[d]) for d in days[m][::5]) if a.notna().sum()>50 and c.notna().sum()>50])
        print(h,lab,"rank corr %.3f"%ic,{k:(f"{v*100:+.2f}%",int(n)) for k,v,n in zip(b.cat.categories,x.f.groupby(b,observed=False).mean(),b.value_counts().reindex(b.cat.categories))})
