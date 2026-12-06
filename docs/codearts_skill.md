# 华为云码道 RoutePilot Skill：安装、调用和验证

## 最新联调与比赛演示入口

真实自动中转使用`juhe-auto`，原`juhe`仍是单区间；默认最多1次真实HTTP，不自动扩大额度。四城静态候选只是查询线索。
比赛离线演示使用`transfer-demo`，无需Key、0真实HTTP；直达/一次/两次中转复用同一个脚本和算法。
Agent从自然语言提取城市、明确日期、预算、中转上限和偏好，默认读取JSON后组织中文；脚本自身不解析自然语言。
Skill脚本新增可选`--format text`，不带参数仍为原JSON契约。中文先展示推荐、理由、车次和换乘等待，再展示覆盖/调用说明。
三套现成请求、完整命令和Agent测试提示词见[比赛演示指南](../.codeartsdoer/skills/routepilot/references/rehearsal.md)。
本地测试证明脚本可运行，不代替CodeArts界面加载和自然语言解析的人工验收。

当前新增 `provider=juhe` 真实单区间入口，需要用户明确允许本次最多1次调用，并由环境变量 `JUHE_API_KEY` 提供Key。旧ondemand仍为模拟；旧real仍为准备入口。先读[聚合接入说明](juhe_integration.md)了解额度、日期、缓存和覆盖限制，Skill最新规则已写入项目SKILL.md；本次没有代执行真实业务请求。

## 按需数据模式

技能仍使用原项目级目录与原调用脚本。用户只给城市、日期和约束，Agent选择 `provider=ondemand`；当前是明确标记的四城本地Mock，不是真实铁路API。示例文件为 `.codeartsdoer/skills/routepilot/examples/ondemand_mock.json`。安装或重新加载技能后测试即可，不新增平台注册步骤；本次未代操作CodeArts界面。详细命令、缓存与授权适配要求见 [按需获取说明](ondemand.md)；`mock/sqlite`继续可用。

## 已核实的规范与本机状态

