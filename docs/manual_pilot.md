# 四城真实数据人工录入与最小闭环操作指南

本指南用于长沙、武汉、郑州、北京试点。项目没有真实铁路接口或实时余票，本次没有获得可核验的真实车次样本。模板是空白的，自动化测试数据全部虚构；不得把测试通过说成真实铁路数据已验收。

## 1. 准备合法来源和观测证据

只录入你已获准用于本项目的资料，例如权利人授权导出的时刻表、区间报价或经许可保存的观察记录。公开网页能查看不等于允许批量复制、缓存、再分发；权利问题按[可行性调研报告](../reports/真实铁路数据接入可行性调研报告.md)核实。本工具只做格式、关系和时效校验，不能核验授权文件或信息真实性。

不需要提供12306账号、密码、乘车人身份证或API密钥，不要把这些信息写入CSV或证据。

先人工确认一个日期及少量具体运行；若要测试跨日中转，还需核实后续日期的列车。获得完整经停和物理运行标识，不能仅凭显示车次把不同运行日混在一起。候补、没有席别信息、未查询、未开售或无法确定数据时效均不能填成有票。

`collection_sheet.csv` 是逐报价采集与证据索引：记录上下车城市/站、具体到发日期、席别、区间价、余票观测、来源、授权说明、证据位置、观测时间、获取时间、有效期和录入人。**它不是直接导入表**；它保留核验依据，下面六张关联CSV用于实际导入。将 source.reference 指向这份证据索引或对应授权导出说明，使用offer.id关联record_id。不同来源许可边界不同则使用不同source_id，不应静默混成一个来源。

## 2. 复制模板并填写来源

模板目录：[templates/manual_pilot](../templates/manual_pilot)。其中 `import/` 是原有CSV导入格式，`collection_sheet.csv` 在目录外，不会被误当成未知业务表。

首次在项目根目录PowerShell执行：

```powershell
New-Item -ItemType Directory -Force data | Out-Null
Copy-Item -LiteralPath templates\manual_pilot -Destination data\manual_pilot -Recurse
```

已有同名工作目录时不要重复复制覆盖已录入资料。CSV使用UTF-8，UTF-8 BOM也支持；表头不要改名。Excel编辑时把ID、日期时间和金额按文本保存，防止编码、时区或小数被改写。

`source.csv` 恰好一条来源：

| 列 | 怎么填 |
| --- | --- |
| id | 稳定且独立的来源ID，模板为manual-four-city；不要复用模拟来源ID |
| name / description | 数据持有方、人工试点说明、范围及当前缺口 |
| is_simulated | 真正获得并核实的非模拟资料才填false；虚构演示始终true。字段是声明，不代表软件自动认证 |
| reference | 合法来源网址、授权导出文件说明或采集证据索引；不要编造URL |
| authorization_note | 可核验的使用范围、授权依据/文件索引；未知则不能宣称已取得许可 |
| fetched_at | 此来源版本获取时刻，带时区 |
| valid_until | 根据来源更新约定或明确的保守使用策略确定的截止；记录依据，不能仅为测试成功随意延长 |

模板中的尖括号是待填写占位符，不是记录。未填日期会校验失败，不能直接导入成所谓“真实数据”。

## 3. 填写六张原有CSV业务表

每张业务表都带 `source_id,fetched_at,valid_until`：source_id与source.csv一致；各表按自身事实获取时间和截止填写，不用导入时刻覆盖观测时刻。有效范围为 `[fetched_at, valid_until)`，一张票的实际有效截止取其所有依赖最早值。

| 文件 | 主要列与录入规则 |
| --- | --- |
| stations.csv | id,name,city；纳入长沙、武汉、郑州、北京的实际相关车站。ID要稳定，城市归属人工核实，不靠删除站名后缀猜测 |
| runs.csv | id,train_code,operating_date；id区分物理运行与日期，operating_date是始发站发车日期，不一定是你途中上车的日期 |
| stops.csv | run_id,sequence,station_id,arrival,departure；完整经停顺序从0连续。时间带具体日期和时区，跨日写下一日。首站arrival、末站departure可空，其他必要时刻不可空 |
| offers.csv | id,run_id,origin_sequence,destination_sequence,seat_class,fare,availability；一行是一张明确上下车区间的报价，金额为非负CNY文本，最多两位小数 |
| transfers.csv | from_station_id,to_station_id,minimum_minutes；可留空表。跨站必须有明确且有方向的规则；不要把模拟换站60分钟复制成真实规则 |

时间格式例如 `2026-10-18T08:00:00+08:00`，只是格式示范，不表示已获得某班真实列车。上下车站在offers中通过经停序号引用；对应站名和具体时间可从stops与stations得到，并与collection_sheet逐行核对。

同一运行不同上下车区间应分别录入实际报价和席别。不能用A→B与B→C相加推导A→C价格或库存，不能制造缺失报价。完整经停暂不可核实就继续标记数据不足，不伪造中间站。当前导入模式不实现同车分段购票，需完整目标区间报价。

余票严格填写：

- AVAILABLE：来源在本次观测下明确该区间、席别可售且有票；不是锁票或出票保证。
- UNAVAILABLE：来源明确无票。
- UNKNOWN：未查询、不能确认、缺失、失败等；空值也按UNKNOWN处理，永不当有票。

## 4. 填写覆盖声明，少量采集保持PARTIAL

`import/coverage.json` 是同一来源的范围说明，随CSV一起导入并保存在SQLite独立表。它不改变搜索算法，也不将缺失车次补齐。

