# -*- coding: utf-8 -*-
"""
industry_daily_production.py

ALL3_EQ V1 — CMoney 增量更新 + 近一個月產業 Dashboard
===================================================

你每天只要執行：
    python industry_daily_production.py

第一次：
    - 若本地 raw cache 不存在，會從 2020-01-01 抓到今天（一次性 bootstrap）。

第二次以後：
    - 價格資料只回抓最近 N 個「日曆日」的 overlap window（預設 10 天）
    - 舊資料 + 新資料合併後，以 日期 × 股票代號 去重，保留最新版本
    - 公司產業資料只更新「今年」(Y table 很小)
    - 不抓 data4~data10，因為 frozen ALL3_EQ V1 只需要：
        data1/data2：價格、成交金額
        data3：年度產業分類

ALL3_EQ V1：
    Rank(TurnoverShare_Z60)
  + Rank(AdvanceRatio)
  + Rank(RS_20D)
  --------------------------------
                  3

重要：
    RS_20D benchmark 使用「所有有效產業 Equal Weight」，
    不是全股票 EW、不是加權指數、不是 MTX。

輸出：
    production/industry_report.html
    production/latest_top4.csv
    production/industry_stock_contrib.csv（各產業個股貢獻，報表有前幾名產業的摘要）
    production/latest_ranking.csv
    production/recent_top4.csv
    production/industry_factor_recent.pkl
    production/ranking_history.csv

Raw cache：
    data_cache/data1_twse_price.pkl
    data_cache/data2_tpex_price.pkl
    data_cache/data3_industry_yearly.pkl
"""

from __future__ import annotations

import argparse
import html
import math
import sys
import time
import traceback
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

try:
    from WCFAdox import PCAX
except Exception as exc:
    PCAX = None
    WCF_IMPORT_ERROR = exc
else:
    WCF_IMPORT_ERROR = None


# ======================================================================================
# 0. FROZEN PRODUCTION SETTINGS
# ======================================================================================

CMONEY_HOST = "http://172.17.1.205"

BOOTSTRAP_START = "20200101"

# 每天不只抓 last_date+1，而是回抓幾個日曆日，允許 CMoney 修正資料。
OVERLAP_CALENDAR_DAYS = 10

# 算 Z60 + 網頁圖表要有足夠 buffer。
# 2026-12-23 由 220 改為 900（約 600 個交易日，扣掉 Z60 暖機後網頁可畫約 2 年）。
# 最新排名不受影響：Z60 只看近 60 日、RS20 只看近 20 日，往回算多長都一樣。
FACTOR_LOOKBACK_CALENDAR_DAYS = 900

REPORT_TRADING_DAYS = 22
TOP_K = 4
MIN_STOCKS_PER_INDUSTRY = 5
CONTRIB_WINDOWS = (1, 5, 20)  # 個股貢獻期間（交易日）；20 與 RS_20D 相同
CONTRIB_KEEP = 15             # 網頁上每個期間保留貢獻最多 / 最少各幾檔（csv 有全部個股）
CHART_DAYS = 500              # 網頁圖表最多畫幾個交易日（實際受 FACTOR_LOOKBACK_CALENDAR_DAYS 限制）
DASHBOARD_TEMPLATE = Path(__file__).resolve().parent / "industry_dashboard_template.html"

DATA_DIR = Path("data_cache")
PROD_DIR = Path("production")

PRICE1_CACHE = DATA_DIR / "data1_twse_price.pkl"
PRICE2_CACHE = DATA_DIR / "data2_tpex_price.pkl"
INDUSTRY_CACHE = DATA_DIR / "data3_industry_yearly.pkl"

REPORT_HTML = PROD_DIR / "industry_report.html"
LATEST_TOP4_CSV = PROD_DIR / "latest_top4.csv"
LATEST_RANKING_CSV = PROD_DIR / "latest_ranking.csv"
RECENT_TOP4_CSV = PROD_DIR / "recent_top4.csv"
FACTOR_RECENT_PKL = PROD_DIR / "industry_factor_recent.pkl"
RANKING_HISTORY_CSV = PROD_DIR / "ranking_history.csv"
STOCK_CONTRIB_CSV = PROD_DIR / "industry_stock_contrib.csv"


PRICE_COLIST = (
    "日期,股票代號,股票名稱,開盤價,最高價,最低價,收盤價,"
    "成交量,成交筆數,[總市值(億)],[成交金額(千)],[週轉率(%)]"
)

INDUSTRY_COLIST = "年度,股票代號,股票名稱,產業名稱"


# ======================================================================================
# 1. CLI
# ======================================================================================

def parse_args():
    p = argparse.ArgumentParser(
        description="ALL3_EQ V1 — CMoney incremental updater + HTML dashboard"
    )

    p.add_argument(
        "--host",
        default=CMONEY_HOST,
        help=f"CMoney PCAX host，預設 {CMONEY_HOST}",
    )

    p.add_argument(
        "--bootstrap-start",
        default=BOOTSTRAP_START,
        help="第一次無 cache 時的起始日，格式 YYYYMMDD",
    )

    p.add_argument(
        "--overlap-days",
        type=int,
        default=OVERLAP_CALENDAR_DAYS,
        help="每天回抓最近幾個日曆日，預設 10",
    )

    p.add_argument(
        "--report-days",
        type=int,
        default=REPORT_TRADING_DAYS,
        help="HTML 顯示最近幾個交易日，預設 22",
    )

    p.add_argument(
        "--no-open",
        action="store_true",
        help="產完 HTML 不自動開瀏覽器",
    )

    p.add_argument(
        "--no-update",
        action="store_true",
        help="不連 CMoney，只用現有本地 cache 產報表",
    )

    p.add_argument(
        "--force-full",
        action="store_true",
        help="強制重新抓 2020-01-01~今天價格資料；平常不要用",
    )

    return p.parse_args()


