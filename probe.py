import json
from collections import defaultdict
raw=json.load(open("cache_api.json"))
w=lambda v: v[1] if isinstance(v,list) and len(v)==2 else (v.get("d") or v.get("v") or v.get("dane") if isinstance(v,dict) and "_info" not in v else v)
T=defaultdict(dict); n=0
for k,v in raw.items():
    if not k.startswith("espn|pl3|"): continue
    d=w(v)
    if not isinstance(d,dict) or "_info" not in d: continue
    n+=1
    for t,b in d.items():
        if t!="_info": T[t][(d["_info"].get("data"),k)]={i:(x["min"],x.get("sh"),x.get("fc")) for i,x in b["gracze"].items()}
print("START meczow",n,"druzyn",len(T),"probka",list(raw.items())[0][0])
R=defaultdict(lambda:[0,0,0])
for t,M in T.items():
    s=[M[k] for k in sorted(M)]
    for j in range(6,len(s)):
        przed=s[max(0,j-10):j][::-1]
        for p in {q for m in przed for q in m}:
            wy=[m[p][0] for m in przed if p in m]
            if len(wy)<3 or sum(x>=45 for x in wy[:5])<3: continue
            k=0
            while p not in przed[k]: k+=1
            r=R[min(k,6)]; r[0]+=1; r[1]+=p in s[j]; r[2]+= p in s[j] and s[j][p][0]>=45
for k,r in sorted(R.items()): print(f"KONIEC opuscil {k} ostatnich: {r[0]} przypadkow, zagral {100*r[1]/r[0]:.0f}%, 45+ min {100*r[2]/r[0]:.0f}%")
