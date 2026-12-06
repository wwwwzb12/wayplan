# RoutePilot 第二阶段：本地铁路数据接入技术说明

本阶段提供数据适配和管理能力，**没有接入真实数据源或任何 12306 接口**。随附 JSON/CSV、测试和演示数据库中的车次、票价、库存状态全部为模拟数据。

## 统一接口与两种票价语义

`repository.DataProvider` 是结构化 Protocol：

```python
def get_timetable(departure_start: datetime, departure_end: datetime) -> Timetable: ...
```

输入为带时区的具体日期时刻，发车范围含边界。提供器应返回全部城市的合格事件，不能只查出发城市或偷偷截断候选。

- 原有 `MockTimetableRepository` / `InMemoryRepository` 的 `services` 是可相加的相邻停站区间。第一阶段行为保留，模拟网络无真实余票语义。
- `SQLiteDataProvider` 的 `ticket_services` 是有明确上下车位置、票价、席别及库存状态的一张区间票。一个区间即一次乘车，即使跨多个停站，也不增加中转次数。不会把同车 AB+BC 当成 AC 通票，也不通过两张票的库存推断一张通票的库存。本阶段不支持同车分段购票策略。
- 一次快照只选择一个 source_id；相同运行不能同时采用上述两种模式。没有把模拟网络补入导入网络的回退机制。
- 搜索只对原模拟相邻区间扩展“同车连续运行”；导入模式直接搜索整张票的乘车事件。不同车次的票可以在时间与换站约束满足时组合。总价是实际选中的独立票价之和，搜索剪枝仍在同一个最终事件上比较，不依赖票价可由子区间推导。

## JSON 格式（schema_version = 1）

完整可运行样例：`examples/import_data/sample.json`，**全部模拟**。顶层包含：

| 项 | 类型 | 说明 |
| --- | --- | --- |
| schema_version | 整数 1 | 不接受未知版本 |
| source | 对象 | 必填；一次导入恰好一个来源 |
| stations | 对象数组 | 可省略；增量更新时保留未提交的记录 |
| runs | 对象数组 | 同上 |
| stops | 对象数组 | 同上 |
| offers | 对象数组 | 同上 |
| transfers | 对象数组 | 同上 |

所有记录（包含 source）必须显式带 `fetched_at`、`valid_until`，使用带时区的 ISO 日期时间，且有效期严格晚于获取时间。例如 `2026-10-17T10:00:00+08:00`。未知字段、对象重复字段、缺失必要字段都会报错。不能只写 `23:00` 并让程序猜测日期。

每条业务记录的 source_id 由根 source.id 赋值并落库；可重复提供 `source_id`，但必须与根 ID 一致，不能在一个文件中混入其他来源。

| 表 | 必要业务字段 | 说明 |
| --- | --- | --- |
| source | id, name, is_simulated, description, reference, authorization_note | 模拟标记必填 true/false；参考信息可为本地来源标识；授权说明是导入者声明，不等于软件核验 |
| stations | id, name, city | 同一城市允许多站；ID 稳定 |
| runs | id, train_code, operating_date | id 区分具体运行日和方向；operating_date 是第一站发车的中国本地日期 |
| stops | run_id, sequence, station_id, arrival, departure | sequence 从 0 连续；至少两站。第一站 arrival、最后站 departure 可空；其他必要时刻不可空 |
| offers | id, run_id, origin_sequence, destination_sequence, seat_class, fare | 上车位置必须小于下车位置；按列车停站序号引用；fare 为非负人民币字符串，最多两位小数，禁止二进制浮点输入 |
| offers | availability | AVAILABLE / UNAVAILABLE / UNKNOWN；省略或空值转为 UNKNOWN，绝不补为 AVAILABLE |
| transfers | from_station_id, to_station_id, minimum_minutes | 有方向的同城站点规则，可配置同站；分钟数为非负整数 |

金额目前仅支持人民币 CNY。报价键为 `(source_id, run_id, origin_sequence, destination_sequence, seat_class)`，另有稳定 offer.id；同一键不能用两个不同 ID 重复建报价。提供多个席别时使用不同 offer.id 与 seat_class。

