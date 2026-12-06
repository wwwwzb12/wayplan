# RoutePilot · 铁路路线搜索、本地数据、按需获取与 CodeArts Skill

可在本地运行的 Python 3.11+ 项目。输入出发城市、目的城市、出发日期和偏好，自动搜索直达、一次中转和两次中转，输出最快、最便宜、综合均衡方案及 Pareto 可行代表集合。

**内置Mock网络和合成样例均为模拟数据。** 用户提供的 `tests/fixtures/juhe/changsha_qingdao_success.json` 是历史真实响应，原查询日期/采集时刻未知，仅离线验证字段，不能当当前余票。本项目已实现聚合ID817真实单区间HTTP适配，未在本次开发中发出业务请求，未直连12306官方接口。CSV/JSON本地导入继续保留；来源真实性和许可仍需核实。

原有模拟网络、搜索、Pareto 策略及命令保持兼容。运行时仍仅依赖标准库；新增授权HTTPS查询，不包含爬虫、前端或云服务。

## Windows 个人版

使用 `python -m scripts.package_personal` 生成本地个人包。解压后双击 `启动RoutePilot.cmd`，直接填写城市、乘车日、预算和偏好，无需登录码道。默认离线模拟；真实查询须逐次确认，每次最多调用一次聚合接口。详见[个人版使用说明](docs/personal.md)。

## 当前交付状态与比赛复现（2026-11-04）

核心算法、真实供应商适配、自动中转和Skill本地链路已完成；本阶段只补交付可复现性，不扩大真实API调用。比赛操作、作品说明、材料清单及剩余待验收项见[提交指南](docs/submission.md)。当前目录没有Git仓库，尚未上传或提交到平台。
本次完整工作区回归**668项通过**（原648+7项交付+13项便携Skill测试），Ruff通过，mypy覆盖36个源文件通过；另对排除私有样本的实际解压包独立验收。可复制的[申报文案与三分钟演示讲稿](docs/competition_application.md)、[小红书文案草稿](docs/xiaohongshu_draft.md)已备妥；[官方上传入口及规则核验](docs/competition_rules_checked.md)已整理，参赛身份和动态赛事要求仍待确认。
实际解压提交包公共回归**595项通过**，仅明确排除73项依赖私有真实样本的专项；所有此次演示为0真实HTTP。完整结果与材料目录见[比赛提交准备报告](reports/比赛提交准备报告_2026-11-04.md)。

```powershell
# 无需Key，默认以中国本地明天作为合成日期，四例均为模拟数据、0真实HTTP
.\.venv\Scripts\python.exe scripts/demo_routepilot.py --format text --output-dir reports/demo
# 生成本地源码包、Skill包及SHA256；不会上传
.\.venv\Scripts\python.exe -m scripts.prepare_submission
```

默认源码包不含私有真实响应、供应商37站清单、真实录入/缓存和运行日志。私有样本专项不属于公共包可复现范围，公共回归命令与完整工作区验收需分开看。新便携Skill包内嵌原引擎运行时，离开源码目录时可后备导入；旧Skill包未包含引擎，不应混用。
开发工具依赖补充在`requirements-dev.txt`和`.[dev]`，运行时标准库零依赖保持不变。以下较早日期的验收数字与报告保留为历史记录。

## 最新完整验收（2026-10-20）

全量**648项pytest通过**（原636+新增12），Ruff与mypy通过，本次真实HTTP为0。修复不完整空响应的状态判断及自动采集供应商错误码摘要；核心搜索/Pareto/双方案文件未改。
调用链、边界场景、实际输出、尚未完成项和三个CodeArts自然语言指令见[完整功能验收报告](reports/完整功能验收报告_2026-10-20.md)。平台自然语言/UI加载仍需人工验收，离线通过不代表全国真实数据已覆盖。

## CodeArts联调与比赛演示

三个零HTTP案例：直达、自动一次中转、预算不足独立双方案；具体命令、自然语言提示词和预期结果见[比赛演示指南](.codeartsdoer/skills/routepilot/references/rehearsal.md)。全部为合成测试数据，不代表真实车次或票价。
本阶段全量**636项pytest通过**（原619+新增17），Ruff与mypy通过，实际演示0真实HTTP；修改清单、输出证据和平台待验收项见[CodeArts联调报告](reports/CodeArts联调与比赛演示报告_2026-10-19.md)。
Skill脚本默认JSON兼容不变；人类终端可显式加`--format text`。中文输出先推荐路线、票价/耗时/换乘等待与理由，再列覆盖和调用统计。
综合理由严格采用既有Pareto集合内票价45%+耗时45%+中转数10%的min-max归一化评分，不由Agent判断舒适度。静态拓扑不证明当日有车；覆盖不足不称全国最优。

```powershell
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\demo_transfer.json --format text
```

## 自动中转与共享请求预算

