"""RAG 流程层：知识库切分写入 + 检索问答（流式输出）。

职责：
- 加载知识文档并切分写入向量库。索引来源共四类：
  ① knowledge/huawei_devices_introduce.txt（设备知识）
  ② knowledge/experiments/*.md（eNSP 实验：题目 + 拓扑 + 参考答案 + 验收要点）
  ③ data/lab_reports/*.md（实验运行报告 + issues.md 踩坑清单 —— 经验反哺）
  ④ data/run_logs/<当前会话>/*.jsonl（逐轮运行日志摘要 —— 仅当前对话）
- 提供检索（retrieve）与流式问答（ask）：实时打印模型思考过程与回答 token，
  并统计输出 token 数
- 生成走 llama-server，检索向量化走 Ollama

**设备手册为什么不在索引里**（2026-10 起，一个对话一套技能）：
    手册已按会话隔离到 `session/<sid>/skill/<设备>/SKILL.md`，而向量库索引是
    全局单份。把手册塞进索引会出现两个问题：切换会话后旧会话的手册仍会被检索
    出来（正好破坏隔离）；每次切换都重建索引又是「先删后建」，期间检索会拿到
    空库。因此手册改为**当前会话直注系统提示词**（core.device_manual.
    context_for_model），按需读取走 MCP 工具 read_device_manual。
    运行日志摘要同理只取当前会话——「别的对话里发生过什么」不该渗进来。

集合隔离：
- 本模块只操作 KNOWLEDGE_COLLECTION（知识库）这一个集合，且通过
  ollama_interface.get_collection(...) 现取句柄，不持有长生命周期集合对象；
- 命令模板检索在 core/template_search.py（双轨知识库 · 结构化轨）：规则化
  意图解析，**不进向量库**——TEMPLATE_COLLECTION 集合名保留仅为兼容旧索引
  文件，不再有写入方；

运行方式：
    python -m core.rag              # 交互式问答
    python -m core.rag --rebuild    # 强制重建知识库索引
"""
import argparse
import datetime
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from langchain_text_splitters import RecursiveCharacterTextSplitter

from core.llm_client import print_stats, stream_chat
from core.ollama_interface import (
    BASE_DIR,
    KNOWLEDGE_COLLECTION,
    check_embedder,
    compute_fingerprint,
    get_collection,
    index_is_fresh,
    reset_collection,
    save_index_state,
)

KNOWLEDGE_FILE = BASE_DIR / "knowledge" / "huawei_devices_introduce.txt"
EXPERIMENTS_DIR = BASE_DIR / "knowledge" / "experiments"   # eNSP 实验集（tools/ensp_lab_index.py 生成）
LAB_REPORTS_DIR = BASE_DIR / "data" / "lab_reports"        # 批量实验报告 + issues.md（踩坑清单）
RUN_LOGS_DIR = BASE_DIR / "data" / "run_logs"              # 逐轮工具调用与设备回显（JSONL）
TOPOLOGY_DIR = BASE_DIR / "knowledge" / "topology"         # 结构化拓扑数据集（设备/链路/标注）

# 运行报告是「某一次运行的事实」，可能被后续修复推翻——注入时统一加抬头，
# 让模型知道这是历史记录而不是现行规则（issues.md 除外，它是维护中的问题清单）。
REPORT_HEADER = "【历史运行记录（可能已过时，以实验文档与参考答案为准）】"

# ------------------------------------------------------------------ 知识分级
#
# 知识库里的内容可信度并不相同：实验文档是「现行规则」，运行日志是「某一次
# 的事实」。混在一起后模型无法区分"应该怎么做"和"上次是怎么做的"，可能把
# 一次偶发失败当成普遍规律。因此每个来源都打一个 tier 标签，注入时随正文
# 一起进入 prompt，让模型自己掌握取舍尺度。
#
#     rule     现行规则/权威参考：实验文档、设备手册、参考答案
#     history  历史运行记录：实验报告、踩坑清单、运行日志摘要（可能已过时）
#     instance 实例数据：设备介绍、拓扑数据集（事实描述，非操作建议）
TIER_RULE = "rule"
TIER_HISTORY = "history"
TIER_INSTANCE = "instance"

_TIER_PREFIX = {
    TIER_RULE: "【现行规则｜可据此直接作答】",
    TIER_HISTORY: "【历史记录｜仅供参考，与规则冲突时以规则为准】",
    TIER_INSTANCE: "【实例数据｜事实描述，不含操作建议】",
}