跨日必须填写正确日期。例如 10 月 18 日 23:00 从首站出发，下一站到达为 10 月 **19** 日 01:00。程序把所有带时区时刻统一转换为 UTC+08:00，再验证运行日期、停站顺序、行车正时长和同站停车非负。不会自动给异常到达时间加一天。

## CSV 格式

输入是一个目录，包含 `source.csv`（恰好一行来源）和需要导入的 `stations.csv`、`runs.csv`、`stops.csv`、`offers.csv`、`transfers.csv`。

每个文件首行为字段名，业务列与 JSON 表一致，每行都有 `fetched_at,valid_until`。UTF-8 / UTF-8 BOM 均可；空端点时间留空；模拟标记使用 true/false（大小写不敏感）。未知 CSV 表、未知字段、重复/空表头及缺失字段都会报错。可省略本次不更新的表文件；存在但无记录的表仍须有合法表头。

完整目录样例 `examples/import_data/csv/` 与 JSON 样例内容相同，全部模拟。

错误中的 `row=1` 表示第一条数据记录（CSV 物理第 2 行；含跨行引号时不能简单等同物理行号）。跨表关系校验用 `table=dataset,row=0` 表示整个合并快照错误。命令行错误输出为包含 `issues` 的 JSON，退出码 2。

## SQLite 存储与更新

采用标准库 sqlite3，schema 版本通过 `PRAGMA user_version=1` 管理。表为 sources、stations、runs、stops、offers、transfers，业务表均带 source_id、获取时间和有效期；票价以 TEXT 存储，读入为 Decimal。运行日期和完整到发时刻分别存储。主键、区间唯一约束、外键和索引用于记录隔离与一致性。

导入流程：严格解析 → 规范化 → 单次写事务 → 按主键合并 → 验证合并后的完整来源快照 → 成功提交。任何错误整批回滚，既有数据不被部分修改。初次失败可能留下空 schema，不会留下部分业务记录。不会关闭外键检查来强行导入。

重复和冲突策略：

| 情况 | 行为 |
| --- | --- |
| 相同键、全部规范化字段相同 | 跳过，计入 unchanged，包括文件内重复 |
| 不同内容，默认 error | 整批失败并回滚 |
| 不同内容，ignore | 保留已有记录，计入 ignored |
| 不同内容，update 且获取时间更晚 | 覆盖该记录，计入 updated |
| update 且更新比库内旧 | 不覆盖，计入 stale_ignored |
| update 且获取时间相同、内容不同 | 拒绝歧义覆盖，整批回滚 |
| 修改已有来源的 is_simulated | 总是拒绝；新分类使用新 source_id |

支持增量导入，遗漏的记录不会被删除；上游撤销某张票时需要提交更新状态（如 UNAVAILABLE）或缩短有效期，同时提供更新的获取时间。运行日、停站结构改变时必须在同一批提交足以使合并快照一致的更新。当前存储最新记录，不实现多版本历史审计或全量替换/删除命令。

## 余票与有效期策略

`data-status --source-id ...` 返回原始 availability、逐条 expired / not_yet_valid / fresh，以及报价的 dependencies_fresh、effective_availability、effective_valid_until、eligible。

- `AVAILABLE` 只表示数据源在给定检查时刻范围内声明有票，不是出票或锁票保证。
- `UNAVAILABLE` 不进入搜索。
- `UNKNOWN` 不进入搜索，无法用相邻区间或其他席别状态补齐。
- 有效范围为 `[fetched_at, valid_until)`，到达截止时刻即过期。未来获取时间的记录尚未生效。
- 一张票依赖来源记录、运行记录、票记录及所覆盖的全部停站和车站记录。任何依赖失效，effective_availability 为 UNKNOWN；原始观测状态仍保留。共同有效截止时间取所有依赖最早值。
- 换乘规则依赖来源和起终车站。缺少跨站规则禁止换站；存在但过期的同站规则也会禁止该换乘，不回退为更短的请求默认值。未提供同站规则时沿用用户请求的最短换乘时间，这是计划假设，不代表已获得车站官方安全换乘时间。
- 默认使用实际系统当前时间，一次查询只取一个检查时刻。`--as-of` 只用于历史重放/调试，输出会显示该时刻，不能作为当前余票依据。
- 无可行结果时会返回明确状态和排除通知；可以通过 data-status 进一步区分无票、未知、过期和数据覆盖缺口。

