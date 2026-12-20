"""审查指标固定工具（fixplan6 Phase 6 / S8）。

唯一职责：提供 `function_defs` —— 按**固定口径**统计 Python 文件中的函数定义，
供 `docs/review_protocol.md` 的第 ③ 项「增删函数数量」使用。

口径（写进协议，不得每次现定）：
- 统计顶层函数 + 类方法 + 异步函数 + **嵌套函数**（含）；
- 按「定义行」去重（同一行不会重复计数）；
- 返回 ``{相对路径: [(行号, 限定名), ...]}``，便于 base 对照列新增/删除清单。

用法：
    .venv/Scripts/python.exe -m tools.review_metrics functions <base>..HEAD
    .venv/Scripts/python.exe -m tools.review_metrics functions --files core/agent.py core/rag.py

说明：本工具只做统计，不做判断；"新增/删除函数"的语义理由由人工在报告里给出。
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent


def function_defs(files: list[Path]) -> dict[str, list[tuple[int, str]]]:
    """统计每个文件的函数定义（含嵌套、异步、类方法），按定义行去重。"""
    result: dict[str, list[tuple[int, str]]] = {}
    for path in files:
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
        except (OSError, SyntaxError, UnicodeDecodeError):
            result[str(path.relative_to(BASE))] = []
            continue

        entries: list[tuple[int, str]] = []
        seen_lines: set[int] = set()

        def visit(node: ast.AST, prefix: str = "") -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                                      ast.Lambda)):
                    # Lambda 也算函数定义（按定义行去重）
                    name = getattr(child, "name", "") or "<lambda>"
                    lineno = getattr(child, "lineno", 0)
                    if lineno not in seen_lines:
                        seen_lines.add(lineno)
                        entries.append((lineno, f"{prefix}{name}"))
                    # 递归进入函数体，统计嵌套定义
                    visit(child, f"{prefix}{name}.")
                elif isinstance(child, ast.ClassDef):
                    visit(child, f"{prefix}{child.name}.")
                else:
                    visit(child, prefix)

        visit(tree)
        entries.sort(key=lambda e: e[0])
        result[str(path.relative_to(BASE))] = entries
    return result


def _changed_py_files(rev_range: str) -> list[Path]:
    """从 git diff 取变更的 .py 文件（含新增/删除/修改）。"""
    try:
        out = subprocess.run(
            ["git", "diff", "--name-only", "--diff-filter=ACDMR", rev_range],
            cwd=BASE, check=True, capture_output=True, text=True,
        ).stdout
    except subprocess.CalledProcessError as e:
        print(f"git diff 失败：{e.stderr.strip()}", file=sys.stderr)
        return []
    files: list[Path] = []
    for line in out.splitlines():
        line = line.strip()
        if line.endswith(".py"):
            p = BASE / line
            if p.exists():
                files.append(p)
    return files


def _cmd_functions(args: list[str]) -> int:
    if not args:
        print("用法：review_metrics functions <base>..HEAD | --files <file> ...",
              file=sys.stderr)
        return 2
    if args[0] == "--files":
        files = [BASE / a for a in args[1:] if a.strip()]
    else:
        files = _changed_py_files(args[0])
    data = function_defs(files)
    total = sum(len(v) for v in data.values())
    print(f"# 函数定义统计（含嵌套，按定义行去重）：共 {total} 个")
    for path, entries in sorted(data.items()):
        print(f"\n## {path}  ({len(entries)})")
        for lineno, name in entries:
            print(f"  {lineno}: {name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(__doc__)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "functions":
        return _cmd_functions(rest)
    print(f"未知命令：{cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
