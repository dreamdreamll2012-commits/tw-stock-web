# -*- coding: utf-8 -*-
# 雲端（GitHub Actions）每 15 分鐘跑一次：抓美股、美股期貨、日韓、台積電ADR、匯率、原物料的最新報價和日K，
# 寫成 world.json 和 m/<代號>.json，推到倉庫的 live 分支。網頁會優先讀這份，電腦關機也會更新。
# 這個檔案由選股程式自動上傳，不用手動改。
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
GROUPS = [
    ("美股", [("^DJI", "道瓊", ""), ("^GSPC", "S&P500", ""), ("^IXIC", "那斯達克", ""), ("^SOX", "費半", "")]),
    ("美股期貨", [("YM=F", "道瓊期貨", ""), ("NQ=F", "那斯達克100期貨", ""), ("ES=F", "標普500期貨", ""),
              ("^VIX", "VIX恐慌指數", "")]),
    ("日韓今天", [("^N225", "日經", ""), ("^KS11", "韓國KOSPI", "")]),
    ("台股相關", [("TSM", "台積電ADR", ""), ("TWD=X", "美元兌台幣", "台幣貶值時上漲")]),
    ("原物料／利率", [("CL=F", "原油", "塑化、航運成本"), ("GC=F", "黃金", "避險情緒"), ("HG=F", "銅", "電線電纜"),
                ("DX-Y.NYB", "美元指數", "走強時外資較常賣台股"), ("^TNX", "美10年債殖利率", "上升時壓抑高本益比科技股")]),
]


def utc(t):
    return datetime(1970, 1, 1) + timedelta(seconds=t)


def fetch(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            time.sleep(2 + i * 3)
    return None


def info(sym):
    js = fetch("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=2y&interval=1d"
               % sym.replace("^", "%5E").replace("=", "%3D"))
    try:
        r = js["chart"]["result"][0]
        q0 = r["indicators"]["quote"][0]
        ts = r["timestamp"]
        meta = r.get("meta") or {}
        off = meta.get("gmtoffset", -18000)
        pairs = [(utc(t + off).date(), c) for t, c in zip(ts, q0["close"]) if c is not None]
        rmp, rmt = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
        if rmp and rmt:
            rd = utc(rmt + off).date()
            if pairs and rd > pairs[-1][0]:
                pairs.append((rd, rmp))
            elif pairs and rd == pairs[-1][0]:
                pairs[-1] = (rd, rmp)
        if len(pairs) < 2:
            return None
        kk = []
        for i, t in enumerate(ts):
            o, h, l, c = q0["open"][i], q0["high"][i], q0["low"][i], q0["close"][i]
            if c is None and i == len(ts) - 1 and rmp:
                c = rmp
            if None in (o, h, l, c) or c <= 0:
                continue
            v = ((q0.get("volume") or [None] * len(ts))[i]) or 0
            kk.append([utc(t + off).date().strftime("%Y%m%d"), round(o, 4), round(h, 4), round(l, 4), round(c, 4), int(v)])
        if kk and rmp and pairs[-1][0].strftime("%Y%m%d") == kk[-1][0]:
            kk[-1][4] = round(rmp, 4)
            kk[-1][2] = max(kk[-1][2], kk[-1][4]); kk[-1][3] = min(kk[-1][3], kk[-1][4])
        return {"last": pairs[-1][1], "prev": pairs[-2][1], "date": pairs[-1][0],
                "spark": [round(c, 4) for _, c in pairs[-20:]], "k": kk}
    except Exception:
        return None


def main(out):
    os.makedirs(os.path.join(out, "m"), exist_ok=True)
    now_tw = datetime.utcnow() + timedelta(hours=8)
    cards, ok = [], 0
    for g, syms in GROUPS:
        items = []
        for sym, name, note in syms:
            x = info(sym)
            if not x:
                items.append({"n": name, "na": 1})
                continue
            ok += 1
            dec = 3 if sym == "TWD=X" else 2
            if g in ("美股", "台股相關") and not note:
                note = "%d/%d" % (x["date"].month, x["date"].day)
            if g == "日韓今天":
                note = "盤中" if x["date"] == now_tw.date() else "昨收"
            kid = re.sub(r"[^A-Za-z0-9]", "_", sym).strip("_")
            with open(os.path.join(out, "m", kid + ".json"), "w", encoding="utf-8") as f:
                json.dump({"n": name, "dec": dec, "k": x["k"]}, f, ensure_ascii=False, separators=(",", ":"))
            items.append({"n": name, "c": round(x["last"], 4), "chg": round(x["last"] - x["prev"], 4),
                          "pct": round((x["last"] / x["prev"] - 1) * 100, 2), "sp": x["spark"], "dec": dec,
                          "note": note, "old": 0, "id": kid})
        cards.append({"g": g, "items": items})
    if ok == 0:
        print("一個報價都沒抓到，這次不更新")
        sys.exit(1)
    with open(os.path.join(out, "world.json"), "w", encoding="utf-8") as f:
        json.dump({"time": now_tw.strftime("%m/%d %H:%M"), "ts": int(time.time()), "cards": cards}, f,
                  ensure_ascii=False, separators=(",", ":"))
    print("完成：%d 檔，%s" % (ok, now_tw.strftime("%m/%d %H:%M")))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "out")
