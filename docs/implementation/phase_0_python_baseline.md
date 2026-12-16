# 阶段 0 实施说明：Python 3.14.11 基线

## 变更文件

- `.python-version`：`3.14` → `3.14.11`
- `.github/workflows/ci.yml`：删除 3.12/3.13 matrix，固定 `3.14.11`；新增版本断言步骤；
  依赖安装改用 `requirements-ci.txt`；pip 缓存键绑定该锁定文件
- `requirements-ci.txt`（新增）：10 个 CI 离线测试依赖的精确版本
- `README.md`：版本说明、CI 描述、目录树中的依赖文件名同步
- `CONTRIBUTING.md`：新增“环境前置”小节
- `CHANGELOG.md`：Unreleased/Changed 追加迁移记录
- `build_exe.ps1`：新增 `.venv` 解释器版本前置断言（UTF-8 BOM 保留）

## 关键决策

1. **单版本而非多版本矩阵**：项目实际运行与打包只认 3.14.11，矩阵里的 3.12/3.13
   既无实际使用场景，又可能跑出与本地不一致的结果。统一到一个版本，减少维护面。
2. **版本断言不依赖 setup-python 声明**：CI 增加 `sys.version_info[:3] == (3,14,11)`
   断言，避免缓存或镜像漂移时“声称装了 3.14.11 实则不是”。
3. **依赖锁定集中到 requirements-ci.txt**：CI 只装离线测试必需依赖，精确版本来自本机
   `.venv` 实测跑通的组合；`cache-dependency-path` 指向该文件，使锁定真正影响缓存失效。
4. **打包脚本前置断言**：避免用错版本解释器打出与 CI/测试不一致的产物；该脚本为
   含中文的 `.ps1`，修改后确认 UTF-8 BOM 仍在。

## 验证

详见 `MD/reports/phase_0_python_baseline.md`。要点：离线与全量测试均 `EXIT=0`，
compileall 通过，CI YAML 结构与缓存键断言通过，diff check 通过。

## 未覆盖

CI 在 Linux + 3.14.11 下的实际安装与运行结果，须在推送后由新 run 确认。
既有失败的具体用例因日志权限 403 无法取得，本阶段未声称修复。
