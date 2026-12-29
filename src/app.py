"""Chainlit 網頁聊天介面。

用法：
    chainlit run src/app.py -w    # 開 http://localhost:8000
"""
import logging
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # chainlit run 以 src/ 為 sys.path[0]

import datetime as dt
from urllib.parse import urlsplit

import chainlit as cl
from chainlit.data.sql_alchemy import SQLAlchemyDataLayer
from chainlit.input_widget import Select

from src import config, tracing
from src.graph import (
    _qid,
    _side_by_side,
    append_disclaimer,
    apply_fixes,
    build_graph,
    failure_key,
    is_fetching,
    unique_sources,
)
from src.i18n import STRINGS, detect_lang, detect_question_lang, t
from src.logging_setup import setup_logging
from src.number_check import FIX_MARK
from src.periods import fix_periods
from src.tickers import is_tw_ticker
from src.vectorstore import delete_news_older_than, delete_threads_older_than

setup_logging("app")  # chainlit 以模組載入方式啟動，沒有 __main__ 可掛
log = logging.getLogger("app")

@cl.on_app_startup
def prune_expired():
    """啟動時清過期資料。掛在 startup hook 而非模組層：測試 import 本模組取純函式時，
    不該真的連 DB 刪資料，也不該留下背景重連的連線池。"""
    try:  # DB 未起不擋 app
        pruned = delete_news_older_than(config.NEWS_RETENTION_DAYS)
        if pruned:
            log.info("已清除過期新聞 chunk", extra={"fields": {"pruned": pruned}})
    except Exception as e:
        log.warning("新聞清理略過：%s", e)

    try:
        pruned_threads = delete_threads_older_than(config.THREAD_RETENTION_DAYS)
        if pruned_threads:
            log.info("已清除過期對話 thread", extra={"fields": {"pruned": pruned_threads}})
    except Exception as e:
        log.warning("對話清理略過：%s", e)


