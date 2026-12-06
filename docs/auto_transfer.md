# 预算控制的自动中转工作流

本阶段复用已有RoutePlanner/Pareto/双方案算法，没有改写核心搜索。新工作流将有来源的候选网络、受限真实区间查询、快照校验和原搜索连接起来。本次开发**不发送任何真实HTTP请求**；所有新增车次组合验证为明确合成数据。

## 模式和命令

项目根目录运行，零真实调用、无需Key的完整演示：

```powershell
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-10-20 --provider transfer-demo --max-api-requests 0 --budget 500 --max-transfers 1 --preference fastest --show-coverage --format text
```

自动发现武汉、郑州。合成网络下，一次中转最快代表为SYNTH-CW→SYNTH-WB，420元、7小时；一次中转较便宜代表为SYNTH-CZ→SYNTH-ZB，380元、7小时30分。允许两次中转时有340元的合成候选；直达合成价650元。这些都不是实际铁路查询结果。

将 `--max-transfers 1` 改为2可查看两次中转；预算500、原最多0次中转可测试双方案，原参数保持，预算方向为650元直达、中转方向保留500元增加至1次。示例值只对当前合成模板成立。

真实模式只生成计划、0请求预览：

```powershell
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-10-20 --provider juhe-auto --max-api-requests 0 --budget 500 --max-transfers 2 --show-coverage --format text
```

**下面由用户手动执行才会尝试最多1次真实请求；本次开发没有执行：**

```powershell
$travelDate = (Get-Date).AddDays(1).ToString('yyyy-MM-dd')
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 $travelDate --provider juhe-auto --allow-live-query --max-api-requests 1 --budget 500 --max-transfers 2 --preference fastest --show-coverage --format text
```

Key仍只从JUHE_API_KEY读取，安全设置方式见[聚合接入说明](juhe_integration.md)。2026-10-19时示例日期有效；之后若过期，由用户明确改为有效日期，不静默改变出行日期。`--format json`输出完整结构；Skill一直JSON。切换输出格式需要在执行前决定，别为看另一格式额外消耗一次查询。

默认预算1次通常只查询直达，不能拼出两段中转。用户明确许可本次N次时，juhe-auto可将预算配置为0～10，顺序执行且不超过N；同日一次中转通常至少需要直达+两段共3个查询，跨日和多候选还可能更多。**不要因为用户允许一次就自动改为3或10。** 账户每日10次的实际剩余量未知，网页/其他终端消耗不在本地计数内。

单请求超时沿用 `JUHE_TIMEOUT_SECONDS`；一轮总时限默认60秒，可通过Python服务接口的 `TransferAcquisitionConfig.total_timeout_seconds`配置，最高300秒。较慢采集可能令早期余票过期，快照会排除并报告，不会延长有效期或自动重查。

旧 `juhe` 单区间仍只允许0/1次；`mock`、`ondemand`、`sqlite`、`real`均保持原含义。新增模式不读写导入库或响应缓存，不把Mock接到真实模式中。

## 现有能力与新增连接点

| 能力 | 复用或新增 |
| --- | --- |
| 时刻依赖、预算、跨日、多站、Pareto、两次中转、双方案 | 复用原搜索与RoutePlanner |
| Juhe区间解析、HTTPS、单次超时、不重试、席别/余票 | 复用JuheRailProvider，每个计划项只建立一个单次提供器 |
| 有来源候选、排序/去重/截取 | 新增transfer_candidates |
| 多区间/日期计划、共享HTTP预算、统计、失败停止、覆盖语义 | 新增transfer_acquisition |
| 标准观察数据转有效原子票快照 | 新增调度合并；价格仅由实际区间票报价组成 |
| 零联网可重复测试 | 新增transfer_demo合成日循环网络，不包含HTTP或凭据读取 |
| CLI/Skill/中文 | 新增模式与候选/覆盖参数，原参数兼容 |

原全网OnDemandCollector会遍历各区间的时刻/票价/余票组件，并启用专用缓存；不直接用于juhe-auto，避免一轮执行过多HTTP及未经确认的持久缓存。新层直接复用一次HTTP包含所有组件的JuheRailProvider，最后仍调用同一个快照规划器。

## 候选与计划

默认仅是长沙、武汉、郑州、北京的**人工配置候选通道**。边是搜索启发，不能解释为已核实的铁路连线、可购通票或某日有车；站点名称/编码参考既有官方静态清单及本地映射，和车次证据严格分开。真实模式的默认拓扑complete=false，城市全站覆盖也未获确认。

候选按最少拓扑跳数、配置枢纽顺序、连接度、城市名稳定排序。默认最多4城，`--max-candidates 0～20`可调整；截取有CANDIDATE_LIMIT，不能说全局最优。区间边复用旧NetworkTopology的有限步数walk逻辑，保留城市回访，不靠大模型猜中转站。

计划先查原日期直达，再优先候选的两段、其他候选边，然后后续上车日期。对完整有限行程日期范围生成去重计划，包括跨日后续列车；默认最多8天、300个逻辑计划项，超出明确QUERY_PLAN_LIMIT，不把截断当完整。实际HTTP仍只允许用户预算内的前N项，未执行的不是无车。

