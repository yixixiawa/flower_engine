"""单次工作流动作的执行句柄（P11-02）。

Python 不能安全强杀线程。这里明确区分：
- ``running``：线程仍在执行；
- ``termination_requested``：已请求协作取消，但尚未确认退出；
- ``finished``：线程已退出（无论成功或异常）。

超时/取消只承诺「不再等待、不再接受结果、不允许迟到写入」，不谎称强杀成功。
需要强制终止的第三方阻塞调用应放到独立进程；本引擎的动作必须实现协作取消。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field


class WorkflowCancelled(RuntimeError):
    """动作收到协作取消请求。"""


@dataclass
class ExecutionHandle:
    """一次尝试的执行状态与结果；工作线程写结果，编排线程读。"""

    cancel_event: threading.Event = field(default_factory=threading.Event)
    done_event: threading.Event = field(default_factory=threading.Event)
    output: dict = field(default_factory=dict)
    error: BaseException | None = None
    state: str = "waiting"
    cancel_reason: str = ""
    late_result_discarded: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def start(self) -> None:
        self.state = "running"

    def request_cancel(self, reason: str) -> None:
        with self._lock:
            if self.state == "finished":
                return
            self.cancel_reason = self.cancel_reason or reason
            self.state = "termination_requested"
        self.cancel_event.set()

    @property
    def cancel_requested(self) -> bool:
        return self.cancel_event.is_set()

    def ensure_active(self) -> None:
        """设备循环/落盘前的可移植取消检查点。"""
        if self.cancel_event.is_set():
            raise WorkflowCancelled(self.cancel_reason or "工作流已取消")

    def finish(self, output=None, error: BaseException | None = None) -> None:
        with self._lock:
            self.output = output if isinstance(output, dict) else (
                {"value": output} if output is not None else {})
            self.error = error
            self.state = "finished"
        self.done_event.set()
