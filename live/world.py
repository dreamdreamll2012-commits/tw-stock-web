"""V8.40 international quote display only. Shared local/cloud collector.
No broker connections, domestic price reconstruction, or signal computation."""
import json, math, os, re, sys, tempfile, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote

GROUPS=[
 ("美股收盤",[("^DJI","道瓊",""),("^GSPC","S&P500",""),("^IXIC","那斯達克",""),("^SOX","費半","")]),
 ("美股期貨",[("YM=F","道瓊期貨",""),("NQ=F","那斯達克100期貨",""),("ES=F","標普500期貨",""),("^VIX","VIX恐慌指數","")]),
 ("日韓今天",[("^N225","日經",""),("^KS11","韓國KOSPI","")]),
 ("台股相關",[("TSM","台積電ADR",""),("TWD=X","美元兌台幣","台幣貶值時上漲")]),
 ("原物料／利率",[("CL=F","原油","塑化、航運成本"),("GC=F","黃金","避險情緒"),("HG=F","銅","電線電纜"),("DX-Y.NYB","美元指數","走強時外資較常賣台股"),("^TNX","美10年債殖利率","上升時壓抑高本益比科技股")])]
TZ=timezone(timedelta(hours=8))
EXPECTED=sum(len(x) for _,x in GROUPS)
MAX_AGE=1800
def finite(v):
    try:return type(v) in (int,float) and math.isfinite(v)
    except (OverflowError,TypeError):return False
def valid_epoch(v,now):return type(v) in (int,float) and finite(v) and 946684800<=v<=now+60
def day(t,off):return datetime.fromtimestamp(t+off,timezone.utc).strftime("%Y%m%d")
def nth_sunday(y,mon,n):
    """某月第 n 個星期日（n=-1＝最後一個），回傳日期。"""
    if n>0:
        d=datetime(y,mon,1,tzinfo=timezone.utc);return d+timedelta(days=(6-d.weekday())%7+7*(n-1))
    d=datetime(y,mon,31,tzinfo=timezone.utc);return d-timedelta(days=(d.weekday()+1)%7)
ZONES={"America/New_York":("US",-18000),"America/Chicago":("US",-21600),"Europe/London":("UK",0)}
def zone_offset(name,t):
    """V11.21：那個時間點當地真正的時差（含夏令時間）。不認得的時區回 None。
    Yahoo 只給「現在」的時差；拿冬天的時差去算夏天的 K 線，日期會少一天，還會跟假日縮短交易那根撞在同一天。"""
    z=ZONES.get(name)
    if not z:return None
    kind,std=z;y=datetime.fromtimestamp(t,timezone.utc).year
    if kind=="US":a=nth_sunday(y,3,2).timestamp()+7200-std;b=nth_sunday(y,11,1).timestamp()+3600-std
    else:a=nth_sunday(y,3,-1).timestamp()+3600;b=nth_sunday(y,10,-1).timestamp()+3600
    return std+(3600 if a<=t<b else 0)
def kid(sym):return re.sub(r"[^A-Za-z0-9]","_",sym).strip("_")
def safe_json(p):
    try:
        with open(p,encoding="utf-8") as f:return json.load(f)
    except (OSError,ValueError):return None
def atomic(p,z):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=".world840-",suffix=".tmp",dir=p.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            json.dump(z,f,ensure_ascii=False,allow_nan=False,separators=(",",":"));f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def fetch(sym):
    url="https://query1.finance.yahoo.com/v8/finance/chart/"+quote(sym,safe="")+"?range=2y&interval=1d"
    try:
        req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0"})
        with urllib.request.urlopen(req,timeout=8) as r:
            raw=r.read(2*1024*1024+1)
            if len(raw)>2*1024*1024:return None
            return json.loads(raw)
    except (OSError,ValueError):return None
def evening_session(sym,ts,off,quote_t):
    """V10.12：期貨／美元指數每天美東傍晚 18:00 後就開始下一個交易時段，但日曆日還是同一天，
    所以最後兩根會同一個日期：前一根＝剛結束的時段，最後一根＝新時段的即時報價。
    只認這一種（限這些商品、傍晚 18 點後、只有最後一根、時間跟報價對得上）；其他日期重複一律照舊拒收。"""
    if not (sym.endswith("=F") or sym=="DX-Y.NYB") or len(ts)<3:return False
    a,b=ts[-2],ts[-1]
    return day(a,off)==day(b,off)==day(quote_t,off) and int((b+off)%86400)>=64800 and int((a+off)%86400)<64800 and abs(b-quote_t)<=3600
def next_weekday(ds):
    d=datetime.strptime(ds,"%Y%m%d")+timedelta(days=1)
    while d.weekday()>4:d+=timedelta(days=1)
    return d.strftime("%Y%m%d")