def _decorate(text: str, tier: str) -> str:
    """给一段知识正文加可信度前缀（分级标注，随块一起进向量库）。"""
    prefix = _TIER_PREFIX.get(tier, "")
    return f"{prefix}\n{text}" if prefix else text


# ------------------------------------------------------------------ 检索状态
#
# status 取值（调用方据此决定如何向模型交代）：
#     ok            正常命中
#     empty         索引为空（尚未构建 / 被清空）
#     no_match      索引非空，但该问题没有相关片段
#     unavailable   取不到集合句柄（向量库损坏 / 路径不可写）
#     embed_failed  Embedding 服务不可用（Ollama 没跑 / 模型没拉）
#
# 只有 ok 之外的**后两种**属于故障；empty / no_match 是正常结论。
DEGRADED_STATUSES = ("unavailable", "embed_failed")


@dataclass
class RetrievalResult:
    """带状态的检索结果。

    chunks 非空即视为命中；否则看 status 判断是「正常无内容」还是「检索降级」。
    degraded = 检索链路故障（知识库没发挥作用），与「确实没查到」不是一回事。
    """

    chunks: list[str] = field(default_factory=list)
    status: str = "ok"
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok" and bool(self.chunks)

    @property
    def degraded(self) -> bool:
        return self.status in DEGRADED_STATUSES

    def notice(self) -> str:
        """给模型/用户看的一句话说明（ok 时为空串）。"""
        if self.ok:
            return ""
        if self.degraded:
            return (f"⚠ 知识库检索不可用（{self.status}）：{self.reason}。"
                    f"本轮回答**没有**任何知识库依据，请明确告知用户「检索失败、"
                    f"以下内容仅凭模型自身知识」，不要声称查过知识库。")
        if self.status == "empty":
            return f"（知识库为空：{self.reason}。本次未检索到任何片段。）"
        return f"（知识库中没有找到与该问题相关的片段：{self.reason}）"


def _experiment_texts() -> list[str]:
    """eNSP 实验文档：题目 + 拓扑 + 参考答案，让模型配置实验时能"抄"到正确思路。

    文档由 tools/ensp_lab_index.py 从虚拟机实验包解析生成，
    每个实验一个 .md（00-总览.md 是索引，跳过以免噪声）。
    """
    out: list[str] = []
    if not EXPERIMENTS_DIR.is_dir():
        return out
    for p in sorted(EXPERIMENTS_DIR.glob("*.md")):
        if p.name.startswith("00-"):
            continue
        try:
            body = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if body:
            out.append(f"【eNSP 实验 {p.stem}】\n{body}")
    return out


def _lab_report_texts() -> list[str]:
    """批量实验的运行报告 + 踩坑清单（经验反哺）。

    为什么进知识库：模型每次跑同类实验都会重新踩一遍同样的坑
    （视图丢失、undo 被拦、命令报错要换写法……）。把「上一次的实际过程与结论」
    检索回来，能让它复用已修好的做法，而不是从零试错。

    分级：
        issues.md    维护中的问题清单（现象/根因/处置/状态）—— 按现行规则使用
        NN-实验名.md 单次运行记录 —— 一律加「历史运行记录」抬头
    """
    out: list[str] = []
    if not LAB_REPORTS_DIR.is_dir():
        return out
    issues = LAB_REPORTS_DIR / "issues.md"
    if issues.is_file():
        body = issues.read_text(encoding="utf-8", errors="replace").strip()
        if body:
            out.append(f"【eNSP 实验踩坑清单（维护中）】\n{body}")
    for p in sorted(LAB_REPORTS_DIR.glob("*.md")):
        if p.name == "issues.md":
            continue
        body = p.read_text(encoding="utf-8", errors="replace").strip()
        if body:
            out.append(f"{REPORT_HEADER}\n【eNSP 实验运行报告 {p.stem}】\n{body}")
    return out


