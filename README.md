# 產業輪動儀表板（雲端版）

每天由 GitHub Actions 雲端排程執行（`.github/workflows/daily.yml`），不依賴本機或 CMoney。網頁：GitHub Pages（repo 根目錄）。

## 雲端排程（GitHub Actions）

- 台股：交易日台北 18:00 後；美股：台北 06:00 後
- GitHub 排程常晚幾小時，所以每小時觸發一次，由 `schedule_guard.py` 判斷：時間到了、當天資料還沒更新才跑，更新過就直接結束。
- 手動執行：Actions → daily-update → Run workflow（可選 both / tw / us）
- 必要設定：Settings → Secrets and variables → Actions 新增 `APCA_API_KEY_ID`、`APCA_API_SECRET_KEY`
- 跑完會自動 commit 回 repo，GitHub Pages 隨之更新。

| 頁面 | 資料來源 | 程式 |
|---|---|---|
| `tw/` 台股產業輪動（ALL3_EQ V1） | 證交所、櫃買中心公開資料（每日行情、除權息參考價、產業別） | `tw/fetch_tw.py` → `tw/build_tw.py` |
| `us/` 美股產業 ETF 追蹤 | Alpaca 日 K（需 API key）、SPDR／iShares／VanEck 官網持股 | `us/fetch_us.py` → `us/build_us.py` |

## 台股三種分組

同一套排名（`tw/build_tw.py`），頁面上方可切換：

- 產業 `tw/index.html`：證交所官方產業。
- 細產業 `tw/chain.html`：主要看這頁。櫃買中心產業價值鏈（`tw/fetch_chain.py` → `data/tw/chain.csv`），至少 3 檔。
- 題材 `tw/theme.html`：只補官方沒有的市場題材，成分股照 MoneyDJ 名單、附出處網址（`tw/fetch_concept.py` → `data/tw/themes.csv`）。要增減題材改 `fetch_concept.py` 的清單。

兩份名單每週一自動更新。

## 手動執行步驟

```bash
pip install -r requirements.txt
# 台股（台北 15:00 後）
python tw/fetch_tw.py --days 14
python tw/build_tw.py
# 美股（美股收盤後）；需要環境變數 APCA_API_KEY_ID、APCA_API_SECRET_KEY
python us/fetch_us.py
python us/build_us.py
```

存進 git 的：`data/tw/`（台股日資料，增量）、`data/us/holdings/`（ETF 持股）、`tw/index.html`、`us/index.html`、
`output/tw/production/ranking_history.csv`。`cache/`（美股價格，每次重抓）不進 git。

## 注意
- 證交所短時間請求太多會暫時逾時／封鎖；`fetch_tw.py` 每個請求間隔 3.5 秒並自動重試。每天只需要 2～4 個請求。
- 台股排名計算與本機 `industry_daily_production.py` 相同（`tw/industry_rank.py` 是它的複本）；
  2024-08 起的歷史由本機回補後放進 repo。
- 美股成分股是 ETF「目前」持股回推歷史，有倖存者偏差；抓不到某檔 ETF 的持股時沿用上次的檔案。
- API key 只放在 GitHub Actions secrets，不要寫進 repo（這個 repo 是公開的）。
