# finance-ai-assistant

[English](#english) | [中文](#中文)

---

<a id="english"></a>
## English

A financial report & news RAG assistant for individual stocks, built with LangGraph + Ollama (local LLM) + pgvector. All inference runs on your machine — sensitive financial data never leaves it. Response time depends on your hardware: on the 2020 13-inch MacBook Pro (M1, 16 GB) used for development, the local `qwen3.5:9b` generates about 10 characters per second and each question takes about 3–11 minutes. Faster machines will answer sooner.

**Demo:** [Live replay of 4 real Q&A runs](https://thelilywang.github.io/finance-ai-assistant/demo/)
**Screenshot:** ![demo screenshot](docs/demo/screenshot.png)

### Quick Start

Requirements: Python 3.11+, Docker, [Ollama](https://ollama.com).

```bash
# 1. Ollama models
ollama pull qwen3.5:9b     # LLM
ollama pull bge-m3         # embeddings (multilingual)

# 2. Config + database (Postgres + pgvector)
cp .env.example .env       # uses PGVECTOR_URL for the DB connection
python -c "import secrets; print(secrets.token_urlsafe(32))"   # paste into API_JWT_SECRET in .env (the api container refuses to start without it)
docker compose up -d

# 3. Python env
python -m venv venv
source venv/bin/activate
pip install -r requirements.lock   # pinned + hashed; regenerate: uv pip compile requirements.txt --universal --python-version 3.11 --generate-hashes -o requirements.lock
psql "$PGVECTOR_URL" -f db/chainlit_schema.sql   # enables thumbs up/down feedback + threads/history tables
                            # (docker-compose already applies this on a fresh volume;
                            #  only needed manually for a volume created before this file existed)

# 4. Google OAuth login (required — chat is behind login)
# Cloud Console > APIs & Services > Credentials, callback URL:
# http://localhost:8000/auth/oauth/google/callback
# fill OAUTH_GOOGLE_CLIENT_ID / OAUTH_GOOGLE_CLIENT_SECRET in .env
chainlit create-secret      # paste the output into CHAINLIT_AUTH_SECRET in .env

# 5. Fetch some data
python -m src.update report --market us --company AAPL
python -m src.update news --company 2330 --limit 10

# 6. Chat (inside the venv from step 3 — yfinance/plotly live there)
chainlit run src/app.py -w    # http://localhost:8000, sign in with Google to start chatting
```

### Optional: rerank

Rerank the vector-search candidates for financial reports with a cross-encoder running on the host:

```bash
brew install llama.cpp
# download the Q8 GGUF (636MB) from Hugging Face: gpustack/bge-reranker-v2-m3-GGUF
llama-server -m <path to Q8 GGUF> --rerank --host 127.0.0.1 --port 8081 -c 8192 -b 2048 -ub 2048 -np 1
```

Set `RERANK_URL=http://host.docker.internal:8081/v1/rerank` in `.env`, then run `docker compose up -d --build`. It applies to financial reports only and falls back to vector ranking when the server isn't running.

### Installation

See steps 1-4 of Quick Start above (Ollama models, database, Python env, Google OAuth).

### Features

- **Q&A over reports and news** with source citations, plus a structured decision card (facts, inference, valuation, consensus & thresholds, scenario read, earnings-call watch list, stance, triggers, key event, watch metrics) at the end of each answer; retrieval is market-aware, filtering TW/US data separately to prevent cross-market mixing
- **Live market snapshot with real analyst consensus**: price, 52-week range, PE, target price, analyst view, plus yfinance consensus data — current-quarter EPS/revenue consensus range, analyst count, past-4-quarter beat/miss, next earnings date — folded into the decision card; any failure degrades gracefully, never breaks the answer
- **Interactive charts under each answer** (real data, no LLM involved): 6-month price line with a next-earnings-date marker, and 8-quarter EPS estimate vs actual grouped bars colored by beat (green) / miss (red)
- **One-command data updates**: US filings on two tracks (SEC XBRL API for figures, incl. `ifrs-full` for foreign issuers; SEC EDGAR filing text incl. 6-K/20-F), TW filings on two tracks (official TWSE/TPEx OpenAPI for figures, MOPS PDFs for narrative), Yahoo Finance RSS (news), market-news sweep from udn/cmoney/cnyes listings; idempotent re-runs
- **Auto-fetch on demand**: ask about a company not yet in the DB and it fetches its data automatically (listed companies only); company questions whose newest news is stale (>3 days, or not from today when you ask for "latest/today") re-fetch news once; company-less questions trigger a market-news sweep instead
- **HTTP API (FastAPI)**: `python -m src.api.main`, JWT auth, answers streamed over SSE or run as async jobs; interactive docs at `/docs`; `docker compose up -d` also runs it at `localhost:8001`
- **Chainlit web UI**: ChatGPT-style token streaming, multi-turn chat, downloadable PDF report per answer (charts embedded, rendered via headless Chrome; falls back to `.md` when no browser is found)
- **Honest no-result path**: says "no data" instead of hallucinating

### Architecture

```mermaid
flowchart TD
    U[User question] --> RW[rewrite_question]
    RW --> EF[extract_filters]
    EF --> RM[resolve_market]
    RM -->|"off-topic (not a finance question)"| OT[off_topic]
    RM -->|"dual-listed, market not stated"| AM[ask_market]
    RM -->|"filter extraction failed, no company recognized"| AC[ask_company]
    RM -->|otherwise| FQ[fill_quarters]
    FQ --> AG[agent]
    AG -->|LLM picks a tool| TL[tools]
    AG -->|no tool call, or round limit reached| AS[assemble]
    TL -->|"news fresh enough (<=3d; must be today's when asked for 'latest'), or already re-fetched"| AS
    TL -->|"empty, news missing, stale and not yet re-fetched, or just fetched"| AG
    AS -->|has chunks| GEN[generate]
    AS -->|nothing retrieved| NR[no_result]
    GEN --> A[Answer + sources + decision card]
    NR --> B["Honest 'no data' reply + market snapshot"]
    OT --> C[Ask the user to rephrase as a finance question]
    AM --> D[Ask which market: TW or US]
    AC --> E[Ask the user to retry with a ticker]

    subgraph Data pipeline
        SRC[EDGAR / TWSE+TPEx API / MOPS / Yahoo RSS / udn+cmoney+cnyes sweep] --> UP[src/update.py]
        UP --> ING[src/ingest.py: chunk + embed]
        ING --> PG[(pgvector: doc_chunks)]
    end
    PG --> TL
    YF[yfinance snapshot] -.prompt only, not stored.-> GEN
```

### Commands

| Command | What it does |
|---|---|
| `python -m src.update report --market us --company AAPL [--form 10-K]` | Fetch latest US filing on two tracks: figures from the SEC XBRL API, filing text from SEC EDGAR (default 10-Q; falls back to 10-K/6-K/20-F/424B4/S-1). Exits non-zero only if both tracks fail |
| `python -m src.update report --market tw --company 2330` | Fetch latest TW filing on two tracks: figures from the official TWSE/TPEx OpenAPI, narrative PDF from MOPS (prints manual steps if the MOPS track is blocked). Exits non-zero only if both tracks fail |
| `python -m src.update news --company 2330 --limit 10` | Fetch news via Yahoo Finance RSS |
| `python -m src.update market-news [--limit 10]` | Sweep market-news listing pages (udn tw/us, cmoney notes/tag, cnyes us/tw) for general market news |
| `python -m src.update prune --days 180` | Delete news chunks older than N days (reports are never pruned) |
| `python -m src.ingest --file data/x.pdf --company 2330 --doc-type financial_report --date 2026-07-15` | Import a local PDF/txt manually |
| `python -m src.cli` | Terminal chat (single-turn) |
| `python -m src.api.main` | HTTP API at http://localhost:8001 (interactive docs at `/docs`) |
| `python -m src.api.issue_token --sub <name> [--days 30]` | Issue a JWT for the HTTP API (needs `API_JWT_SECRET`) |
| `chainlit run src/app.py -w` | Web chat UI at http://localhost:8000 |

### Testing

```bash
venv/bin/pip install --require-hashes -r requirements-dev.lock   # requirements.lock + pytest/ruff/pip-audit, all pinned + hashed; dev deps are not in the Docker image
venv/bin/pytest                                 # run all (config: pyproject.toml)
venv/bin/pytest tests/test_fetch.py             # single file
venv/bin/pytest tests/test_fetch.py::test_fetch_missing_data_keeps_all_source_messages   # single test
```

`tests/test_market_filter.py` needs Postgres; it's skipped automatically (reason: "需要 Postgres") when the DB is unreachable. `tests/bench_*.py` and `tests/eval_*.py` are benchmark/evaluation scripts, not collected by pytest — run them directly (check each file's docstring for the exact invocation, e.g. `docker exec finance_ai_assistant_app python tests/bench_retrieve.py`). Mocking uses pytest's built-in `monkeypatch`/`caplog` plus stdlib `unittest.mock`; no pytest-mock; no real Ollama/network calls in tests.

### Environment variables (data/token control)

| Variable | Default | What it does |
|---|---|---|
| `NEWS_RETENTION_DAYS` | `180` | News chunks older than this are auto-pruned on app startup (reports are never pruned) |
| `HISTORY_ANSWER_MAX_CHARS` | `400` | Max chars of a past answer kept in chat history (trend section stripped first) sent to the LLM on later turns |
| `CROSS_MARKET_GUARD` | `facts` | Retrieval market-awareness guard level; `off` (disabled), `facts` (reminder appended to facts section), or `common` (reminder in common-rules section) |

For architecture, design decisions, and the full AI Product Case Study (CRISP-DM, ML system design, production risks), see [docs/AI_Product_Case_Study.md](docs/AI_Product_Case_Study.md) and [docs/PROJECT.md](docs/PROJECT.md).

---

<a id="中文"></a>
## 中文

針對個股的財報/新聞 RAG 問答助理,用 LangGraph + Ollama(本地 LLM)+ pgvector 打造。
所有推理都在本機跑,資料不會送到外部 API,適合處理財報這類敏感資料。回應時間依硬體而定:在開發用的 2020 年 13 吋 MacBook Pro(M1、16GB)上,本機 `qwen3.5:9b` 每秒約生成 10 字,每題約 3～11 分鐘;效能較好的機器會更快。

**Demo:** [4 題真實問答重播](https://thelilywang.github.io/finance-ai-assistant/demo/?lang=zh)
**截圖:** ![demo 截圖](docs/demo/screenshot.png)

### 快速開始

環境需求:Python 3.11+、Docker、[Ollama](https://ollama.com)。

```bash
# 1. 安裝 Ollama 模型
ollama pull qwen3.5:9b     # 生成用的 LLM
ollama pull bge-m3         # embedding 模型(支援中文)

# 2. 設定檔 + 啟動資料庫(Postgres + pgvector)
cp .env.example .env       # DB 連線用 PGVECTOR_URL(避免與 chainlit 的 DATABASE_URL 名稱衝突)
python -c "import secrets; print(secrets.token_urlsafe(32))"   # 結果貼到 .env 的 API_JWT_SECRET（沒設 api 容器會拒絕啟動）
docker compose up -d

# 3. Python 環境
python -m venv venv
source venv/bin/activate
pip install -r requirements.lock   # 已釘版+hash;重新產生:uv pip compile requirements.txt --universal --python-version 3.11 --generate-hashes -o requirements.lock
psql "$PGVECTOR_URL" -f db/chainlit_schema.sql   # 套用後才能按讚/倒讚、對話歷史才有 threads 等表
                            # (全新 volume 已由 docker-compose 自動套用;
                            #  只有本檔案上線前就建立的既有 volume 才需要手動跑一次)

# 4. 設定 Google 登入(必要——聊天介面需登入才能使用)
# Cloud Console > APIs & Services > Credentials,callback URL 填:
# http://localhost:8000/auth/oauth/google/callback
# 把 OAUTH_GOOGLE_CLIENT_ID / OAUTH_GOOGLE_CLIENT_SECRET 填進 .env
chainlit create-secret      # 輸出貼進 .env 的 CHAINLIT_AUTH_SECRET

# 5. 抓資料
python -m src.update report --market us --company AAPL
python -m src.update news --company 2330 --limit 10

# 6. 開始聊天(在步驟 3 的 venv 內執行——yfinance/plotly 裝在裡面)
chainlit run src/app.py -w    # 開 http://localhost:8000,用 Google 帳號登入後即可開始聊天
```

### 選用功能:rerank

在主機上跑 cross-encoder,重排財報的向量檢索候選:

```bash
brew install llama.cpp
# 從 Hugging Face 的 gpustack/bge-reranker-v2-m3-GGUF 下載 Q8 GGUF(636MB)
llama-server -m <Q8 GGUF 路徑> --rerank --host 127.0.0.1 --port 8081 -c 8192 -b 2048 -ub 2048 -np 1
```

在 `.env` 設 `RERANK_URL=http://host.docker.internal:8081/v1/rerank`,再執行 `docker compose up -d --build`。只作用於財報,服務沒開時自動退回向量排序。

### 安裝

見上方快速開始的 1-4 步(安裝 Ollama 模型、啟動資料庫、建立 Python 環境、設定 Google 登入)。

### 功能

- **財報/新聞問答**:回答附引用來源,結尾附結構化決策卡(事實、推論、估值、市場共識與門檻、情境解讀、法說會關注清單、立場、觸發條件、關鍵事件、觀察指標);檢索具市場意識,台股/美股資料分開過濾防止跨市混淆
- **即時市場快照含真實分析師共識**:用 yfinance 抓股價、52 週區間、本益比、目標價、分析師評等,加上共識資料——當季 EPS/營收共識區間、分析師人數、近 4 季 beat/miss、下次財報日——併入決策卡;抓取失敗時優雅降級,不影響回答
- **回答附兩張互動圖表**(全部真資料,LLM 不參與畫圖):6 個月股價走勢線圖(含下次財報日標記)、近 8 季 EPS 預估 vs 實際 grouped bar(beat 綠/miss 紅)
- **一鍵抓取更新**:美股財報兩軌(SEC XBRL API 取數字,外國發行人走 ifrs-full;SEC EDGAR 取申報全文,含 6-K/20-F)、台股財報兩軌(證交所/櫃買官方 OpenAPI 取數字、MOPS 取文字敘述)、Yahoo Finance RSS(新聞)、udn/cmoney/鉅亨網 cnyes 市場新聞列表頁掃描;重跑同一來源自動去重
- **自動抓取**:問到未匯入的公司會自動抓取其財報/新聞(僅限上市公司);最新新聞過期時(超過 3 天,或問「最新/今天」(時間窗 7 天內)時新聞不是今天的)自動重抓一次;沒指定公司的問題則觸發市場新聞掃描
- **HTTP API(FastAPI)**:`python -m src.api.main` 啟動,JWT 驗證,以 SSE 串流回答或建立非同步 job;互動文件在 `/docs`;`docker compose up -d` 也會在 `localhost:8001` 啟動
- **Chainlit 網頁介面**:ChatGPT 風格逐字串流、多輪對話、每則回答附可下載 PDF 報告(內嵌圖表,headless Chrome 渲染;找不到瀏覽器時退回 `.md`)
- **查無資料時誠實告知**,不幻覺

### 架構

```mermaid
flowchart TD
    U[使用者問題] --> RW[rewrite_question]
    RW --> EF[extract_filters]
    EF --> RM[resolve_market]
    RM -->|"離題（非財經問題）"| OT[off_topic]
    RM -->|"雙掛牌且未指明市場"| AM[ask_market]
    RM -->|"條件抽取失敗且認不出公司"| AC[ask_company]
    RM -->|其餘情況| FQ[fill_quarters]
    FQ --> AG[agent]
    AG -->|LLM 選定要呼叫的 tool| TL[tools]
    AG -->|不再呼叫 tool 或已達輪數上限| AS[assemble]
    TL -->|"新聞夠新（3 天內；問「最新」時須為今日）或本輪已補抓"| AS
    TL -->|"全空、缺新聞、過期且未補抓或剛補抓完"| AG
    AS -->|有檢索結果| GEN[generate]
    AS -->|完全沒有檢索結果| NR[no_result]
    GEN --> A[回答 + 引用來源 + 決策卡]
    NR --> B[誠實告知查無資料 + 市場快照]
    OT --> C[請使用者改問財經相關問題]
    AM --> D[反問要看台股還是美股]
    AC --> E[請使用者改用股票代號再問]

    subgraph 資料管線
        SRC[EDGAR / 證交所+櫃買 API / MOPS / Yahoo RSS / udn+cmoney+cnyes 掃描] --> UP[src/update.py]
        UP --> ING[src/ingest.py: 切 chunk + embedding]
        ING --> PG[(pgvector: doc_chunks)]
    end
    PG --> TL
    YF[yfinance 即時快照] -.只進 prompt，不入庫.-> GEN
```

### 指令表

| 指令 | 用途 |
|---|---|
| `python -m src.update report --market us --company AAPL [--form 10-K]` | 抓美股最新財報兩軌:數字走 SEC XBRL API,申報全文走 SEC EDGAR(預設 10-Q;依序退回 10-K/6-K/20-F/424B4/S-1)。兩軌都失敗才回非零結束碼 |
| `python -m src.update report --market tw --company 2330` | 抓台股最新財報兩軌:數字走證交所/櫃買官方 OpenAPI,文字敘述走 MOPS PDF(MOPS 那軌被擋時印手動下載步驟)。兩軌都失敗才回非零結束碼 |
| `python -m src.update news --company 2330 --limit 10` | 抓新聞(Yahoo Finance RSS) |
| `python -m src.update market-news [--limit 10]` | 掃市場總覽新聞列表頁（udn tw/us、cmoney notes/tag、鉅亨網 cnyes us/tw） |
| `python -m src.update prune --days 180` | 刪除超過 N 天的新聞 chunk(財報一律保留) |
| `python -m src.ingest --file data/x.pdf --company 2330 --doc-type financial_report --date 2026-07-15` | 手動匯入本地 PDF/txt |
| `python -m src.cli` | 終端問答(單輪) |
| `python -m src.api.main` | HTTP API,http://localhost:8001(互動文件在 /docs) |
| `python -m src.api.issue_token --sub <name> [--days 30]` | 簽發 HTTP API 用的 JWT(需先設 API_JWT_SECRET) |
| `chainlit run src/app.py -w` | 網頁聊天介面 http://localhost:8000 |

範例問題:

- 「AAPL 最新一季營收多少?」
- 「台積電最新一季的毛利率是多少?」
- 「2330 最近有沒有負面新聞?」

### 測試

```bash
venv/bin/pip install --require-hashes -r requirements-dev.lock   # requirements.lock 加 pytest/ruff/pip-audit,全部釘版+hash;Docker image 內未含
venv/bin/pytest                                 # 跑全部(設定見 pyproject.toml)
venv/bin/pytest tests/test_fetch.py             # 只跑單一檔案
venv/bin/pytest tests/test_fetch.py::test_fetch_missing_data_keeps_all_source_messages   # 只跑單一測試
```

`tests/test_market_filter.py` 需要 Postgres;連不到資料庫時會自動跳過(原因顯示「需要 Postgres」)。`tests/bench_*.py` 與 `tests/eval_*.py` 是效能/評測腳本,不會被 pytest 收集,需直接執行(確切指令請看各檔案開頭 docstring,例如 `docker exec finance_ai_assistant_app python tests/bench_retrieve.py`)。Mock 一律用 pytest 內建的 `monkeypatch`/`caplog` 搭配標準庫 `unittest.mock`,不引入 pytest-mock;測試不得呼叫真實 Ollama 或網路。

### 環境變數(資料/token 控制)

| 變數 | 預設值 | 用途 |
|---|---|---|
| `NEWS_RETENTION_DAYS` | `180` | 啟動時自動清除超過此天數的新聞 chunk(財報一律保留) |
| `HISTORY_ANSWER_MAX_CHARS` | `400` | 對話歷史中保留的過去回答最大字數(先去掉趨勢觀點段落),控制後續輪次送給 LLM 的 token 量 |
| `CROSS_MARKET_GUARD` | `facts` | 檢索市場意識防線等級;`off`(關閉)、`facts`(提醒併入事實段)、`common`(提醒併入共用規則區) |

架構、設計決策與完整 AI Product Case Study(CRISP-DM、ML 系統設計、production risks)請見 [docs/AI_Product_Case_Study.md](docs/AI_Product_Case_Study.md) 與 [docs/PROJECT.md](docs/PROJECT.md)。
