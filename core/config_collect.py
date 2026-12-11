"""配置采集（fixplan2 Phase 8 / P8-02）：复用现有设备连接能力，只读拉取配置。

职责边界
--------
- **只采集，不判断**：拿到文本 + 来源 + 型号/版本就交给
  :class:`core.config_snapshot.ConfigRepository` 落库；
- **区分运行/启动配置**：``kind="running"`` / ``"startup"``，命令表按厂商分派；
- **失败绝不落库**：登录失败、回显为空、回显是错误提示，一律抛
  :class:`ConfigCollectError`。让调用方拿到异常，避免「空配置覆盖有效快照」。

为什么不用 ``exec_command`` MCP 工具
------------------------------------
设备全文配置动辄几千行，走工具层会把整份配置写进会话历史（模型上下文瞬间爆掉），
也会受工具回显截断影响。这里与 ``core/compliance.collect_config`` 同样的做法：
直连设备、只读命令、拿完即关。
"""
from __future__ import annotations

RUNNING_COMMANDS = {
    "huawei": "display current-configuration",
    "h3c": "display current-configuration",
    "cisco": "show running-config",
    "ruijie": "show running-config",
}
STARTUP_COMMANDS = {
    "huawei": "display saved-configuration",
    "h3c": "display saved-configuration",
    "cisco": "show startup-config",
    "ruijie": "show startup-config",
}
VERSION_COMMANDS = {
    "huawei": "display version",
    "h3c": "display version",
    "cisco": "show version",
    "ruijie": "show version",
}

#: 回显里出现这些片段，说明命令没被接受（型号不支持 / 视图不对），
#: 不能当成有效配置存下来。
_ERROR_HINTS = (
    "unrecognized command",
    "error:",
    "wrong parameter",
    "incomplete command",
    "invalid input",
    "too many parameters",
    "权限不足",
    "无法识别的命令",
)


class ConfigCollectError(RuntimeError):
    """采集失败（连接/登录/命令不支持/回显为空）。"""


def vendor_of(device: dict) -> str:
    """设备厂商（小写）；未登记时按华为处理（本项目的默认实验环境）。"""
    raw = str((device or {}).get("vendor") or "").strip().lower()
    if raw in RUNNING_COMMANDS:
        return raw
    if raw in ("huawei", "huaweu"):
        return "huawei"
    if raw in ("cisco", "ios"):
        return "cisco"
    if raw in ("ruijie", "rg"):
        return "ruijie"
    return "huawei"


def _commands(kind: str, vendor: str) -> str:
    table = STARTUP_COMMANDS if str(kind or "running") == "startup" else RUNNING_COMMANDS
    return table.get(vendor) or table["huawei"]


def _looks_failed(text: str) -> bool:
    low = str(text or "").lower()
    return any(hint in low for hint in _ERROR_HINTS)


def _open(device: dict, timeout: float):
    from core import device_conn

    if str(device.get("transport") or "") == "serial":
        return device_conn.open_serial(str(device.get("serial_port") or ""),
                                      timeout=timeout, disable_paging=True)
    host = str(device.get("host") or "")
    if not host:
        raise ConfigCollectError("设备缺少 host，无法建立 Telnet 会话")
    return device_conn.open_telnet(host, port=int(device.get("port", 0) or 0),
                                   timeout=timeout, disable_paging=True)


def collect(device: dict, *, kind: str = "running", timeout: float = 30.0,
            with_version: bool = True, check_cancelled=None) -> dict:
    """登录一台设备拉配置。

    Returns:
        ``{"content", "kind", "source", "vendor", "platform", "version"}``；
        ``version`` 是版本回显的前若干行（失败时为空串，不影响配置采集）。
    """
    def checkpoint():
        if check_cancelled is not None:
            check_cancelled()

    checkpoint()
    vendor = vendor_of(device)
    cmd = _commands(kind, vendor)
    try:
        sess = _open(device, timeout)
    except ConfigCollectError:
        raise
    except Exception as e:  # noqa: BLE001  连接/登录失败统一成采集失败
        raise ConfigCollectError(
            f"连接失败（{device.get('name') or device.get('host')}）："
            f"{type(e).__name__}: {e}") from e

    version = ""
    try:
        checkpoint()
        if with_version:
            try:
                version = sess.exec_command(VERSION_COMMANDS.get(vendor, "display version"),
                                           timeout=timeout) or ""
            except Exception:  # noqa: BLE001  版本只是元数据，拿不到不算失败
                version = ""
        checkpoint()
        try:
            content = sess.exec_command(cmd, timeout=timeout) or ""
        except Exception as e:  # noqa: BLE001
            raise ConfigCollectError(
                f"命令执行失败（{cmd}）：{type(e).__name__}: {e}") from e
        checkpoint()
    finally:
        try:
            sess.close()
        except Exception:  # noqa: BLE001
            pass

    if not content.strip():
        raise ConfigCollectError(f"配置回显为空（{cmd}），可能是登录失败或设备不支持")
    if _looks_failed(content):
        raise ConfigCollectError(
            f"设备未接受命令 {cmd}（回显含错误提示），本次不保存快照")
    return {
        "content": content,
        "kind": str(kind or "running"),
        "source": str(device.get("transport") or "telnet"),
        "vendor": vendor,
        "platform": str(device.get("model") or device.get("platform") or ""),
        "version": version[:600],
    }


def collect_and_save(repo, device: dict, *, workspace_id=None, session_id: str = "",
                     kind: str = "running", timeout: float = 30.0,
                     trigger: str = "manual", operator: str = "",
                     retention: int | None = None, before_save=None) -> dict:
    """采集 + 落库。采集失败直接抛出，**不会**产生任何快照文件。

    ``before_save`` 是落盘前的取消检查点；超时任务即使采集返回也拒绝写入。
    """
    fetched = collect(device, kind=kind, timeout=timeout,
                      check_cancelled=before_save)
    if before_save is not None:
        before_save()
    metadata = {
        "version": fetched.get("version", ""),
        "command": _commands(kind, fetched["vendor"]),
        "vendor": fetched["vendor"],
    }
    kwargs = {"workspace_id": workspace_id, "session_id": session_id,
              "kind": fetched["kind"], "source": fetched["source"],
              "trigger": trigger, "operator": operator, "metadata": metadata}
    if retention is not None:
        kwargs["retention"] = int(retention)
    snapshot_device = {**device, "vendor": fetched["vendor"],
                       "model": fetched.get("platform") or device.get("model", "")}
    return repo.save(snapshot_device, fetched["content"], before_write=before_save, **kwargs)
