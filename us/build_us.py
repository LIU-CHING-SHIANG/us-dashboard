# -*- coding: utf-8 -*-
"""build_us.py — 用 fetch_us.py 抓的資料產生美股產業 ETF 追蹤網頁（us/index.html）"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CACHE = ROOT / "cache" / "us"
HOLD = ROOT / "data" / "us" / "holdings"
SITE = ROOT / "us" / "index.html"
sys.path.insert(0, str(HERE))
import us_calc as U  # noqa: E402


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    import warnings
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    t0 = datetime.now()
    es = pd.read_csv(CACHE / "etf_split.csv.gz", parse_dates=["date"])
    ea = pd.read_csv(CACHE / "etf_all.csv.gz", parse_dates=["date"])
    stk = pd.read_csv(CACHE / "stocks_all.csv.gz", parse_dates=["date"])
    cal = pd.Index(sorted(es.loc[es["ticker"] == U.BENCH, "date"].unique()))
    E = {k: U.wide(es, k, cal) for k in ["open", "high", "low", "close", "volume"]}
    Ta = U.wide(ea, "close", cal).ffill(limit=3)
    T, B = Ta, Ta[U.BENCH]
    etfs = [e for e in U.ALL_ETF if e in E["close"].columns]
    print(f"[1/3] ETF {len(etfs)} 檔、成分股 {stk['ticker'].nunique()} 檔，{cal[0].date()} ~ {cal[-1].date()}")

    hold = {}
    for e in etfs + [U.BENCH]:
        f = HOLD / f"{e}.csv"
        if f.exists():
            hold[e] = pd.read_csv(f)
    C, R, sig = U.stock_panel(stk, cal)
    print("[2/3] 廣度與追蹤條件")
    br = {e: U.group_breadth(hold[e], sig, R, T[e]) for e in etfs if e in hold}
    mkt = U.group_breadth(hold[U.BENCH], sig, R, B) if U.BENCH in hold else pd.DataFrame(index=cal)
    t = U.compute(E, T, B, br, etfs)
    contrib = U.stock_contrib(hold, R, C, T, etfs)
    status = {e: (f"{len(hold[e])} 檔" if e in hold else "無成分資料") for e in etfs}
    print("[3/3] 產生網頁")
    payload = U.build_payload(E, T, B, br, mkt, t, contrib, status)
    tpl = (HERE / "us_dashboard_template.html").read_text(encoding="utf-8")
    SITE.parent.mkdir(parents=True, exist_ok=True)
    SITE.write_text(tpl.replace("__DATA__", json.dumps(payload, ensure_ascii=False)), encoding="utf-8")
    top = [f"{r['ETF']}({r['符合數']})" for r in payload["rows"][:6]]
    print(f"完成：{SITE}（資料日 {payload['asof']}，{(datetime.now() - t0).seconds} 秒）前幾名：{'、'.join(top)}")


if __name__ == "__main__":
    main()
