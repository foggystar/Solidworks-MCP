# SolidWorks MCP 1.3.3 的 COM 性能对照

在同一台 Windows 机器上对照 [1.3.2 源码](https://github.com/foggystar/Solidworks-MCP/commit/47a556c01d67f8b4db396d12f349e4152d256ed5)与本次 dev 版本。使用 SolidWorks 2024 SP3.1（32.3.1）、64 位 Python 3.13.7 和同一虚拟环境。

## 如何计时

- 每版单独启动一个可见实例，连续运行三轮。每轮都新建零件和装配体，关闭后进入下一轮。同一实例可能保留系统和文件缓存。未按单项挑选最快的一轮。
- [测试脚本](../tests/benchmark_com.py)直接调用 MCP 处理函数，计入连接目标核验、各工具内部工作和返回值序列化。实例启动、建立空文档、复制测试文件、客户端通信和模型推理不计时。预检与执行分别计时，执行时仍要再次预检。
- 零件包含三个独立的圆柱实体，半径 3.25 mm，关闭自动完全定义，深度由 5、6、7 mm 改为 8、9、10 mm。每轮校验尺寸、实体数、体积、特征和快照。两个版本的最终体积都是 895.942955 mm³。
- 装配体包含一个 754 实体的 PCB 和两个六针连接器。按完整空间变换插入、固定、重建，两个版本都只采集指定板材实体的 1 mm 孔。两版各三轮均通过 12/12 针，最大径向误差约 0.00001432 mm，组件平移和旋转误差均为零。每个工具返回后检查活动文档、进程身份和 `CommandInProgress`。
- 表中为毫秒中位数。总时间先逐轮求和再取中位数。两项“其中”是子阶段，已包含在父项中。小样本适合判断主要瓶颈，不能据此保证其他机型、文档或版本的提速倍数。

| 项目 | 1.3.2 (ms) | 1.3.3 (ms) | 旧耗时 / 新耗时 |
| --- | ---: | ---: | ---: |
| 拉伸预检 | 608.87 | 192.04 | 3.17× |
| 三次草图加拉伸 | 14000.66 | 3479.54 | 4.02× |
| 改尺寸预检 | 514.55 | 122.26 | 4.21× |
| 更新三个尺寸 | 3662.20 | 285.22 | 12.84× |
| 列出尺寸 | 1264.96 | 113.44 | 11.15× |
| 质量属性 | 207.83 | 80.17 | 2.59× |
| 零件验收 | 2671.62 | 169.60 | 15.75× |
| 模型快照 | 228.17 | 230.47 | 0.99× |
| 装配预检 | 1225.56 | 180.23 | 6.80× |
| 插入、定位、固定与验收 | 15010.10 | 10937.77 | 1.37× |
| 其中 `AddComponents3` | 4652.25 | 4735.93 | 0.98× |
| 完整针孔验收 | 3922.51 | 1441.56 | 2.72× |
| 其中 PCB 几何采集 | 1084.00 | 1179.00 | 0.92× |
| **合计** | 43834.17 | 17142.77 | 2.56× |

<details>
<summary>三轮原始数据，按执行顺序排列，单位为毫秒</summary>

| 脚本字段 | 1.3.2 | 1.3.3 |
| --- | --- | --- |
| `extrude_3_preview` | 650.83 / 608.87 / 517.13 | 200.86 / 163.62 / 192.04 |
| `extrude_3` | 12805.34 / 14000.66 / 14360.83 | 3508.28 / 3479.54 / 3440.34 |
| `dimension_3_preview` | 555.62 / 512.48 / 514.55 | 105.51 / 130.01 / 122.26 |
| `dimension_3` | 3581.39 / 3662.20 / 3692.38 | 290.06 / 281.80 / 285.22 |
| `list_dimensions` | 1170.54 / 1264.96 / 1303.12 | 108.42 / 114.60 / 113.44 |
| `mass` | 186.15 / 207.83 / 222.65 | 92.62 / 80.17 / 68.77 |
| `verify_part` | 2555.72 / 2671.62 / 2962.88 | 169.60 / 181.30 / 161.20 |
| `snapshot` | 284.25 / 228.17 / 223.40 | 217.60 / 238.51 / 230.47 |
| `place_preview` | 1225.56 / 1213.95 / 1644.34 | 135.02 / 219.15 / 180.23 |
| `place` | 14966.82 / 15010.10 / 15640.90 | 10540.73 / 10937.77 / 11545.28 |
| `insert_only` | 4652.94 / 4547.02 / 4652.25 | 4735.93 / 4498.15 / 5007.76 |
| `verify_pins` | 3825.95 / 4453.33 / 3922.51 | 1441.56 / 1316.30 / 1775.45 |
| `geometry_only` | 1084.00 / 1169.00 / 1019.00 | 1179.00 / 1075.00 / 1498.00 |
| `total` | 41808.17 / 43834.17 / 45004.69 | 16810.26 / 17142.77 / 18114.70 |

</details>

## 从对照中能看到什么

连续 COM 调用是主要收益来源。独立试验只扩大命令标志的作用范围时，三次拉伸中位数为 3.70 秒，改三个尺寸为 0.33 秒，零件验收为 0.20 秒。之后的局部复用继续减少重复读取。多轮测试有波动，不能把所有差距归因于单个微调。

新版装配定位仍需约 11 秒，其中 `AddComponents3` 本身约 4.74 秒，与旧版接近。模型快照和指定实体的几何采集在旧版已经使用连续 COM 读取，本次中位数分别增加 2.30 ms 和 95 ms。完整针孔验收的收益主要来自几何采集之外的特征、配合、文档和组件核验。这里没有测量逐面扫描全部 754 个实体的时间。

另一次配对试验使用相同的中间版本，单独切换 [EnableGraphicsUpdate](https://help.solidworks.com/2025/English/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.IModelView~EnableGraphicsUpdate.html?format=P&value=)，仅在执行写计划时暂停刷新，结束后恢复并重绘。三次拉伸从 3.54 秒降至 3.20 秒，组件定位从 10.97 秒降至 10.36 秒。考虑到轮次间波动以及用户观察建模过程的需要，发布代码保留正常刷新。

## 优化边界

- 通过 [ISldWorks.CommandInProgress](https://help.solidworks.com/2024/english/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.ISldWorks~CommandInProgress.html?format=P&value=) 集中执行进程外调用。在已绑定的实例、持锁线程和同步操作内使用。遇到已有命令保持原状态，嵌套读取共用外层标志。完成、取消和异常退出时恢复并回读。恢复失败会报告错误，批量计划保留已执行步骤，禁止自动重试。单个挂起的 COM 调用仍需等待宿主返回。
- 复用范围包括零件、装配、尺寸、测量、工程图结构、部分运动算例和已绑定的视觉与原生审查。启动、切换实例、文件生命周期、图形播放等操作单独处理。未做跨请求缓存。诊断时可在启动服务前设置 `SW_COM_BATCH=0`，这会关闭统一的命令标志管理，也会关闭旧版局部读取的同类优化，不能模拟完整的 1.3.2。
- 跳过对 pywin32 已返回的 COM 属性对象的无参默认调用。新建特征优先用本次返回的对象或 [FeatureByName](https://help.solidworks.com/2024/English/api/sldworksapi/SOLIDWORKS.Interop.sldworks~SOLIDWORKS.Interop.sldworks.IPartDoc~FeatureByName.html) 精确查找，引用失效时回到特征树。仅在同一次只读预检中复用重复的基准面、尺寸和组件清单。执行、重建和验收仍独立回读。
- 未全局打开 [AddToDB](https://help.solidworks.com/2016/English/api/sldworksapi/SOLIDWORKS.Interop.sldworks~SOLIDWORKS.Interop.sldworks.ISketchManager~CreateArc.html)。它会绕过自动几何推断，影响原生草图关系。[DisplayWhenAdded](https://help.solidworks.com/2024/english/api/sldworksapi/SOLIDWORKS.Interop.sldworks~SOLIDWORKS.Interop.sldworks.ISketchManager~DisplayWhenAdded.html) 又依赖该模式。保留现有的连续改尺寸合并重建及特征之间的重建。

### 孔组计算的独立测试

Z 轴平行孔按 XY 网格筛选候选，边长为距离公差的两倍。相邻格和所有倾斜孔仍按原顺序精确判断，保留复合孔、反向轴和首次匹配的规则。零公差回到全量搜索。60 组各 100 个混合方向孔段与旧版的完整返回值逐项一致。

以下合成输入在同一 Python 进程中各测五次，仅计 `group_coaxial_hole_segments`。500 个复合孔、1,000 个孔段的中位数从 581.45 ms 降到 5.28 ms。此项不含任何 COM 调用，不能用来推算实际 PCB 验收时间。

```python
from scripts.sw_review import group_coaxial_hole_segments
from time import perf_counter

holes = [dict(axis=[0, 0, z], position_mm=[x * 2.54, y * 2.54, z], diameter_mm=d)
         for x in range(25) for y in range(20) for z, d in ((1, 1), (-1, 2))]
for _ in range(5):
    start = perf_counter()
    groups = group_coaxial_hole_segments(holes)
    print((perf_counter() - start) * 1000)
    assert len(groups) == 500 and all(g["feature_kind"] == "compound" for g in groups)
```

## 如何复测

先关闭其他 SolidWorks 实例。脚本要求显式传入 `--run`，使用临时目录和独立实例。仅测零件不需要提供模型。旧版目录可由 `git archive 47a556c` 导出后解包得到，两个版本都用新版的同一份脚本。

```powershell
.venv\Scripts\python.exe tests/benchmark_com.py --run --samples 3 --source D:\Bench\baseline
.venv\Scripts\python.exe tests/benchmark_com.py --run --samples 3
```

装配测试为两条命令都追加 `--assembly-case D:\Bench\case.json`。该文件使用[装配验收参数](batch-modeling.md)中的 `placements`、`checks.interfaces` 和可选的 `geometry_scope`，直接作为顶层字段。测试创建空装配，每行需提供本地独立零件的绝对路径、别名和 `root_pose`。接口中的两端都用 `$别名`，不引用已有实例。按自己的零件填写针轴、安装面点和孔坐标。脚本仅向装配插入临时副本。仓库不包含测试用的工程原件或私有孔位表。
