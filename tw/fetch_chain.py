# -*- coding: utf-8 -*-
"""fetch_chain.py — 櫃買中心「產業價值鏈資訊平台」的細產業分類 → data/tw/chain.csv

欄位：chain（產業鏈）、node（環節）、sub（細項，可能空白）、code、name。一檔股票可屬於多個細項。
分類很少變動，每週更新一次即可；抓到的資料明顯變少時保留舊檔。
"""
from __future__ import annotations

import html
import re
import sys
import time
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "tw" / "chain.csv"
URL = "https://ic.tpex.org.tw/introduce.php?ic="
UA = {"User-Agent": "Mozilla/5.0"}
GAP = 3.0


def page(ic):
    for k in range(4):
        try:
            r = requests.get(URL + ic, headers=UA, timeout=60)
            r.encoding = "utf-8"
            if r.ok and "companyList_" in r.text:
                return r.text
        except requests.RequestException:
            pass
        time.sleep(8 * (k + 1))
    raise RuntimeError(f"{ic} 抓取失敗")


def text(s):
    return re.sub(r"\s+", "", html.unescape(re.sub(r"<[^>]+>", "", s)))


def parse(chain, h):
    rows = []
    sub_name = {i: re.sub(r"\(\d+家\)$", "", text(t).lstrip("►▶")) for i, t in
                re.findall(r'id="sc_link_(\w+)"[^>]*>(.*?)</div>', h, re.S)}
    marks = list(re.finditer(r'id="(companyList|sc_company)_(\w+)"(?:\s+title="([^"]*)")?', h))
    node = ""
    for m, nxt in zip(marks, marks[1:] + [None]):
        if m[1] == "companyList":
            node = html.unescape(m[3] or "").strip()
        sub = sub_name.get(m[2], "") if m[1] == "sc_company" else ""
        block = h[m.end():nxt.start() if nxt else len(h)]
        for code, name in re.findall(r'stk_code=(\w+)"[^>]*title="([^"]*)"', block):
            rows.append((chain, node, sub, code, html.unescape(name).strip()))
    return rows


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    first = page("D000")
    chains = re.findall(r"<option value='(\w+)'[^>]*>([^<]+)</option>", first)
    if len(chains) < 30:
        raise SystemExit(f"只找到 {len(chains)} 個產業鏈，網頁可能改版")
    rows = []
    for ic, name in chains:
        time.sleep(GAP)
        x = parse(name.strip(), page(ic))
        rows += x
        print(name.strip(), len(x), flush=True)
    df = pd.DataFrame(rows, columns=["chain", "node", "sub", "code", "name"]).drop_duplicates()
    if OUT.exists() and len(df) < 0.8 * len(pd.read_csv(OUT)):
        raise SystemExit(f"只抓到 {len(df)} 筆，比舊檔少太多，保留舊檔")
    df.to_csv(OUT, index=False, encoding="utf-8")
    print(f"完成：{df['chain'].nunique()} 個產業鏈、{len(df)} 筆、{df['code'].nunique()} 檔")


if __name__ == "__main__":
    main()
