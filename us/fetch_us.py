# -*- coding: utf-8 -*-
"""
fetch_us.py — 美股產業 ETF 追蹤用資料（不依賴 CMoney）

  價格：Alpaca 日 K（feed=sip）。ETF 抓兩種：split（只調分割，畫 K 線、均線用）與 all（含股利，算相對強弱用）；
        成分股抓 all（算廣度、個股貢獻用）。每次全部重抓（含股利調整會回頭改歷史，所以不存舊價格）。
  成分股：各 ETF 官網每日持股（SPDR = SSGA、iShares、VanEck、First Trust、Global X）。抓不到時沿用上次成功的檔案。
          大盤廣度用 SPY 的持股（= S&P 500）。
  API key：環境變數 APCA_API_KEY_ID、APCA_API_SECRET_KEY（雲端排程的環境設定裡填，不要寫進程式或 repo）。

輸出：data/us/holdings/<ETF>.csv（ticker, name, weight）、cache/us/*.csv.gz（價格，不進 git）
"""
from __future__ import annotations

try:                                    # 公司網路有 SSL 檢查時用 Windows 憑證庫（必須在 import requests 之前）；雲端不需要
    import truststore
    truststore.inject_into_ssl()
except Exception:
    pass

import io
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
HOLD = ROOT / "data" / "us" / "holdings"
CACHE = ROOT / "cache" / "us"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from us_calc import ALL_ETF, BENCH  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
YEARS_BACK = 3           # 200 日均線暖機 + 2 年圖表
SSGA = "https://www.ssga.com/us/en/intermediary/library-content/products/fund-data/etfs/us/holdings-daily-us-en-{}.xlsx"
ISHARES = {"SOXX": "239705/ishares-phlx-semiconductor-etf", "IGV": "239771/ishares-north-american-techsoftware-etf",
           "IBB": "239699/ishares-nasdaq-biotechnology-etf", "IHI": "239516/ishares-us-medical-devices-etf",
           "ITB": "239512/ishares-us-home-construction-etf", "ITA": "239502/ishares-us-aerospace-defense-etf"}
VANECK = {"SMH": "semiconductor-etf-smh", "OIH": "oil-services-etf-oih"}
FIRSTTRUST = {"CIBR"}       # First Trust：官網持股網頁表格
GLOBALX = {"BUG"}           # Global X：每日持股 CSV（檔名帶日期）


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


# --------------------------------------------------------------------------------------------- holdings
def _clean(df, tcol, ncol, wcol):
    out = pd.DataFrame({"ticker": df[tcol].astype(str).str.strip().str.upper(),
                        "name": df[ncol].astype(str).str.strip(),
                        "weight": pd.to_numeric(df[wcol].astype(str).str.replace("%", "").str.replace(",", ""),
                                                errors="coerce")})
    out = out[out["ticker"].str.fullmatch(r"[A-Z]{1,5}([.\- ][A-Z])?") & (out["weight"] > 0)]
    out["ticker"] = out["ticker"].str.replace(r"[\- ]", ".", regex=True)
    out = out.groupby("ticker", as_index=False).agg(name=("name", "first"), weight=("weight", "sum"))
    out["weight"] = out["weight"] / out["weight"].sum()
    return out.sort_values("weight", ascending=False)


def hold_ssga(e):
    r = requests.get(SSGA.format(e.lower()), headers=UA, timeout=60)
    r.raise_for_status()
    raw = pd.read_excel(io.BytesIO(r.content), header=None)
    h = raw.index[raw.iloc[:, 0].astype(str).str.strip().eq("Name")][0]
    df = raw.iloc[h + 1:].set_axis(raw.iloc[h].astype(str).str.strip(), axis=1)
    return _clean(df.dropna(subset=["Ticker"]), "Ticker", "Name", "Weight")


def hold_ishares(e):
    # 2026 起舊的 .ajax 下載網址改回傳 HTML；新網址是 latest-holdings.csv，舊的留作備援
    base = f"https://www.ishares.com/us/products/{ISHARES[e]}"
    for url in [f"{base}/latest-holdings.csv",
                f"{base}/1467271812596.ajax?fileType=csv&fileName={e}_holdings&dataType=fund"]:
        r = requests.get(url, headers=UA, timeout=60)
        lines = r.text.splitlines()
        h = next((i for i, l in enumerate(lines[:30]) if l.startswith("Ticker")), None)
        if h is not None:
            break
    else:
        raise ValueError("iShares 持股檔格式不符")
    df = pd.read_csv(io.StringIO("\n".join(lines[h:])), on_bad_lines="skip")
    df = df[df.get("Asset Class", "Equity").astype(str).str.contains("Equity")]
    return _clean(df, "Ticker", "Name", "Weight (%)")


def hold_vaneck(e):
    url = f"https://www.vaneck.com/us/en/investments/{VANECK[e]}/downloads/holdings/"
    r = requests.get(url, headers=UA, timeout=60)
    r.raise_for_status()
    raw = pd.read_excel(io.BytesIO(r.content), header=None)
    h = raw.index[raw.apply(lambda x: x.astype(str).str.strip().eq("Ticker").any(), axis=1)][0]
    df = raw.iloc[h + 1:].set_axis(raw.iloc[h].astype(str).str.strip(), axis=1)
    tick = df["Ticker"].astype(str).str.split().str[0]
    wcol = next(c for c in df.columns if "Net Assets" in c or "Weight" in c)
    return _clean(df.assign(Ticker=tick), "Ticker", "Holding Name" if "Holding Name" in df.columns else "Name", wcol)