新增 `juhe-auto`：自动从有来源的本地候选网络发现中转城市、生成跨日区间计划，在用户明确的HTTP预算内复用JuheRailProvider，再调用原Pareto/双方案引擎。默认最多1次，超出部分标记未查询；不把缺失当无解，不用Mock补齐，不启用持久响应缓存。当前默认只是四城候选通道，不是全国已验证拓扑；1次通常只能取得直达，无法保证拼出中转。

新增 `transfer-demo` 提供零联网完整演示，所有车次/价格/余票均明确为合成测试数据：

```powershell
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-10-20 --provider transfer-demo --max-api-requests 0 --budget 500 --max-transfers 1 --preference fastest --show-coverage --format text
```

使用 `--format json`保留完整查询计划。真实最多1次命令、Skill请求、候选来源、覆盖四种状态及全国能力缺口见[自动中转说明](docs/auto_transfer.md)。本次开发不执行真实HTTP；旧juhe单区间和其他模式保留，搜索算法未改写。

本阶段全量验证：**619 passed in 154.67s**（原582项+新增37项），Ruff、mypy通过。实际合成演示和真实0预算预览均为0次HTTP；文件清单和证据见[自动中转开发报告](reports/自动中转工作流开发报告_2026-10-19.md)。具体中转车次示例全部为合成数据，不代表已查询真实全段。

## 聚合ID817真实单区间查询

`--provider juhe`复用既有搜索和优化器；Key仅通过 `JUHE_API_KEY`。默认不联网，用户明确确认本次最多1次请求后使用 `--allow-live-query --max-api-requests 1`；不重试、不追加中转查询、不写响应缓存。城市全站/中转覆盖不足时显示DATA_INCOMPLETE，同时展示已有有效直达候选。旧 `real` 仍是原来的通用准备入口，与juhe不同。

```powershell
# 安全预检：无真实调用。这里用户主动选择中国本地明天，不能替换其已指定日期
$travelDate = (Get-Date).AddDays(1).ToString('yyyy-MM-dd')
.\.venv\Scripts\python.exe -m routepilot 长沙 青岛 $travelDate --provider juhe --budget 500 --max-transfers 2 --preference fastest --format text
```

Key安全设置、**实际会调用一次API的命令**、有效日期、CodeArts确认流程、数据/许可边界见[聚合接入说明](docs/juhe_integration.md)。开发测试使用用户样本离线回放和明确标注的合成边界数据，不消耗真实额度。当前内置站点映射为长沙/青岛8站，其他城市需合法本地清单，不能自动用Mock补齐。

本阶段验证：**582 passed in 163.92s**（原509项 + 聚合专项73项），Ruff、mypy通过。新增/修改清单、离线证据及剩余条件见[聚合接入开发报告](reports/聚合ID817接入开发报告_2026-10-19.md)。真实网络联调仍需用户本次确认；代码完成不等于已验证线上账号可用。

## 真实 API 接入准备（未启用）

上一阶段新增独立 `real_data` 标准数据契约、`RealRailDataProvider`、供应商适配接口及 `RealRailPlanningService`，复用按需 SQLite 缓存和路线引擎。`--provider real` / Skill `provider="real"` 这个通用准备入口仍使用禁止网络的默认适配器，填写Key不会启用它；未配置/未授权返回 `DATA_INCOMPLETE`，不以Mock补齐。**本阶段聚合已通过独立juhe单区间入口实现映射和HTTP，避免全网采集器自动发出大量请求；不要把两个入口混淆。**

```powershell
# 接入未就绪时预期 DATA_INCOMPLETE，退出码2；不会请求真实接口
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-11-01 --provider real --budget 500 --max-transfers 2 --preference fastest --format json
```

环境变量、非密钥授权清单、独立缓存、标准化校验、服务接口与后续供应商核实条件见[真实数据接入准备指南](docs/real_data_preparation.md)。旧模式及JSON输出契约保留；CLI仍默认中文text，Skill仍输出JSON。

接入准备阶段的历史验证：**509 passed in 165.94s**（原453项 + 新增56项），Ruff、mypy通过。real通用入口仍返回待接入状态；历史文件清单和记录见[准备阶段开发报告](reports/真实铁路API接入准备开发报告_2026-10-19.md)。

## 中文终端展示与JSON输出

路线查询CLI默认使用中文text模式，可显式选择 `--format text` 或 `--format json`。原 `--json` 等价于 `--format json`，继续兼容已有机器调用；CodeArts的 `plan_route.py` 默认JSON，显式`--format text`输出中文；不因CLI默认值静默改变机器契约。

```powershell
# 推荐：中文结果（省略 --format text 也是同样效果）
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-11-01 --provider ondemand --budget 500 --max-transfers 2 --preference fastest --format text

# 完整结构化结果：供脚本/API读取，原 --json 也可继续使用
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-11-01 --provider ondemand --budget 500 --max-transfers 2 --preference fastest --format json

# 原条件无解：中文同时展示两个独立替代方向
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-11-01 --provider ondemand --budget 300 --max-transfers 0 --preference fastest --format text
```