# ======================================================================================
# 2. BASIC HELPERS
# ======================================================================================

def normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    x = df.copy()
    x.columns = [
        str(c).strip().replace("[", "").replace("]", "")
        for c in x.columns
    ]
    return x


def normalize_ticker(s: pd.Series) -> pd.Series:
    return (
        s.astype(str)
        .str.strip()
        .str.replace(r"\.0$", "", regex=True)
    )


def to_num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def ensure_dirs():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PROD_DIR.mkdir(parents=True, exist_ok=True)


def ymd(ts) -> str:
    return pd.Timestamp(ts).strftime("%Y%m%d")


def load_pickle_if_exists(path: Path) -> pd.DataFrame | None:
    if not path.exists():
        return None
    obj = pd.read_pickle(path)
    if not isinstance(obj, pd.DataFrame):
        raise TypeError(f"{path} 不是 DataFrame")
    return obj


def date_min_from_cache(
    old: pd.DataFrame | None,
    date_col: str,
    bootstrap_start: str,
    overlap_days: int,
    force_full: bool = False,
) -> str:
    if force_full or old is None or old.empty or date_col not in old.columns:
        return bootstrap_start

    d = pd.to_datetime(old[date_col], errors="coerce").dropna()

    if d.empty:
        return bootstrap_start

    start = d.max().normalize() - pd.Timedelta(days=overlap_days)
    return ymd(start)


def merge_incremental(
    old: pd.DataFrame | None,
    new: pd.DataFrame,
    keys: list[str],
) -> pd.DataFrame:
    if old is None or old.empty:
        x = new.copy()
    elif new is None or new.empty:
        x = old.copy()
    else:
        x = pd.concat([old, new], ignore_index=True)

    if x.empty:
        return x

    # 保留新抓回的版本
    x = x.drop_duplicates(keys, keep="last").reset_index(drop=True)
    return x


# ======================================================================================
# 3. CMONEY API
# ======================================================================================

def connect_pcax(host: str):
    if PCAX is None:
        raise ImportError(
            "找不到 WCFAdox / PCAX。\n"
            "請用原本可以連 CMoney 的 Anaconda environment 執行。\n"
            f"原始錯誤：{WCF_IMPORT_ERROR}"
        )

    px = PCAX(host)

    # 若 server 版本檢查偶爾失敗，不阻止後續。
    try:
        print("Adox version:", px._returnAdoxVer())
    except Exception as exc:
        print("⚠️ _returnAdoxVer() 失敗，但繼續嘗試抓資料：", exc)

    return px


def fetch_price(px, start: str, end: str, market_code: int) -> pd.DataFrame:
    print(
        f"CMoney price market={market_code}: {start} -> {end}"
    )

    x = px.Pal_Data(
        "日收盤還原表排行(還原分紅)",
        "D",
        start,
        end,
        colist=PRICE_COLIST,
        ps=f"<CM代號,{market_code}>",
    )

    if x is None:
        return pd.DataFrame()

    x = pd.DataFrame(x).copy()

    if x.empty:
        return x

    x = normalize_columns(x)

    # API 偶爾欄位順序沒問題，但先保留原始中文欄位方便 cache。
    if "日期" in x.columns:
        x["日期"] = pd.to_datetime(x["日期"], errors="coerce")

    if "股票代號" in x.columns:
        x["股票代號"] = normalize_ticker(x["股票代號"])

    return x


def fetch_industry_year(px, year: int) -> pd.DataFrame:
    print(f"CMoney industry yearly: {year}")

    x = px.Pal_Data(
        "上市櫃公司基本資料",
        "Y",
        str(year),
        str(year),
        colist=INDUSTRY_COLIST,
    )

    if x is None:
        return pd.DataFrame()

    x = pd.DataFrame(x).copy()

    if x.empty:
        return x

    x = normalize_columns(x)

    if "年度" in x.columns:
        x["年度"] = pd.to_numeric(x["年度"], errors="coerce")

    if "股票代號" in x.columns:
        x["股票代號"] = normalize_ticker(x["股票代號"])

    return x


