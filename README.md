# FarePulse 平機票雷達（免 Gemini API · 5 分鐘快取架構）

靜態前端＋GitHub Actions 定時抓取 Google Flights 真實票價（使用開源套件 [`AWeirdDev/flights`](https://github.com/AWeirdDev/flights) `fast-flights`），搭配 2027 打工仔請假攻略與「包行李 / 不包行李」一鍵切換比價。

## 檔案結構
- `index.html`：靜態前端網站（自動讀取 `flights.json` 或本地 `flights.js`；若無則退回內建示範數據）
- `scripts/update_flights.py`：使用 `fast-flights` 抓取 `HKD` / `TWD` / `SGD` 真實票價並輸出 `flights.json` 與 `flights.js`
- `.github/workflows/update-flights.yml`：GitHub Actions 自動更新快取工作流

---

## GitHub 雲端部署步驟（不需本機安裝 Python / Node.js）

### 1. 上傳到 GitHub Repository
1. 到 GitHub 建立一個新 Repository（例如 `farepulse`），設為 Public（免費使用 GitHub Pages 與無限 Actions 分鐘數）。
2. 將本資料夾所有檔案（包含隱藏資料夾 `.github/`）上傳／Push 到 `main` 分支。

### 2. 開啟 Actions 寫入權限與 GitHub Pages
1. 進入 Repo 的 **Settings → Actions → General → Workflow permissions**，勾選 **Read and write permissions** 並儲存。
2. 進入 **Settings → Pages**：
   - **Source** 選擇 **GitHub Actions**（工作流每次更新 `flights.json` 後會直接透過 `deploy-pages` 發佈最新靜態網站）。

### 3. 立即抓取第一份真實票價
1. 點上方 **Actions** 分頁 → 左側選擇 **Update Flight Deals (5-min Cache)**。
2. 點右側 **Run workflow** 按鈕執行一次。
3. 等約 30–60 秒執行完成後，Repo 內會自動多出 `flights.json`、`flights.js` 與 `data/price_history.json`。
4. 打開你的 GitHub Pages 網址（`https://<你的帳號>.github.io/<Repo名稱>/`），頂部狀態列會顯示「即時快取快照 (flights.json · fast-flights)」，畫面價格即為真實抓取結果。

---

## 如何讓快取穩定控制在「5 分鐘內」？
GitHub Actions 原生 `schedule: "*/5 * * * *"` 在尖峰時段通常會延遲 10–30 分鐘。若要穩定在 **5 分鐘內更新**：

1. 到 [cron-job.org](https://cron-job.org)（免費）或 Cloudflare Workers Cron 建立一個每 **5 分鐘**執行一次的 HTTP POST 任務：
   - **URL**：`https://api.github.com/repos/<你的帳號>/<Repo名稱>/dispatches`
   - **Headers**：
     - `Accept: application/vnd.github+json`
     - `Authorization: Bearer <你的 GitHub Personal Access Token (repo 權限)>`
   - **Body (JSON)**：`{"event_type": "refresh-flights"}`
2. Workflow 收到 `repository_dispatch` 後會立即啟動抓價並更新 `flights.json`。