中文结果包含原条件、来源/完整性、查询与检查时间、首选和其他候选、各段席别/票价/日期以及换乘缓冲；重复推荐合并，默认最多展开3条不同路线，完整候选仍在JSON中。text不输出逐条缓存元数据或调试对象。模拟结果醒目标注“模拟数据，仅用于测试，不代表真实铁路车次及票价”；席别缺失时说明未提供，不生成假信息。数据不足明确显示DATA_INCOMPLETE及原因，非模拟来源也只按来源声明展示，不能据此认证真实或有票。

输出采用UTF-8，中文按显示宽度自动折行，无需依赖彩色终端或固定宽度表格。现有数据管理命令 `import-data` / `data-status` / `validate-data` 保持原JSON契约，新的 `--format` 用于路线查询；同一次查询不要同时传 `--format` 和 `--json`。详细PowerShell操作见[按需操作指南](docs/ondemand.md)。

本次展示功能验证：**453 passed in 76.36s**，原有419项与新增34项全部通过；mypy、Ruff通过。新增独立 `presentation.py` 复用原结果字典，搜索、Pareto、双方案规划器、数据提供者与Skill脚本均未修改。完整测试记录见 [terminal_format_pytest.txt](reports/terminal_format_pytest.txt)，[默认中文输出实录](reports/terminal_default.txt)和[无解双方案实录](reports/terminal_alternatives.txt)均明确为模拟数据。

## 按需数据获取（本阶段仅Mock）

新增 `OnDemandDataProvider`、拓扑候选区间生成、异步获取、去重限速及专用SQLite缓存。用户无需提前录入车次；该ondemand模式从既有模拟网络推导长沙、武汉、郑州、北京四城区间，所有时刻、价格和余票仍为模拟。**ondemand不调用真实API；真实单区间另选juhe。** 原CSV/JSON导入、SQLite来源、模拟模式和核心算法保留。

```powershell
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-11-01 --provider ondemand --budget 500 --max-transfers 2 --preference fastest --json
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\ondemand_mock.json
```

CLI默认仍为旧mock；按需模式明确选择ondemand，Agent可自动填此模式。默认专用缓存为data/ondemand/mock-v1.sqlite，与人工导入库隔离。时刻表24小时、票价6小时、余票45秒分别过期，并服从来源更短有效期。失败、过期、未知余票或覆盖不足返回DATA_INCOMPLETE；不会回退模拟补齐，也不把无结果说成现实无车。无解双方案继续基于本次实际获取的同一快照。操作、参数边界和合法授权适配要求见[按需获取说明](docs/ondemand.md)，本次实测见[开发报告](reports/按需数据获取开发报告.md)。

按需获取阶段的全量实际结果：**419 passed in 76.53s**，原有370项与新增49项全部通过；mypy、Ruff、Skill格式校验通过。核心搜索、Pareto与双方案规划文件保持不变。

## 四城人工真实数据验证准备

长沙、武汉、郑州、北京试点提供了[空白CSV采集模板](templates/manual_pilot)和[中文录入操作指南](docs/manual_pilot.md)。**当前没有附带可核实的真实车次或实时余票；全部自动化样本仍为虚构测试数据。** 模板、校验与导入链路可使用，真实车次验收须待用户提供获准使用的记录。

`collection_sheet.csv` 留存逐区间观测和证据索引；`import/` 内的source/stations/runs/stops/offers/transfers六张CSV沿用已有格式，另附coverage.json声明四城及日期范围，初批少量采集保持PARTIAL。模板的来源和时间占位符必须填写，工具不会生成缺失车次、价格或AVAILABLE状态。

```powershell
# 将模板复制到工作目录并人工填写后：只读校验，不改用户数据库。
.\.venv\Scripts\python.exe -m routepilot validate-data data\manual_pilot\import --json

# 复用已有导入器；事务校验、重复处理和来源隔离继续生效。
.\.venv\Scripts\python.exe -m routepilot import-data data\manual_pilot\import --db data\manual_pilot.sqlite --json

# 日期改成实际录入日期；不指定as_of则按当前时间检查。
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-10-18 --provider sqlite --db data\manual_pilot.sqlite --source-id manual-four-city --budget 500 --max-transfers 2 --preference fastest --json
```

结构校验通过不代表数据真实、完整或有票，需阅读warnings。非模拟声明来源覆盖不足时，CLI/Skill返回 `status=data_incomplete`、原因码 `DATA_INCOMPLETE`、退出码1；`engine_status`保留原引擎结果，`route_found`说明是否存在已导入有效候选，候选路线不会被删除或用模拟路线补齐。`data_status`保留过期、未知余票等具体原因。即使候选存在，也不将其称为真实全网最快/最省。

来源与新鲜度、coverage声明、两方向替代及其来源均进入Skill JSON。DECLARED_COMPLETE只是来源有限范围的声明，软件不认证全国完整性或授权真实性。旧数据库和模拟模式继续兼容；新增可选source_coverage表，不改变核心搜索或票价算法。详细测试与实录边界见[人工数据闭环验证报告](reports/四城人工数据闭环验证报告.md)。

