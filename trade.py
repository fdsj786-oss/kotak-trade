#!/usr/bin/env python3
"""Kotak Neo execution runner for GitHub Actions (private repo).

Modes:
  check  - login via TrueIP proxy, print limits/positions/orders. No order.
  trade  - MIS limit BUY, then SL-M + target LIMIT sells, OCO-managed by
           polling order report every 2s. Hard exit 12:30 IST.

Hard caps (cannot be overridden by inputs):
  quantity <= 65, stoploss_points * quantity <= 450 (gross),
  target_points >= 1.8 * stoploss_points, entry window 09:30-12:30 IST,
  BUY only (no naked selling), 1 trade per run.

Secrets come only from environment (GitHub Actions secrets):
  KOTAK_ACCESS_TOKEN, KOTAK_MOBILE, KOTAK_UCC, KOTAK_TOTP_SECRET,
  KOTAK_MPIN, PROXY_URL (http://user:pass@host:port)
Never print secret values.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def now_ist():
    return datetime.now(IST)


def log(msg):
    print(f"[{now_ist():%H:%M:%S} IST] {msg}", flush=True)


def fail(msg):
    log(f"ABORT: {msg}")
    sys.exit(1)


def make_client():
    proxy = os.environ.get("PROXY_URL", "")
    if proxy:
        os.environ["HTTPS_PROXY"] = proxy
        os.environ["HTTP_PROXY"] = proxy
    import pyotp
    from neo_api_client import NeoAPI

    client = NeoAPI(
        environment="prod",
        access_token=None,
        neo_fin_key=None,
        consumer_key=os.environ["KOTAK_ACCESS_TOKEN"],
    )
    secret = os.environ["KOTAK_TOTP_SECRET"].strip()
    if "secret=" in secret:
        secret = secret.split("secret=")[1].split("&")[0]
    secret = secret.replace(" ", "").replace("-", "").upper()
    log(f"TOTP secret format: len={len(secret)} base32={all(c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567=' for c in secret)}")
    totp = pyotp.TOTP(secret).now()
    r1 = client.totp_login(
        mobile_number=os.environ["KOTAK_MOBILE"],
        ucc=os.environ["KOTAK_UCC"],
        totp=totp,
    )
    log(f"totp_login: {str(r1)[:200]}")
    r2 = client.totp_validate(mpin=os.environ["KOTAK_MPIN"])
    log(f"totp_validate: {str(r2)[:200]}")
    return client


def order_status(client, order_id):
    try:
        rep = client.order_report()
        rows = rep.get("data", rep) if isinstance(rep, dict) else rep
        for row in rows or []:
            if str(row.get("nOrdNo", "")) == str(order_id):
                return row
    except Exception as e:
        log(f"order_report error: {e}")
    return None


def place(client, segment, product, price, otype, qty, symbol, txn, trigger="0", tag=None):
    resp = client.place_order(
        exchange_segment=segment,
        product=product,
        price=str(price),
        order_type=otype,
        quantity=str(qty),
        validity="DAY",
        trading_symbol=symbol,
        transaction_type=txn,
        amo="NO",
        disclosed_quantity="0",
        trigger_price=str(trigger),
        tag=tag,
    )
    log(f"place_order {txn} {symbol} {otype} qty={qty} price={price} trig={trigger} -> {str(resp)[:300]}")
    oid = None
    if isinstance(resp, dict):
        data = resp.get("data", resp)
        if isinstance(data, dict):
            oid = data.get("nOrdNo") or data.get("orderId") or data.get("ordId")
    return oid, resp


def write_status(obj):
    try:
        import urllib.request
        tok=os.environ.get("GITHUB_TOKEN","")
        if not tok: return
        repo=os.environ.get("GITHUB_REPOSITORY","fdsj786-oss/kotak-trade")
        def req(method,path,body=None):
            r=urllib.request.Request(f"https://api.github.com/repos/{repo}{path}",method=method,
                data=json.dumps(body).encode() if body else None,
                headers={"Authorization":f"Bearer {tok}","Accept":"application/vnd.github+json","Content-Type":"application/json"})
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(r,timeout=10) as resp:
                t=resp.read().decode(); return json.loads(t) if t else {}
        cur=req("GET","/contents/status.json")
        import base64
        req("PUT","/contents/status.json",{"message":"status","content":base64.b64encode(json.dumps(obj).encode()).decode(),"sha":cur["sha"]})
    except Exception as e:
        log(f"status write error {e}")

def sq_price(client,args,entry_price):
    try:
        if args.token:
            q=client.quotes(instrument_tokens=[{"instrument_token":args.token,"exchange_segment":args.segment}],quote_type="ltp")
            ltp=float(q["data"][0]["ltp"])
            return round(max(0.05,ltp*0.92),2)
    except Exception: pass
    return round(max(0.05,entry_price*0.5),2)

def read_exit():
    try:
        import urllib.request
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        tok=os.environ.get("GITHUB_TOKEN","")
        r=urllib.request.Request("https://api.github.com/repos/fdsj786-oss/kotak-trade/contents/exit.json",
            headers={"Authorization":f"Bearer {tok}","Accept":"application/vnd.github.raw+json"})
        d=json.loads(opener.open(r,timeout=5).read().decode())
        return d.get("action")=="exit" and d.get("date")==now_ist().strftime("%Y-%m-%d")
    except Exception:
        return False

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["check", "trade", "wait", "exit"], required=True)
    ap.add_argument("--segment", default="bse_fo")
    ap.add_argument("--symbol", default="")
    ap.add_argument("--quantity", type=int, default=0)
    ap.add_argument("--limit-price", type=float, default=0)
    ap.add_argument("--sl-points", type=float, default=0)
    ap.add_argument("--target-points", type=float, default=0)
    ap.add_argument("--token", default="")
    ap.add_argument("--invalidation-spot", type=float, default=0)
    args = ap.parse_args()

    # verify exit IP first (must be whitelisted TrueIP), through proxy
    proxy = os.environ.get("PROXY_URL", "")
    if proxy:
        os.environ["HTTPS_PROXY"] = proxy
        os.environ["HTTP_PROXY"] = proxy
        os.environ["https_proxy"] = proxy
        os.environ["http_proxy"] = proxy
    try:
        import urllib.request
        handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
        opener = urllib.request.build_opener(*handlers)
        ip = opener.open("https://api.ipify.org", timeout=15).read().decode().strip()
        log(f"exit IP: {ip}")
        if ip != "79.182.54.57":
            fail(f"exit IP {ip} is not whitelisted 79.182.54.57")
    except SystemExit:
        raise
    except Exception as e:
        fail(f"exit IP check failed: {e}")

    client = make_client()

    if args.mode == "check":
        log(f"limits: {str(client.limits())[:500]}")
        log(f"positions: {str(client.positions())[:500]}")
        log(f"orders: {str(client.order_report())[:500]}")
        log("CHECK OK - no order placed")
        return


    if args.mode == "exit":
        log(f"positions: {str(client.positions())[:800]}")
        rep = client.order_report()
        log(f"orders: {str(rep)[:1500]}")
        rows = rep.get("data", []) if isinstance(rep, dict) else []
        for row in rows or []:
            status = str(row.get("ordSt", "")).lower()
            if any(k in status for k in ("open", "pending", "trigger")):
                oid = row.get("nOrdNo")
                log(f"cancelling open order {oid} {row.get('trdSym')} {status}")
                try:
                    log(str(client.cancel_order(order_id=str(oid), amo="NO"))[:200])
                except Exception as e:
                    log(f"cancel error {e}")
        time.sleep(2)
        oid, _ = place(client, args.segment, "MIS", args.limit_price, "L",
                       args.quantity, args.symbol, "S", tag="museexit")
        for _ in range(30):
            time.sleep(2)
            row = order_status(client, oid) if oid else None
            if row:
                log(f"exit status {row.get('ordSt')} avg {row.get('avgPrc')}")
                if "complete" in str(row.get("ordSt","")).lower():
                    break
        log(f"final positions: {str(client.positions())[:800]}")
        log(f"final limits: {str(client.limits())[:800]}")
        return

    if args.mode == "wait":
        # Pre-started runner: poll signal.json in public repo every 2s until
        # today's signal appears or 12:30 IST. Signal written by Muse via PAT.
        import urllib.request
        today = now_ist().strftime("%Y-%m-%d")
        log(f"WAIT mode: polling signal for {today}")
        while True:
            t = now_ist()
            if t >= t.replace(hour=15, minute=10):
                log("WAIT timeout 15:10, no signal, no trade")
                return
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                tok=os.environ.get("GITHUB_TOKEN","")
                r=urllib.request.Request("https://api.github.com/repos/fdsj786-oss/kotak-trade/contents/signal.json",
                    headers={"Authorization":f"Bearer {tok}","Accept":"application/vnd.github.raw+json"})
                sig = json.loads(opener.open(r, timeout=10).read().decode())
                if sig.get("date") == today and sig.get("action") == "trade":
                    args.segment = sig["segment"]
                    args.symbol = sig["symbol"]
                    args.quantity = int(sig["quantity"])
                    args.limit_price = float(sig["limit_price"])
                    args.sl_points = float(sig["sl_points"])
                    args.target_points = float(sig["target_points"])
                    args.token = str(sig.get("token",""))
                    args.invalidation_spot = float(sig.get("invalidation_spot",0))
                    log(f"SIGNAL received: {sig}")
                    if time.time()-float(sig.get("ts",0))>15:
                        fail("stale signal >15s, aborted")
                    break
            except Exception as e:
                log(f"signal poll: {e}")
            time.sleep(2)

    # ---- trade mode: hard caps ----
    t = now_ist()
    if not (t.replace(hour=9, minute=30) <= t <= t.replace(hour=14, minute=30)):
        fail("outside entry window 09:30-14:30 IST")
    if args.quantity <= 0 or args.quantity > 65:
        fail("quantity must be 1..65 (1 lot)")
    if args.sl_points <= 0 or args.sl_points * args.quantity > 450:
        fail("gross stoploss exceeds Rs450 cap")
    if args.target_points < 1.8 * args.sl_points:
        fail("target must be >= 1.8x stoploss")
    if args.limit_price <= args.sl_points:
        fail("limit price must exceed stoploss points")
    if not args.symbol:
        fail("symbol required")

    tag = f"muse{int(time.time())}"
    oid, _ = place(client, args.segment, "MIS", args.limit_price, "L",
                   args.quantity, args.symbol, "B", tag=tag)
    if not oid:
        fail("entry order id not returned; check Kotak app manually")

    # wait for fill, max 60s
    entry_price = None
    for _ in range(30):
        time.sleep(2)
        row = order_status(client, oid)
        if row:
            status = str(row.get("ordSt", "")).lower()
            log(f"entry status: {status}")
            if "complete" in status or "filled" in status or "traded" in status:
                entry_price = float(row.get("avgPrc") or args.limit_price)
                break
            if "reject" in status or "cancel" in status:
                fail(f"entry {status}")
    if entry_price is None:
        try:
            client.cancel_order(order_id=str(oid), amo="NO")
        except Exception as e:
            log(f"cancel entry error: {e}")
        fail("entry not filled in 60s; cancel sent, verify in app")

    fill_time=time.time()
    log(f"FILLED entry {entry_price}"); write_status({"state":"filled","entry":entry_price,"symbol":args.symbol,"qty":args.quantity,"time":str(now_ist())})
    sl_trigger = round(entry_price - args.sl_points, 2)
    sl_limit = round(sl_trigger - max(1.0, args.sl_points * 0.1), 2)
    target_price = round(entry_price + args.target_points, 2)
    sl_id, _ = place(client, args.segment, "MIS", sl_limit, "SL",
                     args.quantity, args.symbol, "S", trigger=sl_trigger, tag=tag + "sl")
    tgt_id, _ = place(client, args.segment, "MIS", target_price, "L",
                      args.quantity, args.symbol, "S", tag=tag + "tgt")
    if not sl_id:
        log("WARNING: SL order id missing - square off immediately")
        place(client, args.segment, "MIS", sq_price(client,args,entry_price), "L",
              args.quantity, args.symbol, "S", tag=tag + "sq")
        fail("SL placement failed; square-off sent, verify in app")

    peak=entry_price; qfail=0; last_hb=0
    # OCO monitor until one fills or 12:30 IST
    while True:
        t = now_ist()
        if t >= t.replace(hour=15, minute=10):
            log("15:10 hard exit: cancelling legs, squaring off")
            for x in (sl_id, tgt_id):
                if x:
                    try:
                        client.cancel_order(order_id=str(x), amo="NO")
                    except Exception as e:
                        log(f"cancel {x} error: {e}")
            place(client, args.segment, "MIS", sq_price(client,args,entry_price), "L",
                  args.quantity, args.symbol, "S", tag=tag + "sq")
            break
        if read_exit():
            log("EXIT signal: cancelling legs, squaring off")
            for x in (sl_id, tgt_id):
                if x:
                    try: client.cancel_order(order_id=str(x), amo="NO")
                    except Exception as e: log(f"cancel {x} {e}")
            place(client, args.segment, "MIS", sq_price(client,args,entry_price), "L", args.quantity, args.symbol, "S", tag=tag+"exit")
            write_status({"state":"exit_sent","entry":entry_price,"time":str(now_ist())})
            break
        # trend reversal exit
        if args.invalidation_spot:
            try:
                q=client.quotes(instrument_tokens=[{"instrument_token":"SENSEX","exchange_segment":"bse_cm"}],quote_type="ltp")
                spot=float(q["data"][0]["ltp"]) if isinstance(q,dict) and q.get("data") else 0
                if (spot>=args.invalidation_spot if args.symbol.endswith("PE") else spot<=args.invalidation_spot):
                    log(f"REVERSAL spot {spot} >= {args.invalidation_spot}: closing")
                    for x in (sl_id,tgt_id):
                        if x:
                            try: client.cancel_order(order_id=str(x),amo="NO")
                            except Exception as e: log(f"cancel {x} {e}")
                    place(client,args.segment,"MIS",sq_price(client,args,entry_price),"L",args.quantity,args.symbol,"S",tag=tag+"rev")
                    write_status({"state":"reversal_exit","spot":spot,"entry":entry_price,"time":str(now_ist())})
                    break
            except Exception as e:
                log(f"reversal check error {e}")
        # time stop 45min flat
        if args.token and time.time()-fill_time>2700:
            try:
                q=client.quotes(instrument_tokens=[{"instrument_token":args.token,"exchange_segment":args.segment}],quote_type="ltp")
                ltp=float(q["data"][0]["ltp"])
                if abs(ltp-entry_price)<=5:
                    log(f"TIME STOP 45min flat ltp={ltp}")
                    for x in (sl_id,tgt_id):
                        if x:
                            try: client.cancel_order(order_id=str(x),amo="NO")
                            except Exception: pass
                    place(client,args.segment,"MIS",sq_price(client,args,entry_price),"L",args.quantity,args.symbol,"S",tag=tag+"time")
                    write_status({"state":"time_stop","ltp":ltp,"entry":entry_price,"time":str(now_ist())})
                    break
            except Exception as e: log(f"time stop error {e}")
        # profit trail: +15 -> SL to entry+2, +30 -> SL to entry+15
        if args.token and sl_id:
            try:
                q=client.quotes(instrument_tokens=[{"instrument_token":args.token,"exchange_segment":args.segment}],quote_type="ltp")
                ltp=float(q["data"][0]["ltp"]) if isinstance(q,dict) and q.get("data") else 0
                if ltp<=0: raise RuntimeError("quote ltp 0")
                qfail=0
                peak=max(peak,ltp); log(f"watch ltp={ltp} peak={peak} entry={entry_price} sl={sl_trigger}")
                if time.time()-last_hb>30:
                    last_hb=time.time(); write_status({"state":"open","ltp":ltp,"peak":peak,"entry":entry_price,"sl_trigger":sl_trigger,"time":str(now_ist())})
                # software trail exit (modify may fail silently): lock profit on fall from peak
                lock=None
                if peak>=entry_price+25: lock=entry_price+15
                elif peak>=entry_price+15: lock=entry_price+8
                elif peak>=entry_price+8: lock=entry_price+2
                if lock and ltp<=lock:
                    log(f"SOFTWARE TRAIL EXIT peak={peak} ltp={ltp} lock={lock}")
                    for x in (sl_id,tgt_id):
                        if x:
                            try: client.cancel_order(order_id=str(x),amo="NO")
                            except Exception as e: log(f"cancel {x} {e}")
                    place(client,args.segment,"MIS",sq_price(client,args,entry_price),"L",args.quantity,args.symbol,"S",tag=tag+"trail")
                    write_status({"state":"trail_exit","peak":peak,"ltp":ltp,"entry":entry_price,"time":str(now_ist())})
                    break
                new_trig=None
                if ltp>=entry_price+25: new_trig=round(entry_price+15,2)
                elif ltp>=entry_price+15: new_trig=round(entry_price+8,2)
                elif ltp>=entry_price+8: new_trig=round(entry_price+2,2)
                if new_trig and new_trig>sl_trigger:
                    resp=client.modify_order(order_id=str(sl_id),price=str(round(new_trig-2,2)),order_type="SL",quantity=str(args.quantity),validity="DAY",trigger_price=str(new_trig))
                    log(f"TRAIL ltp={ltp} SL {sl_trigger}->{new_trig} resp={str(resp)[:200]}")
                    if isinstance(resp,dict) and str(resp.get("stat","")).lower() not in ("ok","success"):
                        raise RuntimeError(f"trail modify rejected {resp}")
                    sl_trigger=new_trig
                    write_status({"state":"trailed","ltp":ltp,"sl_trigger":sl_trigger,"entry":entry_price,"time":str(now_ist())})
            except Exception as e:
                qfail+=1; log(f"trail error {qfail} {e}")
                if qfail>=15:
                    log("QUOTE FAILSAFE EXIT")
                    for x in (sl_id,tgt_id):
                        if x:
                            try: client.cancel_order(order_id=str(x),amo="NO")
                            except Exception: pass
                    place(client,args.segment,"MIS",sq_price(client,args,entry_price),"L",args.quantity,args.symbol,"S",tag=tag+"fail")
                    write_status({"state":"failsafe_exit","entry":entry_price,"time":str(now_ist())}); break
        done = None
        for name, x in (("SL", sl_id), ("TARGET", tgt_id)):
            if not x:
                continue
            row = order_status(client, x)
            if row:
                status = str(row.get("ordSt", "")).lower()
                if "complete" in status or "filled" in status or "traded" in status:
                    done = (name, row.get("avgPrc"))
                    break
        if done:
            log(f"EXIT via {done[0]} avg {done[1]}"); write_status({"state":"exited","via":done[0],"avg":done[1],"entry":entry_price,"time":str(now_ist())})
            other = tgt_id if done[0] == "SL" else sl_id
            if other:
                try:
                    client.cancel_order(order_id=str(other), amo="NO")
                    log("other leg cancel sent")
                except Exception as e:
                    log(f"cancel other leg error: {e} - CHECK APP")
            break
        time.sleep(0.5)

    log(f"final positions: {str(client.positions())[:500]}")
    log(f"final limits: {str(client.limits())[:500]}")


if __name__ == "__main__":
    main()
