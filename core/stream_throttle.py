"""流式输出节流聚合器（无 Qt 依赖，纯 asyncio/标准库，可在 CI 离线测试）。

解决什么问题：
    模型 token 是逐片段回调的（一秒几十次）。每次回调都 emit 一个 Qt 信号的话，
    一旦 GUI 主线程渲染 Markdown 卡顿，跨线程事件队列会瞬间堆积成百上千条
    待渲染事件——界面越来越卡，后台虽然不会被真正"阻塞"，但大量积压会让
    打字机效果滞后数十秒，且长任务期间事件泵持续高负载。

做法：
    - 按 (sid, 通道) 聚合片段；距该 sid 上次发送不足 interval（默认 50ms）时只缓存不发；
    - 缓存非空且未到间隔时，用 loop.call_later 安排一次定时 flush（每个 sid 至多
      一个挂起的定时器）；
    - 收尾（任务结束/异常）时调用 flush(sid) 把残余片段一次性发出，不丢尾巴。

并发正确性（2026-12 修复）：
    - 时间基准是 **per-sid**：旧版用全局 _last，sid A 的 flush 会重置基准，
      导致 sid B 的首个片段误判为"窗口内"而被延迟 50ms；
    - 定时器带 **代次令牌**：旧版陈旧定时器触发时会 discard 掉新任务刚挂的
      同一 sid 的标记，破坏"每 sid 至多一个定时器"不变量。现在每个定时器
      持 (sid, token)，只有 token 仍是该 sid 的当前令牌时才 flush；
    - 空缓冲的定时器不重置时间基准，也不误删新标记。

emit 回调签名：emit(sid, think_text, answer_text)——两个通道合并成一次发送，
把每轮的信号数量从「与 token 数成正比」压到「与时间成正比」（约 20 条/秒封顶）。
"""
from __future__ import annotations

import itertools
import time
from collections.abc import Callable

#: 默认合并窗口（秒）：50ms 对打字机效果足够平滑，事件量上限约 20 条/秒
DEFAULT_INTERVAL = 0.05


class StreamThrottle:
    """把高频流式片段按时间窗口合并后回调 emit。"""

    def __init__(self,
                 emit: Callable[[str, str, str], None],
                 interval: float = DEFAULT_INTERVAL,
                 clock: Callable[[], float] = time.monotonic,
                 loop_fn: Callable[[], object | None] | None = None):
        """
        Args:
            emit: flush 时的回调 emit(sid, think, answer)
            interval: 最小发送间隔（秒）
            clock: 单调时钟（测试可注入假时钟）
            loop_fn: 返回当前 asyncio 事件循环（可为 None——无循环时不安排定时器，
                依赖下一次 push 越过间隔或收尾 flush 兜底；测试场景即如此）
        """
        self._emit = emit
        self._interval = max(0.001, float(interval))
        self._clock = clock
        self._loop_fn = loop_fn or (lambda: None)
        self._pending: dict[str, dict[str, str]] = {}   # sid -> {"think"/"answer": 文本}
        self._last: dict[str, float] = {}               # per-sid 上次发送时刻（不共享）
        self._tokens: dict[str, int] = {}               # per-sid 定时器代次令牌
        self._token_seq = itertools.count(1)

    def push(self, sid: str, channel: str, piece: str) -> None:
        """累积一个片段；越过间隔立即发送，否则缓存并按需安排定时 flush。"""
        if not piece:
            return
        buf = self._pending.setdefault(sid, {})
        buf[channel] = buf.get(channel, "") + piece
        now = self._clock()
        # 首片段立即发出（per-sid：另一个会话的 flush 不影响本会话）
        if now - self._last.get(sid, float("-inf")) >= self._interval:
            self.flush(sid)
            return
        self._arm(sid, now)

    def flush(self, sid: str) -> None:
        """把该会话缓冲的残余片段一次性发出（任务收尾必须调用，防丢尾巴）。"""
        # 作废该 sid 的所有挂起定时器：pop 掉令牌后，陈旧定时器到点发现
        # _tokens.get(sid) != 自己的 token，自然忽略；同时不阻碍后续 push 重新 arm。
        self._tokens.pop(sid, None)
        buf = self._pending.pop(sid, None)
        if not buf:
            return  # 空缓冲是 no-op：不重置时间基准，否则该 sid 的首片段会被误延迟
        self._last[sid] = self._clock()
        self._emit(sid, buf.get("think", ""), buf.get("answer", ""))

    def _arm(self, sid: str, now: float) -> None:
        loop = self._loop_fn()
        if loop is None:
            return  # 无事件循环：靠下一次 push 越过间隔或收尾 flush 兜底
        token = self._tokens.get(sid, 0)
        if token:
            return  # 该 sid 已有挂起的定时器
        token = next(self._token_seq)
        self._tokens[sid] = token
        delay = max(0.0, self._interval - (now - self._last.get(sid, float("-inf"))))
        loop.call_later(delay, self._flush_if_current, sid, token)

    def _flush_if_current(self, sid: str, token: int) -> None:
        """定时器到点回调：只有令牌仍是当前代次才 flush。

        陈旧定时器（来自上一次任务/已经被收尾 flush 作废）到点时，令牌已变，
        这里直接返回——不会误删新定时器标记、不会提前发出新任务的缓冲、
        也不会重置其它会话的时间基准。
        """
        if self._tokens.get(sid) != token:
            return
        self.flush(sid)
