# 真实铁路 API 接入准备（尚未启用真实查询）

> 本文保留上一准备阶段的通用 `real` 入口说明。当前聚合ID817已另行实现单区间 `juhe` 入口，并收到用户真实样本；最新配置、额度门控及执行方式以[聚合接入说明](juhe_integration.md)为准。原通用工厂仍不联网。下文“未获得样本”等描述是准备阶段的历史状态。

本阶段仅建立可替换的接口、标准化边界、配置、授权检查和本地验证。**真实业务 API 调用为 0；没有取得 API Key、授权证明或供应商真实响应样本。** 聚合 ID817 是待核实候选，不是已完成的适配器。本项目没有定义它的 URL、参数或字段映射。第五阶段公开资料结论见[数据源验证报告](../reports/第五阶段_真实铁路数据源验证报告_2026-10-19.md)。

## 1. 结构与复用范围

```text
CLI / CodeArts Skill / 未来 API controller
  → RealRailPlanningService.plan(SearchRequest, limits, audience=...)
  → RealDataCollector（缓存前后授权/来源/区间身份校验）
  → PreparedRealRailProvider（实现 RealRailDataProvider / OnDemandDataProvider）
  → SupplierAdapter（供应商映射、未来授权传输）
  → RoutePilot 自有 StandardTopology / StandardIntervalBatch
  → 现有 OnDemandCache / 现有快照 RoutePlanner
```

搜索、Pareto 和无解双方案算法没有改写。`ondemand.plan_acquisition` 只是提取原来的快照规划与 JSON 序列化流程，供两个采集入口共用。原 `mock`、`ondemand`、`sqlite` 行为继续保留。

新包 `src/routepilot/real_data/`：

| 文件 | 职责 |
| --- | --- |
| `config.py` | 非密钥配置、环境变量凭据、安全错误码 |
| `contracts.py` | 内部标准数据、观测时间、数据性质与本地授权声明 |
| `adapters.py` | 供应商接口；目前只有不可调用的 `PendingSupplierAdapter` |
| `provider.py` | 标准数据转换到既有按需协议、区间请求合并、超时及限流 |
| `service.py` | 每请求独立生命周期、缓存来源检查、现有引擎调用、稳定 JSON |

环境工厂固定使用 `PendingSupplierAdapter`。**即使环境变量和本地授权声明填全，也仍返回 `ADAPTER_NOT_READY`，不会发出网络请求。** 将来必须通过代码审查注入已核实的供应商适配器，不能由 Agent 请求 JSON 指定任意类或 URL。

## 2. 当前可执行的入口

在项目根目录运行（未配置时预期 `DATA_INCOMPLETE / REAL_NOT_CONFIGURED`，退出码 2）：

```powershell
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-11-01 --provider real --budget 500 --max-transfers 2 --preference fastest --format text
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-11-01 --provider real --budget 500 --max-transfers 2 --preference fastest --format json
```

Skill 请求（保存为 UTF-8 JSON 文件，例如 `real_request.json`）：

```json
{
  "provider": "real",
  "origin_city": "长沙",
  "destination_city": "北京",
  "departure_date": "2026-11-01",
  "budget": "500.00",
  "max_transfers": 2,
  "preference": "fastest"
}
```

```powershell
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input real_request.json
# 项目随附的同等请求（预期未就绪，不会访问真实接口）
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\real_pending.json
```

脚本仍只输出一个 JSON 对象。禁止在请求中发送 API Key、供应商 URL 或授权状态；这些字段不在白名单中。不要将真实请求改成 `ondemand` 来制造成功，后者始终是四城模拟网络。

原 JSON 字段保持，包括 `schema_version=1`、`request`、`status`、`recommendations`、`pareto`、`alternatives`。真实入口增加 `real_data`：`data_nature`、`authorization_status`、`mapping_version`、`audience`、`mock_fallback=false`。有效响应的每份观测在 `data_freshness.observations[].provenance` 保留供应商、响应追踪 ID、映射版本/依据、本地授权引用/有效期、获取与观测时间、原始有效期及完整性；外层 `valid_until` 是当前策略压缩后的有效期。CLI text 只展示简短来源和授权说明。

## 3. 环境配置约定

当前不需要为测试申请或填写真实 Key。未来由操作者按已核实的供应商文档配置，**项目不猜测真实 URL、配额或 TTL，也没有真实供应商默认值**。