def update_raw_cache(args):
    """
    回傳 data1/data2/data3 的本地完整 cache。
    每天 API 只增量抓 overlap window。
    """

    ensure_dirs()

    old1 = load_pickle_if_exists(PRICE1_CACHE)
    old2 = load_pickle_if_exists(PRICE2_CACHE)
    old3 = load_pickle_if_exists(INDUSTRY_CACHE)

    if args.no_update:
        if old1 is None or old2 is None or old3 is None:
            raise FileNotFoundError(
                "--no-update 需要既有 data1/data2/data3 cache。"
            )

        print("NO-UPDATE mode：只讀本地 cache。")
        return old1, old2, old3

    px = connect_pcax(args.host)

    today = datetime.now().strftime("%Y%m%d")

    start1 = date_min_from_cache(
        old1,
        "日期",
        args.bootstrap_start,
        args.overlap_days,
        force_full=args.force_full,
    )

    start2 = date_min_from_cache(
        old2,
        "日期",
        args.bootstrap_start,
        args.overlap_days,
        force_full=args.force_full,
    )

    # ------------------------------------------------------------------
    # Price 1 / 2
    # 若增量抓取失敗，但已有 cache，退回舊 cache，仍可產報表。
    # ------------------------------------------------------------------

    try:
        new1 = fetch_price(px, start1, today, 1)
        data1 = merge_incremental(
            None if args.force_full else old1,
            new1,
            ["日期", "股票代號"],
        )
        if data1.empty and old1 is not None:
            data1 = old1.copy()
    except Exception as exc:
        if old1 is None:
            raise
        print("⚠️ data1 更新失敗，改用既有 cache：", exc)
        data1 = old1.copy()

    try:
        new2 = fetch_price(px, start2, today, 2)
        data2 = merge_incremental(
            None if args.force_full else old2,
            new2,
            ["日期", "股票代號"],
        )
        if data2.empty and old2 is not None:
            data2 = old2.copy()
    except Exception as exc:
        if old2 is None:
            raise
        print("⚠️ data2 更新失敗，改用既有 cache：", exc)
        data2 = old2.copy()

    # ------------------------------------------------------------------
    # data3 年度產業：
    # 首次 bootstrap：2020~今年
    # 日常：只更新今年
    # ------------------------------------------------------------------

    current_year = datetime.now().year

    if args.force_full or old3 is None or old3.empty:
        industry_parts = []

        for year in range(
            int(args.bootstrap_start[:4]),
            current_year + 1,
        ):
            try:
                part = fetch_industry_year(px, year)
                if not part.empty:
                    industry_parts.append(part)
            except Exception as exc:
                print(f"⚠️ data3 {year} 抓取失敗：{exc}")

        if not industry_parts:
            if old3 is None:
                raise RuntimeError("完全抓不到 data3 產業資料")
            data3 = old3.copy()
        else:
            data3 = pd.concat(industry_parts, ignore_index=True)

    else:
        try:
            current = fetch_industry_year(px, current_year)
        except Exception as exc:
            print("⚠️ data3 當年度更新失敗，使用舊 cache：", exc)
            current = pd.DataFrame()

        data3 = merge_incremental(
            old3,
            current,
            ["年度", "股票代號"],
        )

    # ------------------------------------------------------------------
    # SAVE RAW CACHE
    # ------------------------------------------------------------------

    data1 = normalize_columns(data1)
    data2 = normalize_columns(data2)
    data3 = normalize_columns(data3)

    if "日期" in data1.columns:
        data1["日期"] = pd.to_datetime(data1["日期"], errors="coerce")
    if "日期" in data2.columns:
        data2["日期"] = pd.to_datetime(data2["日期"], errors="coerce")

    data1 = (
        data1
        .drop_duplicates(["日期", "股票代號"], keep="last")
        .sort_values(["日期", "股票代號"])
        .reset_index(drop=True)
    )

    data2 = (
        data2
        .drop_duplicates(["日期", "股票代號"], keep="last")
        .sort_values(["日期", "股票代號"])
        .reset_index(drop=True)
    )

    data3 = (
        data3
        .drop_duplicates(["年度", "股票代號"], keep="last")
        .sort_values(["年度", "股票代號"])
        .reset_index(drop=True)
    )

    data1.to_pickle(PRICE1_CACHE)
    data2.to_pickle(PRICE2_CACHE)
    data3.to_pickle(INDUSTRY_CACHE)

    print()
    print("Raw cache updated:")
    print(" ", PRICE1_CACHE, f"{len(data1):,} rows")
    print(" ", PRICE2_CACHE, f"{len(data2):,} rows")
    print(" ", INDUSTRY_CACHE, f"{len(data3):,} rows")

    return data1, data2, data3


# ======================================================================================
# 4. BUILD ONLY WHAT ALL3_EQ V1 NEEDS
# ======================================================================================

def prepare_recent_price(data1, data2) -> pd.DataFrame:
    a = normalize_columns(data1)
    b = normalize_columns(data2)

    a["Market"] = "TWSE"
    b["Market"] = "TPEx"

    p = pd.concat([a, b], ignore_index=True)

    p["日期"] = pd.to_datetime(
        p["日期"],
        errors="coerce",
    )

    p["股票代號"] = normalize_ticker(
        p["股票代號"]
    )

    numeric_cols = [
        "開盤價",
        "最高價",
        "最低價",
        "收盤價",
        "成交量",
        "成交筆數",
        "總市值(億)",
        "成交金額(千)",
        "週轉率(%)",
    ]

    for c in numeric_cols:
        if c in p.columns:
            p[c] = to_num(p[c])

    p = p.dropna(
        subset=["日期", "股票代號", "收盤價"]
    ).copy()

    p = p.loc[p["收盤價"] > 0].copy()

    # 只在本地算最近一段，不需要每次重跑 2020~today。
    latest = p["日期"].max()

    if pd.isna(latest):
        raise ValueError("data1/data2 沒有有效日期")

    calc_start = latest.normalize() - pd.Timedelta(
        days=FACTOR_LOOKBACK_CALENDAR_DAYS
    )

    p = p.loc[p["日期"] >= calc_start].copy()

    p["Turnover"] = (
        p["成交金額(千)"] * 1000
    )

    p["年度"] = p["日期"].dt.year

    p = (
        p.sort_values(["股票代號", "日期"])
        .drop_duplicates(["日期", "股票代號"], keep="last")
        .reset_index(drop=True)
    )

    # 個股報酬
    p["Return"] = (
        p.groupby(
            "股票代號",
            observed=True,
        )["收盤價"]
        .pct_change(fill_method=None)
    )

    # Breadth
    p["Advance"] = np.where(
        p["Return"].notna(),
        (p["Return"] > 0).astype(float),
        np.nan,
    )

    return p


