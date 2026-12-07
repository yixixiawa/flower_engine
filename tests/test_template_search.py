"""core/template_search.py 单元测试：规则化意图解析（双轨知识库 · 结构化轨）。

改造后不再依赖 Chroma / Ollama——纯 CSV + 规则匹配，验证四条关键行为：
① 空意图直接返回空（不发起任何查询）；
② 口语触发词（"改接口"/"划vlan"）能照亮对应分类并给出权威命令；
③ 意图词面命中（n-gram / 精确子串）能排到前面；
④ vendor / device_type 过滤生效，无命中返回空。
"""
from core import template_search as ts


# ---------------------------------------------------------------- 基础行为

def test_empty_intent_returns_empty():
    assert ts.search("") == []
    assert ts.search("   ") == []


def test_load_rows_from_csv():
    rows = ts.load_rows()
    assert len(rows) >= 100                      # 当前模板库 174 条
    assert all(r.get("intent") for r in rows)
    assert {r["vendor"] for r in rows} == {"Huawei", "H3C", "Cisco"}


# ---------------------------------------------------------------- 规则命中

def test_colloquial_interface_hits_vlan_category():
    """「改接口」→ RULES 照亮 VLAN（进入接口视图/access/trunk 都在这类）+ 接口IP。"""
    items = ts.search("改接口")
    assert items, "口语「改接口」必须有命中"
    cats = {it["category"] for it in items}
    assert "VLAN" in cats
    assert all("interface" in it["command"].lower()
               or "port" in it["command"].lower()
               for it in items[:3]), "命中条目的命令应与接口相关"


def test_colloquial_vlan_keyword():
    """「给SW1划个vlan」→ VLAN 分类，且命令是 vlan 系。"""
    items = ts.search("给SW1划个vlan 10")
    assert items
    assert all(it["category"] == "VLAN" for it in items[:3])
    assert any("vlan" in it["command"].lower() for it in items)


def test_intent_face_match_ranks_first():
    """「配置ospf宣告网段」→「宣告网段到OSPF」这类意图词面命中应排最前。"""
    items = ts.search("配置ospf宣告网段")
    assert items
    assert items[0]["category"] == "OSPF"
    assert items[0]["score"] >= ts._RULE_SCORE + 2 * ts._TOKEN_SCORE


def test_exact_intent_substring_scores_highest():
    """查询与 intent 互为子串 → 精确命中加分，应排第一。"""
    items = ts.search("查看当前运行配置")
    assert items
    assert items[0]["intent"] == "查看当前运行配置"
    assert items[0]["score"] >= ts._EXACT_SCORE


def test_no_match_returns_empty():
    """无命中（如纯问候语）返回空列表，不做语义猜测。"""
    assert ts.search("你好呀") == []


# ---------------------------------------------------------------- 过滤

def test_vendor_filter():
    items = ts.search("划vlan", vendor="Cisco")
    assert items
    assert all(it["vendor"] == "Cisco" for it in items)


def test_device_type_filter_keeps_both():
    """device_type 过滤时 both（通用条目）始终保留。"""
    items = ts.search("划vlan", device_type="switch")
    assert items
    assert all(it["device_type"] in ("switch", "both") for it in items)


def test_vendor_filter_no_match_short_circuits():
    assert ts.search("划vlan", vendor="Juniper") == []


# ---------------------------------------------------------------- 返回结构

def test_result_carries_score_and_matched():
    items = ts.search("配置ssh远程登录")
    assert items
    first = items[0]
    assert isinstance(first["score"], int) and first["score"] > 0
    assert first["matched"], "命中原因要可解释"
    for key in ("vendor", "device_type", "category", "intent",
                "command", "mode", "note"):
        assert key in first


def test_results_sorted_by_score_desc():
    items = ts.search("配置ospf宣告网段")
    scores = [it["score"] for it in items]
    assert scores == sorted(scores, reverse=True)
