"""命令模板意图解析（双轨知识库 · 结构化轨）。

职责：
- 读取 knowledge/command_templates.csv（手工维护的命令模板表，唯一数据源）
- 用**规则匹配 + 轻量意图提取**把用户的口语化输入（如"改接口"、"给 SW1 划个 vlan"）
  精准命中对应的 intent，直接拉取配置命令——**不进向量库、不做语义猜测**

为什么不用向量检索（阶段二方案已废弃）：
    命令模板是人工整理的 174 条结构化数据，分类固定（10 类）、意图明确。
    向量检索在这里只会引入两种成本：① 依赖 Ollama + Chroma，检索链路挂了
    就拿不到命令；② 语义相似会带来"隔壁命令"（问 VLAN 给你 ACL），
    模型再拿去拼配置就是幻觉。规则匹配在召回错误时是**可解释、可修复**的
    （改 RULES 表即可），适合这类小而权威的语料。

匹配打分（三层，从强到弱）：
    1. 精确意图命中：查询串与 intent 互为子串（"查看当前运行配置"）→ +6
    2. 口语规则命中：查询触发 RULES 表（"划 vlan"→ VLAN、"改接口"→ 接口类），
       行的 category 被命中 → +3；同时关键词也出现在行 intent 里 → 再 +2
    3. 词面命中：查询 CJK 词组的 2/3-gram 出现在行的 intent/category 里 → 每个 +2；
       英文词元（interface / ospf / acl…）出现在 command 里 → 每个 +2

运行方式：
    python -m core.template_search "改接口" --vendor Huawei
    python -m core.template_search "给SW1划个vlan 10"
"""
from __future__ import annotations

import argparse
import csv
import re
from pathlib import Path

from core.paths import BASE_DIR

TEMPLATE_CSV = BASE_DIR / "knowledge" / "command_templates.csv"

# ---------------------------------------------------------------- 口语 → 分类规则表
#: key: 查询里的触发词（原文子串匹配，不切词）；value: 命中的分类集合。
#: 分类名必须与 CSV 的 category 列一致。命中多分类时给"接口类"这类宽意图
#: 同时照亮 VLAN（进入接口视图/access/trunk 都归在这）与 接口IP。
RULES: dict[str, set[str]] = {
    # VLAN
    "vlan": {"VLAN"},
    "划vlan": {"VLAN"},
    "划个vlan": {"VLAN"},
    "划分vlan": {"VLAN"},
    "vlan划分": {"VLAN"},
    "access": {"VLAN"},
    "trunk": {"VLAN"},
    "hybrid": {"VLAN"},
    # 接口类（宽意图：进接口、配接口、改口、端口相关都照亮两类）
    "接口": {"VLAN", "接口IP"},
    "接口配置": {"VLAN", "接口IP"},
    "改接口": {"VLAN", "接口IP"},
    "配接口": {"VLAN", "接口IP"},
    "配口": {"VLAN", "接口IP"},
    "改口": {"VLAN", "接口IP"},
    "端口": {"VLAN", "接口IP"},
    "interface": {"VLAN", "接口IP"},
    # 接口 IP / 网关
    "ip地址": {"接口IP"},
    "配ip": {"接口IP"},
    "网关": {"接口IP"},
    "三层口": {"接口IP"},
    "svi": {"接口IP"},
    "路由口": {"接口IP"},
    # 路由
    "静态路由": {"静态路由"},
    "默认路由": {"静态路由"},
    "缺省路由": {"静态路由"},
    "下一跳": {"静态路由"},
    "路由": {"静态路由"},
    # 远程登录
    "ssh": {"SSH"},
    "stelnet": {"SSH"},
    "远程登录": {"SSH"},
    "远程": {"SSH"},
    "vty": {"SSH"},
    "登录设备": {"SSH"},
    # NTP
    "ntp": {"NTP"},
    "时间同步": {"NTP"},
    "时钟": {"NTP"},
    "时区": {"NTP"},
    # OSPF
    "ospf": {"OSPF"},
    "宣告": {"OSPF"},
    "ospf邻居": {"OSPF"},
    # BGP / ISIS
    "bgp": {"BGP/ISIS"},
    "isis": {"BGP/ISIS"},
    "as号": {"BGP/ISIS"},
    "ibgp": {"BGP/ISIS"},
    "ebgp": {"BGP/ISIS"},
    # AAA / RADIUS
    "aaa": {"AAA/RADIUS"},
    "radius": {"AAA/RADIUS"},
    "认证": {"AAA/RADIUS", "SSH"},
    "计费": {"AAA/RADIUS"},
    "认证服务器": {"AAA/RADIUS"},
    # ACL
    "acl": {"ACL"},
    "访问控制": {"ACL"},
    "流量过滤": {"ACL"},
    "acl规则": {"ACL"},
    # 系统管理
    "改名": {"系统管理"},
    "sysname": {"系统管理"},
    "设备名": {"系统管理"},
    "保存配置": {"系统管理"},
    "当前配置": {"系统管理"},
    "系统视图": {"系统管理"},
    "特权模式": {"系统管理"},
    "全局配置模式": {"系统管理"},
}