人工录入阶段的全量实际测试为 **370 passed in 20.33s**（原332项保留通过、新增38项），mypy/Ruff和Skill格式检查通过。真实记录尚未提供；这不是“真实铁路已验证”的声明。

## 无解自动双方案推荐

原始查询先正常执行。有解时直接返回；无解时，同一次输出自动提供两个独立方向，均标记为**不满足原始约束的替代建议**：

- 提高预算：保持原最大中转次数，在配置预算上限内求最低所需总票价，返回最小新预算和增加金额。
- 增加中转：保持原预算，在配置次数范围内求最少所需中转，返回最小新上限和增加次数。

两个方向均保留城市、日期、首次出发窗口、最短换乘、最长行程、来源和余票规则。它们不会同时提高预算和中转。每个方向在**最小新上限**下给出最快、最便宜和综合均衡推荐；最快与均衡相同可以合并。某一方向无结果仍明确返回原因，数据缺失、过期或未知余票不能称为现实无票。

默认替代预算搜索上限为2000元、中转上限为4次，可配置，中转上限最高6次。搜索复用同一时刻表快照和原引擎；最小放宽仅针对当前数据、原日期与其他硬约束、配置范围，不声称真实全国的全局最小。

```powershell
# 原条件无解，但同时返回预算替代和中转替代；退出码仍为1。
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-11-01 --budget 180 --max-transfers 2 --json

# 配置替代搜索边界，不修改原始预算180和最大中转2。
.\.venv\Scripts\python.exe -m routepilot 长沙 北京 2026-11-01 --budget 180 --max-transfers 2 --alternative-budget-ceiling 2000 --alternative-max-transfers 4

# CodeArts Skill 的同一无解双方案示例。
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\no_route_alternatives.json
```

此模拟案例预算方向从180提高到188元（增加8元），仍最多2次中转；中转方向从2提高到3次（增加1次），预算仍180元。所有车次和票价仍为模拟。

JSON 顶层 `status`、`recommendations`、`pareto` 继续代表原条件；即使替代成功也保持 `no_route`、null、[]。新增 `alternatives` 包含 triggered、limits、optimality_scope，以及 budget/transfers 两类结果；各自含 required_limit、increase、query、result。Skill 另包含每方向的 data_freshness/data_status。**退出码1时也要读取完整 JSON 展示两类建议。**

用户明确选定后，把该方向返回的 query 作为新请求。保留旧的0～2次校验；选择3～6次方案时，query 会包含显式 alternative_max_transfers，允许在其上限内的新条件。CLI 对应例如 `--max-transfers 3 --alternative-max-transfers 4`。不要在用户选择前自动重查、用建议覆盖原条件，或反复要求修改起终点。

实际全量测试 **332 passed in 14.67s**（原259项保留通过，新增73项）；mypy和Ruff通过。算法与中文验收记录见 [无解双方案推荐测试报告](reports/无解双方案推荐测试报告.md)，Skill 展示协议见 [protocol.md](.codeartsdoer/skills/routepilot/references/protocol.md)。

## 第三阶段：华为云码道 CodeArts Agent Skill

项目级技能已放在 `.codeartsdoer/skills/routepilot/`，包含符合已核实华为规范的 `SKILL.md`、
JSON 调用脚本、输入/输出协议和自然语言示例。脚本直接复用现有 `RouteSearchEngine`、
`MockTimetableRepository`、`SQLiteDataProvider` 和结果序列化，没有重写路线算法。

先按下文准备 Python 环境，在项目根目录运行：

```powershell
# 原模拟网络有解示例：JSON 输入，stdout 输出一个 JSON 对象。
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\beijing_shanghai_mock.json

# 长沙→北京：生成器覆盖修复后 found，最快 480 元、390 分钟、零中转。
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\nov1_changsha_beijing.json

# 另附的明确模拟验收数据：用于同一需求的有解链路，不改变原模拟网络。
.\.venv\Scripts\python.exe -m routepilot import-data examples\import_data\skill_acceptance_mock.json --db reports\phase3-demo.sqlite --json
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\imported_acceptance.json
```

有解验收样例首选 `MOCK-SKILL-CS-ZZ`、`MOCK-SKILL-ZZ-BJ`，长沙南 2026-11-01 08:00 →
郑州东 12:00，12:30 → 北京西 15:00；总价 ¥340，7 小时，1 次中转；同站间隔 30 分钟，要求至少 20 分钟。
**全部为模拟记录，并按示例指定的历史 as_of 时刻检查，不代表当前真实余票。**

### 在码道中安装、加载和测试