def _run_log_digests(session_id: str, limit_sessions: int = 40) -> list[str]:
    """把**指定会话**的逐轮运行日志压成摘要，作为第五数据源。

    Phase 1（Session 身份传递完整化）：``session_id`` 必填，函数内部不再读取
    ``session_skills.current()``。调用方必须传入显式身份——来自冻结的
    RequestContext.session_id（请求路径），或 CLI / 展示层的显式当前会话。
    空字符串表示"本次不取任何会话的日志摘要"，绝不隐式回退全局。

    为什么不是直接把 JSONL 塞进向量库：
        run_logs 里每行都带完整的工具回显（一次 display 可能上千字），直接切块
        会瞬间淹没其它来源——用户问「BGP 邻居起不来怎么办」时，检索到的大概率是
        某次无关实验的 `display current-configuration` 全文。因此这里只提取
        **结构化的结论**：做过哪些实验、命中率多少、哪些设备探测失败、下发过
        哪些配置类命令、有无报错回显。

    为什么只取当前会话（2026-10 起）：
        设备技能已按对话隔离（session/<sid>/skill/<设备>/）。运行日志摘要性质
        相同——它是「这段对话里发生过的事」。若把其他对话的摘要也检索回来，
        模型会把别处的结论当成本对话的经验，与隔离目标直接冲突。需要跨对话
        复盘时，数据仍在 data/run_logs/ 里，可人工查看或用 tools/build_sft.py。

    读取方式：
        复用 core.run_log 的 read_session，不自己拼路径——会话名做过安全化
        处理（`_safe`），直接按文件名猜会漏掉含中文/顿号的实验名。
    """
    sid = str(session_id or "").strip()
    if not sid:
        return []                       # 无显式身份 → 不取摘要，不回退全局指针

    try:
        from core import run_log
    except Exception:
        return []

    out: list[str] = []
    today = datetime.date.today()
    for delta in range(3):                   # 只取最近 3 天
        day = (today - datetime.timedelta(days=delta)).isoformat()
        try:
            rows = run_log.read_session(sid, day)
        except Exception:
            continue
        digest = _digest_session(day, sid, rows)
        if digest:
            out.append(digest)
            if len(out) >= limit_sessions:
                break
    return out


def _digest_session(day: str, tag: str, rows: list[dict], max_steps: int = 12) -> str:
    """把单个会话的 JSONL 行压成一段可检索的摘要文本。"""
    if not rows:
        return ""

    calls = [r for r in rows if r.get("kind") == "llm_call"]
    steps = [r for r in rows if r.get("kind") == "tool_step"]
    if not steps:
        return ""

    models = sorted({c.get("model", "") for c in calls if c.get("model")})
    # 命令去重且保持出现顺序：同一个 display 反复执行只留一次
    seen: dict[str, int] = {}
    for s in steps:
        cmd = str((s.get("args") or {}).get("command", "")).strip()
        if cmd:
            seen[cmd] = seen.get(cmd, 0) + 1

    conf_cmds = [c for c in seen if not c.lower().startswith(("display", "show", "ping", "tracert", "dir", "more"))]
    err_lines = []
    for s in steps:
        out_text = str(s.get("output", ""))
        for kw in ("Error", "Unrecognized", "Wrong parameter", "失败", "不可达"):
            if kw in out_text:
                err_lines.append(f"    - {kw}: {out_text[:120].replace(chr(10), ' ')}")
                break
        if len(err_lines) >= 5:
            break

    parts = [
        f"【运行日志摘要 {day} / {tag}】",
        f"模型：{'/'.join(models) or '未知'}；LLM 调用 {len(calls)} 次，工具下发 {len(steps)} 次。",
    ]
    if conf_cmds:
        parts.append(f"下发过的配置类命令（首次出现的写法）：{'；'.join(conf_cmds[:max_steps])}")
    else:
        parts.append("本次会话只做只读查看，没有下发配置类命令。")
    if err_lines:
        parts.append("出现过的报错回显：\n" + "\n".join(err_lines))
    return "\n".join(parts)


