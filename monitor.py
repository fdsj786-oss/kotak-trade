import os,json,time,urllib.request,base64
from datetime import datetime,timezone,timedelta
IST=timezone(timedelta(hours=5,minutes=30))
TOKEN=os.environ["KOTAK_ACCESS_TOKEN"]; GH=os.environ["GITHUB_TOKEN"]; REPO=os.environ["GITHUB_REPOSITORY"]
def gh_read(path):
    req=urllib.request.Request(f"https://api.github.com/repos/{REPO}/contents/{path}",headers={"Authorization":f"Bearer {GH}","Accept":"application/vnd.github.raw"})
    return json.loads(urllib.request.urlopen(req,timeout=15).read())
def gh_write(path,obj,msg):
    url=f"https://api.github.com/repos/{REPO}/contents/{path}"
    req=urllib.request.Request(url,headers={"Authorization":f"Bearer {GH}"})
    sha=json.loads(urllib.request.urlopen(req,timeout=15).read())["sha"]
    body=json.dumps({"message":msg,"content":base64.b64encode(json.dumps(obj).encode()).decode(),"sha":sha}).encode()
    req=urllib.request.Request(url,data=body,method="PUT",headers={"Authorization":f"Bearer {GH}","Content-Type":"application/json"})
    urllib.request.urlopen(req,timeout=15).read()
def quotes(seg_tok):
    q=",".join(seg_tok)
    url=f"https://mis.kotaksecurities.com/script-details/1.0/quotes/neosymbol/{q}/ltp"
    req=urllib.request.Request(url,headers={"Authorization":TOKEN,"accept":"application/json"})
    return json.loads(urllib.request.urlopen(req,timeout=15).read())

def watchdog():
    try:
        req=urllib.request.Request(f"https://api.github.com/repos/{REPO}/actions/workflows/trade.yml/runs?per_page=10",headers={"Authorization":f"Bearer {GH}"})
        runs=json.loads(urllib.request.urlopen(req,timeout=15).read())["workflow_runs"]
        if any(r["status"] in ("in_progress","queued","pending","waiting") for r in runs):
            return
        print("WATCHDOG runner missing, dispatching",flush=True)
        body=json.dumps({"ref":"main","inputs":{"mode":"wait"}}).encode()
        req=urllib.request.Request(f"https://api.github.com/repos/{REPO}/actions/workflows/trade.yml/dispatches",data=body,method="POST",headers={"Authorization":f"Bearer {GH}","Content-Type":"application/json"})
        urllib.request.urlopen(req,timeout=15).read()
    except Exception as e: print("watchdog err",e,flush=True)
cfg=gh_read("monitor.json"); print("cfg",cfg,flush=True)
pulled=False; last_wd=0; cfg_key=None; trig_since=None
while datetime.now(IST).strftime("%H:%M")<"14:30":
    try:
        if time.time()-last_wd>60: last_wd=time.time(); watchdog()
        cfg=gh_read("monitor.json")
        key=(cfg.get("date"),cfg.get("symbol"),cfg.get("pullback"),cfg.get("trigger"))
        if key!=cfg_key: cfg_key=key; pulled=False; trig_since=None
        if cfg.get("action")!="watch" or cfg.get("filters_pass") is not True or cfg.get("date")!=datetime.now(IST).strftime("%Y-%m-%d") or not cfg.get("max_premium"): print("idle/filters/stale",flush=True); time.sleep(30); continue
        d=quotes([f"bse_cm|SENSEX",f"bse_fo|{cfg['token']}"])
        spot=float(d[0]["ltp"]); prem=float(d[1]["ltp"])
        print(datetime.now(IST).strftime("%H:%M:%S"),spot,prem,pulled,flush=True)
        if cfg["direction"]=="PE":
            if spot>=cfg["pullback"]: pulled=True
            trig=pulled and spot<=cfg["trigger"] and prem<=cfg["max_premium"]
        else:
            if spot<=cfg["pullback"]: pulled=True
            trig=pulled and spot>=cfg["trigger"] and prem<=cfg["max_premium"]
        if trig and trig_since is None: trig_since=time.time(); print("trigger hold start",flush=True)
        if not trig: trig_since=None
        if trig and time.time()-trig_since>=30:
            sig={"date":datetime.now(IST).strftime("%Y-%m-%d"),"action":"trade","segment":"bse_fo","symbol":cfg["symbol"],"quantity":25,"limit_price":round(prem+2,2),"sl_points":22,"target_points":44,"ts":time.time(),"token":cfg["token"],"invalidation_spot":cfg["invalidation_spot"]}
            gh_write("signal.json",sig,"signal"); print("SIGNAL",sig,flush=True); break
    except Exception as e: print("err",e,flush=True)
    time.sleep(2)