def prepare_industry_mapping(data3) -> pd.DataFrame:
    x = normalize_columns(data3)

    x["年度"] = pd.to_numeric(
        x["年度"],
        errors="coerce",
    )

    x["股票代號"] = normalize_ticker(
        x["股票代號"]
    )

    # 防止 CMoney / 舊 cache 中產業名稱混入非字串型態，
    # 後續以 Industry 排序時不會出現 Timestamp vs str 比較錯誤。
    if "產業名稱" in x.columns:
        x["產業名稱"] = (
            x["產業名稱"]
            .astype("string")
            .str.strip()
        )
        x.loc[
            x["產業名稱"].isin(["", "nan", "NaT", "None", "<NA>"]),
            "產業名稱",
        ] = pd.NA

    x = x[
        [
            "年度",
            "股票代號",
            "股票名稱",
            "產業名稱",
        ]
    ].copy()

    x = x.dropna(
        subset=[
            "年度",
            "股票代號",
            "產業名稱",
        ]
    )

    x = (
        x.sort_values(["股票代號", "年度"])
        .drop_duplicates(
            ["年度", "股票代號"],
            keep="last",
        )
        .reset_index(drop=True)
    )

    return x


def build_stock_master(data1, data2, data3) -> pd.DataFrame:
    """個股日資料＋產業分類（排名與個股貢獻共用同一份）"""
    price = prepare_recent_price(data1, data2)
    industry = prepare_industry_mapping(data3)

    master = price.merge(
        industry[
            [
                "年度",
                "股票代號",
                "產業名稱",
            ]
        ],
        on=["年度", "股票代號"],
        how="left",
        validate="many_to_one",
    )

    return master.loc[
        master["產業名稱"].notna()
    ].copy()


