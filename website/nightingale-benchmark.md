# 更夫 × 夜莺（Nightingale / FlashCat）能力对标

> 对标对象：夜莺监控 v8/v9（快猫星云 FlashCat 同源开源版，n9e.io）。
> 定位先行：夜莺是**监控告警引擎**（采集判定层），更夫是**告警之后的平台**（聚合响应层）——
> 两者是上下游关系而非竞品，本文对标的是「用户从夜莺迁移/组合使用时，更夫补不补得上」。

## 一、能力矩阵

| 能力 | 夜莺 v8/v9 | 更夫现状 | 差距结论 |
|---|---|---|---|
| 多数据源告警规则判定 | ✅ 强项（Prometheus/VM/ES/CH 等 10+） | ❌ 不做（定位边界） | 不补，监控层留给夜莺 |
| 告警接入汇聚 | ✅ 内置 | ✅ 130+ 个 provider + webhook，含夜莺原生 Provider（`/alerts/event/nightingale`） | 等价 |
| 去重降噪关联 | 基础聚合 | ✅ 指纹去重 + CEL 关联 + AI 关联 | 更夫强 |
| 通知规则（媒介模板化） | ✅ 规则上直配钉钉/短信/电话/HTTP/脚本 | ✅ **通知模板向导已落地（P2）**：三步表单免 YAML，一键生成通知 + 升级工作流 | 已拉平 |
| 订阅规则（个人订阅） | ✅ 按等级/规则订阅事件 | ✅ **已落地（P1）**：`/subscriptions` 按 CEL 自助订阅，东八区跨午夜静默时段，钉钉/企微/飞书/Webhook 直达 | 已拉平 |
| 屏蔽/静默规则 | ✅ 屏蔽规则 | ✅ 维护窗口（maintenance windows） | 等价 |
| 事件中心 | ✅ 事件列表/认领 | ✅ 更完整（关联、时间线、AI 报告） | 更夫强 |
| 自愈（告警触发脚本） | ✅ ident + 权限校验 | ✅ **HTTP 自愈内置模板已落地（P3 起步）**：`gengfu-self-heal-http`，bash/python provider 可扩展 | 已拉平（起步） |
| 值班排班 | ❌ 本体无（FlashDuty 才有） | ✅ P1-P3 已落地（排班/认领/升级/Override/MTTA） | **更夫强** |
| 效能运营大盘 | ⚠️ 侧重监控视图 | ✅ **已落地（`/operations`）**：三级降噪漏斗、MTTR、值班组 MTTA/认领率排行、高频噪源 Top | **更夫强** |
| 仪表盘可视化 | ✅ 内置时序大盘 | ❌ 不做时序监控大盘 | 不补（可视化归 Grafana / 夜莺） |
| AI 分析 | ❌ 无原生 LLM | ✅ 国产模型直连（DeepSeek/GLM 实测）、中文报告、全局 AI 助手与 MCP/Skill | **更夫强** |
| 中文化 | ✅ | ✅ | 等价 |

## 二、建议吸收的三件事（按优先级，均已落地）

### P1：订阅规则（个人告警订阅）——已落地

夜莺用户最顺手的「我关心某类告警，私聊通知我」能力，原先只能靠管理员建工作流实现。

- 落地形态：`/subscriptions` 页自助「订阅」入口 → 按预设/CEL/等级过滤（`POST /subscriptions/validate-cel` 实时校验）→ 通知走钉钉/企微/飞书/Webhook；
- 数据模型：订阅表（user_id + CEL + 渠道 + 静默时段），静默时段支持东八区（`Asia/Shanghai`）跨午夜；
- 专题文档：[效能大盘与告警订阅](/operations-and-subscriptions)。

### P2：通知向导（把工作流翻译成表单）——已落地

更夫的通知能力不输夜莺，原先要求用户理解工作流 YAML——门槛高于夜莺的通知规则表单。

- 落地形态：不做新引擎，做「通知模板向导」：选触发条件（预设/CEL，预设含 Nightingale/Prometheus/Zabbix）→ 选媒介（钉钉/企微/飞书，可绑定值班组与升级策略）→ 预览 YAML → 保存为工作流；
- 本质是 gengfu-* 内置模板的表单化包装（`/notification-wizard/meta` / `/preview` / `/create`），复用度极高。

### P3：自愈模板库——已起步

工作流引擎能力等价于夜莺自愈，补上了开箱即用的第一条模板：

- 已内置 `gengfu-self-heal-http`（磁盘 critical 告警自动调用自愈接口 + 结果推送与人工复核提醒），bash/python provider 可按需扩展，文档见[快速上手](/quickstart)第 4 步模板分组。

## 三、明确不跟的

- **多数据源告警判定**：定位边界，监控层继续交给夜莺/Prometheus/Zabbix；
- **Prometheus 时序监控大盘**：可视化归 Grafana / 夜莺，更夫的差异化在告警后链路、效能运营大盘与 AI。

## 四、一句话卖点（对外口径）

夜莺管「告警的产生」，更夫管「告警的一生」：聚合降噪、值班通知、事件管理、AI 分析、自动处置——并补上夜莺本体没有的值班排班与 AI 能力。

## 参考来源

- [夜莺 v8 通知规则与 Flashduty 分工](https://flashcat.cloud/blog/nightingale-vs-flashduty)
- [夜莺订阅规则文档（v8）](https://flashcat.cloud/docs/content/flashcat-monitor/nightingale-v8/usecase/subscribe)
- [夜莺告警引擎架构（屏蔽/通知/订阅/事件 Pipeline）](https://flashcat.cloud/blog/grafana-n9e-alerting)
- [夜莺告警自愈机制](https://www.cnblogs.com/ulricqin/p/18180258)
