# -*- coding: utf-8 -*-
"""
build_tw.py — 用 fetch_tw.py 抓的官方資料算台股產業排名（ALL3_EQ V1）並產生網頁

排名、個股貢獻、網頁都沿用 industry_rank.py（= 本機 industry_daily_production.py 的同一套計算），
這裡只負責把官方資料轉成它要的格式：
  - 報酬：一般日 = 收盤 / 前一日收盤 − 1；除權息日 = 收盤 / 除權息參考價 − 1
  - 沒成交的日子沿用前一日收盤（報酬 0），與 CMoney 相同
  - 收盤價欄位放「還原價」（由報酬連乘），所以排名程式算出的報酬就是上面的報酬
  - 不含創新板（名稱以「-創」或「KY創」結尾；緯創、群創等是一般上市櫃公司，不能排除）

輸出：tw/index.html（官方產業）、tw/theme.html（題材）、tw/chain.html（細產業），以及 output/tw/production/ 底下的排名 csv（latest_ranking.csv 等）
"""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = ROOT / "data" / "tw"
OUT = ROOT / "output" / "tw"
SITE = ROOT / "tw" / "index.html"
# 這些產業鏈的細項幾乎是同一批軟體、系統整合公司，拆開看不出差別，整個產業鏈算一組
CHAIN_WHOLE = {"區塊鏈", "金融科技", "人工智慧", "雲端運算", "資通訊安全", "大數據", "體驗科技", "運動科技", "電子商務"}
THEME_MIN = 3              # 題材至少幾檔
CHAIN_MIN = 3              # 細產業至少幾檔才列入（銅箔、玻纖布這類本來就只有幾家）
sys.path.insert(0, str(HERE))
import industry_rank as R  # noqa: E402


def load_daily(start: pd.Timestamp) -> pd.DataFrame:
    files = sorted((DATA / "daily").glob("*/*.csv.gz"))
    files = [f for f in files if pd.Timestamp(f.name[:8]) >= start]
    if not files:
        raise RuntimeError("data/tw/daily 沒有資料，請先執行 fetch_tw.py")
    df = pd.concat((pd.read_csv(f, dtype={"code": str}) for f in files), ignore_index=True)
    df["date"] = pd.to_datetime(df["date"])
    return df


def load_exright() -> pd.DataFrame:
    fs = sorted((DATA / "exright").glob("*.csv"))
    if not fs:
        return pd.DataFrame(columns=["date", "code", "mkt", "ref"])
    x = pd.concat((pd.read_csv(f, dtype={"code": str}) for f in fs), ignore_index=True)
    x["date"] = pd.to_datetime(x["date"])
    x = x.dropna(subset=["ref"])
    x = x[x["ref"] > 0]
    return x.drop_duplicates(["date", "code", "mkt"], keep="last")[["date", "code", "mkt", "ref"]]