def load_chunks(session_id: str = "") -> list[str]:
    """读取知识文档 + eNSP 实验集 + 实验运行报告 + 指定会话运行日志摘要，切分为文本块。

    ``session_id`` 显式透传给 ``_run_log_digests``：来源以本函数为准（fixplan6
    Phase 1）。CLI 重建 ``python -m core.rag --rebuild`` 无请求身份，传空串即
    不注入日志摘要——这是 CLI 兼容边界，不回退 ``session_skills.current()``。
    Agent 请求若要重建索引，须由调用方从冻结 RequestContext 传入 session_id。

    设备手册不在这里——它按会话隔离，改为直注系统提示词（见模块 docstring）。

    「精」而非「多」（2026-11 起职责分离）：
    - 命令语法以 command_templates.csv（core/template_search 规则匹配，
      不进向量库）为唯一权威来源，
      知识库不再收编纯命令语法块——语法碎片既占检索名额，又和模板库互相过时；
    - 设备上下文以 SKILL.md（会话内直注）为准，知识库只留概念性/事实性知识。
      切分后统一过 _clean_chunks 清洗（碎片、纯命令块、重复块剔除）。
    """
    with open(KNOWLEDGE_FILE, "r", encoding="utf-8") as f:
        raw_text = f.read()

    # chunk 从 300 调到 600：300 的块在中文里经常只剩一两句话（碎片化），
    # 检索回来的片段缺少上下文，模型看到的是断言而不是知识。
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=600,
        chunk_overlap=80,
        separators=["\n\n", "\n", "。", "，", " "]
    )
    chunks = splitter.split_text(_decorate(raw_text, TIER_INSTANCE))
    for text in _experiment_texts():
        chunks += splitter.split_text(_decorate(text, TIER_RULE))
    for text in _lab_report_texts():
        chunks += splitter.split_text(_decorate(text, TIER_HISTORY))
    for text in _run_log_digests(session_id):
        chunks += splitter.split_text(_decorate(text, TIER_HISTORY))
    return _clean_chunks(chunks)


# ------------------------------------------------------------------ 知识清洗

#: 命令行特征词（行首匹配，不区分大小写）。覆盖 VRP 常见配置/查看命令与
#: Cisco 侧的 switchport/no/conf t。判定意图是剔除「纯语法块」，
#: 宁可漏剔（带解释的命令块保留）不可误剔（说明文字绝不能像命令）。
_CMD_LINE_WORDS = (
    "system-view", "sysname", "undo ", "display ", "quit", "return",
    "vlan ", "vlan batch", "interface ", "port ", "port-group",
    "eth-trunk", "link-aggregation", "trunkport", "stp ", "ospf ", "bgp ",
    "rip ", "acl ", "aaa", "local-user", "ip route", "ip address",
    "dhcp ", "save", "shutdown", "ping ", "tracert ", "switchport",
    "no ", "conf t", "hostname ", "enable", "set ", "commit",
)


def _looks_like_command(line: str) -> bool:
    """一行是否像裸命令（VRP 视图提示符 / 命令词开头且不是自然语句）"""
    s = line.strip()
    if not s:
        return False
    if s.startswith("[") and s.endswith("]"):
        return True                                    # [SW1-GigabitEthernet0/0/1] 视图提示符
    if s.endswith(("。", "，", "；", "：", ".", ",", ";", ":")):
        return False                                   # 自然语言句子结尾特征
    low = s.lower()
    return any(low.startswith(w) for w in _CMD_LINE_WORDS)


def _clean_chunks(chunks: list[str]) -> list[str]:
    """入库前清洗：碎片块、纯命令语法块、重复块剔除。

    为什么在切分后统一洗而不是各来源自己洗：清洗标准必须全局一致
    （「重复」要跨来源去重，「纯命令」要看块的整行构成），且来源还会增减。
    返回清洗后的块列表；剔除统计打到 stdout 便于重建日志追溯。
    """
    seen: set[str] = set()
    out: list[str] = []
    dropped = {"fragment": 0, "syntax": 0, "duplicate": 0}
    for ch in chunks:
        text = re.sub(r"\n{3,}", "\n\n", ch).strip()
        if len(text) < 40:                             # 一两句话的碎片，缺上下文
            dropped["fragment"] += 1
            continue
        lines = [ln for ln in text.splitlines() if ln.strip()]
        body = lines[1:] if lines and lines[0].startswith("【") else lines
        # 判定「纯语法块」：整块几乎全是命令，且**开头就是命令**。
        # 开头是解释句的（例如「在接入交换机上执行下面的命令……」后跟命令示例）
        # 属于做法讲解，必须保留——否则实验参考答案会被整体剔掉。
        if (body and len(body) >= 3 and _looks_like_command(body[0])
                and sum(_looks_like_command(ln) for ln in body) >= 0.85 * len(body)):
            dropped["syntax"] += 1
            continue
        key = re.sub(r"\s+", "", text)
        if key in seen:
            dropped["duplicate"] += 1
            continue
        seen.add(key)
        out.append(text)
    total_dropped = sum(dropped.values())
    if total_dropped:
        print(f"知识库清洗：剔除碎片 {dropped['fragment']}、纯命令语法块 "
              f"{dropped['syntax']}、重复块 {dropped['duplicate']}（共 {total_dropped}）")
    return out