| 环境变量 | 含义 |
| --- | --- |
| `ROUTEPILOT_REAL_SUPPLIER_ID` | 来源编号，小写字母、数字、`_`、`-`，最长64字符 |
| `ROUTEPILOT_REAL_API_URL` | 文档确认的 HTTPS 地址；禁止用户信息、查询串、fragment，禁止在 URL 中放 Key |
| `ROUTEPILOT_REAL_KEY_ENV` | 存储凭据的**环境变量名称**，不是 Key 值 |
| 由上一项指定的环境变量 | Key 值；仅凭据读取器读取，不进入配置对象、JSON、SQLite或日志 |
| `ROUTEPILOT_REAL_QPS` | 正有限请求频率，不得超过本地授权清单中的合同上限 |
| `ROUTEPILOT_REAL_CONCURRENCY` | 正整数并发上限 |
| `ROUTEPILOT_REAL_TIMEOUT_SECONDS` | 单次调用超时 |
| `ROUTEPILOT_REAL_TOTAL_TIMEOUT_SECONDS` | 获取/排队总时限 |
| `ROUTEPILOT_REAL_TOPOLOGY_TTL` | 拓扑缓存秒数 |
| `ROUTEPILOT_REAL_TIMETABLE_TTL` | 时刻表缓存秒数 |
| `ROUTEPILOT_REAL_FARE_TTL` | 票价缓存秒数 |
| `ROUTEPILOT_REAL_INVENTORY_TTL` | 余票缓存秒数，必须短于时刻表 TTL |
| `ROUTEPILOT_REAL_EMPTY_TTL` | 空响应短缓存秒数 |
| `ROUTEPILOT_REAL_AUTH_FILE` | 可选，本地人工核实后的非密钥授权声明 JSON 路径；未配置则 UNCONFIRMED |
| `ROUTEPILOT_REAL_CACHE_DB` | 可选，默认 `data/real/prepared-v1.sqlite`；CLI `--cache-db` / Skill `cache_path` 可覆盖 |

QPS/并发限制同时受既有 SQLite 共享配额门与适配器调用门限制。共享配额门只覆盖使用**同一个 SQLite 文件**的进程；未来部署多个实例/不同缓存库时必须增加集中式配额控制。未来传输层若一次方法调用包含多次 HTTP、重试或分页，必须对每一次真实请求重新执行供应商配额控制；不能用当前组件调用频率冒充供应商 HTTP 配额保证。当前适配层不自动重试，不处理账户、验证码或登录。

授权声明不是法律证明，也不能自动核验文件真实性。必须先取得真实合同/邮件/许可文档，再由操作者录入。允许字段如下（以下**未授权模板**不能用于启用查询）：

```json
{
  "supplier_id": "pending-supplier",
  "status": "UNCONFIRMED",
  "reference": "",
  "valid_from": null,
  "valid_until": null,
  "cities": [],
  "start_date": null,
  "end_date": null,
  "purposes": [],
  "max_qps": 0,
  "max_concurrency": 0
}
```

启用所需状态是 `APPROVED`，必须填写可追溯引用、带时区有效期、城市/日期范围、合同频率和用途 `query`、`route_planning`、`cache`，以及实际展示端的 `display_cli` / `display_agent` / `display_api` / `display_miniapp`。未获准展示到小程序时，不能因 CLI 获准就自动用于小程序。清单拒绝未知字段、重复 JSON 键、Key 字段和异常数值；授权过期/撤销时连缓存也不返回。`SYNTHETIC_TEST_ONLY` 仅限代码中明确注入的合成测试提供器，环境工厂不能启用它。

## 4. 标准化和校验流程

以下字段属于 **RoutePilot 内部契约，不是 ID817 字段名**：

1. `ObservationIdentity`：供应商编号、`REAL_OBSERVED / SYNTHETIC / UNKNOWN`、响应追踪 ID、完整性布尔值。真实入口拒绝合成和未知来源，合成测试入口只能保留模拟标记。`REAL_OBSERVED` 是未来适配器的来源声明，软件格式校验不等于独立认证真实性。
2. `StandardTopology`：有日期范围的可购区间边、车站 ID/名称/城市、明确的有向跨站换乘规则。没有合法拓扑来源时应声明不完整，不能让模型猜测铁路网络或列车。
3. `StandardOffer`：唯一 offer ID（必须含席别/上下车区间身份）、区分运行日期的 run ID、车次、始发运行日、上下车站、完整带时区发到时间、明确席别、CNY 区间票价、三态余票。
4. 分别为时刻表、票价、余票保存 `fetched_at`、`valid_until`，余票还须明确 `observed_at`。到达必须晚于出发；跨日填写次日日期；查询日期按中国时区上车日匹配，不盲目等同于列车始发日。
5. 票价用非负、有限、最多两位小数 `Decimal`。缺失票价保留缺失，不能填0。不相同区间/席别不能混价；不能将相邻区间相加冒充可购通票。缺失余票观测时间即降为 UNKNOWN，UNKNOWN 不进入可行购票快照。
6. 校验车站目录与拓扑完全一致、run ID 对应车次/运行日一致、offer ID 跨时刻/票价/余票组件身份一致；重复冲突拒绝，缓存来源或映射不符则作废。缓存保存 `_real` 来源信封，旧的无来源数据不能当真实缓存使用。
7. 有效期取来源有效期、类型 TTL、本地授权有效期的最早值；余票额外受 `observed_at + inventory_ttl` 限制。重新获取/命中缓存不会刷新观测时间。实际 TTL 仍需合同确认，操作者必须采用合同允许值或更保守值。
8. 只将通过校验且有效、明确 AVAILABLE 的区间交给原引擎。缺失、错误、过期或范围不足返回 DATA_INCOMPLETE；个别有效候选也不能证明全网最优。严重来源/身份冲突清空本次候选，不输出拼接结果。

