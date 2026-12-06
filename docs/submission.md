# RoutePilot：CodeArts比赛作品交付与复现指南

RoutePilot是Python 3.11+铁路规划引擎及CodeArts项目级Skill。用户输入城市、日期、预算、中转上限和偏好，系统从数据范围内寻找直达、一次/两次中转并比较最快、最便宜、综合方案。原条件无解时提供两项独立替代：只提高预算、或只增加中转次数。

**本交付包的全部离线演示均为模拟数据，仅用于测试，不代表真实铁路车次及票价。** 真实Juhe ID817适配已实现，用户曾反馈单区间在线查询成功；此次提交准备不调用真实API，不保证当前账号、当前车次或全网覆盖。

2026-11-04最终验收：完整开发工作区668项pytest通过；解压公共包595项通过（明确排除私有历史样本专项73项）；Ruff通过，mypy检查36个源文件通过。独立wheel安装及`-I -S`隔离Skill运行通过。新版本仅补交付工具与说明，三个核心算法文件哈希未变。

## 交付文件与使用方式

- `routepilot-source.zip`：引擎源码、Skill、明确合成示例、测试、模板及说明。解压后进入`routepilot`目录。
- `routepilot-skill.zip`：CodeArts技能导入包，含技能指令、脚本、引用及`assets/routepilot-runtime.zip`内嵌引擎。优先使用项目源码；离开源码目录后回退内嵌运行时，无需安装项目即可离线执行。
- `checksums.json`：两个包的SHA256。源码包内`submission_manifest.json`逐文件记录大小、SHA256和排除范围。
- 源码包根README使用本交付指南，避免把开发工作区的旧报告链接误当成随包材料。`docs/`其余历史指南仅为背景；旧reports/链接未随包提供。

## 全新环境安装

运行时只依赖Python标准库，不需要供应商Key。解压后首先直接运行，无需安装项目或构建工具：

```powershell
py -3 scripts/demo_routepilot.py --format text
```

可选：创建本机虚拟环境。需要安装项目时，先由操作者准备构建工具；新建Python 3.12+虚拟环境通常没有setuptools/wheel，未准备时不要直接执行离线pip安装：

```powershell
py -3 -m venv .venv
# 本地离线构建：环境需已安装setuptools>=68和wheel；本命令禁止联网拉依赖
.\.venv\Scripts\python.exe -m pip install --no-index --no-deps --no-build-isolation .
.\.venv\Scripts\python.exe scripts/demo_routepilot.py --date 2026-11-05 --format text
```

演示脚本会定位本目录的src，不必安装项目。若随交付目录另提供已构建wheel，可用`pip install --no-index --no-deps 路径.whl`安装普通CLI，不需要再次构建。
开发验证工具另列在`requirements-dev.txt`及`.[dev]`；联网安装工具与真实车次API是不同操作，应由操作者选择。
本地wheel安装可供普通CLI运行；源码及便携Skill均不包含私有站表，不将安装成功视为完整全国数据包。独立Skill的相对DB/缓存/拓扑路径以其自身目录解析，真实数据建议使用用户明确的绝对路径。

## 一条命令演示四项能力（零真实HTTP）

```powershell
.\.venv\Scripts\python.exe scripts/demo_routepilot.py --format text --output-dir reports/demo
```

默认使用中国本地明天作为**合成上车日**，不改变任何真实查询日期。`--date YYYY-MM-DD`可固定演示日期；`--case direct|transfer|two-transfers|alternatives`选单例，`--format json`获取演示集合的JSON。
演示集合本身成功退出0；其中无解案例保留原查询`exit_code=1`，不会把替代方案冒充原查询成功。此演示入口复用真实Skill脚本与原搜索引擎，禁止外部连接，不需要Key。

| 演示 | 预期（全部合成） |
| --- | --- |
| 直达 | 700元/0次；SYNTH-DIRECT，650元、5小时 |
| 自动一次中转 | 500元/最多1次；最快SYNTH-CW→SYNTH-WB，420元、7小时，武汉等待40分钟；较便宜380元、7小时30分钟 |
| 两次中转 | 500元/最多2次/最便宜；SYNTH-CW→SYNTH-WZ→SYNTH-ZB，340元、8小时 |
| 无解双方案 | 原500元且必须直达无解；A预算+150至650元，仍0次；B上限+1次，预算仍500元，最快420元/7小时 |

