"""Small cross-process file lock used for read-modify-write data files."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path


@contextmanager
def file_lock(path: Path):
    """Lock a stable sidecar file for the duration of a filesystem update.

    不要在获取锁之前写入锁文件来“初始化”它：Windows 的字节锁同样拦截
    同进程其他句柄的写入，冷启动并发时会因初始化写入失败而丢锁/丢写。
    空文件本身即可锁定（msvcrt/lockf 均支持），直接加锁即可。
    """
    lock_path = Path(path).with_name(Path(path).name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        locked = True
        yield
    finally:
        try:
            if locked:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
