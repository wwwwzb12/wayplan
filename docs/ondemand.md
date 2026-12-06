# RoutePilot 按需数据获取操作与适配说明

真实 API 的接口、配置及授权边界已另行准备，见[真实数据接入准备指南](real_data_preparation.md)。新增 `provider=real` 当前只返回未就绪状态，尚无供应商传输与字段映射；本文 `provider=ondemand` 继续保持四城模拟语义，不能当真实来源。

本阶段完成的是可运行的获取架构和本地Mock闭环。**没有真实铁路API、真实余票或新增授权。** 已阅读现有[数据接入调研报告](../reports/真实铁路数据接入可行性调研报告.md)，其中授权、限额、缓存/再展示权等待确认事项继续有效；本次没有重新作外部商务核实。

## 运行

在项目根目录使用现有环境，无新增运行时依赖：

```powershell
# 中文终端结果，默认模式（也可省略 --format text）
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-11-01 --provider ondemand --cache-db data\ondemand\mock-v1.sqlite --budget 500 --max-transfers 2 --preference fastest --format text

# 完整JSON，供机器读取；原 --json 完全兼容
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-11-01 --provider ondemand --cache-db data\ondemand\mock-v1.sqlite --budget 500 --max-transfers 2 --preference fastest --format json

# Skill入口继续只输出JSON，不接受 --format
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\ondemand_mock.json

# 无解双方案演示：原预算300、最多0次中转保持不变；两方向独立。
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-11-01 --provider ondemand --budget 300 --max-transfers 0 --format text
```

路线查询CLI默认text；`--format json` 与原 `--json` 输出同一完整JSON结构，不加入中文标题。两种参数互斥，避免格式意图冲突。成功退出码0，原条件无解或DATA_INCOMPLETE为1，输入/程序错误为2；JSON错误结果或stderr提示需配合退出码读取。Skill stdout始终为一个JSON对象，退出码非零也应读取结果，不能把新的CLI格式参数传给Skill脚本。CLI默认数据提供器仍为旧mock；Agent按需规划填写 `provider=ondemand`，不要求用户准备CSV。原数据导入、校验、状态命令保持原JSON输出，不改默认契约。

text展示查询条件、来源类别、查询/数据检查时刻、数据完整性、首选及其他候选。每段显示车次、车站、跨日完整日期、席别/价格/余票观测；缺少席别显示“未提供”。同车连续乘坐不计换乘，跨站显示明确时间要求。首选根据原偏好选择，重复推荐合并，最多展开3条不同路线，其余候选数量会提示，完整内容用JSON查看。双方案分开展示原/新约束、放宽幅度、配置上限和完整车次，不把替代成功当作原条件成功。

缓存的observations列表、内部搜索计数和对象结构只保留在JSON，普通文本不展开。DATA_INCOMPLETE显示具体原因（如超时、范围外城市、未知余票、过期），即使有候选也说明覆盖不足。程序运行失败显示明确中文提示，不给出虚构方案；参数错误仍可通过帮助信息修正。

PowerShell输出与重定向均采用UTF-8；使用中文段落和缩进而非固定宽度表格，按终端显示列数折行（中文按双宽计算），不依赖ANSI彩色功能。需要保存文本时可使用 `... --format text | Out-File -Encoding utf8 route.txt`；保存机器结果使用 `... --format json | Out-File -Encoding utf8 route.json`，前面的 `...` 替换为上面的完整查询命令。旧版PowerShell读取文件时也明确指定 `Get-Content -Encoding utf8`。查询结果不锁票，Mock的“可用”也只是模拟观测。

如果Windows PowerShell 5.1的原生程序管道仍出现乱码，先将当前会话的管道编码与Python的UTF-8输出对齐，再执行上面的查询命令（不修改系统设置或用户配置文件）：

```powershell
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
```

