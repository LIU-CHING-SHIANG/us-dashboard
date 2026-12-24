# -*- coding: utf-8 -*-
"""
us_calc.py — 美股產業 ETF 每日追蹤的計算（雲端版，資料來自 Alpaca + ETF 官網持股）

條件與本機版 us_track.py 相同：
 1 廣度改善：成分股站上 MA20 的比例，5 日內增加 ≥ BREADTH_UP（只用兩天都有資料的成分股）
 2 相對強弱轉強：相對 SPY 的 RS20 比 10 日前高，且 RS5 > 0（含息報酬）
 3 位置：近 60 日曾跌破 MA200 → 需站上 MA50 與 MA200；否則需站上 MA5
 4 相對其他產業強勢：26 檔 ETF 依 RS20 排名在前 1/3
與本機版的差別：成分股改用 ETF「目前」的實際持股（含權重）回推歷史，有倖存者偏差；
本機版是 S&P500 歷史成分 × GICS 近似。只追蹤，不代表買賣建議。
"""
from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd

SECTOR_ZH = {"XLK": "資訊科技", "XLC": "通訊服務", "XLY": "非必需消費", "XLP": "必需消費", "XLF": "金融", "XLV": "醫療保健",
             "XLI": "工業", "XLE": "能源", "XLB": "原物料", "XLU": "公用事業", "XLRE": "不動產"}
SUB_ZH = {"SMH": "半導體(SMH)", "SOXX": "半導體(SOXX)", "IGV": "軟體", "KBE": "銀行", "KRE": "區域銀行", "XBI": "生技(等權)",
          "IBB": "生技(市值)", "IHI": "醫材", "XHB": "住宅建築", "ITB": "建商", "XAR": "航太國防(等權)", "ITA": "航太國防(市值)",
          "XOP": "油氣探勘", "OIH": "油服", "XRT": "零售", "CIBR": "資安(CIBR)", "BUG": "資安(BUG)"}
ETF_ZH = {**SECTOR_ZH, **SUB_ZH}
ALL_ETF = list(SECTOR_ZH) + list(SUB_ZH)
BENCH = "SPY"

BREADTH_UP = 0.05
RS_LOOKBACK = 10
BOTTOM_LOOKBACK = 60
RANK_TOP = 1 / 3
N_COND = 4
CHART_DAYS = 500
CONTRIB_WINDOWS = (1, 5, 20)
CONTRIB_KEEP = 15


def wide(df, col, cal):
    return df.pivot_table(index="date", columns="ticker", values=col, aggfunc="last").reindex(cal)


# --------------------------------------------------------------------------------------------- breadth
def stock_panel(stk: pd.DataFrame, cal):
    C = wide(stk, "close", cal).astype(float)
    V = wide(stk, "volume", cal).astype(float)
    Cf = C.ffill(limit=3)
    R = (C / C.ffill(limit=10).shift(1) - 1).where(C.notna())
    R = R.where(R.abs() < 3)
    ma = {n: Cf.rolling(n, min_periods=n).mean() for n in (20, 50, 200)}
    hi20 = Cf.shift(1).rolling(20, min_periods=20).max()
    lo20 = Cf.shift(1).rolling(20, min_periods=20).min()
    v20 = V.shift(1).rolling(20, min_periods=10).mean()
    valid = C.notna() & C.shift(1).notna()
    sig = dict(valid=valid, up=R > 0,
               ma20=(C > ma[20]) & ma[20].notna(), ma50=(C > ma[50]) & ma[50].notna(), ma200=(C > ma[200]) & ma[200].notna(),
               ma20_ok=ma[20].notna(), ma50_ok=ma[50].notna(), ma200_ok=ma[200].notna(),
               nh20=(C > hi20) & hi20.notna(), nl20=(C < lo20) & lo20.notna(),
               volup=(R > 0) & (V > 1.5 * v20) & v20.notna())
    return C, R, sig


def _share(cond, base):
    return (cond & base).sum(1) / base.sum(1).replace(0, np.nan)


def _wshare(cond, base, w):
    ww = base.astype(float).mul(w, axis=1)
    return (ww * cond.astype(float)).sum(1) / ww.sum(1).replace(0, np.nan)