def adjusted_prices(df: pd.DataFrame, exr: pd.DataFrame) -> pd.DataFrame:
    df = df[~df["name"].astype(str).str.contains(r"(?:-|KY)創$")].copy()
    df = df.sort_values(["mkt", "code", "date"]).drop_duplicates(["mkt", "code", "date"], keep="last")
    # 每檔股票在自己的交易期間內補齊每個交易日（沒成交 → 沿用前收）
    cal = pd.Index(sorted(df["date"].unique()), name="date")
    wide = df.pivot_table(index="date", columns=["mkt", "code"], values="close", aggfunc="last").reindex(cal)
    span = df.groupby(["mkt", "code"])["date"].agg(["min", "max"]).reindex(wide.columns)
    lo = span["min"].values[None, :]
    hi = span["max"].values[None, :]
    c = cal.values[:, None]
    alive = pd.DataFrame((c >= lo) & (c <= hi), index=cal, columns=wide.columns)
    # 沒成交的日子（與 CMoney 相同）：最後賣價 < 前收 → 用賣價；最後買價 > 前收 → 用買價；否則沿用前收
    def side_wide(col):
        if col not in df.columns:
            return np.full(wide.shape, np.nan)
        return df.pivot_table(index="date", columns=["mkt", "code"], values=col, aggfunc="last") \
                 .reindex(index=cal, columns=wide.columns).to_numpy(dtype=float)
    px, bid, ask = wide.to_numpy(dtype=float), side_wide("bid"), side_wide("ask")
    out = px.copy()
    for i in range(1, len(cal)):
        prev, cur = out[i - 1], out[i]
        miss = np.isnan(cur) & ~np.isnan(prev)
        if miss.any():
            v = prev.copy()
            a_, b_ = ask[i], bid[i]
            v = np.where(~np.isnan(a_) & (a_ > 0) & (a_ < prev), a_, v)
            v = np.where(~np.isnan(b_) & (b_ > prev), b_, v)
            cur[miss] = v[miss]
    filled = pd.DataFrame(out, index=cal, columns=wide.columns).where(alive)
    ret = filled / filled.shift(1) - 1
    # 除權息日：收盤 / 參考價 − 1
    if len(exr):
        e = exr.pivot_table(index="date", columns=["mkt", "code"], values="ref", aggfunc="last")
        e = e.reindex(index=cal).reindex(columns=wide.columns)
        ret = ret.where(e.isna(), filled / e - 1)
    ret = ret.where(alive)
    first_day = alive & ~alive.shift(1, fill_value=False)
    ret = ret.mask(first_day)                                   # 上市第一天沒有報酬
    adj = (1 + ret.fillna(0)).cumprod().where(alive)
    scale = filled.ffill().iloc[-1] / adj.ffill().iloc[-1]      # 只是比例，讓最後一天 = 實際收盤
    adj = adj * scale
    long = adj.stack(["mkt", "code"], future_stack=True).rename("adj").reset_index()
    long = long.dropna(subset=["adj"])
    amt = df.set_index(["date", "mkt", "code"])[["amount", "volume", "name"]]
    long = long.join(amt, on=["date", "mkt", "code"])
    long["amount"] = long["amount"].fillna(0)
    long["volume"] = long["volume"].fillna(0)
    long["name"] = long.groupby(["mkt", "code"])["name"].transform(lambda s: s.ffill().bfill())
    return long


def to_cmoney_format(long: pd.DataFrame):
    def side(mkt):
        x = long[long["mkt"] == mkt]
        return pd.DataFrame({"日期": x["date"].values, "股票代號": x["code"].values, "股票名稱": x["name"].values,
                             "收盤價": x["adj"].values, "成交金額(千)": (x["amount"] / 1000).values,
                             "成交量": (x["volume"] / 1000).values})
    return side("TWSE"), side("TPEx")


def industry_table(years) -> pd.DataFrame:
    p = DATA / "industry_hist.csv"
    if not p.exists():
        p = DATA / "industry.csv"
    ind = pd.read_csv(p, dtype=str).dropna(subset=["industry"])
    ind = ind.drop_duplicates("code", keep="last")
    return pd.concat([pd.DataFrame({"年度": y, "股票代號": ind["code"].values, "股票名稱": ind["name"].values,
                                    "產業名稱": ind["industry"].values}) for y in years], ignore_index=True)


VIEWS = [("index.html", "產業"), ("chain.html", "細產業"), ("theme.html", "題材")]


def nav(cur: str) -> str:
    return "".join(f'<a href="{f}"{" class=on" if f == cur else ""}>{u}</a>' for f, u in VIEWS)


def theme_groups() -> pd.DataFrame:
    t = pd.read_csv(DATA / "themes.csv", dtype=str, encoding="utf-8-sig")
    return t.rename(columns={"code": "股票代號", "theme": "產業名稱"})[["股票代號", "產業名稱"]].drop_duplicates()


def chain_groups(codes: set) -> pd.DataFrame:
    """產業價值鏈：有細項用細項，沒有就用環節；只留上市櫃 CHAIN_MIN 檔以上的組，成分相同的只留一組"""
    c = pd.read_csv(DATA / "chain.csv", dtype=str).fillna("")
    c = c[c["code"].isin(codes)]
    leaf = c["sub"].where(c["sub"] != "", c["node"]).str.replace(r"\(.*?\)|（.*?）", "", regex=True)
    c = c[~leaf.str.startswith("其他") & (c["chain"] != "其他")]
    chain = c["chain"].str.replace("產業|業$", "", regex=True)
    c["g"] = np.where(c["chain"].isin(CHAIN_WHOLE) | (leaf[c.index] == c["chain"]), chain, chain + "｜" + leaf[c.index])
    c = c.drop_duplicates(["g", "code"])
    sets = c.groupby("g")["code"].agg(frozenset)
    sets = sets[sets.map(len) >= CHAIN_MIN]
    keep = sets[~sets.duplicated()].index
    c = c[c["g"].isin(keep)]
    return c.rename(columns={"code": "股票代號", "g": "產業名稱"})[["股票代號", "產業名稱"]]