2026-10-17 查阅华为云官方文档，确认项目级目录为 `.codeartsdoer/skills/`，每项技能须有 `SKILL.md`，顶部 YAML 含 name、description，可附 scripts 和 references。技能名须与目录一致；routepilot 满足命名限制。[官方 Skill 结构说明](https://support.huaweicloud.com/usermanual-cli/codeartsagent_cli_0019.html)

官方 IDE 文档给出了设置中“技能与规则”的项目级管理和启用入口，支持在聊天中以技能名称触发，也列有 `/` 选择技能的方式。本项目不额外假设需要 HTTP/MCP 注册或其他 manifest。[官方 IDE 操作说明](https://support.huaweicloud.com/usermanual-codeartsagent/codeartsagent_ug_0024.html)

本机已读取 VS Code 扩展清单：`huaweicloud.vscode-codebot` / CodeArts Agent，版本 **26.9.901**；项目已有 `.codeartsdoer` 目录与 Python 工程上下文。没有从 PATH 找到 `codearts` 命令。**使用者已确认 Skill 能被识别和调用**；本次覆盖修复另通过实际本地 Skill 脚本复测，未代操作插件界面。若界面不同应以当前插件提供的项目级技能管理为准。

已按可验证规范创建：

```text
.codeartsdoer/skills/routepilot/
  SKILL.md
  scripts/plan_route.py
  references/protocol.md
  references/examples.md
  examples/nov1_changsha_beijing.json
  examples/beijing_shanghai_mock.json
  examples/imported_acceptance.json
  examples/no_route_alternatives.json
```

脚本协议是 RoutePilot 自定义的本地协议，详见技能的 references/protocol.md；不是臆造的平台工具 API。

## 在当前项目中加载（人工确认）

1. 在 CodeArts Agent 所在编辑器打开整个 RoutePilot 根目录，确认存在上述目录以及 `src/routepilot`。不需要复制搜索算法。
2. 按官方 IDE 操作说明进入设置的“技能与规则”，检查项目级列表有 routepilot 并处于开启状态。若当前插件有不同名称，使用其等价技能管理入口；不要凭空增加未知配置。官方状态文件由客户端管理，本次没有手工写入启用状态或修改其他技能配置。
3. 在可执行本地命令的智能体模式开始新聊天，先用下方显式“使用 routepilot 技能”提示词确认是否加载，再测试自然语言自动选择。若新文件尚未显示，可重新打开该项目再检查；这里的重新打开是排查建议，不是声称官方强制要求重启。
4. 检查执行记录中确实调用 `scripts/plan_route.py` 并获得 JSON。仅生成文字答复或只显示技能名称，不能算路线引擎端到端验收通过。
5. 平台若要求本地脚本执行授权，按界面提示授予当前查询所需的执行权限；不需要网络、云部署、全局安装或凭证。

初始封装阶段仅准备项目文件和本地脚本验证；此后使用者已确认平台识别和调用。以下步骤供新环境安装使用，当前项目无需为覆盖修复重新登录或修改启用状态。

如需要 ZIP 导入，先运行 `python -m scripts.package_routepilot_skill` 生成 `dist/routepilot-skill.zip`。
在客户端的技能导入入口选择此包，确认项目级/个人级作用域。新包带`assets/routepilot-runtime.zip`，由原Python模块打包，不含数据库、Key、私有响应或虚拟环境；
脚本优先使用原项目，否则回退内嵌运行时。可用--project-root明确选择已有源码；早期无运行时旧包仍依赖原项目。

## 本地 CLI 验证

先按 README 准备 Python 3.11+ 和项目环境；在根目录运行：

```powershell
# 用户指定案例：覆盖修复后返回 found（退出码 0），最快 480 元、390 分钟、零中转。
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\nov1_changsha_beijing.json

# 有解的原模拟网络查询，预算和出发窗口均生效。
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\beijing_shanghai_mock.json
```

stdout默认是一个完整JSON对象；显式加`--format text`为中文展示。退出码0=原条件有推荐且数据检查通过，1=无解或覆盖不足（仍可能有候选/替代），2=参数、输入文件、数据或环境错误；JSON模式非零时仍读取结果。支持stdin；为避免旧版PowerShell管道编码问题，中文请求优先用随附UTF-8文件或以`Set-Content -Encoding UTF8`写文件。UTF-8 BOM也可读取。

现在退出码1只表示**原条件**未找到可行路线，仍可能包含 `alternatives.budget/transfers` 的有效替代建议。必须在同一回复展示两个方向，不等待用户许可、不覆盖原条件；用户选择后才提交对应 query。默认只在预算2000元/中转4次的有限范围内独立搜索，中转可配置到最高6次；全部其他硬约束和来源不变。

个人级安装或技能脚本移到仓库外时，新便携包可直接执行；如需指定外部项目路径：

```powershell
python "实际技能目录\scripts\plan_route.py" --project-root "F:\Users\21952\华为+小红书" --input "实际请求.json"
```

脚本按自身位置或显式根目录直接加载原项目 `src/routepilot`。没有原项目就返回 environment_error，不会改写一个新的搜索实现。

## 同一自然语言场景的有解演示（单独的模拟导入来源）

覆盖修复前，原生成网络在长沙到北京、最多两次中转条件下无解。现已在生成器增加每天运行的明确模拟车次，原请求直接可解，无需导入替代数据。另附的 `examples/import_data/skill_acceptance_mock.json` 仍用于独立验证 SQLite 链路；其全部车次、时刻、票价、库存和有效期均为虚构，不与生成网络合并。

```powershell
.\.venv\Scripts\python.exe -m routepilot import-data examples\import_data\skill_acceptance_mock.json --db reports\phase3-demo.sqlite --json
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\imported_acceptance.json
```

该请求明确指定 `provider=sqlite`、`source_id=skill-acceptance-mock`，并按 2026-10-17 12:00+08:00 历史重放；**不表示当前真实有票，也不会修改原模拟网络**。预期首选：

| 模拟车次 | 出发 | 到达 | 票价 |
| --- | --- | --- | ---: |
| MOCK-SKILL-CS-ZZ | 长沙南，2026-11-01 08:00 | 郑州东，2026-11-01 12:00 | ¥180 |
| MOCK-SKILL-ZZ-BJ | 郑州东，2026-11-01 12:30 | 北京西，2026-11-01 15:00 | ¥160 |

总价 ¥340，总耗时 420 分钟，1 次中转；郑州东同站间隔 30 分钟、最低要求 20 分钟、裕量 10 分钟。票记录获取时刻及共同有效截止分别为 2026-10-17 10:00+08:00、2026-11-02 00:00+08:00，均为模拟元数据。

真正使用本地授权数据时，手工准备有效数据库并在 JSON 中填其 db_path/source_id；默认按实际当前时间检查，省略 as_of。Skill 不导入文件、不更改数据库、不访问网络，也不以未知余票替代 AVAILABLE。

## 可复制的平台测试提示词

无解自动双方案（无需导入，全部模拟）：

> 请使用 routepilot 技能，用模拟数据规划2026年11月1日长沙到北京，预算180元以内，最多中转两次，尽量省时间。若原条件无解，请在同一次回复直接展示“提高预算”和“增加中转”两类独立替代建议，不要先询问是否放宽。预算方向最多搜索2000元、中转方向最多搜索4次。保留原始城市、日期和其他硬约束；说明最小放宽只在当前数据范围内成立，展示每类最快和综合均衡路线的完整车次、票价、时间、换乘与模拟标记。

预期：原条件 no_route；预算替代需188元（增加8元）、仍最多2次；中转替代需3次（增加1次）、预算仍180元。对应可复制脚本：

```powershell
.\.venv\Scripts\python.exe .codeartsdoer\skills\routepilot\scripts\plan_route.py --input .codeartsdoer\skills\routepilot\examples\no_route_alternatives.json
```

单方向有解：将预算改为100元，预算方向188元可解，中转方向在4次内无解；分别说明，不能把两项一起放宽。两方向均无解：指定首次出发02:00–02:10，即使提高预算或增加中转仍不能删除时间窗口。

选择测试：

> 我选择刚才的增加中转方案，请按它的新条件重新规划，保留其他参数。

Agent 应提交 transfers.query，max_transfers=3、budget=180、显式 alternative_max_transfers=4，原始条件之外的其他参数均保持；这时新查询有解，不再次要求修改起终点。

显式调用、测试用户原始场景：

> 请使用 routepilot 技能。帮我规划11月1日长沙到北京的火车，预算500元以内，最多中转两次，尽量省时间。没有指定真实来源，使用原模拟网络并明确提示模拟；若无解如实说明，不编造车次。先说明解析出的年份和参数，再执行 Skill 脚本。

以 2026-10-17 的当前日期上下文，应解析为 2026-11-01、budget=500、max_transfers=2、preference=fastest。覆盖修复后的模拟生成网络返回 found，首选 MOCK-NORTH-CS-BJ-D：长沙南 08:00 → 北京西 14:30，¥480，390 分钟，零中转。以后日期上下文可能不同，不能将示例年份硬编码为自然语言解析规则。无解反例可单独指定预算 100 元，或出发窗口 02:00–02:10。

显式调用、有解链路（先执行前述模拟导入）：

> 请使用 routepilot 技能，选择 reports/phase3-demo.sqlite 的 skill-acceptance-mock 模拟来源，按 2026-10-17T12:00:00+08:00 历史重放。规划2026年11月1日长沙到北京的火车，预算500元以内，最多中转两次，尽量省时间。请实际执行 plan_route.py，展示三类推荐、每段车次票价、换乘分钟要求、数据来源与有效期，并明确全部为模拟。

自然选择测试（先不输入技能名）：

> 帮我规划2026年11月1日北京到上海的火车，早上7点到9点上车，预算300元，最多中转两次，尽量便宜；可以用明确标记的模拟数据。

检查 Agent 是否根据 description 加载 routepilot；该过程属于模型和平台行为，pytest 仅验证解析后的 JSON 调用，不保证自然选择每次触发。

## 验收范围与剩余人工工作

自动化测试覆盖既有引擎实际调用、JSON 标准输入/文件、中文编码、参数校验、退出码、未知城市、无解、数据库缺失/损坏、来源缺失、过期/未来/未知/无票、新鲜度与搜索共用同一快照、有解长沙到北京，以及复制到其他目录后的项目定位。

使用者已确认客户端识别和调用；更新后可用原提示词复测结果展示，检查自然语言参数解析及模拟、新鲜度说明。新环境仍需人工确认加载和执行；脚本测试不代替平台 UI 测试。覆盖原因、修改前后实际结果及回归测试见 [模拟网络覆盖修复报告](../reports/模拟网络覆盖修复报告.md)。

当前仍无真实铁路数据源。没有接入未授权 12306 接口、没有前端、没有云服务器部署，也没有将 Skill 发布到公共市场或云端。

## 四城人工数据试点

新增 `examples/manual_pilot_request.json`，仅提供SQLite查询参数，不附真实数据库；使用前按[人工录入指南](manual_pilot.md)填写空白CSV、只读校验，并通过原import-data导入。保持provider=sqlite、明确source_id，禁止mock回退。

覆盖不足返回status=data_incomplete、原因码DATA_INCOMPLETE、退出码1。Agent要同时读取engine_status、route_found、coverage、data_status和data_freshness：有实际导入候选可以展示，但标为当前导入集的候选，不能称真实全网最优或实时有票；没有候选只说明数据不足，不断言现实无车。两个替代方向也只能使用同一来源实际报价，失效/UNKNOWN记录不能补成AVAILABLE。

来源authorization_note和verification由JSON披露；false分类只是声明，不能代替人工核验。DECLARED_COMPLETE也不代表程序已经证明数据完整。首批真实记录尚需用户从获准使用的来源录入，目前软件端到端测试使用明确说明的虚构夹具。
