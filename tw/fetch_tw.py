# -*- coding: utf-8 -*-
"""
fetch_tw.py — 從證交所 / 櫃買中心官方公開資料抓台股日資料（不依賴 CMoney）

存檔（data/tw/ 底下，可直接放進 git）：
  daily/YYYY/YYYYMMDD.csv.gz   每日全部上市櫃股票：代號、名稱、市場、收盤、成交金額、成交股數
  exright/YYYYMM.csv           除權息 / 減資等參考價（算報酬用：除權息日報酬 = 收盤 / 參考價 − 1）
  industry.csv                 上市櫃公司產業別（官方代碼 → 名稱，名稱與 CMoney 一致）
  holidays.txt                 查過但沒有交易的日期（避免重查）

用法
  python fetch_tw.py                     # 補到最新交易日（預設往回檢查 10 天）
  python fetch_tw.py --start 2024-06-01  # 回補歷史（已存在的日期會跳過）
慢慢抓：每個請求間隔 3.5 秒、失敗退避重試；證交所短時間請求太多會暫時封鎖 IP。
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "tw"
DAILY, EXR = DATA / "daily", DATA / "exright"
HOLI = DATA / "holidays.txt"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0 Safari/537.36", "Accept": "application/json,text/plain,*/*"}
GAP = 3.5
_last = [0.0]

# 官方產業代碼 → 名稱（與 CMoney 產業名稱一致，2026-12-22 比對 1,970 檔全數相同）
IND = {"01": "水泥工業", "02": "食品工業", "03": "塑膠工業", "04": "紡織纖維", "05": "電機機械", "06": "電器電纜",
       "08": "玻璃陶瓷", "09": "造紙工業", "10": "鋼鐵工業", "11": "橡膠工業", "12": "汽車工業", "14": "建材營建",
       "15": "航運業", "16": "觀光餐旅", "17": "金融保險", "18": "貿易百貨", "19": "綜合", "20": "其他",
       "21": "化學工業", "22": "生技醫療", "23": "油電燃氣", "24": "電子–半導體", "25": "電子–電腦及週邊設備",
       "26": "電子–光電", "27": "電子–通信網路", "28": "電子–電子零組件", "29": "電子–電子通路", "30": "電子–資訊服務",
       "31": "電子–其他電子", "32": "文化創意", "33": "農業科技", "34": "電子商務", "35": "綠能環保",
       "36": "數位雲端", "37": "運動休閒", "38": "居家生活", "91": "存託憑證"}


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


def get_json(url: str, tries: int = 5):
    for i in range(tries):
        wait = GAP - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        try:
            r = requests.get(url, headers=UA, timeout=45)
            if r.status_code == 200 and r.content.strip():
                return r.json()
            log(f"  HTTP {r.status_code}，重試 {i + 1}/{tries}")
        except Exception as e:
            log(f"  {type(e).__name__}，重試 {i + 1}/{tries}")
        time.sleep(min(120, 10 * 2 ** i))     # 10, 20, 40, 80, 120 秒
    raise RuntimeError(f"抓取失敗：{url}")


def num(s):
    return pd.to_numeric(pd.Series(s, dtype="object").astype(str).str.replace(",", "", regex=False)
                         .str.replace("--", "", regex=False).str.strip(), errors="coerce")


# --------------------------------------------------------------------------------------------- daily quotes
def twse_day(d: date) -> pd.DataFrame | None:
    j = get_json(f"https://www.twse.com.tw/exchangeReport/MI_INDEX?response=json&date={d:%Y%m%d}&type=ALLBUT0999")
    if j.get("stat") != "OK":
        return None
    tabs = j.get("tables") or []
    t = next((x for x in tabs if "每日收盤行情" in (x.get("title") or "")), None)
    if t is None or not t.get("data"):
        return None
    df = pd.DataFrame(t["data"], columns=t["fields"])
    return pd.DataFrame({"code": df["證券代號"].str.strip(), "name": df["證券名稱"].str.strip(), "mkt": "TWSE",
                         "close": num(df["收盤價"]).values, "amount": num(df["成交金額"]).values,
                         "volume": num(df["成交股數"]).values,
                         "bid": num(df["最後揭示買價"]).values, "ask": num(df["最後揭示賣價"]).values})


def tpex_day(d: date) -> pd.DataFrame | None:
    j = get_json(f"https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date={d:%Y/%m/%d}&type=EW&response=json")
    tabs = j.get("tables") or []
    if not tabs or not tabs[0].get("data"):
        return None
    t = tabs[0]
    df = pd.DataFrame(t["data"], columns=t["fields"])
    if str(j.get("date", "")) and str(j.get("date"))[:8] not in (f"{d:%Y%m%d}",):
        # 櫃買非交易日有時回傳最近交易日的資料，用日期欄位確認
        jd = str(j.get("date"))
        if jd and jd[:8] != f"{d:%Y%m%d}":
            return None
    return pd.DataFrame({"code": df["代號"].str.strip(), "name": df["名稱"].str.strip(), "mkt": "TPEx",
                         "close": num(df["收盤"]).values, "amount": num(df["成交金額(元)"]).values,
                         "volume": num(df["成交股數"]).values,
                         "bid": num(df["最後買價"]).values, "ask": num(df["最後賣價"]).values})


def day_path(d: date) -> Path:
    return DAILY / f"{d:%Y}" / f"{d:%Y%m%d}.csv.gz"


def has_bidask(p: Path) -> bool:
    with gzip.open(p, "rt", encoding="utf-8") as g:
        return "bid" in g.readline()


def fetch_day(d: date) -> str:
    a = twse_day(d)
    if a is None:
        return "holiday"
    b = tpex_day(d)
    if b is None or len(b) < 0.5 * len(a):
        raise RuntimeError(f"{d} 證交所有資料但櫃買沒有（或太少），稍後再試")
    df = pd.concat([a, b], ignore_index=True)
    # 只留股票（4 碼普通股／特別股、91 開頭存託憑證），去掉權證、ETF、債券等
    df = df[df["code"].str.match(r"^(\d{4}[A-Z]?|91\d{4})$")]
    df.insert(0, "date", f"{d:%Y-%m-%d}")
    p = day_path(d)
    p.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as g:    # mtime=0：內容相同 → 檔案相同，git 不會有假變更
        g.write(df.to_csv(index=False).encode("utf-8"))
    p.write_bytes(buf.getvalue())
    return f"{len(a)} + {len(b)} 檔"


# --------------------------------------------------------------------------------------------- ex-rights
def roc(s: str) -> str:
    s = str(s).strip().replace("年", "/").replace("月", "/").replace("日", "")
    y, m, dd = s.split("/")
    return f"{int(y) + 1911:04d}-{int(m):02d}-{int(dd):02d}"


def fetch_exright_month(y: int, m: int) -> int:
    start = date(y, m, 1)
    end = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
    end = min(end, date.today())
    rows = []
    j = get_json(f"https://www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate={start:%Y%m%d}&endDate={end:%Y%m%d}&response=json")
    if j.get("stat") == "OK":
        for r in j.get("data") or []:
            rows.append(dict(date=roc(r[0]), code=str(r[1]).strip(), mkt="TWSE", prev_close=r[3], ref=r[4], kind=r[6]))
    j = get_json(f"https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ?startDate={start:%Y/%m/%d}&endDate={end:%Y/%m/%d}&response=json")
    for t in j.get("tables") or []:
        for r in t.get("data") or []:
            rows.append(dict(date=roc(r[0]), code=str(r[1]).strip(), mkt="TPEx", prev_close=r[3], ref=r[4], kind=r[8]))
    df = pd.DataFrame(rows, columns=["date", "code", "mkt", "prev_close", "ref", "kind"])
    for c in ["prev_close", "ref"]:
        df[c] = num(df[c]).values
    EXR.mkdir(parents=True, exist_ok=True)
    df.to_csv(EXR / f"{y:04d}{m:02d}.csv", index=False, encoding="utf-8")
    return len(df)


# --------------------------------------------------------------------------------------------- industry
def fetch_industry() -> int:
    a = get_json("https://openapi.twse.com.tw/v1/opendata/t187ap03_L")
    b = get_json("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O")
    df = pd.concat([
        pd.DataFrame({"code": [x["公司代號"].strip() for x in a], "name": [x["公司簡稱"].strip() for x in a],
                      "ind_code": [x["產業別"].strip() for x in a], "mkt": "TWSE"}),
        pd.DataFrame({"code": [x["SecuritiesCompanyCode"].strip() for x in b],
                      "name": [x["CompanyAbbreviation"].strip() for x in b],
                      "ind_code": [x["SecuritiesIndustryCode"].strip() for x in b], "mkt": "TPEx"}),
    ], ignore_index=True)
    if len(df) < 1500:
        raise RuntimeError(f"產業別資料只有 {len(df)} 筆，不完整")
    df["industry"] = df["ind_code"].map(IND)
    unknown = sorted(set(df.loc[df["industry"].isna(), "ind_code"]))
    if unknown:
        log("  注意：未知產業代碼（請補進 IND）：", unknown)
    df.to_csv(DATA / "industry.csv", index=False, encoding="utf-8")
    # 累積歷史：已下市的股票不在最新名單裡，保留最後一次看到的產業別
    hp = DATA / "industry_hist.csv"
    today = f"{date.today():%Y-%m-%d}"
    cur = df.assign(last_seen=today)[["code", "mkt", "name", "ind_code", "industry", "last_seen"]]
    if hp.exists():
        old = pd.read_csv(hp, dtype=str)
        cur = pd.concat([old, cur.astype(str)]).drop_duplicates(["code", "mkt"], keep="last")
    cur.sort_values(["mkt", "code"]).to_csv(hp, index=False, encoding="utf-8")
    return len(df)


# --------------------------------------------------------------------------------------------- main
def main():
    global GAP
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", help="回補起日 YYYY-MM-DD（預設：今天往回 --days 天）")
    ap.add_argument("--end", help="迄日（預設今天）")
    ap.add_argument("--days", type=int, default=10)
    ap.add_argument("--no-industry", action="store_true")
    ap.add_argument("--force", action="store_true", help="已存在但缺買賣價欄位的日期也重抓")
    ap.add_argument("--gap", type=float, default=GAP, help="請求間隔秒數（回補大量歷史時可加大）")
    a = ap.parse_args()
    GAP = a.gap
    sys.stdout.reconfigure(encoding="utf-8")
    DATA.mkdir(parents=True, exist_ok=True)
    today = date.today()
    end = date.fromisoformat(a.end) if a.end else today
    start = date.fromisoformat(a.start) if a.start else end - timedelta(days=a.days)
    holidays = set(HOLI.read_text(encoding="utf-8").split()) if HOLI.exists() else set()

    if not a.no_industry:
        log("產業別：", fetch_industry(), "筆")

    # 台北時間 15:00 前不抓當天（收盤資料還沒出來）
    now_tw = datetime.now(timezone.utc) + timedelta(hours=8)
    last_ok = now_tw.date() if now_tw.hour >= 15 else now_tw.date() - timedelta(days=1)
    d, n_new, months = start, 0, set()
    while d <= min(end, last_ok):
        ds = f"{d:%Y-%m-%d}"
        p = day_path(d)
        need = (not p.exists()) or (a.force and not has_bidask(p))
        if d.weekday() < 5 and ds not in holidays and need:
            res = fetch_day(d)
            log(ds, res)
            if res == "holiday":
                if d < last_ok:                 # 當天查不到可能只是還沒公布，不記成休市
                    holidays.add(ds)
            else:
                n_new += 1
                months.add((d.year, d.month))
        d += timedelta(days=1)
    HOLI.write_text("\n".join(sorted(holidays)) + "\n", encoding="utf-8")

    # 除權息：新抓到的月份 + 最近一個月（公告可能晚到）
    months.add((last_ok.year, last_ok.month))
    for y, m in sorted(months):
        if date(y, m, 1) >= start.replace(day=1) or (y, m) == (last_ok.year, last_ok.month):
            log(f"除權息 {y}-{m:02d}：", fetch_exright_month(y, m), "筆")
    log(f"完成，新增 {n_new} 個交易日")


if __name__ == "__main__":
    main()