def knowledge_sources() -> str:
    """索引来源的可读描述（写入 data/index_state.json，便于追溯）。"""
    return (f"{KNOWLEDGE_FILE.name}[instance] + knowledge/experiments/*.md[rule] + "
            f"data/lab_reports/*.md[history] + data/run_logs/<当前会话>/*.jsonl[history]；"
            f"设备手册按会话隔离，走 session/<sid>/skill/ 直注提示词，不进索引；"
            f"清洗规则：碎片/纯命令语法/重复块剔除，命令语法以 command_templates.csv "
            f"为唯一来源，设备上下文以 SKILL.md 为准（职责分离）")


def build_index(force: bool = False, session_id: str = "") -> int:
    """把知识文档切分后写入知识库集合，返回文本块数量。

    ``session_id`` 只影响「运行日志摘要」这一来源；索引本身是全局单份（fixplan6
    Phase 1）。请求路径必须从冻结 RequestContext 传入，CLI 重建留空即不注入
    摘要；模块内部不读全局会话指针。

    以「内容指纹 + 块数」判断是否需要重建：
    - 一致 → 跳过（幂等，可在每次启动时放心调用）
    - 不一致或 force=True → 仅重建知识库集合（不触碰命令模板集合）

    注意：改完 knowledge/ 里的文档后无需手动清理，指纹变化会自动触发重建。
    """
    chunks = load_chunks(session_id)
    fingerprint = compute_fingerprint(chunks)

    if not force and index_is_fresh(KNOWLEDGE_COLLECTION, fingerprint, len(chunks)):
        print(f"知识库索引已是最新（{len(chunks)} 个文本块），跳过重建")
        return len(chunks)

    check_embedder()  # 先预检：重建是「先删后建」，Embedding 不可用时不能动旧索引
    coll = reset_collection(KNOWLEDGE_COLLECTION)
    coll.add(
        documents=chunks,
        ids=[f"hw_{i}" for i in range(len(chunks))]
    )
    save_index_state(
        KNOWLEDGE_COLLECTION, fingerprint, len(chunks),
        source=knowledge_sources(),
    )
    print(f"知识库索引已重建：{len(chunks)} 个文本块写入集合 {KNOWLEDGE_COLLECTION}")
    return len(chunks)


def retrieve(query: str, n_results: int = 3) -> list[str]:
    """从知识库集合检索相关片段。

    检索依赖 Ollama 的 Embedding 服务，而它不一定在跑（尤其在交付给别人的机器上）。
    因此这里把「取不到片段」统一降级为返回空列表 + 一条可读提示：
    对话仍可继续（由模型自身知识回答），而不是整轮问答直接失败。

    注意：需要区分降级原因时请用 `retrieve_ex()`——本函数保留为兼容接口，
    只返回片段列表（旧调用方无需改动）。
    """
    return retrieve_ex(query, n_results).chunks


def retrieve_ex(query: str, n_results: int = 3) -> RetrievalResult:
    """检索并返回**带状态**的结果（推荐入口）。

    为什么要返回状态而不是裸列表：
        裸列表无法区分「索引本来就是空的」「问题确实没有匹配」与
        「Embedding 服务挂了导致检索失败」这三种情况。前两种是正常结论，
        第三种是**故障**——但两者在调用方看来都是 []，模型于是会把「检索失败」
        当成「知识库中没有相关内容」照常作答，给出看似合理、实则未经验证的答案。
        返回值里带上 status 后，调用方（ask / search_knowledge）就能把降级
        明确写进 prompt，让模型知道自己是在「没有弹药」的情况下发言。
    """
    try:
        coll = get_collection(KNOWLEDGE_COLLECTION)
        total = coll.count()
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        print(f"[警告] 知识库不可用（{msg}），本次跳过检索")
        return RetrievalResult([], "unavailable", msg)

    if total == 0:
        return RetrievalResult([], "empty", "索引为空（尚未构建或集合被清空）")
    n_results = max(1, min(n_results, total))
    try:
        results = coll.query(query_texts=[query], n_results=n_results)
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        print(f"[警告] 知识库检索失败（Embedding 服务不可用？）：{msg}")
        print("       本次跳过检索，仅依赖模型自身知识回答。"
              "修复方式：启动 Ollama（ollama serve）并拉取模型 ollama pull nomic-embed-text")
        return RetrievalResult([], "embed_failed", msg)
    docs = results["documents"][0]
    if not docs:
        return RetrievalResult([], "no_match", "索引非空，但没有匹配到相关片段")
    return RetrievalResult(docs, "ok", "")