def parse(sym,js,now):
    """Only actual regularMarketTime/Price is a timestamped quote. Daily bar
    timestamp is NOT quote time. Never substitute request time or zeros."""
    try:
        r=js["chart"]["result"][0];m=r["meta"];q=r["indicators"]["quote"][0];ts=r["timestamp"]
        if m.get("symbol")!=sym:return None
        t=m.get("regularMarketTime");c=m.get("regularMarketPrice");off=m.get("gmtoffset")
        if not valid_epoch(t,now) or not finite(c) or c<=0 or not finite(off) or abs(off)>14*3600:return None
        if not isinstance(ts,list) or len(ts)>1000 or not ts:return None
        if any(not valid_epoch(x,now) for x in ts) or any(a>=b for a,b in zip(ts,ts[1:])):return None
        qday=day(t,off);bars=[];closes=[];seen=set()
        zone=m.get("exchangeTimezoneName");local=zone_offset(zone,t)==off      # 算出來的時差跟 Yahoo 給的一致才採用，否則照舊
        bday=lambda x:day(x,zone_offset(zone,x) if local else off)
        dates=[bday(x) for x in ts];twice={d for d in dates[:-5] if dates.count(d)>1}-set(dates[-5:])      # 很久以前的重複日期：那天不畫，不影響現在的報價
        # 新時段的即時那根，日期記成下一個交易日；漲跌跟剛結束的時段收盤比
        night=evening_session(sym,ts,off,t);barday=next_weekday(qday) if night else qday
        for i,bt in enumerate(ts):
            ds=barday if night and i==len(ts)-1 else dates[i]
            if ds in twice:continue
            if ds in seen:return None
            seen.add(ds)
            if ds>barday:continue
            close=q["close"][i]
            if finite(close) and close>0 and ds<barday:closes.append((ds,close))
            o,h,l=(q[k][i] for k in ("open","high","low"))
            v=(q.get("volume") or [None]*len(ts))[i]
            if ds==barday and (close is None or finite(close)):close=c
            if not all(finite(x) and x>0 for x in (o,h,l,close)) or h<max(o,l) or l>o:continue
            if ds==barday:h=max(h,c);l=min(l,c)
            if not l<=close<=h:continue
            if bars and ds<=bars[-1][0]:return None
            bars.append([ds,round(o,4),round(h,4),round(l,4),round(close,4),int(v) if finite(v) and v>=0 else None])
        if not closes or night and closes[-1][0]!=qday:return None
        prev=closes[-1][1]
        # 前一個交易日 Yahoo 沒給收盤（空的）：不可以拿更早一天當「昨收」，改用 Yahoo 同一份回應裡自己寫的漲跌幅
        gap=[d for d,v in zip(dates,q["close"]) if closes[-1][0]<d<qday and not finite(v) and datetime.strptime(d,"%Y%m%d").weekday()<5]
        p2=m.get("regularMarketChangePercent")
        if gap and not night and finite(p2) and -90<p2<900:prev=c/(1+p2/100)
        return {"quote_ts":int(t),"quote_day":qday,"bar_day":barday,"c":round(c,4),"chg":round(c-prev,4),"pct":round((c/prev-1)*100,2),"sp":[round(v,4) for _,v in closes[-19:]]+[round(c,4)],"k":bars}
    except (TypeError,KeyError,IndexError,ValueError,OverflowError):return None
def valid_price(x):
    return isinstance(x,dict) and not x.get("na") and all(finite(x.get(k)) for k in ("c","chg","pct")) and x["c"]>0
def previous_cards(prior):
    out={}
    if not isinstance(prior,dict):return out
    for g in prior.get("cards",[]) if isinstance(prior.get("cards"),list) else []:
        if not isinstance(g,dict):continue
        for x in g.get("items",[]) if isinstance(g.get("items"),list) else []:
            if isinstance(x,dict) and isinstance(x.get("n"),str):out[x["n"]]=x
    return out
def quality(t,now):
    return "近期報價" if now-t<=MAX_AGE else "報價較早／可能休市"