综合推荐采用已有Pareto集合内票价45%、耗时45%、中转次数10%的min-max归一化加权评分；不让Agent猜舒适度或自行编造推荐分数。

## CodeArts现场操作与演示话术

1. 在CodeArts打开解压后的完整源码目录，确认项目级`.codeartsdoer/skills/routepilot/SKILL.md`被加载；或导入便携Skill ZIP，离开源码目录时使用内嵌运行时。需要指定外部源码时传`--project-root`。具体按钮/格式以实际市场规则为准。
2. Agent提取自然语言并调用`plan_route.py --input 请求.json`，默认接收JSON后用中文展示；显式`--format text`仅供人类终端，不能为转换格式重复调用在线API。
3. 日期按现场中国本地日期解释。例如：“使用routepilot Skill，只用transfer-demo模拟数据，规划明天长沙到北京，500元内，最多中转一次，优先耗时。自动选择中转城市，中文展示车次、票价与等待时间；禁止联网。”
4. 展示真实脚本调用记录、模拟标识和0外部调用，再展示最快与便宜的权衡；接着改为必须直达，验证原条件无解与两类独立替代。
5. 最后解释：候选来自有限静态线索，不是全国已验证铁路拓扑；真实接口只能依据实际已获取的有效区间，未查询须标DATA_INCOMPLETE。

建议3分钟顺序：30秒问题与目标→60秒自动中转→45秒无解双方案→30秒Skill调用链与Pareto解释→15秒数据/额度边界。未录制的视频、未完成的平台操作不能在材料里写成已完成。

## 可复现测试与私有数据说明

默认提交包排除用户历史真实API响应、37站供应商静态清单、手工录入数据、数据库、密钥、原始运行日志及全部旧reports/。没有以合成响应替换真实历史样本，也没有给未知数据改标“真实”。

工作区完整验收包含依赖私有历史样本的`tests/test_juhe.py`。公开交付包缺该样本时不要声称全量相同测试可直接复现；使用下列**明确排除私有样本专项**的公开回归命令：

```powershell
.\.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_juhe.py -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src tests scripts examples .codeartsdoer/skills/routepilot/scripts
.\.venv\Scripts\python.exe -m mypy src/routepilot .codeartsdoer/skills/routepilot/scripts/plan_route.py --check-untyped-defs
```

有权使用的操作者将其真实历史响应另行放入`tests/fixtures/juhe/changsha_qingdao_success.json`后，方可运行相应完整样本验收。该专项含样本结构断言，不承诺任意其他响应都符合原样本断言。
测试默认清除真实Key并阻断外网；原始工作区的完整结果与解压包的公共回归结果应分开报告。示例和单元测试不会消耗真实聚合额度。

## 真实模式与剩余限制

当前不自动执行真实演示。JUHE_API_KEY只读环境变量；默认真实请求上限1，可能只覆盖直达。更多区间需明确本次调用预算；不重试，不用Mock补齐，不假装知道账号每日余量。
日期必须用用户明确要求的有效日期；示例含过去日期时不能静默改期。站点/运行日/跨站规则缺失、未知余票和过期数据须明确报告覆盖不足；不承诺全国最优或锁票成功。
默认提交包未包含供应商37站目录；会使用已存在的小型种子映射并继续报告覆盖不足。不同安装方式/目录不能被解释成已获取全国数据。
正式真实中转在线复核、CodeArts界面验收、视频录制、参赛身份及市场上传校验仍需实际完成。已核实的官方入口和未能读取的动态规则见`docs/competition_rules_checked.md`，不声称已满足未确认的大小、版权或格式要求。

## 提交前待填写清单

- [x] 按华为×小红书Skill创新赛准备，官方上传入口已核实
- [ ] 登录官方赛事页确认赛道/截止时间/材料格式/包限制；不采信冲突的第三方日期
- [ ] 参赛者姓名、团队、联系方式和作品署名（由参赛者填写）
- [ ] 权利声明：代码署名/开源许可、第三方数据及素材使用范围（未替作者选定开源许可证）
- [ ] CodeArts实际加载Skill与三条提示词的参数/结果核对记录
- [ ] 演示视频及截图（当前未代录制或上传）
- [ ] 复核SHA256、模拟标识、无密钥、无真实原始数据、无购票或全国最优误导
- [ ] 最终人工检查后上传平台；当前脚本只生成本地材料，不提交/发布