def _build_prompt(query: str, context: str, notice: str = "") -> str:
    """组装 RAG 提示词。

    notice 非空时（检索降级/空库）插在知识片段之前，明确告诉模型
    「你没有拿到依据」——否则空 context 会被模型当成「知识库里确实没有」，
    从而放心地用自身记忆编出看似权威的答案。
    """
    warning = f"\n{notice}\n" if notice else ""
    basis = "以下知识片段" if context else "（本轮没有可用的知识片段）"
    return f"""你是一个华为网络设备专家。请严格根据{basis}回答问题。如果知识片段中没有相关信息，请明确说“知识库中没有找到相关信息”。
{warning}
知识片段：
{context}

用户问题：{query}

回答："""


def ask(query: str, show_thinking: bool = True, stream: bool = True,
        images: list[str] | None = None, provider=None,
        on_think: Callable[[str], None] | None = None,
        on_answer: Callable[[str], None] | None = None,
        session: str = "") -> str:
    """检索 + 流式 LLM 生成，返回最终回答文本。

    - show_thinking=True 时实时打印模型思考过程
    - stream=True 时逐 token 实时打印回答；stream=False 则只收集不打印，
      由调用方（如 main.py）统一渲染返回值，便于同时记录会话历史。
    - images：随问题一起送入模型的图片路径（拓扑截图等）；需要该提供方支持图片。
    - provider：使用的模型提供方（名称或 Provider），默认当前激活的。
    - on_think / on_answer：流式片段回调（GUI 用）；一旦给出，对应内容就交给回调
      渲染而不再打印到 stdout（桌面端靠它做逐 token 打字机效果）。
    """
    result_ret = retrieve_ex(query)
    retrieved = result_ret.chunks
    if retrieved:
        print(f"检索到 {len(retrieved)} 个相关片段：")
        for i, doc in enumerate(retrieved, 1):
            print(f"  [{i}] {doc[:80]}...")
    elif result_ret.degraded:
        # 故障与「确实没查到」必须区分：前者要提示用户修服务，后者不用
        print(f"[降级] 知识库未能参与本轮回答：{result_ret.status} —— {result_ret.reason}")
    else:
        print("知识库中未检索到相关片段（索引为空或问题不匹配），将仅依赖模型自身知识回答")

    prompt = _build_prompt(query, "\n\n".join(retrieved), result_ret.notice())
    content = prompt
    if images:
        try:
            from core.vision import build_user_content
            content = build_user_content(prompt, images)
        except Exception as e:
            print(f"[警告] 图片读取失败，本次按纯文本提问：{type(e).__name__}: {e}")
            content = prompt

    # 拓扑快照注入：自动巡检的当前拓扑结论作为 system 消息，供回答时参考。
    # Phase 4 / 全局隔离 Phase 1：只读本会话快照；无 session（CLI 旧调用）不注入，
    # 绝不隐式读全局，也不吞掉无效会话标识的身份错误。
    messages: list[dict] = []
    if str(session or "").strip():
        from core.topology_repository import TopologyRepository

        ctx = TopologyRepository().vision_context(session=session, max_chars=800)
        if ctx:
            messages.append({"role": "system", "content": ctx.strip()})
    messages.append({"role": "user", "content": content})

    result = stream_chat(
        messages=messages,
        show_thinking=show_thinking,
        show_answer=stream,
        provider=provider,
        on_think=on_think,
        on_answer=on_answer,
    )
    print_stats(result)
    return result.content


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="RAG 知识库问答")
    parser.add_argument("--rebuild", action="store_true", help="强制重建知识库索引")
    args = parser.parse_args()

    # CLI 兼容边界：命令行重建没有冻结请求身份，传空串即不注入任何会话的
    # 运行日志摘要；不回退 session_skills.current()（fixplan6 Phase 1）。
    build_index(force=args.rebuild, session_id="")
    while True:
        query = input("\n请输入查询内容（q 退出）：")
        if query.strip().lower() in ("q", "quit", "exit"):
            break
        ask(query)