def _delta(cond, ok, k):
    mk = ok & ok.shift(k, fill_value=False)
    n = mk.sum(1)
    return ((cond & mk).sum(1) - (cond.shift(k, fill_value=False) & mk).sum(1)) / n.replace(0, np.nan)


def group_breadth(members: pd.DataFrame, sig, R, etf_T):
    cols = [t for t in members["ticker"] if t in R.columns]
    w = members.set_index("ticker")["weight"].reindex(cols).fillna(0)
    s = {k: v[cols] for k, v in sig.items()}
    mv = s["valid"]
    out = pd.DataFrame(index=R.index)
    out["n_members"] = len(members)
    out["n_valid"] = mv.sum(1)
    out["coverage"] = out["n_valid"] / max(len(members), 1)
    out["adv"] = _share(s["up"], mv)
    out["adv5"] = out["adv"].rolling(5, min_periods=3).mean()
    for k in ["ma20", "ma50", "ma200"]:
        base = mv & s[k + "_ok"]
        out[f"pct_{k}"] = _share(s[k], base)
        out[f"pct_{k}_w"] = _wshare(s[k], base, w)
    out["d5_ma20"] = _delta(s["ma20"], s["valid"] & s["ma20_ok"], 5)
    out["d20_ma50"] = _delta(s["ma50"], s["valid"] & s["ma50_ok"], 20)
    out["nhnl20"] = _share(s["nh20"], mv) - _share(s["nl20"], mv)
    out["volup"] = _share(s["volup"], mv)
    ew = R[cols].mean(1)
    ew_idx = (1 + ew.fillna(0)).cumprod()
    out["ew_gap20"] = ew_idx / ew_idx.shift(20) - etf_T / etf_T.shift(20)
    return out


# --------------------------------------------------------------------------------------------- tracking
def compute(E: dict, T: pd.DataFrame, B: pd.Series, br: dict, etfs) -> dict:
    C = E["close"][etfs].ffill(limit=3)
    ma5 = C.rolling(5, min_periods=5).mean()
    ma20, ma50, ma200 = (C.rolling(n, min_periods=n).mean() for n in (20, 50, 200))
    rs = lambda n: (T[etfs] / T[etfs].shift(n)).div(B / B.shift(n), axis=0) - 1
    rs5, rs20, rs60 = rs(5), rs(20), rs(60)
    d_rs = rs20 - rs20.shift(RS_LOOKBACK)
    above200 = C > ma200
    from_bottom = (~above200 & ma200.notna()).astype(float).rolling(BOTTOM_LOOKBACK, min_periods=1).max().astype(bool)
    n_avail = rs20.notna().sum(1)
    rank20 = rs20.rank(axis=1, ascending=False, method="min")
    rank60 = rs60.rank(axis=1, ascending=False, method="min")
    rank_chg = rank20.shift(RS_LOOKBACK) - rank20
    top_cut = np.ceil(n_avail * RANK_TOP)
    bf = lambda col: pd.DataFrame({e: br[e][col] if e in br else np.nan for e in etfs}, index=C.index)
    pct20, pct50, d5 = bf("pct_ma20"), bf("pct_ma50"), bf("d5_ma20")
    c1 = d5 >= BREADTH_UP
    c2 = (d_rs > 0) & (rs5 > 0)
    c3 = (from_bottom & (C > ma50) & (C > ma200)) | (~from_bottom & (C > ma5))
    c4 = rank20.le(top_cut, axis=0) & rank20.notna()
    score = c1.astype(int) + c2.astype(int) + c3.astype(int) + c4.astype(int)
    full = score == N_COND
    c = full.fillna(False).astype(int)
    cs = c.cumsum()
    full_days = cs - cs.where(c == 0).ffill().fillna(0)
    return dict(C=C, ma5=ma5, ma20=ma20, ma50=ma50, ma200=ma200, rs5=rs5, rs20=rs20, rs60=rs60, d_rs=d_rs,
                from_bottom=from_bottom, c1=c1, c2=c2, c3=c3, c4=c4, score=score, rank20=rank20, rank60=rank60,
                rank_chg=rank_chg, n_avail=n_avail, full=full, full_days=full_days, pct20=pct20, pct50=pct50, d5=d5,
                etfs=etfs)


