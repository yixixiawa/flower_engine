"""core/stream_throttle.StreamThrottle 单元测试：纯标准库，CI 离线可跑。

覆盖：
  ① 首个片段立即发出（不白等一个窗口）；
  ② 窗口内的爆发片段合并成一次发送（防 GUI 卡顿时信号洪泛）；
  ③ flush 收尾发送残余且不重复发送；
  ④ 同一会话至多安排一个挂起定时器（不随片段数线性增长）；
  ⑤ 无事件循环时（测试/早期）不安排定时器也不崩，靠 flush 兜底。
"""
from __future__ import annotations

from core.stream_throttle import StreamThrottle


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class FakeLoop:
    def __init__(self) -> None:
        self.timers: list[tuple[float, object, tuple]] = []

    def call_later(self, delay, fn, *args):
        self.timers.append((delay, fn, args))

    def fire_all(self):
        """把挂起的定时器全部触发（模拟事件循环到点）。"""
        pending = list(self.timers)
        self.timers.clear()
        for _delay, fn, args in pending:
            fn(*args)


def test_first_push_emits_immediately():
    outs = []
    th = StreamThrottle(lambda sid, t, a: outs.append((sid, t, a)), interval=0.05, clock=FakeClock(),
                        loop_fn=lambda: None)
    th.push("s1", "answer", "你好")
    assert outs == [("s1", "", "你好")]


def test_burst_within_window_is_merged():
    clock, loop, outs = FakeClock(), FakeLoop(), []
    th = StreamThrottle(lambda sid, t, a: outs.append((sid, t, a)), interval=0.05, clock=clock,
                        loop_fn=lambda: loop)
    th.push("s1", "answer", "A")            # 首片段立即发出
    assert outs == [("s1", "", "A")]
    clock.advance(0.01)
    for ch in "BCDEF":                      # 窗口内爆发：只缓存不发
        th.push("s1", "answer", ch)
    assert len(outs) == 1                   # 未越过窗口，没有新信号
    clock.advance(0.05)
    loop.fire_all()                         # 定时器到点，一次带走全部
    assert len(outs) == 2
    assert outs[1] == ("s1", "", "BCDEF")   # 顺序完整、合并为一条


def test_channels_are_merged_in_one_emit():
    clock, loop, outs = FakeClock(), FakeLoop(), []
    th = StreamThrottle(lambda sid, t, a: outs.append((sid, t, a)), interval=0.05,
                        clock=clock, loop_fn=lambda: loop)
    th.push("s1", "answer", "答")           # 首片段立即发出（answer 通道）
    clock.advance(0.01)
    th.push("s1", "think", "想")            # think 通道缓存在窗口内
    clock.advance(0.05)
    loop.fire_all()                         # 定时器到点：think 残余单独发出
    assert outs == [("s1", "", "答"), ("s1", "想", "")]


def test_flush_sends_remaining_and_never_duplicates():
    clock, outs = FakeClock(), []
    th = StreamThrottle(lambda sid, t, a: outs.append((sid, t, a)), interval=0.05, clock=clock,
                        loop_fn=lambda: None)
    th.push("s1", "answer", "X")
    clock.advance(0.01)
    th.push("s1", "answer", "Y")            # 缓存在窗口内
    th.flush("s1")
    assert outs == [("s1", "", "X"), ("s1", "", "Y")]
    th.flush("s1")                          # 再 flush 不重复发送
    assert outs == [("s1", "", "X"), ("s1", "", "Y")]


def test_only_one_pending_timer_per_session():
    clock, loop, outs = FakeClock(), FakeLoop(), []
    th = StreamThrottle(lambda sid, t, a: outs.append((sid, t, a)), interval=0.05, clock=clock,
                        loop_fn=lambda: loop)
    th.push("s1", "answer", "A")
    clock.advance(0.01)
    for ch in "BCDEFGHIJ":
        th.push("s1", "answer", ch)
    assert len(loop.timers) == 1            # 爆发多少片段也只挂一个定时器


def test_without_loop_push_never_crashes():
    outs = []
    th = StreamThrottle(lambda sid, t, a: outs.append((sid, t, a)), interval=0.05, clock=FakeClock(),
                        loop_fn=lambda: None)
    th.push("s1", "answer", "A")
    clock = FakeClock()
    clock.advance(0.01)
    th.push("s1", "answer", "B")
    assert outs == [("s1", "", "A")]        # 只有越过窗口的推送才发送
    th.flush("s1")                          # 收尾兜底带走残余
    assert outs[-1] == ("s1", "", "B")


def test_sid_isolation():
    clock, loop, outs = FakeClock(), FakeLoop(), []
    th = StreamThrottle(lambda sid, t, a: outs.append((sid, t, a)), interval=0.05, clock=clock,
                        loop_fn=lambda: loop)
    th.push("a", "answer", "A1")
    th.push("b", "answer", "B1")            # 不同会话互不串缓冲
    clock.advance(0.05)
    loop.fire_all()
    sids = {sid for sid, _t, _a in outs}
    assert sids == {"a", "b"}


def test_stale_timer_does_not_drop_new_task_buffer():
    """陈旧定时器（来自已被 flush 作废的旧任务）到点不得提前发新任务的缓冲。"""
    clock, loop, outs = FakeClock(), FakeLoop(), []
    th = StreamThrottle(lambda sid, t, a: outs.append((sid, t, a)), interval=0.05,
                        clock=clock, loop_fn=lambda: loop)
    th.push("s1", "answer", "A")            # 首片段立即发
    clock.advance(0.01)
    th.push("s1", "answer", "B")            # 缓存 + 挂定时器 #1
    stale = list(loop.timers)               # 保存旧定时器
    th.flush("s1")                          # 收尾：作废 #1、发出 B
    assert outs == [("s1", "", "A"), ("s1", "", "B")]
    clock.advance(0.01)
    th.push("s1", "answer", "C")            # 新任务片段 + 挂定时器 #2
    loop.fire_all()                         # #1 与 #2 同时到点
    # 旧定时器必须被忽略；新定时器到点后 C 才发出，且只发一次
    assert outs == [("s1", "", "A"), ("s1", "", "B"), ("s1", "", "C")]


def test_per_sid_time_base_is_independent():
    """一个 sid 的 flush 不得重置另一个 sid 的时间基准（首片段仍应立即发）。"""
    clock, outs = FakeClock(), []
    th = StreamThrottle(lambda sid, t, a: outs.append((sid, t, a)), interval=0.05,
                        clock=clock, loop_fn=lambda: None)
    th.push("a", "answer", "A1")            # a 首片段立即发
    th.flush("b")                           # b 空 flush（模拟其它会话收尾）
    th.push("b", "answer", "B1")            # b 首片段也应立即发，不受 a 影响
    assert outs == [("a", "", "A1"), ("b", "", "B1")]