#: 精确命中的加分（查询与 intent 互为子串）
_EXACT_SCORE = 6
#: 分类规则命中的加分
_RULE_SCORE = 3
#: 关键词同时出现在行 intent 里的追加分
_RULE_IN_INTENT_SCORE = 2
#: 每个 n-gram / 英文词元命中的加分
_TOKEN_SCORE = 2

_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_TOKEN = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]*")


def load_rows() -> list[dict]:
    """读取命令模板 CSV（utf-8-sig，兼容 Excel 直接编辑保存）"""
    with open(TEMPLATE_CSV, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    return [r for r in rows if (r.get("vendor") or "").strip()]


def _ngrams(run: str, sizes: tuple[int, ...] = (2, 3)) -> set[str]:
    """CJK 连续段的 2/3-gram（轻量词面特征，不做分词）"""
    grams: set[str] = set()
    for size in sizes:
        if len(run) >= size:
            grams.update(run[i:i + size] for i in range(len(run) - size + 1))
    return grams


def _matched_rules(query: str) -> set[str]:
    """查询触发了哪些分类（RULES 的 key 是原文子串匹配）"""
    cats: set[str] = set()
    for key, cats_of in RULES.items():
        if key in query:
            cats |= cats_of
    return cats


def _score_row(query: str, row: dict, rule_cats: set[str],
               query_grams: set[str], query_tokens: set[str]) -> tuple[int, list[str]]:
    """给一行模板打分，返回 (score, 命中原因列表)。score<=0 表示无命中。"""
    intent = (row.get("intent") or "").strip()
    category = (row.get("category") or "").strip()
    command = (row.get("command") or "").strip().lower()
    note = (row.get("note") or "").strip()
    score = 0
    why: list[str] = []

    # 1. 精确意图命中：查询与 intent 互为子串
    if intent and (intent in query or query in intent):
        score += _EXACT_SCORE
        why.append(f"意图「{intent}」")

    # 2. 口语规则命中：分类被照亮；关键词同时出现在 intent 里再加分
    if category in rule_cats:
        score += _RULE_SCORE
        why.append(f"分类「{category}」")
        hit_keys = [k for k, cs in RULES.items()
                    if category in cs and k in query and k in intent]
        if hit_keys:
            score += _RULE_IN_INTENT_SCORE

    # 3a. 词面命中：查询 n-gram 出现在 intent / category / note 里
    face = f"{intent}｜{category}｜{note}"
    hit_grams = {g for g in query_grams if g in face}
    if hit_grams:
        score += _TOKEN_SCORE * len(hit_grams)
        why.append(f"词面 {'、'.join(sorted(hit_grams)[:4])}")

    # 3b. 英文词元命中：查询里的英文词出现在 command 里
    hit_tokens = {t for t in query_tokens if t in command}
    if hit_tokens:
        score += _TOKEN_SCORE * len(hit_tokens)
        why.append(f"命令词 {'、'.join(sorted(hit_tokens)[:4])}")

    return score, why


def search(intent: str, vendor: str | None = None, device_type: str | None = None,
           n: int = 5) -> list[dict]:
    """按用户意图做规则化检索命令模板；vendor / device_type 指定时做元数据过滤。

    返回：[{"vendor", "device_type", "category", "intent", "command", "mode", "note",
            "score", "matched"}, ...]（按 score 降序，同分保持 CSV 顺序）。
    无命中（score<=0）或查询为空时返回空列表（不报错、不猜）。
    """
    query = (intent or "").strip().lower()
    if not query:
        return []

    rows = load_rows()
    if vendor:
        rows = [r for r in rows if r["vendor"].strip().lower() == vendor.strip().lower()]
    if device_type:
        dt = device_type.strip().lower()
        rows = [r for r in rows if (r.get("device_type") or "both").strip().lower() in (dt, "both")]

    rule_cats = _matched_rules(query)
    cjk_runs = _CJK_RUN.findall(query)
    query_grams: set[str] = set()
    for run in cjk_runs:
        query_grams |= _ngrams(run)
    query_tokens = {t.lower() for t in _ASCII_TOKEN.findall(query)}

    scored: list[tuple[int, int, dict, list[str]]] = []
    for idx, row in enumerate(rows):
        score, why = _score_row(query, row, rule_cats, query_grams, query_tokens)
        if score > 0:
            scored.append((score, idx, row, why))

    # score 降序；同分按 CSV 原始顺序（人工整理的编排顺序就是权威顺序）
    scored.sort(key=lambda x: (-x[0], x[1]))

    items = []
    for score, _idx, row, why in scored[:max(1, n)]:
        items.append({
            "vendor": row["vendor"].strip(),
            "device_type": (row.get("device_type") or "both").strip(),
            "category": (row.get("category") or "").strip(),
            "intent": (row.get("intent") or "").strip(),
            "command": (row.get("command") or "").strip(),
            "mode": (row.get("mode") or "").strip(),
            "note": (row.get("note") or "").strip(),
            "score": score,
            "matched": "；".join(why[:3]),
        })
    return items


def _main():
    parser = argparse.ArgumentParser(description="命令模板意图解析（规则匹配，不走向量库）")
    parser.add_argument("intent", nargs="*", help="用户意图，例如：改接口 / 给SW1划个vlan")
    parser.add_argument("--vendor", default=None, help="按厂商过滤：Huawei / H3C / Cisco")
    parser.add_argument("--device-type", default=None, dest="device_type",
                        help="按设备类型过滤：switch / router / both")
    parser.add_argument("--top", type=int, default=5, help="返回条数，默认 5")
    args = parser.parse_args()

    if not args.intent:
        parser.error("请提供要检索的意图描述")
    query = " ".join(args.intent)

    items = search(query, vendor=args.vendor, device_type=args.device_type, n=args.top)

    print(f"\n意图：{query}"
          + (f"（厂商过滤：{args.vendor}）" if args.vendor else "")
          + (f"（设备过滤：{args.device_type}）" if args.device_type else ""))
    if not items:
        print("没有匹配到命令模板")
        return
    for i, it in enumerate(items, 1):
        print(f"\n[{i}] {it['vendor']} ｜ {it.get('device_type', '')} ｜ {it['category']} ｜ 命中分 {it['score']}")
        print(f"    意图：{it['intent']}")
        print(f"    命令：{it['command']}")
        print(f"    模式：{it['mode']}")
        print(f"    命中：{it['matched']}")
        if it["note"]:
            print(f"    说明：{it['note']}")


if __name__ == "__main__":
    _main()
