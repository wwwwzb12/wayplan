# 长沙→武汉：手动验证聚合真实查询

验证日期：2026-10-19。本次仅做代码接线检查、离线测试、密钥扫描和公开静态站点准备；**没有调用车次查询API，没有消耗真实额度，不能据此声称已完成线上联调。**

CLI已将 `--provider juhe` 接到JuheRailProvider，Skill脚本同样识别 `provider=juhe`、`allow_live_query` 和 `max_api_requests`。本次离线结果：**73 passed in 0.63s**。用户真实样本可正确解析8条区间、32条席别报价；保留同车次多站区间、票价和余票，不二次应用折扣。样本为长沙→青岛，不能证明长沙→武汉的当前车次。

发现默认8站映射不含武汉。因此新增 `data/reference/juhe_changsha_wuhan_stations.json`，从[聚合文档链接的公开静态站点文件](https://juhe.oss-cn-hangzhou.aliyuncs.com/api_file/817/all_train_stations.json)按城市提取37条记录，并保存来源侧文件。下载没有使用Key，也没有访问业务查询端点。它只是站点映射，不含模拟或真实车次/票价/余票，不证明查询结果全市完整。

## 在同一PowerShell手动执行

进入项目根目录后，先配置本地映射；如果当前终端尚未设置Key，再安全输入。不要把Key放到聊天、JSON或脚本常量中。

```powershell
Set-Location 'F:\Users\21952\华为+小红书'
$env:JUHE_STATIONS_FILE = (Resolve-Path '.\data\reference\juhe_changsha_wuhan_stations.json').Path
if (-not $env:JUHE_API_KEY) {
    $env:JUHE_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host '请输入聚合API Key（不回显）' -AsSecureString)).Password
}
```

然后执行下面**一条真实查询命令**，会尝试最多一次HTTP业务请求，不重试、不追加中转城市：

```powershell
.\.venv\Scripts\python.exe -m routepilot 长沙 武汉 2026-10-20 --provider juhe --allow-live-query --max-api-requests 1 --max-transfers 0 --preference fastest --format text
```

2026-10-19时，上述日期在接口有效窗口内；以后执行如日期已过，请用户明确选择有效日期。可显式查询明天，但这是另一种日期选择，不能代替原日期静默执行：

```powershell
.\.venv\Scripts\python.exe -m routepilot 长沙 武汉 ((Get-Date).AddDays(1).ToString('yyyy-MM-dd')) --provider juhe --allow-live-query --max-api-requests 1 --max-transfers 0 --preference fastest --format text
```

两条命令二选一，不要为了验证重复执行消耗额度。本次没有替用户执行它们。max-transfers=0明确本次只验证直达，不运行全国中转查询；未设置预算则核对全部返回席别。响应缓存保持关闭。

## 如何核对

- 调用显示success、供应商错误码0、外部调用尝试1/1；若失败，应显示错误类别和可用的供应商错误码，不自动切回Mock。
- 来源为“聚合数据ID817”，没有“模拟数据”或“本地样本回放”标记。
- 车次、实际上下车站、席别、票价和余票均来自本次响应。G1848/G942是青岛样本中的编号，不能强制要求武汉查询出现它们。
- “供应商返回的区间与席别”用于核对无票/未知/超预算记录；只有明确有票且符合约束的报价进入推荐。不能将无座当成坐席。
- 检查完整发到日期与历时是否一致，跨日不能仅比较钟点；来源获取时间应为本次查询。
- 出现DATA_INCOMPLETE不必然表示HTTP失败：该程序没有证明全市车站覆盖，仍会展示本次有效直达候选。要区分调用失败、返回空数组和覆盖不足。
- 错误时不要重复试很多次。超时也可能已消耗额度，剩余次数以聚合控制台为准。

如需继续核对，可提供本次终端结果正文（不包含Key或请求正文）；在看到这次真实响应之前，不能确认在线接通或给出具体武汉车次结论。

## 密钥检查范围

本目录不是Git仓库，`git rev-parse`返回not a git repository，无法列出Git跟踪文件或审计提交历史。扫描了项目源码、文档、报告/日志及Skill ZIP中的文本；按Key赋值/URL模式及独立或引号包围的32位十六进制字面量检查，未输出任何匹配值。

Key模式扫描最初覆盖197个文本项，命中两处均为明确的合成测试常量；补充32位字面量扫描覆盖200个文本项，没有新增命中。未发现真实Key或未解决疑似项。记录见 `reports/juhe_key_scan_verification.json`。

本执行环境中不存在JUHE_API_KEY，无法对实际Key作精确全文比对，也无法读取用户其他PowerShell会话的环境变量。扫描不覆盖项目外日志、Git远端/历史、运行时依赖缓存、临时目录、数据库及二进制文件，不能将模式扫描解释为绝对无泄露证明。核心搜索、Pareto及双方案算法未修改。
