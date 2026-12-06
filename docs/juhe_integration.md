# 聚合数据ID817单区间接入说明

本次实现了实际HTTPS传输与字段解析，使用用户提供的真实响应离线验证；**本次开发真实业务API调用为0，没有读取或使用真实Key执行查询**。网络端到端及账号权限仍待用户明确允许一次调用后核验。不是12306官方直连，不提供购票、抢票、支付或账户操作。

## 1. 文档依据与当前边界

官方依据：[ID817文档](https://www.juhe.cn/docs/api/id/817)。已核实查询地址 `https://apis.juhe.cn/fapigw/train/query`，GET/POST，表单Content-Type，JSON返回。实现采用POST、`application/x-www-form-urlencoded; charset=utf-8`，Key在正文，TLS证书及主机名校验开启；不复制示例中的跳过证书校验做法，不重试、不跟随重定向。

请求使用 `search_type=1`、`departure_station`、`arrival_station`、`date`、`enable_booking=2`。最后一项只是“所有班次”筛选，绝不是预订操作。可选 `filter` 和 `departure_time_range` 不传，取得区间内完整返回后用原引擎执行精确出发窗口、预算、最长耗时等约束，避免供应商粗粒度筛选改变请求。

文档称15天内，本地保守采用中国时区今天至第14天；超出或已过时拒绝且不联网，不擅自更换日期。站名可能返回多个车站，但文档没有保证全市站对的完整性，也未提供全国自动中转所需网络数据。因此结果只称“本次返回范围内的直达候选”；`DATA_INCOMPLETE`与`route_found=true`可以同时存在。

## 2. Windows PowerShell设置Key

在项目根目录、准备亲自允许一次真实查询时，在当前终端安全输入：

```powershell
$juheSecret = Read-Host '请输入聚合ID817 API Key（不回显）' -AsSecureString
$env:JUHE_API_KEY = [System.Net.NetworkCredential]::new('', $juheSecret).Password
Remove-Variable juheSecret
```

Key只从环境变量读取，不写Python、JSON、.env、日志或测试报告。不需要将Key发给Agent。环境变量仅保留在当前进程及其后续子进程；CodeArts使用的终端/扩展进程需要能继承它，不要通过聊天传递Key。如果扩展没有继承，可让Agent使用已设置该变量的项目终端执行。

可选配置（不填使用默认）：

| 环境变量 | 默认及作用 |
| --- | --- |
| `JUHE_TIMEOUT_SECONDS` | 15秒，允许正有限数，最高60；连接/读超时及响应体读取期限 |
| `JUHE_SNAPSHOT_TTL_SECONDS` | 30秒，范围1～60；仅本次内存快照的保守期限，不是供应商承诺的有效期 |
| `JUHE_STATIONS_FILE` | 可选，本地官方格式静态站点清单路径；未配置使用经核实的长沙/青岛8站子集 |

站点清单来源是[官方文档链接的公开JSON](https://juhe.oss-cn-hangzhou.aliyuncs.com/api_file/817/all_train_stations.json)，字段包括编码、站名和城市。本阶段仅内置必要小子集，未自动下载全量清单、未将其当成全国车次拓扑。其他城市由操作者合法取得本地清单后显式配置；未知站码/名称/城市不猜测、不用Mock映射。

## 3. 一条命令查询

**下一条命令会尝试一次真实API请求；由用户亲自执行表示明确允许本次最多1次调用。开发者本次没有执行它。**

```powershell
$travelDate = (Get-Date).AddDays(1).ToString('yyyy-MM-dd')
.\.venv\Scripts\python.exe -m routepilot 长沙 青岛 $travelDate --provider juhe --allow-live-query --max-api-requests 1 --budget 500 --max-transfers 2 --preference fastest --format text
```

以上仅适用于用户主动选择明天的例子；已有明确出行日时必须保留用户日期，不在Agent中静默改期。旧示例中的2026-10-20是历史日期，不能照抄为当前真实查询。等价写法：

```powershell
.\.venv\Scripts\python.exe -m routepilot 长沙 青岛 ((Get-Date).AddDays(1).ToString('yyyy-MM-dd')) --provider juhe --allow-live-query --max-api-requests 1 --budget 500 --max-transfers 2 --preference fastest --format text
```

`--format json`输出完整机器JSON，`--json`旧别名保持。不要为查看另一格式重新查询消耗一次额度；需要时从同一JSON结果调用 `presentation.render_text`。CLI退出码2表示错误/尚未确认；有效但覆盖不完整为1，不能只凭非零码把成功返回的直达候选丢弃。应同时读取 `supplier_call.status`、`error`、`route_found` 和 `status`。

不允许调用的安全预检：省略 `--allow-live-query` 或设置 `--max-api-requests 0`，返回 `LIVE_CONFIRMATION_REQUIRED` 或 `CALL_LIMIT`。0请求上限可用于禁止发送；不会偷偷尝试连接。juhe不接受 `--cache-db`、`--db`、`--source-id`、`--as-of`。

## 4. 免费额度保护及许可

- 每次计划创建独立提供器，最多1次供应商请求；同一提供器即使并发调用也不能追加。
- 不自动搜索中转城市，不分页、重试、轮询或补查日期；失败也可能被计费，必须显示尝试次数和供应商错误码。
- 同进程HTTPS传输串行、至少间隔2秒。不同进程或未来不同服务器实例需集中配额控制，当前门控不能替代账号级限额。
- 用户目前每天10次，但本地无法知道网页测试或其他调用的消耗。`remaining_account_quota=null`，以供应商控制台为准，不假装剩余10次。
- 10012/10013映射额度限制，10011映射频率限制；权限/业务失败分别报告，不隐藏为“没有车”。HTTP 429不重试；重定向不跟随。10012不一定特指免费日额度，不能解释成已确认余额为0。
- 持久化响应缓存关闭。新juhe服务不读写原OnDemandCache或导入库；不因已有SQLite功能自动开启数据存储。
- 当前仅按用户明确请求在本地终端/CodeArts私有会话返回查询结果。公开再展示、商业微信小程序/App、长期缓存许可仍未确认，没有启动公开API或前端；不得直接上线。将来必须先核实合同条件。

## 5. 解析与搜索规则

本地真实样本：`tests/fixtures/juhe/changsha_qingdao_success.json`，由用户提供，保留原样；旁边的manifest注明原请求日期/采集时刻未知。它包含8条区间、32条席别报价，不能把离线测试日期当作其真实请求日期，也不能当成当前余票。

接口中实际站名/编码用于映射城市，不通过去掉“南/北/东/西”等字猜城市。同车次不同上下车区间和不同席别均独立标识；相同记录去重，冲突记录排除并标不完整。区间价直接使用price，**不再次乘discount**，也不把分段票价相加构造不存在的通票。

发到时刻按查询的上车日解释，使用duration计算完整到达日期，再核对返回到达时分。一日以上历时、连续两次跨零点均支持；缺失/矛盾历时不根据钟点大小补猜。接口未提供列车始发运行日，标准模型保留None；内部run ID只用于当前上车区间，不声称是全国可拼接的完整运行标识。原全网准备提供器仍拒绝未知始发日，防止此类记录被误用于全网拼接。

每个席别分别转换三态余票：有或正整数且班次Y为AVAILABLE；无/0为UNAVAILABLE；班次N不作为可购；缺失、候补、异常或未知班次标记不能按有票处理。缺失票价保留未知，不填0。所有报价可在 `interval_quotes` 核对，只有有效、明确有票并满足约束的报价进入原引擎。

接口没有源端观测时间/有效期，因此保留 `provider_observed_at=null / provider_valid_until=null`，记录本地获取时间及短有效期，不能称铁路官方实时保证。来源是聚合数据ID817。真实网络响应、合成数据和离线真实样本回放分别标识，真实模式不回退Mock。

优化复用原RoutePlanner及Pareto：最快、最便宜、均衡。当前未实现席别舒适度偏好，同价同耗时的席别可能只保留一个Pareto代表；务必展示所选席别，尤其是无座，不能误标为坐席。

原条件无解时：预算方向仅基于本次报价寻找最小增加，保留原中转数；中转方向保持预算，但由于没有中转区间，一般为DATA_INCOMPLETE。不会为双方案再发API请求，也不宣称已证明全国最小放宽。

## 6. CodeArts调用

刷新/重新加载项目Skill，或重新导入生成的便携Skill ZIP。新包内嵌原引擎运行时，原项目优先；独立安装可回退内嵌引擎，不包含真实响应、站点目录或Key。旧包没有该运行时，需原项目。

随附 `examples/juhe_direct.json` 默认 `allow_live_query=false`，可用于检查无调用门控。用户明确确认本次最多1次后，实际请求示例：

```json
{
  "provider": "juhe",
  "origin_city": "长沙",
  "destination_city": "青岛",
  "departure_date": "YYYY-MM-DD",
  "budget": "500.00",
  "max_transfers": 2,
  "preference": "fastest",
  "allow_live_query": true,
  "max_api_requests": 1
}
```

保存为UTF-8请求文件，再运行 `plan_route.py --input 文件.json`。Key不在文件中，脚本始终只输出一个JSON对象，不接受CLI的 `--provider` / `--format` 参数。真实执行前需要本次允许；仅申请过接口或设置过Key不能自动表示确认。

可复制提示词（**这是用户对未来一次真实执行的确认，不是本次离线开发授权**）：

> 使用项目级routepilot Skill，provider=juhe。查询2026年10月20日长沙到青岛，预算500元，最多2次中转，最快优先。我明确允许本次最多消耗1次聚合API请求。不要重试、不要追加中转查询，不用Mock补齐；说明返回覆盖、席别和余票。若日期不在可查询范围，请说明并等待我选日期，不自动改期。

展示既有JSON字段，新增 `supplier_call`、`interval_quotes`、`budget_filter`；部分覆盖状态不能遮蔽已返回的有效直达候选。错误码、无票、未知和空结果必须区分。

## 7. 可插拔结构与后续工作

`rail_http.py` 是可注入的通用HTTPS表单传输；`juhe.py`包含供应商配置、映射、JuheRailProvider；`juhe_stations.py`提供官方站点映射；`single_interval.py`定义供应商无关的 `SingleIntervalDataProvider` 及规划服务。未来ApiHz提供器实现同一单区间端口并返回标准观察数据即可，核心算法和CLI JSON序列化无需重写。

没有强行使用全网OnDemandCollector，因为它会枚举多个区间/日期并使用持久缓存，与本阶段单次额度和缓存许可不符。旧 `real` 准备层、mock、ondemand、CSV/JSON导入和SQLite模式均保留。

后续仍需：用户批准一次真实联调；完整站点清单的运维更新；供应商对城市查询覆盖及时间语义的进一步确认；源端新鲜度信息；正式缓存/公开再展示许可；经确认的多区间请求预算、跨进程额度和用户确认流程。全国自动中转、经停完整运行拼接和公开小程序服务未在本阶段启用。