def build_groups(master: pd.DataFrame, groups: pd.DataFrame, page: str, unit: str, note: str, days: int,
                 min_stocks: int):
    """用同一套排名、圖表產生另一種分組的網頁（一檔股票可屬於多組）"""
    m = master.drop(columns="產業名稱").merge(groups, on="股票代號", how="inner")
    old_min, R.MIN_STOCKS_PER_INDUSTRY = R.MIN_STOCKS_PER_INDUSTRY, min_stocks
    try:
        ranked = R.build_v1_factor_panel(m, market_master=master)
    finally:
        R.MIN_STOCKS_PER_INDUSTRY = old_min
    latest = ranked[ranked["Date"] == ranked["Date"].max()].sort_values("ModelRank")
    contrib = R.build_stock_contrib(m, latest)
    chart_days, R.CHART_DAYS = R.CHART_DAYS, days               # 組數多，圖表天數放少一點，網頁才不會太大
    try:
        payload = R.build_dashboard_payload(ranked, master, contrib, latest, R.REPORT_TRADING_DAYS)
    finally:
        R.CHART_DAYS = chart_days
    (SITE.parent / page).write_text(R.build_html(payload, unit, nav(page), note), encoding="utf-8")
    print(f"      {unit}：{len(latest)} 組，前 5 名：" + "、".join(latest["Industry"].head(5)))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    t0 = datetime.now()
    files = sorted((DATA / "daily").glob("*/*.csv.gz"))
    latest = pd.Timestamp(files[-1].name[:8])
    start = latest - pd.Timedelta(days=R.FACTOR_LOOKBACK_CALENDAR_DAYS + 10)
    print(f"[1/4] 讀取 {start.date()} ~ {latest.date()} 日資料")
    long = adjusted_prices(load_daily(start), load_exright())
    d1, d2 = to_cmoney_format(long)
    d3 = industry_table(sorted(long["date"].dt.year.unique()))
    print(f"      上市 {d1['股票代號'].nunique()} 檔、上櫃 {d2['股票代號'].nunique()} 檔、產業對照 {d3['股票代號'].nunique()} 檔")

    OUT.mkdir(parents=True, exist_ok=True)
    os.chdir(OUT)                                   # industry_rank 的輸出路徑是相對路徑 production/
    R.ensure_dirs()
    print("[2/4] 計算 ALL3_EQ 排名")
    master = R.build_stock_master(d1, d2, d3)
    ranked = R.build_v1_factor_panel(master)
    latest_date, latest_df, latest_top4, recent, recent_top4 = R.save_outputs(ranked, R.REPORT_TRADING_DAYS)
    print("[3/4] 個股貢獻")
    contrib = R.build_stock_contrib(master, latest_df)
    contrib.to_csv(R.STOCK_CONTRIB_CSV, index=False, encoding="utf-8-sig")
    print("[4/4] 產生網頁")
    payload = R.build_dashboard_payload(ranked, master, contrib, latest_df, R.REPORT_TRADING_DAYS)
    SITE.parent.mkdir(parents=True, exist_ok=True)
    SITE.write_text(R.build_html(payload, nav=nav("index.html")), encoding="utf-8")
    codes = set(master["股票代號"])
    if (DATA / "themes.csv").exists():
        build_groups(master, theme_groups(), "theme.html", "題材",
                     "官方分類沒有的市場題材。成分股完全照 MoneyDJ 概念股／細產業名單（出處網址在 data/tw/themes.csv），一檔股票可屬於多個題材；檔數少的容易被一檔拉動。過去走勢是用「現在的成分股」回推，漲幅會被高估，請以近期排名為主。",
                     130, THEME_MIN)
    if (DATA / "chain.csv").exists():
        build_groups(master, chain_groups(codes), "chain.html", "細產業",
                     f"分類來自櫃買中心產業價值鏈資訊平台，一檔股票可屬於多個細產業，至少 {CHAIN_MIN} 檔才列入，檔數少的容易被一檔拉動。點「細產業」欄位標題可把同一產業排在一起。過去走勢用現在的分類回推。", 90, CHAIN_MIN)
    print(latest_top4[["ModelRank", "Industry", "ALL3_EQ", "RS20Rank", "AdvanceRank", "TurnoverRank"]].to_string(index=False))
    print(f"完成：{SITE}（資料日 {pd.Timestamp(latest_date).date()}，{(datetime.now() - t0).seconds} 秒）")


if __name__ == "__main__":
    main()