def hold_firsttrust(e):
    url = f"https://www.ftportfolios.com/Retail/Etf/EtfHoldings.aspx?Ticker={e}"
    r = requests.get(url, headers=UA, timeout=60)
    r.raise_for_status()
    for t in pd.read_html(io.StringIO(r.text)):
        hdr = t.iloc[0].astype(str).str.strip()
        if {"Identifier", "Weighting"} <= set(hdr):
            df = t.iloc[1:].set_axis(hdr, axis=1)
            return _clean(df, "Identifier", "Security Name", "Weighting")
    raise ValueError("First Trust 持股表格找不到")


def hold_globalx(e):
    # 檔名帶日期；往回找最近一份（週末、假日沒有新檔）
    for k in range(10):
        d = datetime.now(timezone.utc) - timedelta(days=k)
        url = f"https://assets.globalxetfs.com/funds/holdings/{e.lower()}_full-holdings_{d:%Y%m%d}.csv"
        r = requests.get(url, headers=UA, timeout=60)
        if r.status_code != 200:
            continue
        lines = r.text.splitlines()
        h = next((i for i, l in enumerate(lines[:10]) if "Ticker" in l), None)
        if h is not None:
            df = pd.read_csv(io.StringIO("\n".join(lines[h:])), on_bad_lines="skip")
            return _clean(df.dropna(subset=["Ticker"]), "Ticker", "Name", "% of Net Assets")
    raise ValueError("Global X 持股檔找不到")


def fetch_holdings():
    HOLD.mkdir(parents=True, exist_ok=True)
    status = {}
    for e in ALL_ETF + [BENCH]:
        f = HOLD / f"{e}.csv"
        try:
            df = (hold_ishares(e) if e in ISHARES else hold_vaneck(e) if e in VANECK else
                  hold_firsttrust(e) if e in FIRSTTRUST else hold_globalx(e) if e in GLOBALX else hold_ssga(e))
            if len(df) < 15:
                raise ValueError(f"只有 {len(df)} 檔")
            df.to_csv(f, index=False, encoding="utf-8")
            status[e] = f"{len(df)} 檔"
        except Exception as x:
            status[e] = f"失敗（{type(x).__name__}），{'沿用舊檔' if f.exists() else '無成分資料'}"
        time.sleep(0.5)
    log("持股：", "；".join(f"{k} {v}" for k, v in status.items()))
    return status


# --------------------------------------------------------------------------------------------- prices
def _keys():
    kid, sec = os.environ.get("APCA_API_KEY_ID"), os.environ.get("APCA_API_SECRET_KEY")
    if not kid or not sec:
        env = Path(os.environ.get("ALPACA_ENV_FILE", ""))
        if env.is_file():
            for line in env.read_text(encoding="utf-8-sig").splitlines():
                if "=" in line and not line.strip().startswith("#"):
                    k, v = line.strip().split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
            kid, sec = os.environ.get("APCA_API_KEY_ID"), os.environ.get("APCA_API_SECRET_KEY")
    if not kid or not sec:
        raise SystemExit("找不到 Alpaca key：請設定環境變數 APCA_API_KEY_ID、APCA_API_SECRET_KEY")
    return {"APCA-API-KEY-ID": kid, "APCA-API-SECRET-KEY": sec, **UA}


def bars(symbols, start, adjustment):
    H = _keys()
    end = (datetime.now(timezone.utc) - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = []
    for i in range(0, len(symbols), 200):
        params = dict(symbols=",".join(symbols[i:i + 200]), timeframe="1Day", start=start, end=end,
                      adjustment=adjustment, feed="sip", limit=10000, sort="asc")
        while True:
            for k in range(6):
                try:
                    r = requests.get("https://data.alpaca.markets/v2/stocks/bars", headers=H, params=params, timeout=60)
                except requests.RequestException:
                    time.sleep(5 * (k + 1)); continue
                if r.status_code == 429 or r.status_code >= 500:
                    time.sleep(15 * (k + 1)); continue
                if r.status_code in (401, 403):
                    raise SystemExit(f"Alpaca 拒絕（{r.status_code}）：key 錯誤或沒有權限")
                r.raise_for_status()
                break
            else:
                raise RuntimeError("Alpaca 重試太多次")
            js = r.json()
            for s, bs in (js.get("bars") or {}).items():
                rows += [(s, b["t"][:10], b["o"], b["h"], b["l"], b["c"], b["v"]) for b in bs]
            if not js.get("next_page_token"):
                break
            params["page_token"] = js["next_page_token"]
    return pd.DataFrame(rows, columns=["ticker", "date", "open", "high", "low", "close", "volume"])


def fetch_prices():
    CACHE.mkdir(parents=True, exist_ok=True)
    start = (datetime.now() - timedelta(days=365 * YEARS_BACK + 30)).strftime("%Y-%m-%d")
    etfs = ALL_ETF + [BENCH]
    for adj in ["split", "all"]:
        df = bars(etfs, start, adj)
        df.to_csv(CACHE / f"etf_{adj}.csv.gz", index=False)
        log(f"ETF 日 K（{adj}）：{df['ticker'].nunique()} 檔，{df['date'].min()} ~ {df['date'].max()}")
    tick = sorted({t for f in HOLD.glob("*.csv") for t in pd.read_csv(f)["ticker"]})
    df = bars(tick, start, "all")
    df.to_csv(CACHE / "stocks_all.csv.gz", index=False)
    log(f"成分股日 K：{df['ticker'].nunique()} / {len(tick)} 檔，{df['date'].min()} ~ {df['date'].max()}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if "--no-holdings" not in sys.argv:
        fetch_holdings()
    fetch_prices()