| 字段 | 含义 |
| --- | --- |
| cities | 已声明范围的城市列表；模板为四城 |
| start_date / end_date | 资料所覆盖的发车事件日期范围，含边界；必须包含后续跨日换乘所需日期 |
| completeness | 初批少量采集保持PARTIAL。DECLARED_COMPLETE仅用于持有充分范围说明的来源声明，软件仍不证明其实际完整 |
| basis / reference | 覆盖依据、检查清单、仍缺城市/车次/区间及证据索引 |
| fetched_at / valid_until | 范围声明的时间与截止，也要带时区 |

默认最长行程72小时，首次出发可至当天23:59，因此查询可能需要覆盖到出发日后三天的发车事件。只写出发当天不能证明整个搜索时间范围有完整数据。

系统检查声明缺失、PARTIAL、城市或日期范围不足、声明过期、查询城市没有车站、范围内没有报价、已录入运行没有报价、已录入停站间OD报价缺失、报价或其依赖无效和UNKNOWN余票。**填DECLARED_COMPLETE不会自动获得真实性或全国完整性认证，也无法发现从未录入的真实车次。**

## 5. 先只读校验，再导入SQLite

```powershell
.\.venv\Scripts\python.exe -m routepilot validate-data data\manual_pilot\import --json
```

该命令只在临时数据库复用原导入器做全量关系、重复、时序、价格和元数据校验，不更改输入文件或用户数据库。返回：

- `valid_structure=false`、退出码2：格式、价格、时区、经停关系、冲突重复或覆盖格式错误；根据issues中的table/row修正。
- `valid_structure=true`、退出码0：结构校验通过。`valid_with_warnings`仍可能有DATA_INCOMPLETE、过期或未知余票；**退出码0不表示数据真实、完整或有票**。
- 相同记录重复会跳过并计数；相同键内容矛盾默认整批拒绝。换乘可衔接/不足数量只是以默认最短20分钟诊断，独立有效车次不会因为某个组合赶不上而被删除。

确认校验信息后：

```powershell
.\.venv\Scripts\python.exe -m routepilot import-data data\manual_pilot\import --db data\manual_pilot.sqlite --json
.\.venv\Scripts\python.exe -m routepilot data-status --db data\manual_pilot.sqlite --source-id manual-four-city --json
```

这仍是既有CSV/JSON导入器，使用事务整批校验和来源隔离。后续更新可用 `--on-conflict update`，仅更新的获取时间可覆盖；coverage声明也遵守重复/更新/回滚规则。省略coverage的增量文件不删除原声明。旧schema-v1数据库仍可读，缺少声明即未确认覆盖；下次正常导入自动添加可选覆盖表。

## 6. 查询和CodeArts Skill调用

下例日期只作命令参数示例；先改成实际已录入并核验的出发日期：

```powershell
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-10-18 --provider sqlite --db data\manual_pilot.sqlite --source-id manual-four-city --budget 500 --max-transfers 2 --preference fastest --json
```

少量数据一般返回 `status=data_incomplete`、`reason_codes`含`DATA_INCOMPLETE`，退出码1。这是正确的保守结果：

- `engine_status=found,route_found=true`：已有导入数据内存在有效候选，recommendations保留实际车次，可人工核验；不能称其真实全网最快/最省。
- `engine_status=no_route,route_found=false`：仅在当前有效导入集内找不到原条件路线，不能据此声称现实不存在路线。
- `data_status`和`data_freshness`保留过期、缺报价、未知余票等具体原因；覆盖不足不是把这些原因抹掉。
- 两个替代方向只基于同一来源、同一有效快照独立搜索；有则显示实际车次，没有则说明DATA_INCOMPLETE或具体状态，不用模拟线路补齐。
- 只有来源声明完整且覆盖检查通过才维持通常的found/no_route等状态，仍只代表声明范围，软件不验证全国完整性。

Skill请求示例为 `.codeartsdoer/skills/routepilot/examples/manual_pilot_request.json`，其中日期和数据库须按实录内容修改，**不附带真实数据库**：

```powershell
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\manual_pilot_request.json
```

正常当前查询省略as_of，按当前时间检查。只有明确重放历史数据时才提供带时区as_of；不得将其当作使过期数据重新“实时有票”的办法。

CodeArts测试提示词：

> 请调用routepilot技能，仅使用data/manual_pilot.sqlite中的manual-four-city来源，查询我已录入日期的长沙到北京，预算500元，最多中转两次，优先总耗时。保留数据来源、采集时间、有效截止和覆盖说明。若DATA_INCOMPLETE，明确只是已导入数据不足；已有候选就展示实际车次，不宣称全网最优或实时有票。原条件未找到时，同时展示两个独立放宽方向，不使用任何模拟车次补齐，不更改起终点和日期。

## 7. 第一批真实数据的验收边界

建议先录入并核验一张直达票、一组不同运行的可衔接中转票，再逐步补充两次中转、明确无票、UNKNOWN、跨日和有向换站记录。采集不到的案例留缺口，不编造。逐段比对来源、物理运行、日期、报价和库存观测，再用同一小快照独立穷举对照候选与Pareto目标。

当前交付可以验收“模板与校验工具→已有导入器→SQLite→搜索→Skill JSON”的软件链路。**只有实际提供获准使用且可核验的真实记录后，才可另行确认真实车次组合验证完成。** 自动化测试里的虚构数字、来源分支测试或把is_simulated改为false均不构成这一步的证据。