按需默认缓存为 `data/ondemand/mock-v1.sqlite`。CLI `--cache-db` 相对当前目录，Skill `cache_path` 相对项目根目录；不要指定原导入库。独立SQLite缓存只接受自身od_*表，发现其他业务表会拒绝写入。原 `import-data`、`validate-data`、`--provider sqlite --db ... --source-id ...` 和 `--provider mock` 保持原用法，按需结果不会写入或补齐人工真实数据。

## 获取与规划流程

1. `OnDemandDataProvider` 声明来源、缓存命名空间、授权依据及允许的频率/并发上限；异步提供 `get_topology` 和按起点城市、终点城市、具体上车日期及类型的 `query_trains`。
2. 从提供器获得带日期范围和完整性声明的拓扑、车站/城市映射、明确的同城定向换乘规则。拓扑边表示一次乘车可购买的区间，不能把相邻铁轨或经停站边当作一次中转。真实适配器必须提供完整的可购OD覆盖或安全的候选超集；OSM轨道图本身不能证明这种覆盖。
3. 动态可达性计算找出所有不超过配置乘车次数的路径所需区间，包含直达、一次、两次中转，也覆盖默认中转替代上限4次（可配置最高6次）。保留重复城市的有界路径，不按价格、城市名气或猜测时刻剪枝。Mock拓扑由原模拟网络的连续同车区间推导，仅声明长沙、武汉、郑州、北京四城，未声明全国覆盖。
4. 对候选区间按上车当地日期获取时刻表、区间票价和余票，日期从首次出发日至既有最长行程时域末日，后续上车可跨日/跨年。Mock包含前一日始发且本日中途上车的列车。默认最多8个日期、600个区间/日期/类型请求，超限返回QUERY_LIMIT，不截取数据后冒充完整搜索。
5. 校验编号唯一、时区、到达晚于出发、上车日期/城市、席别关联、金额、来源与有效期。时刻、报价和余票ID集合不一致则记录覆盖不足并清除该区间组件缓存，下次重新获取；不拼凑相邻区间的真实通票价或余票。Mock原本采用的加和票价仅在Mock适配器内部构造模拟通票。
6. 只有明确AVAILABLE且所有依赖仍有效的区间进入不可变Timetable票区间快照。UNKNOWN不等于有票；UNAVAILABLE不加入路线，但与UNKNOWN统计分开。跨站必须有来源明确的换乘时间；同车连续乘坐用提供器返回的直通OD票表示。
7. 原有RoutePlanner与RouteSearchEngine处理快照，保持预算、时间窗、换乘缓冲和最长行程。原条件无解才执行预算/中转两个独立替代搜索；只使用本次快照，不能切回旧模拟数据补齐。为保持快照一致，本阶段一次预取包含中转替代上限的候选区间；这可能比按阶段增量拉取请求更多。

搜索器 `search.py`、Pareto `optimization.py`、双方案规划器 `planning.py` 均未修改。

## 缓存与频率

| 类型 | 本地默认TTL上限 | 说明 |
| --- | --- | --- |
| 拓扑、车站、城市映射、换乘规则 | 7天 | 仍受来源日期范围与更短有效期约束 |
| 具体日期时刻表 | 24小时 | 不等于运行变更不会发生 |
| 区间票价 | 6小时 | 必须与区间/席别ID匹配 |
| 余票 | 45秒 | 模拟测试策略，不是实时或可售承诺 |
| 空查询 | 15秒 | 限制负缓存寿命，完整性仍须声明 |

有效期取来源有效期与本地TTL中较早者；缓存命中不更新获取时刻，不延长有效期。更短的新配置也作用于既有缓存。部分响应不缓存，错误不缓存；过期记录刷新失败时不回退使用。SQLite保留source_id、namespace、query_key、kind、fetched_at、valid_until和响应JSON，便于检查来源与观察时刻；它不与原导入表混用。缓存命名空间另加simulated/real前缀，即使未来适配器误复用来源ID，也不把模拟缓存读成真实数据。

