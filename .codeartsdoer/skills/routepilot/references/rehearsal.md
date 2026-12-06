# CodeArts离线联调与比赛演示

本页所有车次、时间、价格和余票均为**模拟数据，仅用于测试，不代表真实铁路车次及票价**。日期为合成日循环，不证明2026-11-01现实有车。
不需要JUHE_API_KEY，真实HTTP为0，不改动真实CSV/SQLite。三个案例均使用同一Skill脚本、原搜索引擎、原Pareto评分和原双方案。

## 可复制命令（项目根目录PowerShell）

```powershell
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\demo_direct.json --format text
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\demo_transfer.json --format text
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\demo_alternatives.json --format text
```

省略`--format text`或改成`--format json`读取原机器JSON。第三例原条件无解，正常退出码为1，并非脚本崩溃；JSON仍包含两个替代方向。

## 三个自然语言提示词和验收点

1. **直达**：“使用项目级routepilot技能，仅用transfer-demo离线模拟数据，规划2026年11月1日长沙到北京，预算700元，必须直达，优先总耗时。不得联网，中文展示路线和推荐理由。”
   应映射budget=700、max_transfers=0、preference=fastest、max_api_requests=0。SYNTH-DIRECT，长沙09:00→北京14:00，650元，5小时，0次中转。
2. **自动一次中转**：“使用routepilot技能和transfer-demo，2026年11月1日长沙到北京，500元以内，最多中转一次，尽量省时间。自动发现中转城市，不要联网；比较最快、最便宜和综合方案。”
   应映射budget=500、max_transfers=1、preference=fastest。最快SYNTH-CW→SYNTH-WB，长沙08:00→武汉10:00，武汉10:40→北京15:00，420元，7小时，同站等待40分钟。较便宜SYNTH-CZ→SYNTH-ZB，380元、7小时30分钟；郑州等待40分钟。综合使用45%/45%/10%规则，不按舒适度猜选。
3. **预算不足双方案**：“使用routepilot技能和transfer-demo，2026年11月1日长沙到北京，预算500元，必须直达，尽量快。原条件无解时同次展示提高预算和增加中转两类独立建议，预算搜索上限1000元，中转搜索上限2次。不要联网。”
   原结果no_route，原预算和max_transfers不改变。A：预算500→650元，增加150元，仍0次中转；SYNTH-DIRECT，5小时。B：中转0→1次，增加1次，预算仍500元；最快420元、7小时。均标“不满足原始约束的替代建议”，最小放宽仅在合成有效范围内成立。

另可把第二例max_transfers改为2：最便宜SYNTH-CW→SYNTH-WZ→SYNTH-ZB，340元、8小时，2次中转；不要把它放入一次中转原查询。

## 展示及异常

展示顺序：数据性质和原约束→首选与理由→其他推荐→具体车次/费用/换乘等待→双方案（仅无解时）→覆盖/调用统计。
三类排序规则见SKILL.md。Agent优先读取默认JSON后组织中文；CLI/text直接使用相同展示模块。不要为“转成文字”重复执行真实请求。
`PARTIAL_RESPONSE`表示区间含有效记录但仍有缺失，不等于全部失败；“有数据0、部分响应1”不表示无可用车次。
`STATION_MAPPING_MISSING`表示站点编码/站名/城市缺失或不一致，需脱敏原响应核对，不允许猜城市。
`DATA_INCOMPLETE`要展示现有候选与具体缺口；`QUOTA_EXCEEDED`、权限、超时或HTTP失败说明具体原因并停止，不重试/回退Mock。

## 真实模式边界及平台操作

juhe-auto默认最多1次真实请求，通常只够直达；仅在用户明确本次N次后才设置allow_live_query=true及对应上限。离线演示不提供这种确认。
本地默认四城候选只是静态线索，不是完整铁路网；未查询不等于无车，局部结果不称全国最优。
开发测试验证Python脚本和参数契约，不能证明CodeArts某一客户端版本已加载新文件或准确理解自然语言。
人工在CodeArts打开本项目，确认加载更新后的项目级Skill，再逐条发送以上提示词，核对实际JSON参数与展示；如从ZIP导入则使用新便携包，离开源码树时回退内嵌运行时，需要选择外部项目才传--project-root。
本阶段不新增平台接口、购票功能或部署，也不声称已完成无法观察的平台UI联调。