## 来源真实性、授权接口与尚缺数据

**软件当前没有任何已接通的真实铁路数据源。** 导入文件被标为非模拟，只表示导入者声明其来自非模拟来源；本地程序不验证真实性、授权文件或服务商身份。发布和演示随附样例仍必须保留模拟标签，不能把改标记当成取得真实数据。

接入工作应由数据持有人与接入方先确认可用范围、授权条件和更新协议，再进行字段映射。技术上可接受由授权方提供的本地导出文件或将来经确认授权的 API。项目不声称已有可用的公开官方 API，不提供任何未经确认的 URL、凭证获取方式或绕过机制。

`importing.AuthorizedAPIAdapter.fetch_bundle(start, end) -> ImportBundle` 仅预留协议，没有实现网络请求。后续适配器应输出同一规范，再调用 `SQLiteStore.import_bundle` 完成校验和原子更新；不得跳过来源、区间库存或有效期字段。授权说明字段仅用于记录，需要接入方在项目外核验相应证明。

## 人工四城试点扩展：可选覆盖声明与只读校验

详见[中文操作指南](manual_pilot.md)。`routepilot validate-data PATH --json`会在临时SQLite库中复用已有导入器检查结构、时序、票价、重复/冲突、来源和有效期，返回警告及默认20分钟的可衔接/不足换乘对数量；不写用户数据库，不判断真实性。退出码0仅表示结构有效，退出码2表示格式/关系错误。

JSON顶层可增加 `coverage` 对象；CSV目录可另放 `coverage.json`。必填且仅允许：cities、start_date、end_date、completeness（PARTIAL或DECLARED_COMPLETE）、basis、reference、fetched_at、valid_until。缺省声明不影响旧文件导入，但不能据此确认非模拟来源完整。人工初批保持PARTIAL；后者也仅代表来源声明，软件不能证明未录入的真实车次不存在。

覆盖内容随同一来源事务写入可选 `source_coverage` 表，遵守相同的error/ignore/update、同时间冲突、旧更新忽略和回滚规则。省略coverage的增量导入保留既有声明。仍兼容schema-v1的旧库，尚无覆盖表的只读查询视为无声明；正常创建/导入时添加可选表。

覆盖检查针对整个请求发车搜索时间范围（含最长行程后的后续日期），检查城市/站点、日期、声明时效、缺报价运行、已知站序中的区间报价缺口及UNKNOWN/失效依赖。这是对已导入记录的保守检查，不是全国数据完备性认证。

CLI/Skill针对非模拟声明来源增加展示层 `data_incomplete` / `DATA_INCOMPLETE`，保留 `engine_status`、`route_found`、实际候选及原数据状态/时效；原搜索引擎本身不改状态枚举或算法。候选只对当前导入集成立，双方向替代同样不能切入mock。is_simulated=false仍仅是导入者声明，不意味着软件已经核验授权或车次真实性。模拟来源的既有状态协议保留。

| 数据字段 / 能力 | 当前状态 |
| --- | --- |
| 真实车站编号、城市归属、站点变更 | 尚未获得；现有名称仅模拟展示 |
| 真实运行日期、临客/停运及停站时刻 | 尚未获得；仅具备导入结构 |
| 真实逐上下车区间、逐席别票价 | 尚未获得；禁止由相邻票价推算通票 |
| 真实逐区间逐席别余票及状态更新时间 | 尚未获得；无数据必须 UNKNOWN |
| 权威同站/跨站最短换乘时间 | 尚未获得；示例为模拟或用户计划假设 |
| 来源有效期、刷新频率、授权范围证明 | 需由授权提供者明确；软件不自行虚构 |
| 锁票、下单、出票或票价保证 | 不在本阶段范围 |

未获得这些真实数据前，可验收“文件→数据库→搜索→输出”的技术链路，不能据此宣称完成了真实铁路在线查询。