为保留原独立中转放宽能力，候选范围使用原最大中转数与替代最大中转上限的较大值；这不会放宽原查询，原引擎仍分别执行两种请求。费用和精确时间窗口在最终搜索时执行，不提前以原预算过滤昂贵区间，也不把首发窗口错误应用到第二天连接列车。

可用 `--topology-file` 显式配置本地JSON：

```json
{
  "source": "操作者维护的候选线索；不是当日车次证明",
  "is_simulated": false,
  "priority": ["武汉"],
  "network": {
    "cities": ["长沙", "武汉", "北京"],
    "edges": [["长沙", "北京"], ["长沙", "武汉"], ["武汉", "北京"]],
    "start_date": "2026-10-01",
    "end_date": "2026-11-30",
    "complete": false,
    "version": "operator-hints-v1"
  },
  "stations": [
    {"id": "juhe:CSQ", "name": "长沙", "city": "长沙"},
    {"id": "juhe:WHN", "name": "武汉", "city": "武汉"},
    {"id": "juhe:BXP", "name": "北京西", "city": "北京"}
  ],
  "transfers": []
}
```

这是格式示例，不是完整城市清单。跨站规则需要from_station_id、to_station_id、minimum_minutes及source；跨站时间必须正数、同城且不能重复。未列规则的跨站不会连接；同站继续使用用户最短换乘和已配置更大值。未声明/未验证的交通时间不能由模型填0。真实模式拒绝is_simulated=true的拓扑；操作者提供的来源声明不等于软件认证。

## 来源、时间和错误

每个已取区间验证供应商ID、REAL_OBSERVED/SYNTHETIC、原查询城市/日期及完整车站目录。真实模式拒绝合成记录，离线模式拒绝非合成记录。票价缺失、余票UNKNOWN/UNAVAILABLE不进入可购快照。快照完成时再次检查各组件有效期，过期不刷新、不重试、不缓存兜底。

同车次不同上下车区间分别保留。Juhe缺少全局运行日/别名时，同编号区间保守使用相同内部运行组，以阻止将同车连续票段误算为中转或推算通票；要在车上连续乘坐，需要实际返回的对应通票区间。该保守处理也可能排除隔日同编号的真正换车方案，因此必须标RUN_IDENTITY_UNKNOWN，不能保证完整最优。车次别名/途中变号仍需要供应商完整运行身份进一步核验。

查询失败、额度受限、未查与空结果独立记录。额度/频率/权限、凭据、超时等错误会停止后续计划，不把剩余预算耗尽。错误消息不透传原始异常或Key。`supplier_call.external_calls_attempted`为传输尝试计数，不保证对应扣费次数。

## 输出语义

- ROUTES_FOUND_WITHIN_SCOPE：在已声明并已查询的有限范围内有解。
- NO_MATCH_WITHIN_QUERIED_SCOPE：有限已查范围内无符合约束路线；不代表全国或现实无车。
- INSUFFICIENT_DATA：未查、失败、过期或覆盖不足，尚不能判断。
- PARTIAL_ROUTES_FOUND：找到有效候选，仍有缺口，展示候选并明确不能保证最优。

JSON保留原recommendations、pareto、alternatives，新增coverage_state、query_plan及供应商统计。计划项区分SUCCESS_WITH_DATA、EMPTY_RESULT、PARTIAL_RESPONSE、FAILED、NOT_QUERIED_*。text默认只汇总，`--show-coverage`最多展开25项，完整明细在JSON，不输出缓存对象或原始供应商报文。

两类替代只使用本次有效快照，预算方向保持原中转上限，中转方向保持原预算。数据不足时找不到某方向应标尚不能确认，不应伪装现实无解；找到时仅是已取范围内的候选，不保证全网最小。替代请求默认allow_live_query=false，再次查询需要新一次明确许可。

## Skill

刷新项目级Skill。零调用请求见 `examples/transfer_demo.json`；真实模式预览见 `examples/juhe_auto_preview.json`，两者都不会联网。脚本仍 `plan_route.py --input 请求.json`，不向脚本传CLI参数。

零调用提示词：

> 使用RoutePilot，provider=transfer-demo，模拟规划2026年10月20日长沙到北京，预算500元，最多1次中转，最快优先；max_api_requests=0。自动发现候选，不让我指定中转城市，明确标注全部为合成测试数据。

真实提示词（这代表未来执行的用户许可，本次开发不执行）：

> 使用RoutePilot，provider=juhe-auto，规划2026年10月20日长沙到北京，预算500元，最多2次中转，最快优先。我明确允许本次最多1次真实请求；其余计划不要执行，展示未查区间和覆盖不足，不重试、不用Mock补齐。

## 全国范围仍缺少的条件

需要有合法来源并可维护的全国可购区间/历史经停拓扑、完整站点城市映射、全局运行日及车次别名/经停顺序、足够的当日区间席别票价/余票、明确跨站交通与缓冲时间，以及供应商查询/缓存/商业再展示许可。还需要更充足配额或正式多区间接口、账号级/跨进程额度协调和更新策略。当前每天10次不支持盲目穷举全国，不会因静态候选多就自动耗尽额度。
