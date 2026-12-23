"""How large is a true one-day change in a stock's open futures? Run from the repository root."""
import pandas as pd, numpy as np
df=pd.read_csv("data/fo_oi_daily_2024_2026.csv"); g=df.groupby(["symbol","date"]).fut_oi.sum().unstack(0).sort_index()
r=(g/g.shift(1)); x=r.stack(); x=x[np.isfinite(x)&(x>0)]
print("stock-days",len(x),"quantiles",x.quantile([.0001,.001,.01,.5,.99,.999,.9999]).round(3).to_dict())
ca=pd.read_csv("data/corporate_actions_2010_2026.csv",low_memory=False); print(list(ca.columns)[:8])
sc=[c for c in ca.columns if c.lower()=="symbol"][0]; ec=[c for c in ca.columns if "ex" in c.lower() and "date" in c.lower()][0]; su=[c for c in ca.columns if c.lower() in("subject","purpose")][0]
ca["d"]=pd.to_datetime(ca[ec],errors="coerce",dayfirst=True); k=ca[ca[su].astype(str).str.contains("split|bonus|sub-div|consolid|demerg|rights",case=False)]
acts={}
for s,d in zip(k[sc],k.d): acts.setdefault(s,set()).add(d)
first=g.apply(lambda c:c.first_valid_index())
for lo,hi in ((.55,1.9),(.5,2.0),(.6,1.6)):
    out=x[(x<lo)|(x>hi)]; act=[];new=0;other=[]
    for (d,s),v in out.items():
        D=pd.Timestamp(d); a=any(abs((D-e).days)<=4 for e in acts.get(s,()))
        pos=g.index.get_loc(d)-g.index.get_loc(first[s])
        if a: act.append(1)
        elif pos<=15: new+=1
        else: other.append((s,d,round(v,2)))
    print((lo,hi),"outside",len(out),"at a share action",len(act),"first 15 days of a new contract",new,"other",len(other),other[:12])