def build_v1_factor_panel(master: pd.DataFrame, market_master: pd.DataFrame | None = None) -> pd.DataFrame:
    # 與原本研究一致：MarketTurnover 用有有效產業分類的股票。
    # market_master：題材／細產業用，一檔股票可屬於多組，全市場成交金額要用沒有重複的那份算。
    market_turnover = (
        (master if market_master is None else market_master).groupby(
            "日期",
            observed=True,
        )["Turnover"]
        .sum(min_count=1)
        .rename("MarketTurnover")
        .reset_index()
        .rename(columns={"日期": "Date"})
    )

    # ------------------------------------------------------------
    # Industry Equal Weight return / breadth / turnover
    # ------------------------------------------------------------

    ind = (
        master.groupby(
            ["日期", "產業名稱"],
            observed=True,
        )
        .agg(
            EW_Return=("Return", "mean"),
            StockCount=("股票代號", "nunique"),
            IndustryTurnover=("Turnover", "sum"),
            AdvanceRatio=("Advance", "mean"),
        )
        .reset_index()
        .rename(
            columns={
                "日期": "Date",
                "產業名稱": "Industry",
            }
        )
    )

    ind = ind.loc[
        ind["StockCount"] >= MIN_STOCKS_PER_INDUSTRY
    ].copy()

    ind = ind.merge(
        market_turnover,
        on="Date",
        how="left",
    )

    ind = (
        ind.sort_values(["Industry", "Date"])
        .reset_index(drop=True)
    )

    # ------------------------------------------------------------
    # TurnoverShare_Z60
    # 完整複製原研究：
    # rolling mean 60, min_periods=30
    # rolling std 60, min_periods=20
    # ------------------------------------------------------------

    ind["TurnoverShare"] = (
        ind["IndustryTurnover"]
        / ind["MarketTurnover"].replace(0, np.nan)
    )

    tmean = (
        ind.groupby(
            "Industry",
            observed=True,
        )["TurnoverShare"]
        .transform(
            lambda s:
            s.rolling(
                60,
                min_periods=30,
            ).mean()
        )
    )

    tstd = (
        ind.groupby(
            "Industry",
            observed=True,
        )["TurnoverShare"]
        .transform(
            lambda s:
            s.rolling(
                60,
                min_periods=20,
            ).std()
        )
    )

    ind["TurnoverShare_Z60"] = (
        (ind["TurnoverShare"] - tmean)
        / tstd.replace(0, np.nan)
    )

    # ------------------------------------------------------------
    # 34產業 Equal Weight Benchmark
    #
    # 注意：
    # 這裡刻意不用 uploaded original code 的 MarketEW_Return，
    # 而是用你後來正式修改的 primary benchmark：
    # 先每個產業 EW，再所有產業 Equal Weight。
    # ------------------------------------------------------------

    ind["EW_Index"] = (
        ind.groupby(
            "Industry",
            observed=True,
        )["EW_Return"]
        .transform(
            lambda s:
            100 * (1 + s.fillna(0)).cumprod()
        )
    )

    # 先算產業自己的日報酬（與 EW_Return 理論上一致，
    # 但這樣跟你後來的 CELL A 定義完全對齊）
    ind["IndustryRet_1D"] = (
        ind.groupby(
            "Industry",
            observed=True,
        )["EW_Index"]
        .pct_change(fill_method=None)
    )

    bench = (
        ind.groupby(
            "Date",
            observed=True,
        )
        .agg(
            IndustryEW_BenchmarkRet_1D=(
                "IndustryRet_1D",
                "mean",
            ),
            N_Industries=(
                "Industry",
                "nunique",
            ),
        )
        .reset_index()
        .sort_values("Date")
        .reset_index(drop=True)
    )

    bench["IndustryEW_BenchmarkIndex"] = (
        1
        + bench[
            "IndustryEW_BenchmarkRet_1D"
        ].fillna(0)
    ).cumprod()

    bench["IndustryEW_BenchmarkRet_20D"] = (
        bench["IndustryEW_BenchmarkIndex"]
        / bench["IndustryEW_BenchmarkIndex"].shift(20)
        - 1
    )

    ind = ind.merge(
        bench[
            [
                "Date",
                "IndustryEW_BenchmarkRet_1D",
                "IndustryEW_BenchmarkIndex",
                "IndustryEW_BenchmarkRet_20D",
                "N_Industries",
            ]
        ],
        on="Date",
        how="left",
    )

    ind["IndustryRet_20D"] = (
        ind.groupby(
            "Industry",
            observed=True,
        )["EW_Index"]
        .transform(
            lambda s:
            s / s.shift(20) - 1
        )
    )

    ind["RS_20D"] = (
        (1 + ind["IndustryRet_20D"])
        /
        (
            1
            + ind["IndustryEW_BenchmarkRet_20D"]
        )
        - 1
    )

    # ------------------------------------------------------------
    # FROZEN cross-sectional ranks
    # ------------------------------------------------------------

    rank_specs = [
        ("TurnoverShare_Z60", "R_TurnoverShare_Z60"),
        ("AdvanceRatio", "R_AdvanceRatio"),
        ("RS_20D", "R_RS_20D"),
    ]

    for raw, rank_col in rank_specs:
        ind[rank_col] = (
            ind.groupby(
                "Date",
                observed=True,
            )[raw]
            .rank(
                pct=True,
                method="average",
            )
        )

    ind["ALL3_EQ"] = ind[
        [
            "R_TurnoverShare_Z60",
            "R_AdvanceRatio",
            "R_RS_20D",
        ]
    ].mean(axis=1)

    ind["CoreValid"] = ind[
        [
            "TurnoverShare_Z60",
            "AdvanceRatio",
            "RS_20D",
        ]
    ].notna().all(axis=1)

    # ------------------------------------------------------------
    # exact daily rank
    # ------------------------------------------------------------

    parts = []

    for date, g in ind.groupby(
        "Date",
        observed=True,
        sort=True,
    ):
        q = (
            g.loc[g["CoreValid"]]
            .copy()
            .sort_values(
                ["ALL3_EQ", "Industry"],
                ascending=[False, True],
                kind="mergesort",
            )
            .reset_index(drop=True)
        )

        if q.empty:
            continue

        q["ModelRank"] = np.arange(1, len(q) + 1)

        for raw_col, out_col in [
            ("AdvanceRatio", "AdvanceRank"),
            ("RS_20D", "RS20Rank"),
            ("TurnoverShare_Z60", "TurnoverRank"),
        ]:
            tmp = (
                q[["Industry", raw_col]]
                .sort_values(
                    [raw_col, "Industry"],
                    ascending=[False, True],
                    kind="mergesort",
                )
                .reset_index(drop=True)
            )

            lookup = {
                industry_name: rank
                for rank, industry_name
                in enumerate(
                    tmp["Industry"],
                    start=1,
                )
            }

            q[out_col] = q[
                "Industry"
            ].map(lookup)

        q["ConsensusTop30"] = (
            (
                q["R_AdvanceRatio"] >= 0.70
            ).astype(int)
            +
            (
                q["R_RS_20D"] >= 0.70
            ).astype(int)
            +
            (
                q["R_TurnoverShare_Z60"] >= 0.70
            ).astype(int)
        )

        parts.append(q)

    if not parts:
        raise ValueError("沒有日期可建立 ALL3_EQ 排名")

    ranked = pd.concat(
        parts,
        ignore_index=True,
    )

    # 最後再強制統一排序鍵型態，避免舊 cache 的 object 混合型態。
    ranked["Date"] = pd.to_datetime(
        ranked["Date"],
        errors="coerce",
    )
    ranked["Industry"] = (
        ranked["Industry"]
        .astype("string")
        .str.strip()
    )
    ranked = ranked.dropna(
        subset=["Date", "Industry"]
    )

    ranked = ranked.sort_values(
        ["Date", "ModelRank"]
    ).reset_index(drop=True)

    return ranked


# ======================================================================================
# 5. SAVE PRODUCTION OUTPUTS
# ======================================================================================

def update_ranking_history(ranked: pd.DataFrame):
    latest_date = ranked["Date"].max()

    snap_cols = [
        "Date",
        "Industry",
        "ModelRank",
        "ALL3_EQ",
        "AdvanceRatio",
        "AdvanceRank",
        "RS_20D",
        "RS20Rank",
        "TurnoverShare_Z60",
        "TurnoverRank",
        "ConsensusTop30",
        "N_Industries",
    ]

    snapshot = ranked.loc[
        ranked["Date"] == latest_date,
        snap_cols,
    ].copy()

    snapshot["RunTimestamp"] = pd.Timestamp.now()

    if RANKING_HISTORY_CSV.exists():
        try:
            old = pd.read_csv(
                RANKING_HISTORY_CSV,
                encoding="utf-8-sig",
            )

            old["Date"] = pd.to_datetime(
                old["Date"],
                errors="coerce",
            )

            # FIX 2026-10-27:
            # CSV 讀回來的 RunTimestamp 是字串，而本次 snapshot 是 pd.Timestamp。
            # 兩者 concat 後直接 sort_values 會出現：
            # TypeError: '<' not supported between instances of 'Timestamp' and 'str'
            if "RunTimestamp" in old.columns:
                old["RunTimestamp"] = pd.to_datetime(
                    old["RunTimestamp"],
                    errors="coerce",
                )

            hist = pd.concat(
                [old, snapshot],
                ignore_index=True,
            )
        except Exception:
            hist = snapshot.copy()
    else:
        hist = snapshot.copy()

    # 同一資料日重跑時保留最後一次版本。
    # 再保險一次：確保歷史檔與本次 snapshot 的時間型態完全一致。
    hist["Date"] = pd.to_datetime(
        hist["Date"],
        errors="coerce",
    )
    hist["RunTimestamp"] = pd.to_datetime(
        hist["RunTimestamp"],
        errors="coerce",
    )

    hist = (
        hist.sort_values("RunTimestamp", na_position="first")
        .drop_duplicates(
            ["Date", "Industry"],
            keep="last",
        )
        .sort_values(
            ["Date", "ModelRank"]
        )
        .reset_index(drop=True)
    )

    hist.to_csv(
        RANKING_HISTORY_CSV,
        index=False,
        encoding="utf-8-sig",
    )


