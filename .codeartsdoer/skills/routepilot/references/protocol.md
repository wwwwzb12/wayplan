# RoutePilot 脚本 JSON 协议 v1

这是本项目脚本协议，不是华为平台强制的参数格式。Skill 的平台入口是 SKILL.md。

模式：真实自动中转选择`juhe-auto`，真实单区间选择`juhe`；零联网比赛演示选择`transfer-demo`。
`ondemand`为原按需模拟，可选`cache_path`，见[ondemand.md](ondemand.md)。省略provider仍为旧默认mock以保持兼容。
自动模式参数及额度门控以SKILL.md为准；真实模式不得自动回退任何模拟来源。
脚本接受`--input`、`--project-root`和`--format json|text`，默认json；用户约束在请求JSON内，format不属于JSON字段。

## 输入

```json
{
  "schema_version": 1,
  "origin_city": "长沙",
  "destination_city": "北京",
  "departure_date": "2026-11-01",
  "budget": "500.00",
  "max_transfers": 2,
  "earliest_departure": "00:00",
  "latest_departure": "23:59:59.999999",
  "preference": "fastest",
  "provider": "mock"
}
```

前三个业务字段必填。schema_version 可省略，存在时必须为整数 1。预算可为 JSON 数字或字符串，非负、有限、最多两位小数；null/省略表示不限。整数参数不接受布尔值、字符串或小数。未知字段、重复 JSON 字段、NaN 和 Infinity 均报错。

替代搜索自动启用，无需额外确认开关：`alternative_budget_ceiling` 默认 `"2000.00"`，为非负有限、最多两位小数的绝对预算搜索上限；`alternative_max_transfers` 默认 4，范围 0～6。上限未超过原约束时，该方向返回 limit_reached，不偷偷扩大配置。未设预算时预算方向返回 not_applicable。

为保留旧接口，未显式填写 alternative_max_transfers 时，原请求 max_transfers 仍只接受 0～2。用户选定三次以上中转后，直接提交返回的 query（包含显式 alternative_max_transfers），可查询 0～6 次、且不超过该显式上限的新条件。用户指定了中转次数超过可配置范围时说明限制，不静默截断。

可选 `min_transfer_minutes` 默认 20，非负整数；`max_journey_minutes` 默认 4320，正整数。首次上车窗口必须在同一天且起点不晚于终点，包含边界；后续换乘可以跨日、在窗口以外。脚本不解析“11月1日”“明天”“便宜一点”等自然语言，交由 Agent 完成年份和偏好映射。

`provider=sqlite` 时还需要 `db_path`、`source_id`。相对数据库路径以 RoutePilot 项目根目录解析，与当前 shell 目录无关；绝对路径保持明确定位。库不存在不会自动创建，也不会落回 mock。可选 `as_of` 必须为带时区 ISO 时刻，仅用于明确的历史重放。

例如：

```json
{
  "origin_city": "长沙",
  "destination_city": "北京",
  "departure_date": "2026-11-01",
  "budget": 500,
  "max_transfers": 2,
  "preference": "fastest",
  "provider": "sqlite",
  "db_path": "reports/phase3-demo.sqlite",
  "source_id": "skill-acceptance-mock",
  "as_of": "2026-10-17T12:00:00+08:00"
}
```

该来源是另附的**模拟导入验收数据**，不是现有网络或真实数据。先按项目 README 导入；Skill 查询不会自行执行导入。

## 输出

默认及`--format json`的stdout只输出一个JSON对象，无Markdown包裹或调试日志。显式`--format text`展示同一结果的中文路线及原优化规则推荐理由，不改变退出码，也不额外查询。Agent解析JSON后组织中文，不要为展示重复调用在线接口。金额为字符串，时刻为带偏移的ISO 8601。

| 字段 | 含义 |
| --- | --- |
| schema_version / ok / status / message | 协议版本、原条件有无推荐、明确状态及中文说明；替代成功不改写原状态 |
| request | 规范化后的全部请求，包括已应用默认值；解析失败时为 null |
| recommendations | fastest、cheapest、balanced、preferred；无解/错误时为 null |
| pareto / stats | 现有引擎的 Pareto 代表及搜索计数；错误时没有虚构路线 |
| data_source | 名称、模拟标记、来源 ID、说明和 reference；尚未读到来源时为 null |
| data_freshness | 下面所述的检查时刻、有效期及排除统计；无法读取时为 null |
| notices | 模拟、历史检查时刻、来源未经自动核验和库存排除信息 |
| reason_codes | 无推荐时的明确原因代码 |
| error | 技术错误的 code/message/details；已完成查询的无解状态为 null |
| alternatives | 是否启动、配置上限、最优性范围、budget 与 transfers 两条独立建议 |

