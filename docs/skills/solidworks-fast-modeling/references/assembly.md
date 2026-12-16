# 装配定位和 PCB 验收

1. 从图纸、元件库、孔表或原生模型确认安装面、Pin 1、针序、正方向和安装高度。区分零件局部系、PCB 局部系、装配根系。先确认 STEP 是否已含接插件，避免重复插入。确认需要静态定位还是可随动的原生配合。
2. 对已知局部坐标和目标坐标，用列向量 `p_root = R p_local + t_mm`。两组正交右手基的列为轴时，R = B目标 × B源的转置，t = O目标 − R × O源。验证 RᵀR≈I、det(R)≈+1，变换原点、第一针、末针和法向，避免镜像与轴反向。MCP 长度传毫米。PCB 不在装配原点时先把目标姿态变到根系，孔表仍用板局部坐标。
3. 同一装配用一次 `sw_place_components`，以 `placements` 代替零件 `steps`。新增组件用原生文件绝对路径和唯一 alias，已有组件用实际顶层实例名。1.4.1 移动既有组件前检查已解析、未固定、无配合。不要自动解配合或改变基准组件。fix 只用于明确的静态固定需求，不能代替配合。
4. 大型 PCB 先核实基材实体的精确名称。已知孔径时同时提供筛选值。所有连接器共用一次 checks.interfaces，每个实例一组。命名匹配不到时先查实体名和导入结构，避免盲目全板扫描。干涉选项可能改变文档保存标记，严格只读时使用隔离副本或跳过。
5. 检查实际姿态、固定状态、未移动基准及其他组件是否漂移。检查 board_measurements 中选中的实体、扫描面、孔组和过滤结果。逐针看唯一匹配、径向、座面、轴线、插入方向，再单列干涉结果和需人工确认的选项。无干涉不能证明针序、压缩行程、焊接或电气正确。

## 两针演示数据

下面的 plan 假设 PCB-1 在根系原点，针脚局部沿 +X 排列，旋转后沿 +Y。孔中心、元件路径、实体名、固定策略、公差和插入方向都是示例。执行前替换为当前被核实的数据，覆盖**全部目标针位**。将工程快照 target 与 plan 一起传给预检，核对每个新路径、已有实例、位姿和固定状态后再提交。

```json
{
  "placements":[{
    "alias":"J2","path":"D:/Example/Connector.SLDPRT","fix":true,
    "root_pose":{"rotation":[[0,-1,0],[1,0,0],[0,0,1]],"translation_mm":[35,28,0]}
  }],
  "geometry_scope":{"body_names":["FR4"],"expected_hole_diameters_mm":[1.0]},
  "checks":{
    "interfaces":[{
      "instance":"$J2","board_instance":"PCB-1",
      "position_mm":0.05,"angle_deg":0.5,"seat_tolerance_mm":0.1,
      "pins":[
        {"pin":"1","hole":"J2.1","seat_mm":[0,0,0],"axis":[0,0,-1],"hole_mm":[35,28,0],"insertion_axis":[0,0,-1],"diameter_mm":1.0},
        {"pin":"2","hole":"J2.2","seat_mm":[2.54,0,0],"axis":[0,0,-1],"hole_mm":[35,30.54,0],"insertion_axis":[0,0,-1],"diameter_mm":1.0}
      ]
    }]
  }
}
```

独立复检把 $J2 换成返回的实际实例名，重开后再次核实。用新快照 target、checks 和 geometry_scope 调用 `sw_verify_geometry`，不带 placements。若要验证判错能力，仅在测试副本上交换两项目标孔数据，期望对应两针失败，不移动实体。