def build_stock_contrib(master: pd.DataFrame, latest: pd.DataFrame, windows=CONTRIB_WINDOWS) -> pd.DataFrame:
    """
    最新資料日，每個有排名的產業裡每檔股票的貢獻（windows 例如 1、5、20 個交易日）。

    Contrib_1D：當日對產業等權報酬的貢獻 = 個股報酬 / 當日有報酬的檔數，加總 = EW_Return。
    Contrib_kD：近 k 個交易日對產業 k 日報酬的貢獻。
        產業指數 I_T/I_0 - 1 = Σ_t (I_{t-1}/I_0) × R_t，R_t = Σ_i c_{i,t}，
        所以每天的個股貢獻乘上「前一天累積漲幅」再加總，所有個股加起來剛好等於產業 k 日報酬
        （k=20 即 IndustryRet_20D）。
    StockRet_kD：個股自己的 k 日報酬；TurnoverShare_kD：個股成交金額占產業成交金額的比例。
    """
    latest_date = latest["Date"].max()
    inds = set(latest["Industry"])
    m0 = master.loc[
        master["產業名稱"].isin(inds),
        ["日期", "股票代號", "股票名稱", "產業名稱", "收盤價", "Return", "Turnover"],
    ].rename(columns={"日期": "Date", "產業名稱": "Industry"})

    all_days = pd.Index(m0["Date"].unique()).sort_values()
    all_days = all_days[all_days <= latest_date]
    m0 = m0.loc[m0["Date"].isin(all_days[-max(windows):])].copy()
    n_ret = m0.groupby(["Date", "Industry"], observed=True)["Return"].transform("count")
    m0["c"] = m0["Return"] / n_ret.replace(0, np.nan)

    keys = ["Industry", "股票代號"]
    out = None
    for k in windows:
        m = m0.loc[m0["Date"].isin(all_days[-k:])].copy()
        daily = (
            m.groupby(["Industry", "Date"], observed=True)["c"].sum(min_count=1)
            .fillna(0).rename("R").reset_index().sort_values(["Industry", "Date"])
        )
        daily["G"] = daily.groupby("Industry", observed=True)["R"].transform(
            lambda s: (1 + s).cumprod().shift(1, fill_value=1.0)
        )
        m = m.merge(daily[["Industry", "Date", "G"]], on=["Industry", "Date"], how="left")
        m["cw"] = m["c"] * m["G"]
        m["lr"] = np.log1p(m["Return"])
        a = (
            m.groupby(keys, observed=True)
            .agg(cw=("cw", "sum"), lr=("lr", "sum"), tv=("Turnover", "sum"), nd=("Return", "count"))
            .reset_index()
        )
        a.loc[a["nd"] == 0, ["cw", "lr"]] = np.nan
        a = pd.DataFrame({
            "Industry": a["Industry"], "股票代號": a["股票代號"],
            f"Return_{k}D": np.expm1(a["lr"]),
            f"Contrib_{k}D": a["cw"],
            f"Turnover_{k}D": a["tv"],
            f"TurnoverShare_{k}D": a["tv"] / a.groupby("Industry", observed=True)["tv"].transform("sum"),
        })
        out = a if out is None else out.merge(a, on=keys, how="outer")

    last = m0.sort_values("Date").drop_duplicates(keys, keep="last")[keys + ["股票名稱", "收盤價"]]
    out = last.merge(out, on=keys, how="right")
    out = out.merge(latest[["Industry", "ModelRank"]], on="Industry", how="left")
    out.insert(0, "Date", latest_date)
    k_sort = f"Contrib_{max(windows)}D"
    return out.sort_values(["ModelRank", k_sort], ascending=[True, False]).reset_index(drop=True)


