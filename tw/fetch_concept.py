# -*- coding: utf-8 -*-
"""fetch_concept.py — 官方分類沒有的市場題材，成分股用 MoneyDJ 的概念股／細產業名單 → data/tw/themes.csv

成分股完全照名單，不自行增減；每列附出處網址。要增減題材就改下面的 CONCEPT（概念股）或 FINE（細產業）。
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "tw" / "themes.csv"
B = "https://fubon-ebrokerdj.fbs.com.tw"
GAP = 2.0

CONCEPT = {
    "EH001259": "CoWoS", "EH001283": "CoPoS", "EH001264": "FOPLP面板級封裝", "EH001261": "矽光子", "EH001285": "磷化銦",
    "EH001269": "BBU", "EH001256": "AI伺服器", "EH001258": "輝達AI", "EH001281": "Google TPU",
    "EH090155": "IC載板", "EH090156": "HDI板", "EH090153": "軟板",
    "EH001179": "MOSFET", "EH001224": "第三代半導體", "EH000256": "高速傳輸介面",
    "EH001248": "低軌衛星", "EH001237": "WiFi 7", "EH000273": "無人機", "EH000271": "軍工", "EH001042": "航太",
    "EH000189": "機器人", "EH001267": "特斯拉人形機器人",
    "EH001262": "AI PC", "EH001271": "AI智慧眼鏡", "EH001215": "折疊式手機", "EH001171": "Micro LED",
    "EH001060": "資安", "EH090210": "量子電腦", "EH000221": "儲能", "EH090282": "固態電池",
    "EH000062": "車用電子", "EH001132": "電動車充電", "EH000241": "新藥研發",
}
FINE = {
    "C023208": "探針卡", "C023927": "伺服器散熱模組", "C015212": "滑軌", "C015215": "減速機",
    "C023061": "MLCC", "C023375": "廠務工程", "C023017": "伺服器機殼", "C023209": "ASIC", "C023405": "網路交換器",
    "C015021": "重電設備", "C023322": "矽晶圓",
}


def codes(path):
    for k in range(4):
        try:
            r = requests.get(B + path, headers={"User-Agent": "Mozilla/5.0"}, timeout=40)
            h = r.content.decode("cp950", "replace")
            x = re.findall(r"GenLink2stk\('A[SP]([1-9]\d{3})','([^']+)'\)", h)                 # 概念股頁
            x = x or re.findall(r"Link2Stk\('A[SP]([1-9]\d{3})'\);\">\d{4}([^<]+)<", h)      # 細產業頁
            if x:
                return x
        except requests.RequestException:
            pass
        time.sleep(5 * (k + 1))
    return []


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    old = pd.read_csv(OUT, dtype=str, encoding="utf-8-sig") if OUT.exists() else pd.DataFrame(columns=["theme", "url"])
    old = old.reindex(columns=["theme", "code", "name", "url"])
    jobs = [(n, f"/z/zg/zge/zge_{c}_1.djhtm") for c, n in CONCEPT.items()]
    jobs += [(n, f"/z/zh/zha/zh00.djhtm?A={c}") for c, n in FINE.items()]
    out = []
    for name, path in jobs:
        x = list(dict.fromkeys(codes(path)))
        prev = old[(old["theme"] == name) & (old["url"] == B + path)]
        if len(x) < 0.5 * len(prev):                      # 抓失敗或明顯變少：這個題材沿用舊名單
            print(f"{name}：只抓到 {len(x)} 檔，沿用舊的 {len(prev)} 檔", flush=True)
            out.append(prev)
        else:
            print(f"{name}：{len(x)} 檔", flush=True)
            out.append(pd.DataFrame([(name, c, n, B + path) for c, n in x], columns=["theme", "code", "name", "url"]))
        time.sleep(GAP)
    df = pd.concat(out)
    if df["theme"].nunique() < 0.7 * len(jobs):
        raise SystemExit("抓到的題材太少，網頁可能改版，保留舊檔")
    df.to_csv(OUT, index=False, encoding="utf-8-sig", lineterminator="\n")
    print(f"完成：{df['theme'].nunique()} 個題材、{df['code'].nunique()} 檔")


if __name__ == "__main__":
    main()
