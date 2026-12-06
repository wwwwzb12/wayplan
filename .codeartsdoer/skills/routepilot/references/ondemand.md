# 按需模式：本阶段仅模拟

用户不必先提供CSV。**MockOnDemandProvider是脚本内部Python类，实际JSON必须使用 `"provider": "ondemand"`，不是 `"provider": "MockOnDemandProvider"` 或 `"mock"`。** Agent将自然语言解析为既有请求字段，调用同一plan_route.py；脚本命令行接受--input/--project-root/--format，不能传--provider；默认JSON，显式--format text为中文。项目CLI `python -m routepilot` 则使用--provider ondemand。完整JSON和两种命令已内嵌于 [SKILL.md](../SKILL.md)，无需搜索源码。

可选cache_path默认是项目内data/ondemand/mock-v1.sqlite，相对路径以项目根目录解析。此参数只用于按需模式，不与db_path/source_id/as_of混用。旧mock/sqlite的默认和功能保持兼容。

本阶段只有本地 MockOnDemandProvider，来源ID routepilot-ondemand-mock-v1。全部车次、价格、余票和拓扑均为模拟。覆盖长沙、武汉、郑州、北京；不是全国真实API。数据在查询时获取，缺失部分不会用其他来源补齐。

输出沿用原路线和双方案字段，增加：

- acquisition.status：COMPLETE_WITHIN_SCOPE 或 DATA_INCOMPLETE，只声明有限数据范围。
- acquisition.issues / reason_codes：超时、失败、过期、拓扑不足、余票未知、记录不一致等。
- acquisition.candidate_intervals / dated_queries / max_transfers_covered：实际候选范围；默认包含中转替代上限4次所需区间。
- acquisition.stats：缓存命中、提供器请求、去重次数，AVAILABLE/UNAVAILABLE/UNKNOWN观测统计。
- data_freshness.observations：每种数据的source_id、查询区间/日期、fetched_at、valid_until、complete。缓存命中不续期，未知/过期余票不加入搜索。

本地默认TTL上限：拓扑及车站/换乘规则7天，时刻表24小时，票价6小时，余票45秒，空查询15秒；仍受来源更短有效期限制。它们是模拟开发策略，不是任何真实提供方的更新承诺。

`status=data_incomplete` 时 ok=false、退出码1。engine_status保留引擎状态，route_found说明是否已有有效候选。即使有候选，也说明数据不足，不能说现实无车、确认无可购车票或全国最优。完整有限数据内无解仍是no_route；它也只针对本次数据，不能代表现实情况。

原条件无解会同时给 budget、transfers 两个方向，保持其他硬约束不变；数据不完整时无结果方向为data_incomplete。替代成功也不是原条件成功。两方向均需展示来源、放宽幅度、配置边界和新鲜度；用户选定后才提交返回的query。不能补造车次或同时放宽预算和中转。

测试提示词：

> 调用项目级 routepilot Skill，使用按需模拟数据，规划2026年11月1日长沙到北京，预算500元，最多2次中转，优先总耗时。不要要求我提前录入CSV。展示来源和新鲜度。

> 用相同日期和城市、按需模拟数据，预算300元，最多0次中转；原条件无解时同时展示提高预算和增加中转两类独立建议。

> 用按需模式查询广州到北京。如果超出当前拓扑，明确返回DATA_INCOMPLETE，不要改用其他模拟网络或声称现实无车。