官方规范确认项目级路径、SKILL.md 元数据和脚本资源结构。[官方 Skill 规范](https://support.huaweicloud.com/usermanual-cli/codeartsagent_cli_0019.html)
当前项目中已创建文件，无需再复制搜索算法。按官方 IDE 文档进入“技能与规则”的项目级管理，确认 `routepilot` 已启用，
然后在支持执行本地命令的智能体聊天中以技能名称测试；本机插件版本为 26.9.901，使用者已确认可以识别和调用。
[官方 IDE 加载操作](https://support.huaweicloud.com/usermanual-codeartsagent/codeartsagent_ug_0024.html)

可复制的测试提示词（直接使用模拟生成网络，无需先导入）：

> 请使用 routepilot 技能，用模拟数据帮我规划2026年11月1日长沙到北京的火车，预算500元以内，最多中转两次，尽量省时间。请实际执行 Skill 脚本，展示车次、换乘时间要求、票价、总耗时、来源和新鲜度，并明确提示模拟余票未建模。

不指定数据来源时，Agent 需要说明年份和模拟标签。当前首选为 `MOCK-NORTH-CS-BJ-D`，长沙南 08:00 → 北京西 14:30，¥480，零中转；不代表真实车次或真实有票。
完整提示词、输入协议、平台操作及尚需人工确认的事项见 [CodeArts Skill 安装与测试说明](docs/codearts_skill.md)。

如需通过客户端导入 ZIP，可先构建本地包：

```powershell
.\.venv\Scripts\python.exe -m scripts.package_routepilot_skill
```

输出 `dist/routepilot-skill.zip`，根目录为 `routepilot/`，不含数据库、虚拟环境、缓存或搜索算法副本。
它依赖本仓库；若导入为个人级技能，在脚本调用中增加 `--project-root "实际 RoutePilot 项目目录"`。
新环境的客户端导入、启用和实际 Agent 调用需要人工完成，不能把 pytest 通过当成平台已加载；当前使用者已确认调用成功。

### 模拟网络覆盖修复

原网络虽连接全部 32 个城市，长沙到北京最少仍需四次上车（三次中转），超过用户上限；时间、预算与余票模式另行诊断，详见 [修复报告](reports/模拟网络覆盖修复报告.md)。现仅在模拟生成器新增 5 个每天运行的车次，提供直达、经武汉一次中转、经武汉和郑州两次中转的明确示例；原车次、预算 500 元、中转上限 2、搜索算法和 Skill 调用脚本均保持不变。

同一份 `nov1_changsha_beijing.json` 的实际调用由 `no_route` 变为 `found`。全网络推荐为最快 ¥480 / 390 分钟 / 零中转、最便宜 ¥188 / 1372 分钟 / 两次中转、综合均衡 ¥250 / 532 分钟 / 两次中转。均为虚构车次和票价；内置生成网络不提供真实余票。预算 100 元、02:00–02:10 出发窗口等反例仍无解。

`python -m scripts.diagnose_mock_coverage --label current` 可重新执行生成器、独立穷举与实际 Skill 脚本，保存诊断。修改前后证据为 `reports/mock_coverage_before.json` 和 `reports/mock_coverage_after.json`，不由手工修改诊断 JSON 生成路线。

## 第二阶段：导入、管理和选择数据

先按下文安装项目。以下示例文件**仍全部为模拟数据**，日期、票价和余票状态都不是真实铁路信息：

```powershell
# JSON 导入；首次导入会创建数据库。重复的完全相同记录会跳过。
.\.venv\Scripts\python.exe -m routepilot import-data examples\import_data\sample.json --db routepilot.sqlite --json

# 同格式的 CSV 目录；与上面的 JSON 内容相同，重复导入不增加记录。
.\.venv\Scripts\python.exe -m routepilot import-data examples\import_data\csv --db routepilot.sqlite --json

# 查看所有来源；显式选取一个来源后，可查看逐条数据、余票和过期标志。
.\.venv\Scripts\python.exe -m routepilot data-status --db routepilot.sqlite --json
.\.venv\Scripts\python.exe -m routepilot data-status --db routepilot.sqlite --source-id sample-mock --as-of 2026-10-17T12:00:00+08:00 --json

# 用导入样例查询。--as-of 是演示用的历史数据检查时刻，不代表当前有票。
.\.venv\Scripts\python.exe -m routepilot query 北京 上海 2026-10-18 --provider sqlite --db routepilot.sqlite --source-id sample-mock --as-of 2026-10-17T12:00:00+08:00 --json

# 原有模拟网络仍为默认 provider；不会与 SQLite 数据合并。
.\.venv\Scripts\python.exe -m routepilot 北京 上海 2026-10-18 --provider mock
```

导入示例查询返回 `MOCK-IMPORT-1`，北京南 2026-10-18 23:00 → 上海虹桥 2026-10-19 03:00，显式 A→C 模拟票价 ¥20，0 次中转。它不会用 A→B 的 ¥10 和 B→C 的 ¥15 相加来推断通票。

真实文件导入后，查询时替换 `--source-id` 并**省略 `--as-of`**，按实际当前时间检查数据有效期。默认只使用所有依赖记录均有效且明确 `AVAILABLE` 的区间；`UNKNOWN`、`UNAVAILABLE`、过期或尚未生效的记录仍保留在库中供检查，但不会用于推荐。

更新已有记录使用 `import-data ... --on-conflict update`；内容冲突默认报错并整批回滚。只有获取时间更新的记录才能覆盖旧记录，旧更新会计为 `stale_ignored`，同一获取时间内容矛盾会报错。`--on-conflict ignore` 保留已有冲突记录。每次导入为增量 upsert，未出现的旧记录不会被删除；应以新状态或有效期明确作废。

统一接口为 `DataProvider.get_timetable(...)`；旧名 `TimetableRepository` 保留兼容。SQLite 来源存储站点、运行日、停站、上下车区间报价/席别/余票、换乘规则，以及每条记录的来源、获取时间和有效期。不同 source_id 独立管理，不能改变已有来源的模拟/非模拟分类。

完整字段规范、SQLite 设计、时效策略、授权 API 预留和缺失的真实数据见 [数据接入技术说明](docs/data_integration.md)。

## 安装与运行

要求 Python 3.11 或以上；运行时只依赖标准库，测试使用 pytest。

Windows PowerShell，在项目根目录运行（无需激活虚拟环境）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m routepilot 北京 上海 2026-10-18
.\.venv\Scripts\python.exe -m pytest -q
```

macOS / Linux 可将以上虚拟环境解释器路径替换为 `.venv/bin/python`。

安装后的控制台入口同样可用：

```powershell
.\.venv\Scripts\routepilot.exe 北京 上海 2026-10-18 --preference cheapest --budget 250 --earliest 06:00 --latest 23:30 --max-transfers 2 --min-transfer 20
.\.venv\Scripts\routepilot.exe 北京 上海 2026-10-18 --json
.\.venv\Scripts\python.exe examples\search_routes.py
```

不安装项目也可执行测试：`python -m pytest -q`（pytest 配置已包含 `src` 路径）。若需直接运行 CLI，可在 PowerShell 先设置 `$env:PYTHONPATH = "$PWD\src"`，然后执行 `python -m routepilot 北京 上海 2026-10-18`。

默认查询的实际模拟结果：

| 推荐 | 铁路票价 | 首次上车至到达 | 中转 | 路线 |
| --- | ---: | ---: | ---: | --- |
| 最快 | ¥600.00 | 270 分钟 | 0 | 北京南 → 上海虹桥 |
| 最便宜 | ¥121.00 | 685 分钟 | 2 | 北京西 → 郑州东 → 南京南 → 上海虹桥 |
| 综合均衡 | ¥200.00 | 360 分钟 | 1 | 北京南 → 济南西 → 上海虹桥 |

这是合成网络下的计算结果。更改约束可能改变推荐；三类推荐允许指向同一条路线。

## CLI 参数与输出

| 参数 | 含义 / 默认值 |
| --- | --- |
| `origin destination departure_date` | 城市精确名称、出发日期 `YYYY-MM-DD` |
| `--preference` | `fastest` / `cheapest` / `balanced`；默认 `balanced` |
| `--budget` | 非负人民币预算上限；默认不限 |
| `--earliest` / `--latest` | 首次上车当日的时间窗口，含边界；默认全天 |
| `--max-transfers` | 0、1 或 2；默认 2 |
| `--alternative-budget-ceiling` | 无解时独立预算方向的绝对搜索上限，默认2000元 |
| `--alternative-max-transfers` | 无解时中转方向上限，默认4、最高6；显式提供时支持上限内的3～6次新请求 |
| `--min-transfer` | 用户最短换乘分钟数；默认 20 |
| `--max-journey-hours` | 首次上车至到达的最长行程，含边界；默认 72 小时 |
| `--json` | 输出完整 JSON，金额为字符串，时刻为带偏移的 ISO 8601 |

时间窗口只约束首次上车；后续乘车可以在窗口之外或次日。日期表示用户首次上车的中国本地日期。全程统一使用 UTC+08:00，并接受其他时区的 aware datetime 后转换到中国标准时间。窗口不跨午夜；晚于午夜的换乘使用下一日的具体日期表示。

中文输出展示车次、运行编号、起终站、完整日期时刻、票价、同车途经站和换乘要求。JSON 中：

- `data_source.is_simulated` 明确标识当前来源分类；导入数据同时提供来源 ID 和参考信息，分类由导入者声明。
- `recommendations` 包含 `fastest`、`cheapest`、`balanced` 和按用户偏好选择的 `preferred`。
- 每条路线包含 `legs`、每段乘车内的全部 `segments`、`transfers`、铁路总票价、总耗时和中转次数。
- 换乘包含起终站、到达和后续发车时刻、同站/跨站、要求分钟数、实际可用分钟数和剩余裕量。
- `pareto` 为非支配代表方案；`stats` 为标签搜索计数。
- `notices` 披露数据时效检查时刻和排除情况；导入票记录包含余票状态、席别、来源、获取时间、自身及依赖数据的最早有效截止时间。

退出码：`0` 找到方案，`1` 当前数据和约束下无可行路线，`2` 未知城市或输入不合法。无路线时 `recommendations = null`、`pareto = []`，同时返回明确说明。

## 保留的第一阶段模型与假设

| 模型 | 作用 |
| --- | --- |
| `Station` | 稳定车站 ID、名称及所属城市；同城可有多个车站 |
| `TrainService` | 一次具体列车运行的相邻停站区间、带日期时刻和区间票价 |
| `TransferRule` | 有方向的站到站最低换乘总时间 |
| `SearchRequest` | 城市、日期、偏好、预算和全部搜索约束 |
| `RideLeg` | 同一运行中连续区间合并的一次乘车 |
| `TransferInfo` | 两次乘车间实际换乘明细 |
| `Route` | 完整乘车序列、换乘及计算属性 |

1. `run_id` 标识一列车在某日、某方向的一次物理运行；不同日期即使 `train_code` 相同也必须有不同 `run_id`。`sequence` 是相邻区间序号，同一运行应连续、站点衔接且时序正确。
2. 留在同一 `run_id` 的下一个连续区间，视为同车连续乘坐；停车时间计入总耗时，但不占用中转次数，也不应用最短换乘限制。允许从运行中间的出发城市车站上车。
3. 换到另一运行才计一次中转。默认同站最短时间由请求决定；若提供同站规则则取两者最大值。
4. 跨站换乘只允许同一城市内的明确、有方向的 `TransferRule`；没有规则即禁止，不推测跨站时间。规则包含跨站交通与必要进出站的总最低时间，实际要求为 `max(规则分钟数, 用户最短换乘分钟数)`，两者不相加。内置跨站 60 分钟规则全部为模拟值。
5. 原有模拟网络的铁路票价用 `Decimal` 表示非负相邻区间费用，连续区间相加。第二阶段导入模式则使用明确上下车区间的独立报价、席别及余票，不推导相邻报价间的关系。两种模式隔离。预算与总费用均指铁路票价；跨站交通费、延误概率和城市内首次到站/最终离站时间仍未建模。
6. 起终点分别匹配该城市的全部车站，中间城市从数据网络自动发现；不要求用户填写中转城市。没有额外的城市白名单、候选 Top-K、束宽或静默截断。
7. 最长行程是公开的有限搜索边界，默认 72 小时，可调整；数据未覆盖或约束过严造成的无路线，不代表现实中绝对无车。

## 搜索与 Pareto 正确性

`RouteSearchEngine` 使用基于具体时刻表事件的多标签搜索。每个标签记录最后一个区间事件、首次上车时刻、累计票价、中转次数和前驱。按到达时刻的优先队列扩展，先处理同车继续，再查找能赶上的同站/跨站后续列车。

所有区间的到达严格晚于发车，所有费用非负。扩展时逐一校验预算、中转上限、换乘所需时间和总行程上限。出发站发车索引用二分查找跳过赶不上的列车。即使路线绕行，时间也严格前进；有限事件集下搜索会终止。

只在**同一个最终区间事件**上执行标签支配：A 票价不高于 B、中转不多于 B，且首次上车不早于 B，才可淘汰 B（完全相同状态保留一个代表）。因为二者此时到达时刻及同车继续能力相同，任何相同后缀下 A 都不会更贵、更慢或使用更多中转。更晚的首次上车还能保留更充足的总行程额度。不同到达事件之间不做这种剪枝，避免丢失能赶上后续列车的方案。

到达目的城市后，按以下三个最小化目标做最终严格 Pareto 筛选：

```text
(铁路总票价, 首次上车至最终到达的总耗时, 中转次数)
```

只有各项均不差且至少一项更好的路线才构成支配。等待和停车计入耗时，首次上车前的等待不计入。“最快”按总耗时比较，不等同于最早到达；费用相同优先更快，耗时相同优先更便宜，再按中转、发车时间和区间 ID 稳定打破平局。

综合均衡方案从 Pareto 集合中选择：各目标分别做 min-max 归一化，最小化 `0.45 × 费用 + 0.45 × 耗时 + 0.10 × 中转`。某维全部相同时该维贡献为零。该权重是明确的第一阶段产品假设，评分取决于当前可行集合。

结果保留目标意义下的代表，不承诺枚举所有等价车次组合。三个推荐均来自最终 Pareto 集合，偏好不影响可行性搜索。没有人为规模截断，但最坏情况下标签数量仍会快速增长；当前仅验证了模拟网络及小图穷举对照，尚未证明可承载真实全国生产级数据量。

## 数据访问层与兼容性

搜索模块依赖 `DataProvider.get_timetable(departure_start, departure_end)` 协议（旧名 `TimetableRepository` 兼容保留），返回不可变 `Timetable`。快照的 `services` 保持第一阶段相邻区间语义；新增 `ticket_services` 表示明确上下车区间的一张票，两者不能在同一运行中混用。新增 `notices` 披露排除信息，`blocked_transfers` 防止已过期换乘规则降级为更短默认时间。

未来接入合法授权的数据时，实现该协议即可。适配器必须返回区间内**所有发车事件**，包括出发地以外的全部城市，以及跨日运行的中间区间，不能只返回从起点出发的车。必须使用完整日期、稳定运行编号及区间票价语义，不应将“当天时分”拼接成不明确的跨日运行。

内置两种实现：

- `InMemoryRepository`：接收已验证的快照，用于固定数据和测试。
- `MockTimetableRepository`：按请求日期范围生成确定性的模拟时刻表，不访问网络。

第二阶段新增 `SQLiteDataProvider`：仅使用一个明确选定的来源，将有效 AVAILABLE 区间转为原子乘车事件，继续使用现有事件多标签搜索与 Pareto 筛选。

新增 `RoutePlanner(provider, AlternativeLimits(...)).plan(request)` 负责原搜索和双方向编排；底层 `RouteSearchEngine.search` 行为保持原样。Python 常规请求继续使用 `SearchRequest`（0～2次）；显式扩展请求使用 `ExtendedSearchRequest`（0～6次）。规划层在一次快照上调用现有引擎，不改写剪枝或票价逻辑。

模拟网络包含 **32 个城市、42 个车站、每天 295 次列车运行 / 298 条区间记录**，覆盖东北、华北、华东、华中、华南、西南和西北的示例城市。包含多站城市、夜间列车、跨站中转及同车多区间运行。生成器会覆盖搜索日期范围，并纳入前一日发出的跨日运行。

Python 调用示例见 [examples/search_routes.py](examples/search_routes.py)，可直接修改 `SearchRequest` 的预算和换乘约束。

## 结构与验证

```text
src/routepilot/
  models.py         数据模型与基础不变量
  repository.py     数据访问协议及快照校验
  mock_data.py      明确标记的全国城市模拟网络
  search.py         时刻表事件多标签搜索与约束
  optimization.py   Pareto 筛选及三类推荐
  cli.py            中文与 JSON 命令行
  __main__.py       python -m routepilot 入口
tests/
  test_models.py          模型与非法输入
  test_repository.py      数据范围及运行衔接校验
  test_search.py          直达/中转、预算、换乘、跨日、多站与标签剪枝
  test_optimization.py    严格 Pareto 与均衡推荐
  test_search_oracle.py   随机小图对照独立穷举
  test_mock_cli.py        完整模拟数据与 CLI 集成
examples/search_routes.py
```

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

测试包括自动发现更便宜中转、赶不上车、预算边界、一次/两次中转、跨日、多站且有方向的跨站规则、同车连续乘坐、不同日同车次编号、出发窗口和总时长边界、Pareto/推荐、未知城市、无可行路线及 JSON。独立穷举测试在 30 个确定性随机网络种子上分别检查 0/1/2 次中转，比较完整目标前沿，覆盖不同预算、换乘分钟和最长行程组合。

可选开发检查（需另行安装相应工具）：`python -m mypy src/routepilot --check-untyped-defs`、`python -m ruff check src tests examples`。

第一阶段历史验收记录见 [中文算法验收报告](reports/算法验收报告.md)，完整模拟查询及穷举证据见
[acceptance_evidence.json](reports/acceptance_evidence.json)。在项目根目录执行
`python -m scripts.acceptance_audit` 可重现三个查询、全网络穷举对照和报告（仅使用模拟数据）。
该脚本会重生成第一阶段报告及证据；若需要保留历史验收快照，请先备份原报告目录。

第二阶段新增测试为 `test_importing.py`、`test_sqlite_data.py`、`test_imported_search.py` 和
`test_data_cli.py`，覆盖两种文件格式、重复与增量更新、事务回滚、来源隔离、跨日、独立区间票价/余票、
过期依赖、跨站与同站规则，以及分进程导入和搜索。最新第二阶段结果见 [第二阶段开发与验证报告](reports/第二阶段开发与验证报告.md)。

第三阶段新增 `tests/test_routepilot_skill.py`，包括真实引擎调用、JSON 文件/标准输入、参数与异常状态、
快照一致性、跨目录执行和 Skill ZIP 内容校验。全量运行仍为 `python -m pytest -q`。
第三阶段初次封装的历史全量结果为 **235 passed in 10.23s**，其中前两阶段 189 项全部通过；详见
[第三阶段 Skill 封装与验证报告](reports/第三阶段Skill封装与验证报告.md)。

覆盖修复新增 `tests/test_mock_coverage.py`，校验原图缺口、生成器三类路线、独立穷举对照、换乘/预算/出发窗口反例和每日生成；同时更新 Skill 回归测试。该次覆盖修复全量实际结果为 **259 passed in 12.86s**，见 [覆盖修复测试日志](reports/mock_coverage_pytest.txt) 和 [修复报告](reports/模拟网络覆盖修复报告.md)。最新无解双方案全量结果为332项通过，见上方新报告。