def save_outputs(
    ranked: pd.DataFrame,
    report_days: int,
):
    latest_date = ranked["Date"].max()

    dates = (
        pd.Index(
            ranked["Date"].dropna().unique()
        )
        .sort_values()
    )

    recent_dates = dates[-report_days:]

    latest = (
        ranked.loc[
            ranked["Date"] == latest_date
        ]
        .sort_values("ModelRank")
        .copy()
    )

    latest_top4 = latest.head(TOP_K).copy()

    recent = (
        ranked.loc[
            ranked["Date"].isin(recent_dates)
        ]
        .sort_values(
            ["Date", "ModelRank"],
            ascending=[False, True],
        )
        .copy()
    )

    recent_top4 = recent.loc[
        recent["ModelRank"] <= TOP_K
    ].copy()

    latest.to_csv(
        LATEST_RANKING_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    latest_top4.to_csv(
        LATEST_TOP4_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    recent_top4.to_csv(
        RECENT_TOP4_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    ranked.to_pickle(
        FACTOR_RECENT_PKL
    )

    update_ranking_history(ranked)

    return (
        latest_date,
        latest,
        latest_top4,
        recent,
        recent_top4,
    )


# ======================================================================================
# 6. HTML DASHBOARD（互動網頁，版型同美股產業追蹤；資料以 JSON 嵌入 industry_dashboard_template.html）
# ======================================================================================

def _clean(x):
    if isinstance(x, (float, np.floating)):
        return None if (math.isnan(x) or math.isinf(x)) else round(float(x), 6)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.bool_,)):
        return bool(x)
    if isinstance(x, (pd.Timestamp, datetime)):
        return x.strftime("%Y-%m-%d")
    if isinstance(x, dict):
        return {str(k): _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    return x


def _wide(ranked, col, dates, inds):
    return ranked.pivot(index="Date", columns="Industry", values=col).reindex(index=dates, columns=inds)


def build_dashboard_payload(ranked, master, contrib, latest, report_days) -> dict:
    dates = pd.Index(ranked["Date"].dropna().unique()).sort_values()
    latest_date = dates[-1]
    inds = list(latest["Industry"])
    W = {c: _wide(ranked, c, dates, inds) for c in [
        "EW_Index", "ModelRank", "AdvanceRank", "RS20Rank", "TurnoverRank",
        "AdvanceRatio", "TurnoverShare", "TurnoverShare_Z60", "RS_20D", "ALL3_EQ"]}
    bench = ranked.groupby("Date")["IndustryEW_BenchmarkIndex"].first().reindex(dates)
    idx = W["EW_Index"]
    ret5 = idx / idx.shift(5) - 1
    adv5 = W["AdvanceRatio"].rolling(5, min_periods=3).mean()
    rank = W["ModelRank"]
    rank_chg5 = rank.shift(5) - rank            # 正 = 名次往前
    rdates = dates[-report_days:]
    top4_days = (rank.loc[rdates] <= TOP_K).sum()
    hist = rank.iloc[-10:]

    rows = []
    for _, r in latest.iterrows():
        e = r["Industry"]
        rows.append(dict(
            Industry=e, 排名=r["ModelRank"], 分數=r["ALL3_EQ"], 共振=r["ConsensusTop30"],
            名次5日變化=rank_chg5.at[latest_date, e],
            今日=r["EW_Return"], 近5日=ret5.at[latest_date, e], 近20日=r["IndustryRet_20D"],
            RS20=r["RS_20D"], RS名次=r["RS20Rank"],
            上漲比例=r["AdvanceRatio"], 上漲5日均=adv5.at[latest_date, e], 上漲名次=r["AdvanceRank"],
            量能Z60=r["TurnoverShare_Z60"], 量能名次=r["TurnoverRank"], 成交占比=r["TurnoverShare"],
            檔數=r["StockCount"], Top4天數=top4_days.get(e, 0),
            hist=[None if pd.isna(v) else int(v) for v in hist[e].tolist()],
        ))

    cdates = dates[-CHART_DAYS:]
    charts = {}
    for e in inds:
        s = idx[e]
        rs = (s / bench).reindex(cdates)
        first = rs.first_valid_index()
        rs = rs / rs.loc[first] * 100 if first is not None else rs
        charts[e] = dict(
            idx=s.reindex(cdates).tolist(),
            ma20=s.rolling(20, min_periods=20).mean().reindex(cdates).tolist(),
            ma60=s.rolling(60, min_periods=60).mean().reindex(cdates).tolist(),
            rs=rs.tolist(),
            adv=W["AdvanceRatio"][e].reindex(cdates).tolist(), adv5=adv5[e].reindex(cdates).tolist(),
            z60=W["TurnoverShare_Z60"][e].reindex(cdates).tolist(), ts=W["TurnoverShare"][e].reindex(cdates).tolist(),
            rk=rank[e].reindex(cdates).tolist(), rkA=W["AdvanceRank"][e].reindex(cdates).tolist(),
            rkR=W["RS20Rank"][e].reindex(cdates).tolist(), rkT=W["TurnoverRank"][e].reindex(cdates).tolist(),
        )

    # 大盤：全市場（有產業分類）上漲家數比例、成交金額、產業等權大盤
    mk = master.groupby("日期").agg(adv=("Advance", "mean"), tv=("Turnover", "sum")).reindex(dates)
    mk["tv"] = mk["tv"] / 1e8
    mk["adv5"] = mk["adv"].rolling(5, min_periods=3).mean()
    mk["tv20"] = mk["tv"].rolling(20, min_periods=10).mean()
    b1 = bench / bench.shift(1) - 1
    b5 = bench / bench.shift(5) - 1
    b20 = bench / bench.shift(20) - 1
    market = dict(
        adv=mk["adv"].reindex(cdates).tolist(), adv5=mk["adv5"].reindex(cdates).tolist(),
        tv=mk["tv"].reindex(cdates).tolist(), tv20=mk["tv20"].reindex(cdates).tolist(),
        bench=bench.reindex(cdates).tolist(),
        b1=b1.iloc[-1], b5=b5.iloc[-1], b20=b20.iloc[-1],
        n_consensus=int((latest["ConsensusTop30"] >= 3).sum()),
        n_up=int((latest["EW_Return"] > 0).sum()), n_ind=len(latest),
    )

    # 每日 Top4 路徑
    rp = ranked.loc[ranked["Date"].isin(rdates) & (ranked["ModelRank"] <= TOP_K)]
    path = [
        dict(date=d, top=[dict(ind=x["Industry"], s=x["ALL3_EQ"], a=x["AdvanceRank"], r=x["RS20Rank"], t=x["TurnoverRank"])
                          for _, x in g.sort_values("ModelRank").iterrows()])
        for d, g in rp.groupby("Date")
    ][::-1]

    # 個股貢獻：每期間保留前後 CONTRIB_KEEP 檔
    cmap = {}
    for e, g in contrib.groupby("Industry", observed=True):
        keep = set()
        for k in CONTRIB_WINDOWS:
            col = f"Contrib_{k}D"
            gg = g.dropna(subset=[col])
            keep |= set(gg.nlargest(CONTRIB_KEEP, col).index) | set(gg.nsmallest(CONTRIB_KEEP, col).index)
        q = g.loc[sorted(keep)]
        stocks = []
        for _, s in q.iterrows():
            d = dict(code=s["股票代號"], name=s["股票名稱"], px=s["收盤價"])
            for k in CONTRIB_WINDOWS:
                d[f"r{k}"], d[f"c{k}"], d[f"ts{k}"] = s[f"Return_{k}D"], s[f"Contrib_{k}D"], s[f"TurnoverShare_{k}D"]
            stocks.append(d)
        cmap[e] = dict(stocks=stocks, **{f"sum{k}": g[f"Contrib_{k}D"].sum() for k in CONTRIB_WINDOWS},
                       **{f"n{k}": int(g[f"Contrib_{k}D"].notna().sum()) for k in CONTRIB_WINDOWS})

    return _clean(dict(
        asof=latest_date, generated=datetime.now().strftime("%Y-%m-%d %H:%M"),
        dates=[d.strftime("%Y-%m-%d") for d in cdates], hist_dates=[d.strftime("%m-%d") for d in hist.index],
        rows=rows, charts=charts, market=market, path=path, contrib=cmap,
        contrib_windows=list(CONTRIB_WINDOWS),
        params=dict(top_k=TOP_K, n_ind=len(inds), report_days=len(rdates)),
    ))


def build_html(payload: dict, unit: str = "產業", nav: str = "", note: str = "") -> str:
    """unit：分組的稱呼（產業／細產業／題材），會換掉模板裡的「產業」"""
    import json
    tpl = DASHBOARD_TEMPLATE.read_text(encoding="utf-8")
    keep = "有產業分類的上市櫃股票"
    tpl = unit.join(p for p in tpl.replace(keep, "__KEEP__").split("產業")).replace("__KEEP__", keep)
    tpl = tpl.replace("__NAV__", nav).replace("__NOTE__", note)
    return tpl.replace("__DATA__", json.dumps(payload, ensure_ascii=False))

# ======================================================================================
# 7. MAIN
# ======================================================================================

def main():
    args = parse_args()

    ensure_dirs()

    print("=" * 92)
    print("ALL3_EQ V1 — CMoney INCREMENTAL PRODUCTION")
    print("=" * 92)
    print("Host       :", args.host)
    print("Overlap    :", args.overlap_days, "calendar days")
    print("Report days:", args.report_days)
    print("No update  :", args.no_update)
    print("Force full :", args.force_full)
    print()

    data1, data2, data3 = update_raw_cache(args)

    print()
    print("=" * 92)
    print("BUILD ALL3_EQ V1")
    print("=" * 92)

    master = build_stock_master(
        data1,
        data2,
        data3,
    )

    ranked = build_v1_factor_panel(master)

    (
        latest_date,
        latest,
        latest_top4,
        recent,
        recent_top4,
    ) = save_outputs(
        ranked,
        args.report_days,
    )

    contrib = build_stock_contrib(master, latest)
    contrib.to_csv(
        STOCK_CONTRIB_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    report = build_html(
        build_dashboard_payload(ranked, master, contrib, latest, args.report_days)
    )

    REPORT_HTML.write_text(
        report,
        encoding="utf-8",
    )

    print()
    print("=" * 92)
    print(f"LATEST TOP4 — {pd.Timestamp(latest_date).date()}")
    print("=" * 92)

    print(
        latest_top4[
            [
                "ModelRank",
                "Industry",
                "ALL3_EQ",
                "AdvanceRatio",
                "AdvanceRank",
                "RS_20D",
                "RS20Rank",
                "TurnoverShare_Z60",
                "TurnoverRank",
                "ConsensusTop30",
            ]
        ].to_string(index=False)
    )

    print()
    print("Outputs:")
    print(" ", REPORT_HTML.resolve())
    print(" ", LATEST_TOP4_CSV.resolve())
    print(" ", LATEST_RANKING_CSV.resolve())
    print(" ", RECENT_TOP4_CSV.resolve())
    print(" ", RANKING_HISTORY_CSV.resolve())

    if not args.no_open:
        try:
            webbrowser.open(
                REPORT_HTML.resolve().as_uri()
            )
            print()
            print("已要求系統用預設瀏覽器開啟 HTML。")
        except Exception as exc:
            print(
                "HTML 已產生，但自動開瀏覽器失敗：",
                exc,
            )

    print()
    print("COMPLETE")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print()
        print("=" * 92)
        print("ERROR")
        print("=" * 92)
        print(
            type(exc).__name__ + ":",
            exc,
        )
        print()
        print("完整 traceback：")
        traceback.print_exc()
        sys.exit(1)
