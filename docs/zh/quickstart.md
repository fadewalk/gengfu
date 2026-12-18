# 更夫快速上手：从安装到收到第一条钉钉告警

> 目标：10 分钟内完成 部署 → 接入监控源 → 配置钉钉 → 收到告警通知 的完整闭环。
> 前置要求：一台能跑 Docker 的主机（Linux / macOS 均可），钉钉群一个。

## 第 1 步：部署（2 分钟）

```bash
mkdir gengfu && cd gengfu
curl -O https://raw.githubusercontent.com/fadewalk/gengfu/main/docker-compose.yml
docker compose up -d
```

等容器全部 healthy 后打开 `http://localhost:4000`。默认 NO_AUTH 免认证模式（内网试用），
生产环境请参考 [docker-compose.yml](https://github.com/fadewalk/gengfu/blob/main/docker-compose.yml) 内的注释配置 LDAP 认证与 MySQL。

## 第 2 步：接入监控源（3 分钟）

更夫不替代监控，而是承接监控的告警。以最常用的三种方式为例：

**方式 A：夜莺 Nightingale（原生接入，推荐）**

更夫内置夜莺原生 Provider，专用端点开箱可用（想在界面里看到专属地址与接入说明，可到
「Providers」安装 Nightingale，无需填任何认证信息）。在夜莺「告警管理 → 通知规则 → 新增」里
通知方式选 **HTTP**，地址填更夫的夜莺专用端点：

```
http://<更夫地址>:8080/alerts/event/nightingale
```

夜莺会推送完整事件结构，更夫自动解析 `rule_name`、`busigroup`（业务组）、`cluster`、
`severity` / `severity_s`、`tags` / `tags_map`、`trigger_time` 等字段；恢复事件
（`is_recovered=true`）按同指纹自动闭合对应告警。详见[接入夜莺指南](/nightingale)。

**方式 B：Prometheus（remote_write / Alertmanager webhook）**

在 Prometheus 的 `alertmanager.yml` 中把告警发到更夫：

```yaml
receivers:
  - name: gengfu
    webhook_configs:
      - url: http://<更夫地址>:8080/alerts/event/prometheus
```

**方式 C：任意系统（通用 Webhook）**

任何能发 HTTP POST 的系统都可以接入，更夫会自动解析常见告警格式。
在更夫界面「Providers → Webhook」里安装一个 webhook provider 即可获得专属地址。

接入成功后，更夫「Alerts」页会出现你的告警。

## 第 3 步：配置钉钉机器人（3 分钟）

1. 钉钉群里「设置 → 机器人 → 添加机器人 → 自定义」，安全设置选**加签**，复制 `SEC` 密钥
2. 复制 Webhook URL 中 `access_token=` 之后的参数
3. 更夫界面「Providers」→ 搜索 **DingTalk** → 填入 `access_token` 与 `secret` → 连接
   - 实例名建议就叫 `dingtalk`（与内置模板的引用名一致）

企业微信 / 飞书的接入方法见 [providers 文档目录](https://github.com/fadewalk/gengfu/tree/main/keep/providers)，
其中智谱 GLM 编程套餐订阅 key 的用法见[兼容性文档](https://github.com/fadewalk/gengfu/blob/main/docs/llm-compatibility-zh.md)。

## 第 4 步：创建通知工作流（1 分钟）

**新用户优先用「通知向导」**：打开「Workflows」页点「**通知向导**」按钮，
三步表单——选触发条件（预设严重度 / 业务组，或手写 CEL）→ 选渠道（钉钉 / 企微 / 飞书，
可绑定值班组与升级策略）→ 预览生成的 YAML 并保存。全程免手写 YAML/CEL，
会同时生成主通知工作流与可选的伴生升级工作流。

也可以直接启用内置模板：「Workflows → Templates」搜索「更夫」，置顶的「更夫推荐」分组
共 11 条 `gengfu-*` 模板，按用途分三类：

| 分组 | 模板 | 链路 |
|---|---|---|
| 告警通知 | 更夫 · Prometheus 告警钉钉通知 | Prometheus critical 告警 → 钉钉卡片 + 查看详情 |
| | 更夫 · 夜莺告警钉钉通知 | 夜莺 critical/warning 告警 → 钉钉（含恢复闭合） |
| | 更夫 · Zabbix 告警企业微信通知 | Zabbix 告警 → 企微（可 @ 值班人） |
| | 更夫 · 告警飞书卡片通知 | 高危告警 → 飞书卡片（按严重度配色） |
| 值班认领与升级 | 更夫 · 值班告警钉钉/企微/飞书通知（含认领） | 告警 → 当前值班人 + 免登录认领链接 |
| | 更夫 · 值班升级钉钉/企微/飞书通知 | 超时未认领 → 升级通知下一顺位 / @ 全组 |
| HTTP 自愈 | 更夫 · 磁盘告警自愈（HTTP 触发） | 磁盘 critical 告警 → 调用自愈接口 → 结果推钉钉并提醒人工复核 |

## 第 5 步：触发一条测试告警（1 分钟）

用 curl 模拟一条 critical 告警：

```bash
curl -X POST http://localhost:8080/alerts/event/prometheus \
  -H "Content-Type: application/json" \
  -d '{
    "alerts": [{
      "labels": {
        "alertname": "HighCPUUsage",
        "severity": "critical",
        "instance": "web-01:9100"
      },
      "annotations": {
        "summary": "CPU 使用率 95%",
        "description": "web-01 CPU 使用率超过 90%，持续 5 分钟"
      },
      "status": "firing"
    }]
  }'
```

几秒内钉钉群应收到卡片消息。没收到？按顺序检查：
1. 更夫「Workflows」页该工作流是否有执行记录（有记录但没收到 → 检查钉钉 token/加签密钥）
2. 告警的 `severity` 是否为 `critical`（模板只转发 critical）
3. 后端日志：`docker logs gengfu-backend`

**一键模拟 36 条中文级联故障风暴**（体验去重收敛与效能大盘）：

```bash
python scripts/simulate_gengfu_storm.py --check-health --create-rule --scenario all
```

脚本零第三方依赖，先探活再推送支付链路级联 / 主库连接池 / 夜莺业务组三场景约 36 条
中文告警，并自动创建演示聚合规则（同名已存在则跳过）。发送后到「Alerts」页看指纹去重、
「Incidents」页看 14 条支付级联告警收敛成 1 个事件、「Operations」页看降噪漏斗与 MTTR。
演练数据带 `storm=gengfu-drill` 标签，结束后按标签清理即可（详见脚本头部注释）。

## 进阶

- **AI 事件报告**：告警聚合为事件后，事件页点「报告」可生成中文分析报告（Settings → AI Configuration 里配 DeepSeek / GLM 等，兼容性实测见 [llm-compatibility-zh.md](https://github.com/fadewalk/gengfu/blob/main/docs/llm-compatibility-zh.md)）
- **个人告警订阅**：`/subscriptions` 页自助按 CEL 订阅告警，支持东八区跨午夜静默时段，钉钉/企微/飞书/Webhook 直达，见[效能大盘与告警订阅](/operations-and-subscriptions)
- **效能运营大盘**：`/operations` 页看「原始告警 → 指纹去重 → 事件收敛」三级降噪漏斗、MTTR、值班组 MTTA 排行与高频噪源
- **值班与调班**：设置 → 值班管理，配置日/周轮换、临时调班 / 节假日覆盖与多级升级策略，见[值班排班路线](/oncall-roadmap)
- **告警降噪**：多个同源告警会自动去重聚合；自定义去重规则见设置页
- **全局 AI 助手**：Web 右下角悬浮抽屉，自然语言查告警 / 排值班；写操作有二次确认卡片
- **MCP 与 Skill**：独立 [`gengfu_mcp`](https://github.com/fadewalk/gengfu/tree/main/gengfu_mcp) Server（13 个工具）+ [`skills/`](https://github.com/fadewalk/gengfu/tree/main/skills) 3 个标准运维 Skill，见 [MCP 与 Agent Skill](/mcp-skills)
- **海外集成**：默认隐藏了 55 个海外 SaaS/云服务，设置页「提供商可见性」可随时打开
