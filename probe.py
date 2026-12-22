import json,urllib.request,time
def g(u):
    time.sleep(.6)
    try:
        r=urllib.request.Request(u,headers={"User-Agent":"Mozilla/5.0"})
        return json.load(urllib.request.urlopen(r,timeout=25))
    except Exception as e: return {"_err":str(e)[:80]}
S="https://site.api.espn.com/apis/site/v2/sports/soccer/"; C="https://sports.core.api.espn.com/v2/sports/soccer/leagues/"
for l in "eng.1 eng.2 esp.1 ita.1 ger.1 fra.1 ned.1 por.1 bel.1 tur.1 sco.1 pol.1 bra.1 arg.1 uefa.champions".split():
    j=g(S+l+"/injuries"); x=j.get("injuries"); n=sum(len(t.get("injuries",[])) for t in x) if x else x
    t=g(S+l+"/teams"); ts=[q["team"] for q in t.get("sports",[{}])[0].get("leagues",[{}])[0].get("teams",[])]
    out=[]
    for q in ts[:3]:
        r=g(f"{S}{l}/teams/{q['id']}/roster"); a=r.get("athletes") or []
        inj=[(p.get("displayName"),json.dumps(p.get("injuries"))[:200],(p.get("status")or{}).get("name")) for p in a if p.get("injuries") or (p.get("status")or{}).get("type") not in(None,"active")]
        out.append((q["displayName"],len(a),len(inj),inj[:2]))
    c=g(f"{C}{l}/teams/{ts[0]['id']}/injuries") if ts else None
    print("##",l,"inj:",n,j.get("_err"),"| roster",out,"| core",str(c)[:160],flush=True)
    if n: print(json.dumps(x[0])[:900])
f=g("https://fantasy.premierleague.com/api/bootstrap-static/")
e=[p for p in f.get("elements",[]) if p.get("news")]
print("FPL",f.get("_err"),len(f.get("elements",[])),len(e),[(p["first_name"],p["second_name"],p["web_name"],p["team"],p["status"],p["news"],p["chance_of_playing_next_round"],p["news_added"]) for p in e[:6]])
print([ (t["id"],t["name"]) for t in f.get("teams",[])])
j=g(S+"eng.1/scoreboard"); ev=[x["id"] for x in j.get("events",[])][:1]
for i in ev:
    s=g(S+"eng.1/summary?event="+i); print("summary",list(s), json.dumps(s.get("injuries"))[:300])
