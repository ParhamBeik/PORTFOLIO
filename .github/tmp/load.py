"""Sign in as the demo person and open their pages; print the time of each request."""
import json,sys,time,urllib.request,urllib.error,collections,statistics
from concurrent.futures import ThreadPoolExecutor
B="http://localhost:8000/api/"; H={"Host":"portfolio.test","X-Forwarded-Proto":"https","Content-Type":"application/json"}
def ask(path,data=None,token=None):
    r=urllib.request.Request(B+path,data=data and json.dumps(data).encode(),headers={**H,**({"Authorization":"Bearer "+token} if token else {})})
    t=time.perf_counter()
    try:
        with urllib.request.urlopen(r,timeout=60) as a: s,b=a.status,a.read()
    except urllib.error.HTTPError as e: s,b=e.code,b""
    return path.split("?")[0],s,time.perf_counter()-t,b
tok=json.loads(ask("auth/login/",{"email":"demopro@portfolio.local","password":"demopro12345"})[3])["access"]
P=["valuation/","snapshots/","prices/latest/","performance/","analytics/","optimization/","optimization/my-optimal/","assets/returns/","health/ready/"]
first=[ask(p,token=tok) for p in P]
print("first visit ms:",{p:(s,round(t*1000)) for p,s,t,_ in first})
with ThreadPoolExecutor(4) as x: res=list(x.map(lambda p:ask(p,token=tok),P*30))
g=collections.defaultdict(list); c=collections.Counter()
for p,s,t,_ in res: g[p].append(t*1000); c[s]+=1
print("answers:",dict(c)); al=sorted(t*1000 for _,_,t,_ in res)
print("all pages: median %d ms, 95%% under %d ms"%(statistics.median(al),al[int(len(al)*.95)]))
print("median by page:",{p:round(statistics.median(v)) for p,v in g.items()})
