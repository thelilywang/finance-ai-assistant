"""追問明寫代號時，改寫不得換成前一題的公司。"""
import pytest

from src import graph


@pytest.mark.parametrize("question, rewritten, expected", [
    # 實際發生：前一題問台達電，2330 被冠上台達電
    ("2330 2025 全年營收？", "台達電 (2330) 2025 年全年營收是多少？", "台積電（2330） 2025 年全年營收是多少？"),
    ("2330 2025 全年營收？", "2330（台達電）2025 年全年營收？", "台積電（2330）2025 年全年營收？"),
    ("NVDA 營收？", "台達電 NVDA 的營收？", "輝達（NVDA） 的營收？"),
    # 代號整個被換掉：退回原問句
    ("2330 2025 全年營收？", "台達電 2025 年全年營收？", "2330 2025 全年營收？"),
    # 沒收錄名稱、但庫內有資料的代號
    ("那 2408 呢？", "台達電（2408）的營收？", "2408的營收？"),
    # 正確的改寫不動
    ("那 2330 呢？", "台積電 2025 年第二季營收？", "台積電 2025 年第二季營收？"),
    ("TSM 營收？", "台積電（TSM）的營收？", "台積電（TSM）的營收？"),
    ("跟 2330 比呢？", "台達電（2308）和台積電（2330）的營收比較？", "台達電（2308）和台積電（2330）的營收比較？"),
    ("台達電 2330 哪個好？", "台達電 2330 哪個比較好？", "台達電 2330 哪個比較好？"),
    # 沒寫代號：照常採用改寫
    ("那毛利率呢？", "台達電 2025 年毛利率？", "台達電 2025 年毛利率？"),
])
def test_rewrite_keeps_explicit_ticker(monkeypatch, question, rewritten, expected):
    prompts = []

    class _LLM:
        def invoke(self, prompt):
            prompts.append(prompt)
            return graph.AIMessage(content=rewritten)

    monkeypatch.setattr(graph, "_llms", lambda model: {"llm": _LLM()})
    monkeypatch.setattr(graph, "_known_companies", lambda c: [x for x in c if x in ("2330", "2408")])
    state = {"question": question, "history": [("台達電 2025 Q2", "ok")], "model": ""}
    assert graph.rewrite_question(state)["question"] == expected
    assert ("2025 是" in prompts[0]) is False


@pytest.mark.parametrize("question, shown", [
    ("那 2308 呢？", "新問題：那 台達電（2308） 呢？"),
    ("台達電 2308 呢？", "新問題：台達電 2308 呢？"),  # 使用者自己寫了名稱就不重複
    ("那 2025 呢？", "新問題：那 2025 呢？"),
])
def test_rewrite_prompt_names_the_company(monkeypatch, question, shown):
    """代號旁直接附公司名；另加指令會讓模型弄丟前一題的期間與指標。"""
    prompts = []

    class _LLM:
        def invoke(self, prompt):
            prompts.append(prompt)
            return graph.AIMessage(content=question)

    monkeypatch.setattr(graph, "_llms", lambda model: {"llm": _LLM()})
    monkeypatch.setattr(graph, "_known_companies", lambda c: [])
    graph.rewrite_question({"question": question, "history": [("2454 營收？", "ok")], "model": ""})
    assert shown in prompts[0]