`AVAILABLE` 仅表示该观测时点的状态，不锁票、不保证购票成功。明确 UNAVAILABLE 与未知/过期分别处理；完整的有限数据集无解也只说明当前范围未找到，不能宣称现实无车。

异常码包括 `REAL_NOT_CONFIGURED`、`NOT_AUTHORIZED`、`PURPOSE_NOT_ALLOWED`、`SCOPE_NOT_ALLOWED`、`MISSING_CREDENTIAL`、`ADAPTER_NOT_READY`、`INVALID_STANDARD_DATA`、`PROVENANCE_MISMATCH`、`SUPPLIER_TIMEOUT`、`SUPPLIER_ERROR`、`SECRET_IN_DATA`。供应商原始异常不直接透传；回显当前凭据的内容禁止写缓存/输出。未来适配器必须遵守同样的无原始凭据日志约定，本边界不能阻止第三方代码自行打印秘密。

无解双方案基于同一次合法获取快照。预算方向只放宽预算，中转方向只放宽中转；不访问 Mock 补齐，不跨来源拼接。数据获取严重失败或未授权时两类候选为空；不制造替代车次。

## 5. 本地测试及未来服务接口

`tests/fixtures/real_contract_synthetic.json` 明确为内部合成契约。车次全部 `SYNTH-`，不是供应商响应样本；测试适配器只在 `tests/real_contract_fixtures.py` 中。正向成功测试始终 `is_simulated=true / data_nature=SYNTHETIC`。负向测试防止其晋升为真实来源，并禁止网络解析/连接。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
# 仅本阶段适配测试
.\.venv\Scripts\python.exe -m pytest -q tests/test_real_data_preparation.py
```

未来服务端调用契约（当前无 FastAPI 依赖、未部署）：

```python
from routepilot.real_data.contracts import Audience
from routepilot.real_data.service import RealRailPlanningService

service = RealRailPlanningService.from_environment()
# request: 已完成严格输入校验的 SearchRequest
# limits: AlternativeLimits；由服务端限定搜索上限
output = await service.plan(request, limits, audience=Audience.API)
# 微信小程序面向最终用户展示时使用 Audience.MINIAPP，并取得相应用途许可。
```

每请求创建提供器并在 finally 中取消/释放任务；返回普通 JSON 可序列化字典。未来 HTTP 层负责鉴权、请求参数验证、用户级配额、服务端固定供应商/路径及 HTTP 状态映射，不应把缓存路径/Key/授权声明开放给小程序用户。长期保存或跨账户共享缓存仍须合同允许；本阶段没有实现分布式配额或自动数据真实性认证。

## 6. 下一步仍需取得的条件

- 向聚合 ID817 等候选供应商核实：具体上车日查询、完整经停/上下车站 ID 与城市映射、所有可购区间和席别的明确票价、始发运行日/跨日语义、余票观测时间和完整性标志是否存在；缺失时不能补猜。
- 正式文档、脱敏真实响应（含空结果/错误/过期/无票）、字段版本和稳定 offer/run ID 规则。收到前不编写具体映射。
- 明确允许自动查询、路线组合、缓存时长、结果再展示、微信小程序/App 商业使用及必要归因的书面条件；确认费用、QPS/并发/日配额和更新频率。
- 取得测试环境和环境变量中的 Key；在已授权范围内，另行实施少量真实查询并与合法人工页面逐项核验。当前测试通过只能证明软件契约闭环，不能证明供应商提供数据足够或真实查询已可用。

此阶段不新增前端、不部署服务器、不编写爬虫、不涉及购票、支付或12306账户操作。
