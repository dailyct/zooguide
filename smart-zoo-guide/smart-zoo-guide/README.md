# 🦁 智慧動物園導覽 Smart Zoo Guide

手機網頁上的動物園 AI 導遊：支援**雙影像辨識方案一鍵切換**、語音／文字導覽問答、依興趣與剩餘時間推薦下一站，並在地圖上畫出完整參觀路線。

## 🔀 雙影像辨識方案比較（網頁內可一鍵切換）

| 項目 | 方案 A：即時鏡頭 ONNX（`212325d` · `zoo_ai`） | 方案 B：Gemini 拍照導覽（`215b829` · 多模態） |
|---|---|---|
| **模型與架構** | 本地自訓 ConvNeXt-Tiny INT8 ONNX（`backend/models/zoo_classifier.onnx`，34 MB） | 雲端 Google Gemini 多模態視覺模型 |
| **可辨識範圍** | 臺北市立動物園 **261 種動物**（含中文名、學名、館區、保育等級） | 園區導覽地圖上的 **6 大代表動物展區** |
| **拍攝方式** | 手機即時相機串流（每 0.5 秒一格 + EMA 平滑）或單張拍照／選圖 | 單張高畫質照片自動縮圖（≤ 1024px）後上傳 |
| **需要 `GEMINI_API_KEY`？** | **不需要**（純本機 CPU/GPU 推論，零 API 費用） | **需要**（未設定時退回依檔案名稱判斷，如 `tiger.jpg`） |
| **問答與地圖連動** | 點「問問牠」自動帶入臺北市立動物園開放資料解說；若屬於地圖 6 動物亦可直接打卡 | 辨識後自動標示園區 SVG 地圖位置、支援打卡扣時間與 RAG 問答 |

## 核心功能總覽

| 功能 | 做法 |
|---|---|
| 相機辨識（雙方案） | 方案 A：ONNX 261 種即時串流／單張辨識；方案 B：Gemini 多模態拍照辨識 |
| 導覽問答 | RAG：導覽地圖動物檢索 `backend/data/knowledge/*.txt`；261 種園區動物自動帶入臺北市立動物園開放資料解說 → Gemini 生成（離線模式直接回覆檢索段落） |
| 語音 | 瀏覽器內建語音辨識／朗讀；不支援時改為錄音後由後端轉文字 |
| 推薦與路線 | 規則式 Agent：興趣、距離、剩餘時間、新鮮度加權評分 |
| 使用者資料 | SQLite：興趣、已參觀、剩餘時間、對話紀錄 |

## 快速開始

```powershell
cd smart-zoo-guide\smart-zoo-guide          # 專案根目錄（有 backend/ 與 frontend/ 的那層）
py -3.11 -m venv .venv
.\.venv\Scripts\activate
pip install -r backend\requirements.txt

copy .env.example .env                      # 可選：填入 GEMINI_API_KEY 啟用方案 B 與 AI 生成問答
uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
```

開啟 <http://127.0.0.1:8000>，API 文件在 <http://127.0.0.1:8000/docs>。

### 手機到動物園現場實測（HTTPS 穿透）

手機在戶外使用行動網路（4G/5G），且瀏覽器要求 **`https://`** 才開放即時相機串流與麥克風語音。最快的現場實測方式是在電腦啟動後端後，開一個免費 Cloudflare Tunnel：

```powershell
winget install Cloudflare.cloudflared
cloudflared tunnel --url http://localhost:8000
```

用手機瀏覽器打開終端機印出的 `https://xxxx.trycloudflare.com` 網址即可直接切換測試**方案 A** 與**方案 B**。

### 離線模式（未設定 `GEMINI_API_KEY`）

- **方案 A（ONNX 261 種辨識）完全正常運作**，不受影響！
- **方案 B** 退回只看檔案名稱（例如 `tiger.jpg` 認成老虎）。
- **AI 導覽問答** 直接回覆知識庫或臺北市立動物園開放資料中最相關的解說段落（右上角顯示「離線模式」）。

## 專案結構

```
frontend/                 純靜態網頁，由 FastAPI 掛載在 /
├─ index.html  css/style.css
└─ js/  api.js（請求與 DOM 工具）  map.js（SVG 地圖）  camera.js（方案 A 即時串流 + 方案 B 縮圖）
        voice.js（語音輸入與朗讀）  app.js（雙方案切換與畫面流程）
backend/
├─ main.py                FastAPI 入口、啟動時建立資料表
├─ config.py              路徑、環境變數、評分常數
├─ models/                zoo_classifier.onnx（261 類 INT8 模型）、labels.json、model_config.json
├─ api/                   HTTP 層：chat / vision（雙方案路由）/ voice / recommendation / route / profile
├─ agent/                 決策層：agent（推薦、路線）/ decision（計分）/ state / tools
├─ rag/                   ingest（切段）→ embeddings → vector_store → retriever
├─ services/              llm / vision（ONNX + Gemini 雙引擎）/ stt / tts
├─ database/              schema.sql、models.py、database.py（SQLite）
└─ data/                  animals.json、routes.json、zones.json、knowledge/*.txt
zoo_ai/                   臺北市立動物園 261 種動物模型資料清理、訓練、量化與評估腳本
tests/                    pytest 單元與整合測試
```

## API

| 方法 | 路徑 | 說明 |
|---|---|---|
| GET | `/api/health` | 狀態與 AI 模式（`gemini` / `offline`） |
| GET | `/api/vision/status` | 查詢方案 A（ONNX 模型載入與類別數）及方案 B 可用狀態 |
| GET | `/api/vision/labels` | 方案 A 支援的 261 種動物清單（含學名、館區、保育等級） |
| POST | `/api/vision/onnx` | **方案 A**：上傳畫格或照片以本地 ONNX 模型辨識（回傳 top-5） |
| POST | `/api/vision/gemini` | **方案 B**：上傳單張照片由 Gemini 多模態辨識導覽地圖動物 |
| POST | `/api/vision` | 相容端點：帶 `image` 欄位走方案 A，帶 `file` 欄位走方案 B |
| GET | `/api/route/map` | 地圖座標、動物清單、距離表、興趣標籤 |
| POST | `/api/recommend` | 下一站推薦 |
| POST | `/api/route` | 在剩餘時間內規劃完整路線 |
| POST | `/api/chat` | 導覽問答 `{user_id, message, current_animal?, species_key?}` |
| POST | `/api/voice/stt` | 音訊轉文字（需要 Gemini） |
| POST | `/api/voice/tts` | 整理成適合朗讀的文字（發聲由瀏覽器負責） |
| GET / PUT | `/api/profile/{user_id}` | 讀取／更新興趣、位置、剩餘時間、已參觀 |
| POST | `/api/profile/{user_id}/visit` | 標記已參觀，並扣除步行與參觀時間 |

## 測試

```powershell
pytest
```

## Docker

```powershell
docker build -t zooguide .
docker run -p 8080:8080 -e GEMINI_API_KEY=你的金鑰 zooguide
```
