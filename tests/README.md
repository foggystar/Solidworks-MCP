# SolidWorks MCP 测试

在仓库根目录使用与 MCP 相同的 Python 环境执行以下命令。pytest 只收集 test_ 前缀的测试，实机脚本另行运行。可选 OCP 未安装时，相关用例会跳过。

    python -X utf8 scripts/validate_skill.py
    python -X utf8 scripts/validate_mcp.py
    python -X utf8 -m pytest -q tests
    node --test tests/test_install_safety.cjs

## 实机验证

[视觉与原生审查](../references/native-review.md#实机复测)要求已有可见窗口。其他脚本可能创建实例、重建、保存或关闭自建文件。按脚本说明准备独立测试目录，避免使用未保存的工作模型。

### 建模与交付

| 脚本 | 用途 | 额外前置 | 预估耗时 |
| --- | --- | --- | --- |
| `solidworks_add_component_regression.py` | 装配体插入组件与定位 | — | 1–3 min |
| `solidworks_appearance_regression.py` | 外观/材质应用与回读 | — | 1–3 min |
| `solidworks_configuration_family_regression.py` | 配置族与设计表驱动 | — | 2–5 min |
| `solidworks_model_health_regression.py` | 模型健康检查（重建、错误特征） | — | 1–2 min |
| `solidworks_sheet_metal_regression.py` | 钣金与展开 | — | 2–5 min |
| `solidworks_sketch_selection_regression.py` | 草图语义选边/选面 | — | 1–3 min |
| `solidworks_spur_gear_regression.py` | 渐开线直齿轮实体 | — | 1–3 min |
| `solidworks_sprocket_live.py` | 近似链轮实体、轴孔与重开；草图约束需复核 | `python tests/solidworks_sprocket_live.py` | 1–3 min |
| `solidworks_rename_copy_live.py` | 属性预览、两个独立零件副本和打开文档保护 | `python tests/solidworks_rename_copy_live.py` | 1–3 min |
| `solidworks_nested_mate_probe.py` / `solidworks_assembly_copy_live.py` | 两层装配及重合配合的引用替换、受限执行器和缺失依赖阻断 | 先运行 `python tests/solidworks_nested_mate_probe.py`，再将其输出的测试源顶层装配路径传给 `python tests/solidworks_assembly_copy_live.py --root <path>` | 2–5 min |
| `solidworks_spring_live.py` | 开放端弹簧实体、旋向回读、极值尺寸与重开 | `python tests/solidworks_spring_live.py` | 1–3 min |
| `solidworks_weldment_regression.py` | 焊件与切割清单 | — | 2–5 min |
| `solidworks_week3_delivery_regression.py` | 第 3 周交付链路（多能力串联） | — | 5–15 min |
| `solidworks_week4_drawing_regression.py` | 第 4 周工程图 + BOM | 需要 A3 图框（`*.slddrt`），见下 | 5–15 min |
| `solidworks_drawing_version_matrix.py` | 工程图跨版本矩阵 | 多版本 SolidWorks | 10–30 min |
| `solidworks_loadfile4_import_regression.py` | 外部文件导入（LoadFile4） | 自备 STEP/IGES 输入 | 2–5 min |
| `solidworks_pack_worker_regression.py` | Pack and Go 打包 | — | 2–5 min |
| `solidworks_reliability_b_regression.py` | 方案 B 可靠性回归（状态/恢复） | — | 5–15 min |
| `solidworks_addin_host_regression.py` | C# 加载项宿主与 37 个 COM 回调 | 需先构建 `dotnet/` 下的加载项 DLL | 3–8 min |
| `live_smoke_new_tools.py` | 新工具真机冒烟（逐工具） | — | 3–10 min |

> **A3 图框**：`solidworks_week4_drawing_regression.py` 的图框候选来自
> `discover_installations("solidworks")` 的安装目录、`SOLIDWORKS_TYPELIB_DIRS` 与 `%ProgramData%\SOLIDWORKS`。
> 若三者都没有 `*a3*.slddrt`，该脚本会因缺少图框而失败——这是环境缺失，不是代码缺陷。

### CalculiX（FEA）

| 脚本 | 用途 | 额外前置 | 预估耗时 |
| --- | --- | --- | --- |
| `calculix_nonlinear_regression.py` | 非线性静力求解与结果审计 | `ccx.exe`（见 `CADSTUDIO_SOLVER_DIRS`） | 2–10 min |
| `calculix_nonlinear_convergence_regression.py` | 网格收敛性检查 | 同上 | 5–20 min |

`ccx.exe` 的查找顺序：`CADSTUDIO_SOLVER_DIRS` → `D:\`、`E:\` 优先 → 本机全部盘符下的
`CADStudio\CalculiX-2.23\calculix_2.23_4win\ccx.exe`。

### MCP 原生线束（一次性人工验收）

| 脚本 | 用途 | 额外前置 | 预估耗时 |
| --- | --- | --- | --- |
| `manual_native_wire_2026.py` | 通过真实 MCP 注册工具验收 SW2026 原生线束读写，只操作本轮自建实例与文件 | 运行前**不得存在任何 SolidWorks 进程**（否则直接退出）；需要 `pywin32`、可导入 `mcp-server/server.py`；两个位置参数 `<repo-root> <不存在的输出目录>`（脚本用 `mkdir(exist_ok=False)` 建目录） | 5–15 min ✅ |

用法：

```powershell
python tests\manual_native_wire_2026.py "$PWD" "$PWD\output\native-wire-$(Get-Date -Format yyyyMMddHHmm)"
```