@cl.data_layer
def get_data_layer():
    # 沿用同一個 Postgres（PGVECTOR_URL），供讚/倒讚回饋持久化用
    return SQLAlchemyDataLayer(conninfo=config.DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://"))


async def oauth_callback(provider_id, token, raw_user_data, default_user, id_token=None):
    # ponytail: 個人專案，不做白名單；identifier 由 provider 給，直接當分租鍵
    return default_user


# cl.oauth_callback 在沒設定任何 provider 環境變數時會直接 raise（chainlit/callbacks.py:127），
# 而這是 import 時執行的。不加這層判斷，未設 OAuth 的環境（如 CI、剛 clone 的專案）連
# import src.app 都會炸，連帶讓幾支不碰認證的測試跑不起來。
if os.getenv("OAUTH_GOOGLE_CLIENT_ID"):
    cl.oauth_callback(oauth_callback)


@cl.set_starters
async def starters(user=None, language=None):
    # language 由 Chainlit 帶入瀏覽器語言（如 "zh-TW"）；拿不到就明確用 zh
    lang = detect_lang(language) if language else "zh"
    return [cl.Starter(label=label, message=msg) for label, msg in STRINGS[lang]["starters"]]


def _clean_url(source: str) -> str | None:
    """http(s) URL 回傳去 query/fragment 的乾淨 URL；EDGAR/SEC-XBRL 回該 ticker 的申報列表；其他回 None。"""
    # ponytail: source 只帶 ticker+accession，沒有 CIK（路徑式申報網址要正確 CIK，猜錯 404），
    # 故連到 ticker 查詢的申報列表；要直達單份申報需把 CIK 寫進 source。
    if source.startswith(("EDGAR:", "SEC-XBRL:")):
        return f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={source.split(':')[1]}&owner=include&count=40"
    if source.startswith(("http://", "https://")):
        split = urlsplit(source)
        return f"{split.scheme}://{split.netloc}{split.path}"
    return None


# ponytail: 有 DB title 就用真標題，沒有（舊資料）才退回 URL slug 當 fallback
def _format_source(source: str, title: str | None = None, published: str | None = None) -> str:
    """把原始來源字串轉成可讀的 markdown（EDGAR/SEC-XBRL/TWSE-API/本地檔案/URL）。
    published 用來區分同一 ticker 的不同申報。"""
    prefix, _, rest = source.partition(":")
    if prefix in ("EDGAR", "SEC-XBRL"):
        name = "SEC EDGAR filing" if prefix == "EDGAR" else "SEC XBRL financials"
        detail = ", ".join(x for x in (rest.split(":")[0], published) if x)
        return f"[{name} ({detail})]({_clean_url(source)})"
    if prefix == "TWSE-API":
        return f"TWSE financials ({rest.replace(':', ', ')})"

    clean_url = _clean_url(source)
    if clean_url:
        split = urlsplit(source)
        domain = split.netloc.removeprefix("www.")
        if title:
            title = (title[:60] + "…") if len(title) > 60 else title
        else:
            title = split.path.rstrip("/").rsplit("/", 1)[-1]
            title = title.replace("-", " ").replace("_", " ").strip()
            title = (title[:60] + "…") if len(title) > 60 else title
            title = title[0].upper() + title[1:] if title else domain
        return f"[{title} — {domain}]({clean_url})"

    # 本地路徑：只留檔名
    return source.rsplit("/", 1)[-1]


def _source_meta(retrieved: list[dict]) -> tuple[dict, dict]:
    """依 source 取第一個 title / published_at。"""
    titles, dates = {}, {}
    for doc in retrieved:
        if doc.get("title"):
            titles.setdefault(doc["source"], doc["title"])
        if doc.get("published_at"):
            dates.setdefault(doc["source"], str(doc["published_at"])[:10])
    return titles, dates


def _link_citations(body: str, label: str, lang: str, urls: list[str | None]) -> str:
    """把 [來源1]/[Source 1] 這類引用標記轉成 markdown 連結，容錯標籤與數字間的空格。
    urls 依編號順序（1-based）對應；為 None（無連結來源）保留為純文字，
    超出範圍（幻覺編號）則整段移除。

    半形與全形括號都要認：prompt 寫的是 [來源N]，但模型在中文語境實測輸出
    【來源N】，只認半形會讓整份決策卡一個連結都轉不出來（2026-09-19 實測
    轉換數 0、殘留 3 個【來源1】）。替換後產生的連結一律用半形。
    """
    label = label.strip()
    sep = "" if lang == "zh" else " "
    for i, url in enumerate(urls, start=1):
        if not url:
            continue
        pattern = rf"[\[【]{re.escape(label)}\s*{i}[\]】]"
        replacement = f"[[{label}{sep}{i}]]({url})"  # 外層是 markdown 連結、內層方括號留在顯示文字，相鄰引用才分得開
        body = re.sub(pattern, replacement, body)

    def _drop_out_of_range(m: re.Match) -> str:
        return "" if int(m.group(1)) > len(urls) else m.group(0)

    body = re.sub(rf"[\[【]{re.escape(label)}\s*(\d+)[\]】]", _drop_out_of_range, body)
    return body


def _compose_final_content(streamed: str, answer: str, timed_out: bool, lang: str,
                           truncated: bool = False, quarter_note: str = "",
                           lead_note: str = "") -> str:
    """組最終訊息本文：串流內容為空用 final state 的 answer，否則補逾時／截斷說明（如有）與免責聲明，
    缺季說明、關鍵數字表與核對提醒（如有）依序放最前面。"""
    if not streamed:
        # no_result 路徑沒有 generate token，用 final state 的 answer 補上
        return answer
    # 串流端拿到的是模型吐的 token，不含 generate 補的免責聲明，這裡補在
    # 來源列之前——免責聲明屬於回答本體，附在來源清單後面讀起來像註腳。
    # 半截內容若不加說明，使用者會把它當完整回答，故逾時時先接逾時說明。
    if timed_out:
        streamed = f"{streamed}\n\n{t(lang, 'generate_timeout_partial')}"
    elif truncated:
        streamed = f"{streamed}\n\n{t(lang, 'generate_truncated')}"
    if lead_note:
        streamed = f"{lead_note}\n\n{streamed}"
    if quarter_note:
        streamed = f"{quarter_note}\n\n{streamed}"
    return append_disclaimer(streamed, lang)


# 標題、空行、表格、空行、來源說明
_KEY_FIGURES_BLOCK = re.compile(r"\*\*(?:關鍵數字（|Key figures \()[^\n]*\n\n(?:\|[^\n]*\n)+\n[^\n]*\n*")


def _trim_for_history(answer: str) -> str:
    """存入 history 前去掉關鍵數字表與趨勢觀點段落並截斷長度，控制 rewrite/generate prompt 的 token 消耗。"""
    answer = _KEY_FIGURES_BLOCK.sub("", answer)  # 否則表會吃掉大半長度
    answer = answer.split("## 📈", 1)[0].rstrip()
    answer = re.sub(rf"\n\n{FIX_MARK} [^\n]*|{FIX_MARK}", "", answer)  # 更正註記留著，模型下一輪會照抄
    return answer[: config.HISTORY_ANSWER_MAX_CHARS]


def _rebuild_history(steps: list[dict]) -> list[tuple[str, str]]:
    """從 ThreadDict["steps"] 重建 on_message 用的 (問, 答) history，供 on_chat_resume 呼叫。

    純函式、不碰 DB／cl，方便獨立測試。只取 user_message/assistant_message，
    tool step 一律跳過（_StepTracker 產生的 tool step 理論上已被 remove()，
    但仍需顯式過濾，不能假設 DB 內容）；答案要過 _trim_for_history 維持與
    正常對話一致的 prompt token 控制；落單（配不成對）的 user step 直接丟棄。
    """
    pairs: list[tuple[str, str]] = []
    pending_question: str | None = None
    for step in steps:
        step_type = step.get("type")
        if step_type == "user_message":
            pending_question = step.get("output", "")
        elif step_type == "assistant_message" and pending_question is not None:
            pairs.append((pending_question, _trim_for_history(step.get("output", ""))))
            pending_question = None
        # 其餘 type（tool 等）跳過
    return pairs[-5:]


def _model_choices() -> dict[str, str]:
    """選單項目：預設模型排在最前面，確保它一定在清單裡（設定漏列時也不會選不到）。"""
    names = [config.LLM_MODEL] + [m for m in config.LLM_MODEL_CHOICES if m != config.LLM_MODEL]
    return {m: m for m in names}


def _chat_settings(label_lang: str, initial_value: str, model: str) -> cl.ChatSettings:
    return cl.ChatSettings([
        Select(
            id="language",
            label=t(label_lang, "settings_label"),
            items={"Auto": "auto", "繁體中文": "zh", "English": "en"},
            initial_value=initial_value,
        ),
        Select(
            id="model",
            label=t(label_lang, "model_label"),
            items=_model_choices(),
            initial_value=model,
        ),
    ])


async def _init_session():
    """on_chat_start／on_chat_resume 共用的初始化：語言、模型、ChatSettings、graph。

    history 不在這裡設，兩個 hook 各自決定（新對話清空、續談從 DB 重建）。
    """
    browser = detect_lang(cl.user_session.get("languages"))
    cl.user_session.set("browser_lang", browser)
    cl.user_session.set("lang_setting", "auto")
    cl.user_session.set("model", config.LLM_MODEL)
    await _chat_settings(browser, "auto", config.LLM_MODEL).send()

    # build_graph 需要跟 MCP server 拿 tool 清單，順便當連線健康檢查：
    # 連不上就明講原因，不讓使用者對著沒反應的輸入框猜
    loading = cl.Message(content=t(browser, "connecting"))
    await loading.send()
    try:
        cl.user_session.set("graph", await build_graph())
        await loading.remove()
    except Exception as e:  # noqa: BLE001
        log.error("MCP server 連線失敗：%s", e)
        loading.content = t(browser, "connect_failed", error=e)
        await loading.update()


@cl.on_chat_start
async def start():
    cl.user_session.set("history", [])
    await _init_session()


@cl.on_chat_resume
async def resume(thread: cl.types.ThreadDict):
    cl.user_session.set("history", _rebuild_history(thread.get("steps", [])))
    await _init_session()


@cl.on_settings_update
async def on_settings_update(settings):
    setting = settings["language"]
    cl.user_session.set("lang_setting", setting)
    model = settings.get("model") or config.LLM_MODEL
    cl.user_session.set("model", model)
    browser = cl.user_session.get("browser_lang", "zh")
    new_lang = setting if setting != "auto" else browser
    await _chat_settings(new_lang, setting, model).send()


class _StepTracker:
    """管理分析進度用的單一 cl.Step，同時間只有一個 step 開著。"""

    def __init__(self, ui_lang: str):
        self.ui_lang = ui_lang
        self.step: cl.Step | None = None

    async def start(self):
        self.step = cl.Step(name=t(self.ui_lang, "step_analyze"), type="tool")
        await self.step.send()

    async def advance(self, name: str):
        """關閉目前 step，開下一個。"""
        if self.step is not None:  # auto_fetch 後 step 已關閉，直接開新的
            await self.step.remove()
        self.step = cl.Step(name=name, type="tool")
        await self.step.send()

    async def close(self):
        if self.step is not None:
            await self.step.remove()
            self.step = None


async def _stream_answer(state: dict, msg: cl.Message, tracker: _StepTracker) -> dict:
    """跑 graph，邊串流 generate 的 token 邊推進 step 顯示，回傳 final state。"""
    graph = cl.user_session.get("graph")
    final_state = None

    # Langfuse：handler 掛在這裡就會跟著 graph 傳到每個 LLM 節點，不必逐一加 decorator。
    # session 用 chainlit thread id，同一串對話在 UI 上才收得在一起；拿不到不影響追蹤。
    user = cl.user_session.get("user")
    trace_config = tracing.callbacks(
        session_id=getattr(cl.context.session, "thread_id", None),
        user_id=getattr(user, "identifier", None),
        model=state.get("model"),
        lang=state.get("lang"),
    )

    # 同時訂閱 messages（逐 token）、updates（節點完成通知）與 values（完整 state）
    async for mode, payload in graph.astream(
        state, stream_mode=["messages", "updates", "values"], config=trace_config
    ):
        if mode == "messages":
            chunk, metadata = payload
            if metadata.get("langgraph_node") != "generate" or not chunk.content:
                continue
            if tracker.step is not None:  # 第一個 generate token 到，關掉還開著的 step
                await tracker.close()
            # 前端把成對的 ~ 當刪除線，「8.40~10.03…562~613」中間會被劃掉，改用全形
            await msg.stream_token(chunk.content.replace("~", "～"))
        elif mode == "updates":
            node = next(iter(payload))
            if node == "extract_filters":
                if tracker.step is not None:
                    await tracker.advance(t(tracker.ui_lang, "step_retrieve"))
            elif node == "agent":
                # agent 完成時它選的 tool 已經定了，但還沒跑——這是補抓開始前唯一
                # 能提前告知的時機（tools 節點的 update 要等補抓跑完才送，那時
                # 已經沒有提示價值）。補抓是全流程最慢的一段（中位 67.6s），
                # 沒有這句的話使用者會一直盯著「檢索資料庫」。
                # ponytail: 只分「有沒有在補抓」，不追逐來源進度——後者的事件在
                # MCP server 那個 process 裡（mcp_server.py 以 asyncio.to_thread
                # 驅動 fetch_missing_data），要送回來得動對外 MCP 契約。
                if is_fetching(payload[node]):
                    await tracker.advance(t(tracker.ui_lang, "step_fetch"))
            elif node == "assemble":
                await tracker.advance(t(tracker.ui_lang, "step_generate"))
        else:  # values：最後一筆就是 final state
            final_state = payload

    await tracker.close()  # 保險：no_result 路徑沒有 generate token，可能還開著
    return final_state


async def _send_with_sources(msg: cl.Message, final_state: dict, question: str, content_lang: str):
    """來源列附加到訊息 + 產生可下載分析報告（no_result 略過）。"""
    if not final_state["retrieved"]:
        return

    unique = unique_sources(final_state["retrieved"])
    label = t(content_lang, "citation_label")
    urls = [_clean_url(s) for s in unique]
    body = _link_citations(msg.content, label, content_lang, urls)
    msg.content = body

    titles, dates = _source_meta(final_state["retrieved"])
    source_list = "\n".join(f"{i}. {_format_source(s, titles.get(s), dates.get(s))}" for i, s in enumerate(unique, start=1))
    await msg.stream_token(f"\n\n---\n**{t(content_lang, 'sources_label')}:**\n{source_list}")

    now = dt.datetime.now()
    report = (
        f"# {question}\n\n{body}\n\n---\n"
        # 標題與清單間留空行，markdown 才會把來源渲染成逐項換行的編號清單（PDF 用）
        f"**{t(content_lang, 'sources_label')}:**\n\n{source_list}\n\n"
        f"{t(content_lang, 'report_generated_at')}: {now:%Y-%m-%d %H:%M:%S}\n"
    )

    from src.charts import eps_chart, price_chart, report_pdf

    # 真資料圖表：同一份 figures 供互動顯示與 PDF 嵌入，生成失敗不影響文字回答
    figures = []
    companies = _side_by_side(final_state)  # 雙掛牌選 both 時一併畫 peer（ADR）
    for company in companies:
        for name, fn in (("price", price_chart), ("eps", eps_chart)):
            try:
                fig = fn(company, content_lang)
                if fig is not None:
                    # 代號進 name：互動版面多標的時才分得出哪張圖是哪家
                    figures.append((f"{name}-{company}", fig))
            except Exception as e:  # noqa: BLE001
                log.warning("圖表生成失敗", extra={"fields": {
                    "chart": name, "company": company, "error": str(e)}})

    msg.elements = [
        cl.Plotly(name=name, figure=fig, display="inline") for name, fig in figures
    ]

    # 優先附 PDF（含圖表），生成失敗退回 .md 下載
    pdf = report_pdf(report, [fig for _, fig in figures])
    if pdf:
        msg.elements.append(cl.File(
            name=f"analysis-{now:%Y%m%d-%H%M%S}.pdf",
            content=pdf,
            mime="application/pdf",
            display="inline",
        ))
    else:
        msg.elements.append(cl.File(
            name=f"analysis-{now:%Y%m%d-%H%M%S}.md",
            content=report.encode("utf-8"),
            mime="text/markdown",
            display="inline",
        ))


async def _pick_market(final_state: dict, ui_lang: str) -> str | None:
    """雙掛牌反問時給出可點選的選項，回傳使用者選的市場（tw/us/both）。

    只收按鈕選擇，拿到的必定是乾淨的 tw/us/both，不必再繞一次 LLM 改寫去猜文字回覆
    的意思。timeout 等的是人類點按鈕（非 LLM），故放寬到一小時——逾時就落回文字
    路徑，正是這裡要避免的不確定輸入。
    使用者直接關掉視窗時回 None，此時把反問訊息留在畫面上，讓下一輪的文字回覆照
    原本的追問流程走（rewrite_question 有專門處理「台股／美股／都要」的規則）。
    這條後路不可移除，否則關掉視窗就卡死。
    """
    company, peer = final_state["companies"][0], final_state["peer_company"]
    tw, us = (company, peer) if is_tw_ticker(company) else (peer, company)
    actions = [
        cl.Action(name="market", payload={"market": m},
                  label=t(ui_lang, f"market_btn_{m}", tw=tw, us=us),
                  tooltip=t(ui_lang, f"market_btn_{m}_tip"))
        for m in ("tw", "us", "both")
    ]
    res = await cl.AskActionMessage(
        # 按鈕提示只在 Chainlit 加：graph 的反問文字也會給 CLI、API 用。
        # 提示接在反問句後面，語言跟反問內容（content lang）走，不跟按鈕的 ui_lang
        content=final_state["answer"] + t(final_state.get("lang", "zh"), "ask_market_btn_hint"),
        actions=actions, timeout=3600
    ).send()
    return res.get("payload", {}).get("market") if res else None


@cl.on_message
async def on_message(message: cl.Message):
    history = cl.user_session.get("history")
    setting = cl.user_session.get("lang_setting", "auto")
    browser = cl.user_session.get("browser_lang", "zh")
    if cl.user_session.get("graph") is None:  # on_chat_start 連 MCP 失敗，錯誤訊息已顯示過
        await cl.Message(content=t(browser, "connect_failed", error="graph unavailable")).send()
        return
    # ui_lang：介面字串（step 名稱等）跟隨設定/瀏覽器語言，不受提問語言影響
    # content_lang：回答/來源/報告內容，auto 時跟隨提問語言（中文問→中文答），判斷不了（純代號）才退回瀏覽器語言
    ui_lang = setting if setting != "auto" else browser
    content_lang = setting if setting != "auto" else (detect_question_lang(message.content) or browser)
    state = {
        "question": message.content, "history": history,
        "companies": [], "doc_type": None, "news_since_days": None,
        "retrieved": [], "answer": "", "fetched": False,
        "fetch_results": [], "messages": [], "lang": content_lang,
        "model": cl.user_session.get("model") or config.LLM_MODEL,
    }

    msg = cl.Message(content="")
    tracker = _StepTracker(ui_lang)
    await tracker.start()

    try:
        final_state = await _stream_answer(state, msg, tracker)

        # 雙掛牌反問：給按鈕讓使用者直接點，選了就帶著市場重跑一次，省掉再過一輪 LLM 改寫
        if final_state and final_state.get("ask_market"):
            picked = await _pick_market(final_state, ui_lang)
            if picked:
                tracker = _StepTracker(ui_lang)
                await tracker.start()
                msg = cl.Message(content="")
                final_state = await _stream_answer(
                    # market_confirmed 讓 rewrite_question 與 extract_filters 早退：市場已定，
                    # 兩次 LLM 呼叫都是白跑。問句要帶上一輪改寫後的，否則追問「那 2330 呢？」
                    # 會丟掉從前文補回的期間與指標。其餘抽取欄位也沿用上一輪的結果。
                    {**state, "question": final_state["question"], "market": picked,
                     "companies": final_state["companies"],
                     "ask_market": False, "messages": [], "market_confirmed": True,
                     "doc_type": final_state.get("doc_type"),
                     "news_since_days": final_state.get("news_since_days"),
                     "answer_shape": final_state.get("answer_shape", "full"),
                     "in_scope": final_state.get("in_scope", True)},
                    msg, tracker,
                )
    except Exception as e:  # noqa: BLE001
        # 重試只涵蓋連線被拒，其餘例外（串流中斷、agent 失敗）到這裡收尾，不丟給 Chainlit 的通用錯誤畫面
        log.exception("回答流程失敗", extra={"fields": {
            "qid": _qid(message.content), "model": state["model"], "error": str(e)}})
        await tracker.close()
        failed = t(content_lang, failure_key(e))
        msg.content = f"{msg.content}\n\n{failed}" if msg.content else failed
        await msg.send()
        return

    answer = final_state["answer"] if final_state else ""
    msg.content = _compose_final_content(
        msg.content, answer, bool(final_state and final_state.get("generate_timed_out")),
        content_lang, truncated=bool(final_state and final_state.get("generate_truncated")),
        quarter_note=(final_state or {}).get("quarter_note", ""),
        lead_note=(final_state or {}).get("lead_note", ""))

    if final_state:
        # 串流內容是模型原始 token，generate 做的期間更正要在這裡補一次
        msg.content = fix_periods(msg.content, [d["content"] for d in final_state["retrieved"]])
        msg.content = apply_fixes(msg.content, [
            (old.replace("~", "～"), new.replace("~", "～"))
            for old, new in final_state.get("body_fixes") or []], content_lang)
        await _send_with_sources(msg, final_state, message.content, content_lang)

    await msg.send()

    history.append((message.content, _trim_for_history(answer)))
    cl.user_session.set("history", history[-5:])  # 只留最近 5 輪