路线内容由既有 `routepilot.cli.result_to_dict` 序列化：`legs` 内含 train_code、run_id、上下车站、带日期的到发时间、票价、完整 segments；`transfers` 内含换乘城市/站、同站或跨站、间隔、最低要求和裕量。票记录含席别、AVAILABLE、来源、获取时间、票记录有效期和共同有效截止时刻；总价、耗时和中转数在路线根部。

模拟网络 `data_freshness.state=SIMULATED`，真实 fetched_at/valid_until 为 null。导入快照会给出 source 的 fetched_at、valid_until、expired、not_yet_valid，以及整个选定来源的记录/报价统计和本次发车搜索范围内报价数量。FRESH 只表示数据记录时效，不表示有票；UNKNOWN 和 UNAVAILABLE 永远排除。PARTIALLY_STALE 表示来源中存在失效记录，不等于选中的每条路线失效；推荐仅来自共同有效的 AVAILABLE 区间。

无解分类：优先报告来源整体过期/未来；搜索范围无报价为 data_missing；所有报价依赖过期为 data_expired；所有尚未生效为 data_not_yet_valid；全部明确无票为 inventory_unavailable；没有可用票且含未知/失效为 inventory_unknown。若范围内仍有可用票但无法组合成路线，保留 no_route 并披露数据可能不完整。未知城市单独为 unknown_city。不要依据某条不相关记录过期就把整个查询称为过期。

退出码为0（原条件有解且数据检查通过）、1（无解或覆盖不足，仍可能有候选/替代建议）、2（技术/输入错误）。不要只根据非零退出码丢弃结构化结果。

## 替代结果

原搜索有解或未知城市时 `alternatives.triggered=false`，budget/transfers 均为 null，不运行额外搜索。原搜索无解时两方向独立运行，同一次输出；顶层 recommendations=null、pareto=[]、ok=false、退出码 1 保持原始含义，即使有替代方案也不变。

每个方向包含 status、message、is_alternative=true、satisfies_original_constraints=false（有替代路线时）、relaxed_constraint、original_limit、search_limit、required_limit、increase、query、result、data_freshness、data_status。result 采用原路线结构，内含 source、完整推荐、Pareto 和搜索统计。required_limit 和 increase 在预算方向为金额字符串，中转方向为整数。无方案时 query/required_limit/increase 为 null。

状态 found 表示有替代建议；no_route 表示在本方向有限范围内未找到；limit_reached 表示配置上限未超过原条件；not_applicable 表示预算本来不限。缺失、过期、未来、未知/无票数据沿用原状态，不因放宽而恢复可用。数据不足不证明现实无车或无票。

预算方向在原中转上限下搜索至预算 ceiling，取 Pareto 中最低票价作为最小新预算，只从该价位路线推荐最快与均衡；中转方向保持原预算，在配置次数上限下取最少中转次数，只从该次数路线推荐最快与均衡。非负费用及原 Pareto 三目标保证这两个最小值保留。三次搜索复用同一时刻表快照、来源和检查时刻，不比较不同数据版本。统计是对应上限搜索的标签统计，而推荐是最小放宽子集。

例：长沙→北京、2026-11-01、预算180元、最多2次中转，mock 网络原条件无解。预算方向最小新预算188元、增加8元、仍最多2次中转；中转方向最少3次、增加1次、仍预算180元。均是模拟替代建议，不能说原条件有解。用户选择后将 query 原样作为下一次输入；未选择前不自动重查。

## 路径与依赖

人工采集的非模拟声明来源增加覆盖检查：status=data_incomplete、reason_codes含DATA_INCOMPLETE，退出码1。它优先报告范围/时效不足；engine_status保留原搜索的found/no_route/unknown_city，route_found说明是否实际找到已导入候选。即使route_found=true仍可ok=false；recommendations/pareto保留真实存在于导入快照的路线，Agent应标记有限范围候选，不宣传全网最优。

coverage包含声明、覆盖原因、检查时刻、整个搜索时间范围和completeness_verified_by_software=false。data_status保留原数据状态（如data_expired/inventory_unknown/data_missing），data_freshness继续给出采集/截止/排除统计。data_source另含authorization_note和verification=IMPORTER_DECLARED_NOT_AUTOMATICALLY_VERIFIED。两类替代附同样coverage，仅使用当前来源，绝不混用模拟网络。模拟模式的原状态协议保持不变。

对应人工模板在项目templates/manual_pilot，完整流程见docs/manual_pilot.md。示例manual_pilot_request.json只是请求参数，不含真实数据库或真实记录；先填模板、validate-data、再用原import-data导入。Skill不会自动生成缺失车次或把UNKNOWN改成AVAILABLE。

项目级脚本沿自身路径寻找含 pyproject.toml 和 src/routepilot/search.py 的目录，并直接导入该目录下的现有引擎。不依赖当前 shell 的工作目录或另一个同名已安装项目。复制到个人技能目录后，用 `--project-root "实际项目目录"` 指定原项目。Skill 包不复制搜索算法、数据库、凭证或虚拟环境。