进程内single-flight合并并发相同查询，共用缓存库的进程/collector通过SQLite查询租约去重。来源级SQLite配额门控制实际请求起始间隔和在途数量，实际并发取配置与提供方上限较小值；不自动重试或爆发补发。默认单次提供器调用5秒、总获取30秒，超时会取消待完成任务并释放租约。不同缓存文件不会共享配额；同一授权账号须使用统一缓存和统一出口。未来多机部署需要服务商认可的共享限流器，不能各自使用独立缓存叠加额度。

适配器必须使用支持取消的异步传输并设置自身传输超时；吞掉取消、脱离监管的线程或后台请求不符合接口契约。SQLite等待和Python计算不是硬实时抢占机制，当前Mock的并发测试不构成真实供应商性能SLA。

Python调用方可以传 `AcquisitionConfig(...)` 设置TTL、concurrency、timeout_seconds、total_timeout_seconds、max_days、max_queries。必须为正数/有效整数，余票TTL须短于时刻表。真实提供方的更严格有效期、频率及并发约束始终优先。当前不允许用户输入任意URL或动态加载未经审查的API适配器。

## 状态与边界

`status=data_incomplete` 对应业务状态DATA_INCOMPLETE；`acquisition.status=DATA_INCOMPLETE`、reason_codes和issues区分TOPOLOGY_FAILED/INCOMPLETE、QUERY_FAILED/TIMEOUT、ACQUISITION_TIMEOUT、QUERY_LIMIT、INVALID_INTERVAL、INCONSISTENT_QUOTES、DATA_EXPIRED、INVENTORY_UNKNOWN、CACHE_ERROR等。

engine_status保留原算法结果，route_found区分是否已找到有效快照内候选。即使已有候选，覆盖不足时ok仍为false，不能宣称全国最优或最小放宽。无有效候选不等于现实无车；观察到部分或全部UNAVAILABLE也只描述所查区间及观测时刻，不证明全国没有可购车票。来源声明完整也只是有限数据范围，不是软件核实的全国事实。

各方向替代附data_status、新鲜度和来源。数据不足时没有候选的方向返回data_incomplete；已有候选明确标注尚不能证明最小放宽。查询结果不锁票，使用者应在购票前通过合法渠道重新确认。

## 将来接入明确授权API

实现同一Protocol即可复用缓存与现有算法，不改搜索器。先确认授权主体、上游权利、规划/展示/缓存用途、费用、QPS/并发、更新频率、日期覆盖、完整性和商业使用条件，填入ProviderPolicy；这里只记录声明，不能自动认证授权真实性。再实现完整日期/时区和站点映射、可购OD时刻、每席别明确票价、三态余票、各批获取/失效时刻。以合同允许的更新周期设置更短TTL并测试失效/取消/限流。

当前没有实现或启用任何网络适配器，没有付费调用、12306内部接口、验证码/登录绕过或爬虫。仍然缺少获准使用的真实运行日期、车次与完整可购OD覆盖、席别区间价、余票更新SLA及城市拓扑数据。

## CodeArts测试提示词

> 调用项目级 routepilot Skill，使用按需模拟数据规划2026年11月1日长沙到北京，预算500元、最多2次中转、优先总耗时。不要要求我提前录入CSV，展示来源、新鲜度和完整换乘信息。

> 同一天长沙到北京，按需模拟模式，预算300元、最多0次中转。原条件无解时，在同一次回复展示提高预算和增加中转两个独立方向，包含放宽幅度，保持其他约束。

> 按需查询广州到北京。超出当前覆盖时报告DATA_INCOMPLETE，不更换数据源补齐，不声称现实无车。

更新文件后在已安装CodeArts插件中重新加载项目技能/会话；原项目目录和脚本不变。若使用ZIP导入，重新运行 `python -m scripts.package_routepilot_skill` 后导入dist/routepilot-skill.zip，运行时仍需原RoutePilot项目和Python环境。本次只验证本地脚本，没有代操作插件界面或核实新的平台规范。