def collect(out,prior=None,*,source="local",fetcher=fetch,clock=time.time):
    """All expected instruments appear, failed fetch retains known previous price
    without moving its quote time. Never roll quote timestamp backward."""
    root=Path(out);old=previous_cards(prior or {});started=int(clock())
    specs=[(sym,n,note) for _,items in GROUPS for sym,n,note in items]
    odd=[]
    def job(spec):
        sym=spec[0]
        try:
            js=fetcher(sym);checked=int(clock());x=parse(sym,js,checked)
            if js is not None and x is None:odd.append(sym)      # 有抓到資料，但格式沒過
            return x,checked
        except Exception:return None,int(clock())
    with ThreadPoolExecutor(max_workers=4) as pool:results=dict(zip((x[0] for x in specs),pool.map(job,specs)))
    now=int(clock());groups=[];back=[];received=fresh=retained=failed=regressed=0
    for g,syms in GROUPS:
        items=[]
        for sym,n,note in syms:
            x,checked=results[sym];p=old.get(n);dec=3 if sym=="TWD=X" else 2
            prev_ts=p.get("quote_ts") if valid_price(p) else None
            proven_old=valid_epoch(prev_ts,now) and p.get("sym")==sym if isinstance(p,dict) else False
            regression=bool(x and proven_old and (x["quote_ts"]<prev_ts or (x["quote_ts"]==prev_ts and x["c"]!=p["c"])))
            # V11.51：收盤後 Yahoo 會把同一筆收盤價改成最後版本（時間相同、或往回一點）。報價已經超過半小時沒動＝收盤了，採用新的，不要卡在舊價一整晚
            if regression and x["quote_day"]==p.get("quote_day") and now-prev_ts>=1800 and prev_ts-x["quote_ts"]<=1800:regression=False
            if regression:back.append(n)
            if x and not regression:
                received+=1;state=quality(x["quote_ts"],now);fresh+=int(state=="近期報價")
                y={k:v for k,v in x.items() if k not in ("k","bar_day")}
                y.update(n=n,sym=sym,dec=dec,note=note,checked_ts=checked,quality=state,source=source,old=int(state!="近期報價"))
                # Versioned chart names prevent cloud/local or newer/older chart confusion.
                # Stable quote timestamp suffices; same-time price conflicts are rejected.
                if len(x["k"])>=2 and x["k"][-1][0]==x["bar_day"] and x["k"][-1][4]==x["c"]:
                    ident=kid(sym)+"_"+str(x["quote_ts"])
                    path=root/"m"/(ident+".json")
                    atomic(path,{"n":n,"dec":dec,"k":x["k"],"quote_ts":x["quote_ts"],"sym":sym})
                    y["id"]=ident
                items.append(y)
            else:
                failed+=1;regressed+=int(regression)
                if valid_price(p):
                    retained+=1
                    y={k:p[k] for k in ("n","c","chg","pct","sp","dec","note","sym","quote_ts","quote_day","source","id") if k in p}
                    if not proven_old:
                        for k in ("quote_ts","quote_day","id","source"):y.pop(k,None)
                    else:
                        if y.get("id")!=kid(sym)+"_"+str(int(prev_ts)) or y.get("source")!=source:y.pop("id",None)
                    y["sp"]=[v for v in y.get("sp",[]) if finite(v) and v>0][-20:] if isinstance(y.get("sp"),list) else []
                    y["dec"]=dec
                    y["note"]=note
                    y.update(n=n,sym=sym,checked_ts=checked,quality="未更新／保留前值",old=1)
                    items.append(y)
                else:items.append({"n":n,"sym":sym,"na":1,"checked_ts":checked,"quality":"缺報價","old":1})
        groups.append({"g":g,"items":items})
    # No TSF fallback is fabricated; original local night card stays visibly date-unverified.
    night=old.get("台指期夜盤")
    if source=="local" and valid_price(night):
        y={k:night[k] for k in ("n","c","chg","pct","sp","dec","note") if k in night}
        y.update(quality="夜盤舊參考／時間未驗證",old=1,source="local",dec=0,sp=[v for v in y.get("sp",[]) if finite(v) and v>0][-20:] if isinstance(y.get("sp"),list) else [],note="保留前值")
        if night.get("id")=="TXF":y["id"]="TXF"
        next(g for g in groups if g["g"]=="台股相關")["items"].append(y)
    z={"schema":840,"source":source,"ts":now,"time":datetime.fromtimestamp(now,TZ).strftime("%m/%d %H:%M"),"started":started,
       "expected":EXPECTED,"received":received,"fresh":fresh,"failed":failed,"retained":retained,"regressed":regressed,"rejected":[n for sym,n,_ in specs if sym in odd],"back":back,
       "missing":[x["n"] for g in groups for x in g["items"] if x.get("quality") in ("未更新／保留前值","缺報價")],"cards":groups}
    return z
def prune(out,z):
    """Only remove own versioned chart files no longer referenced; leave all original K files."""
    keep={x.get("id") for g in z["cards"] for x in g["items"]}
    m=Path(out)/"m"
    if not m.is_dir():return
    syms={kid(s) for _,items in GROUPS for s,_,_ in items}
    for p in m.glob("*.json"):
        match=re.fullmatch(r"(.+)_(\d{10})\.json",p.name)
        if match and match[1] in syms and p.stem not in keep:
            try:p.unlink()
            except OSError:pass
def main(out):
    root=Path(out);old=safe_json(root/"world.json")
    z=collect(root,old,source="cloud");atomic(root/"world.json",z);prune(root,z)
    print("完整輪詢：收到 %d/%d，近期 %d，缺回應 %d，保留前值 %d"%(z["received"],z["expected"],z["fresh"],z["failed"],z["retained"]))
if __name__=="__main__":main(sys.argv[1] if len(sys.argv)>1 else "out")