def today_table(t, d):
    n = int(t["n_avail"].at[d])
    rows = []
    for e in t["etfs"]:
        fb = bool(t["from_bottom"].at[d, e])
        if fb:
            pos = "底部上來：" + "、".join(f"{m}{'✔' if t['C'].at[d, e] > t[m.lower()].at[d, e] else '✘'}"
                                       for m in ["MA20", "MA50", "MA200"])
        else:
            pos = f"原在MA200上：MA5{'✔' if t['C'].at[d, e] > t['ma5'].at[d, e] else '✘'}"
        r20, r60, rc = t["rank20"].at[d, e], t["rank60"].at[d, e], t["rank_chg"].at[d, e]
        rows.append({
            "ETF": e, "名稱": ETF_ZH[e], "符合數": int(t["score"].at[d, e]),
            "①廣度改善": bool(t["c1"].at[d, e]), "②RS轉強": bool(t["c2"].at[d, e]), "③位置": bool(t["c3"].at[d, e]),
            "④相對產業強勢": bool(t["c4"].at[d, e]), "位置細節": pos,
            "RS20排名": None if pd.isna(r20) else int(r20), "RS60排名": None if pd.isna(r60) else int(r60),
            f"排名{RS_LOOKBACK}日變化": None if pd.isna(rc) else int(rc), "產業數": n,
            "MA20比例": t["pct20"].at[d, e], "MA20比例5日變化": t["d5"].at[d, e], "MA50比例": t["pct50"].at[d, e],
            "RS5": t["rs5"].at[d, e], "RS20": t["rs20"].at[d, e], f"RS20較{RS_LOOKBACK}日前": t["d_rs"].at[d, e],
            "RS60": t["rs60"].at[d, e], "距MA200": t["C"].at[d, e] / t["ma200"].at[d, e] - 1,
            "全中連續天數": int(t["full_days"].at[d, e]),
        })
    return pd.DataFrame(rows).sort_values(["符合數", "RS20排名"], ascending=[False, True]).reset_index(drop=True)


def new_signals(t, n=10):
    a = t["full"]
    trig = a & ~a.shift(1, fill_value=False)
    st = trig.iloc[-n:].stack()
    st = st[st]
    return [dict(日期=str(d.date()), ETF=e, 名稱=ETF_ZH[e], 今日仍全中=bool(a.iloc[-1][e])) for d, e in st.index]


# --------------------------------------------------------------------------------------------- contribution
def stock_contrib(hold: dict, R: pd.DataFrame, C: pd.DataFrame, T: pd.DataFrame, etfs, windows=CONTRIB_WINDOWS,
                  keep=CONTRIB_KEEP) -> dict:
    """權重 = ETF 目前持股權重（固定），只算當天有報酬的成分：c_i,t = w_i R_i,t / Σw。
    k 日貢獻 = Σ_t c_i,t × 前一天為止的累積重建報酬 + 1；各股加總 = 重建 k 日報酬（可與 ETF 實際報酬對照）。"""
    out = {}
    cal = R.index[-(max(windows) + 1):]
    for e in etfs:
        h = hold.get(e)
        if h is None or h.empty:
            continue
        cols = [x for x in h["ticker"] if x in R.columns]
        w = h.set_index("ticker")["weight"].reindex(cols)
        r = R.loc[cal, cols]
        ww = r.notna().astype(float).mul(w, axis=1)
        c = (ww * r.fillna(0)).div(ww.sum(1).replace(0, np.nan), axis=0)
        rr = c.sum(1, min_count=1).fillna(0)
        res, pick = {}, set()
        for k in windows:
            d = cal[-k:]
            grow = (1 + rr.loc[d]).cumprod().shift(1, fill_value=1.0)
            ck = c.loc[d].mul(grow, axis=0).sum(0, min_count=1)
            sret = (1 + r.loc[d]).prod(min_count=1) - 1
            et = T[e].loc[d[0]:d[-1]] if e in T else None
            etf_k = float(T[e].loc[d[-1]] / T[e].shift(1).loc[d[0]] - 1) if e in T else None
            res[k] = dict(ck=ck, sret=sret, recon=float((1 + rr.loc[d]).prod() - 1), etf=etf_k, n=int(ck.notna().sum()))
            v = ck.dropna()
            pick |= set(v.nlargest(keep).index) | set(v.nsmallest(keep).index)
        names = h.set_index("ticker")["name"]
        stocks = []
        for code in pick:
            s = dict(code=code, name=str(names.get(code, "")).title(), w=float(w.get(code, np.nan)),
                     px=float(C[code].dropna().iloc[-1]) if code in C and C[code].notna().any() else None)
            for k in windows:
                s[f"c{k}"] = float(res[k]["ck"].get(code, np.nan))
                s[f"r{k}"] = float(res[k]["sret"].get(code, np.nan))
            stocks.append(s)
        out[e] = dict(stocks=stocks, kind="持股權重", n_now=len(h),
                      **{f"recon{k}": res[k]["recon"] for k in windows}, **{f"etf{k}": res[k]["etf"] for k in windows},
                      **{f"n{k}": res[k]["n"] for k in windows})
    return out


# --------------------------------------------------------------------------------------------- payload
def clean(x):
    if isinstance(x, (float, np.floating)):
        return None if (np.isnan(x) or np.isinf(x)) else round(float(x), 6)
    if isinstance(x, np.integer):
        return int(x)
    if isinstance(x, np.bool_):
        return bool(x)
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    return x


def build_payload(E, T, B, br, mkt, t, contrib, hold_status) -> dict:
    D = t["C"].index[-1]
    idx = t["C"].index[-CHART_DAYS:]
    tb = today_table(t, D)
    hist = t["score"].iloc[-10:]
    rows = []
    for r in tb.to_dict("records"):
        r["hist"] = [int(v) for v in hist[r["ETF"]].tolist()]
        rows.append(r)
    charts = {}
    for e in t["etfs"]:
        rs = (T[e] / B).reindex(idx)
        first = rs.first_valid_index()
        rs = rs / rs.loc[first] * 100 if first is not None else rs
        g = lambda k: E[k][e].reindex(idx).tolist()
        charts[e] = dict(o=g("open"), h=g("high"), l=g("low"), c=g("close"),
                         ma5=t["ma5"][e].reindex(idx).tolist(), ma20=t["ma20"][e].reindex(idx).tolist(),
                         ma50=t["ma50"][e].reindex(idx).tolist(), ma200=t["ma200"][e].reindex(idx).tolist(),
                         rs=rs.tolist(), b20=t["pct20"][e].reindex(idx).tolist(), b50=t["pct50"][e].reindex(idx).tolist(),
                         rk20=t["rank20"][e].reindex(idx).tolist(), rk60=t["rank60"][e].reindex(idx).tolist(),
                         score=t["score"][e].reindex(idx).tolist())
    m = mkt.reindex(idx)
    return clean(dict(
        asof=str(D.date()), generated=datetime.now().strftime("%Y-%m-%d %H:%M"),
        dates=[d.strftime("%Y-%m-%d") for d in idx], hist_dates=[d.strftime("%m-%d") for d in hist.index],
        rows=rows, charts=charts,
        market=dict(m20=m["pct_ma20"].tolist(), m50=m["pct_ma50"].tolist(), m200=m["pct_ma200"].tolist(),
                    adv=m["adv"].tolist(), nhnl=m["nhnl20"].tolist(), d50=(m["pct_ma50"] - mkt["pct_ma50"].shift(20).reindex(idx)).tolist()),
        new_signals=new_signals(t), contrib=contrib, contrib_windows=list(CONTRIB_WINDOWS), holdings_status=hold_status,
        params=dict(breadth_up=BREADTH_UP, rs_lookback=RS_LOOKBACK, bottom_lookback=BOTTOM_LOOKBACK,
                    rank_top=RANK_TOP, n_cond=N_COND, n_etf=len(t["etfs"])),
    ))
