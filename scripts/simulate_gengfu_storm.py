#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""更夫（Keep 硬分叉）中文级联故障演练脚本 —— 零第三方依赖，仅用 Python 标准库。

模拟 30～40 条逼真的中文微服务级联故障风暴（默认全部约 36 条），推送到更夫告警接入端点：

- 默认（--source auto）：
    prometheus / db-pool 场景：Prometheus Alertmanager Webhook 格式
        -> POST {api_url}/alerts/event/prometheus
    nightingale 场景：夜莺（Nightingale n9e）原生载荷
        -> POST {api_url}/alerts/event/nightingale（原生夜莺 Provider 端点）
- --source webhook：
    AlertDto 兼容平铺 JSON -> POST {api_url}/alerts/event（通用接入端点）

注意：绝不推 POST /alerts/event/webhook —— webhook Provider 是出站通知 Provider、
未实现 _format_alert，推过去会在异步 process_event 里静默抛 NotImplementedError
导致告警丢失（E2E 真机测试发现的 Bug #1）。

场景（--scenario）：
  payment-cascade  支付链路级联：Redis 超时 -> 支付核心连接池打满 -> 订单接口 502（14 条）
  db-pool          主库连接池耗尽与慢查询：锁等待 / 主从延迟 / 慢 SQL（12 条）
  nightingale      夜莺 busigroup 业务组格式告警（固定走原生夜莺端点，10 条）
  all              全部场景，约 36 条（默认）

认证与分组透传（与仓库现状对齐）：
  - X-API-KEY / Authorization: Bearer：keep/api/middlewares.py:24-30（本脚本统一用 X-API-KEY）
  - X-Keep-Group-Id：可选 --group-id，见 keep/api/routes/alerts.py:210
  - --create-rule 走 POST /rules（RuleCreateDto，keep/api/routes/rules.py:25；
    sqlQuery.sql 必填，见 rules.py:112-113），先 GET /rules 幂等检查，
    同名规则已存在则跳过不报错。

推荐演练步骤：
  1. python scripts/simulate_gengfu_storm.py --dry-run --scenario all   # 先干跑检查载荷
  2. python scripts/simulate_gengfu_storm.py --check-health              # 确认后端在线
  3. python scripts/simulate_gengfu_storm.py --create-rule               # 创建聚合规则
  4. python scripts/simulate_gengfu_storm.py --check-health --create-rule
     --scenario all --delay 0.05                                        # 发送风暴
  5. Web 端观察支付级联告警被规则「更夫演练-支付链路级联聚合」聚合成 1 个 Incident；
     再验证值班通知模板是否正确 @ 值班人（钉钉/企微 markdown 下 @ 有降级，
     飞书走 at_emails 邮箱 @）。
  6. 演练结束后：按标签 storm=gengfu-drill 清理演练告警，并删除
     名为「更夫演练-支付链路级联聚合」的演示规则，避免残留影响生产。

用法示例：
  python scripts/simulate_gengfu_storm.py --dry-run --scenario all
  python scripts/simulate_gengfu_storm.py --scenario payment-cascade --delay 0.1
  KEEP_API_URL=http://10.0.0.8:8080 KEEP_API_KEY=xxx \\
      python scripts/simulate_gengfu_storm.py --group-id <uuid> \\
          --check-health --create-rule --scenario all
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

# 演练标记：每条告警都带 storm=gengfu-drill 标签（清理演练数据用）
# 与 storm_id=<每轮唯一 uuid>（区分不同轮次）。
STORM_LABEL = "gengfu-drill"

# --create-rule 的演示关联规则名（幂等：同名规则已存在则跳过不报错）。
DEMO_RULE_NAME = "更夫演练-支付链路级联聚合"
# 规则按告警名关键词把支付级联告警自动聚合成 1 个 Incident；
# 关键词与 db-pool / nightingale 场景的告警名刻意错开，避免误聚合。
DEMO_RULE_KEYWORDS = ["Redis", "支付", "订单接口", "交易", "退款", "风控", "账户余额"]

SCENARIO_GUIDES = {
    "payment-cascade": (
        "场景一：支付链路级联（14 条）\n"
        "  Redis 超时 -> 支付核心连接池打满 -> 订单接口 502，下单/交易/退款/风控连锁告警。\n"
        "  预期演练效果：配合 --create-rule，14 条支付级联告警自动聚合成 1 个 Incident，\n"
        "  验证值班 @ 与升级链路（oncall / oncall-escalation 模板）。"
    ),
    "db-pool": (
        "场景二：主库连接池耗尽与慢查询（12 条）\n"
        "  MySQL 主库连接池 100% -> 慢查询/锁等待 -> 主从延迟 -> 磁盘 IO 饱和。\n"
        "  预期演练效果：验证基础设施类告警的降噪与根因定位\n"
        "  （根因通常在最先触发的 2~3 条）。"
    ),
    "nightingale": (
        "场景三：夜莺 busigroup 业务组格式告警（10 条，固定走原生夜莺端点）\n"
        "  夜莺（n9e）按业务组（支付业务组/基础架构组/电商业务组/数据平台组）推送告警。\n"
        "  预期演练效果：验证夜莺载荷经 POST /alerts/event/nightingale 的原生接入\n"
        "  （自动解析 busigroup/severity_s/is_recovered）与中文展示。"
    ),
}

# ---------------------------------------------------------------------------
# 场景数据：payment-cascade 支付链路级联（Prometheus 告警名用中文短语）
# (alertname, service, severity, team, instance, summary, description)
# ---------------------------------------------------------------------------
PAYMENT_CASCADE = [
    ("Redis 连接超时率超阈值", "redis-cache", "critical", "基础架构组",
     "redis-01.prod.gengfu.local:6379",
     "支付链路缓存层开始超时，级联故障起点",
     "redis_timeout_errors_ratio > 15% 持续 2 分钟，支付网关与支付核心的缓存读写大量超时，疑似主节点内存达到 maxmemory 或网络抖动。"),
    ("Redis 主从复制延迟持续堆积", "redis-cache", "warning", "基础架构组",
     "redis-02.prod.gengfu.local:6379",
     "缓存层主从延迟扩大，只读流量仍指向从节点",
     "redis_repl_backlog 延迟已达 480MB 且持续增长，读流量切换窗口风险上升。"),
    ("支付网关 Redis 缓存命中率骤降", "payment-gateway", "warning", "支付平台组",
     "payment-gateway-7f9c6d-pgz9s",
     "网关本地缓存大量穿透，回源压力向下游传导",
     "cache_hit_ratio 从 98% 跌至 61%，token 校验与路由信息回源 DB，正在放大主库压力。"),
    ("支付核心服务连接池打满", "payment-core", "critical", "支付平台组",
     "payment-core-6b8f5c-xk2lm",
     "级联第二跳：支付核心 DB 连接池耗尽",
     "payment-core hikari 活跃连接 200/200，等待队列 1800+，获取连接平均等待 4.2s，下单主链路开始阻塞。"),
    ("支付核心接口 P99 延迟飙升", "payment-core", "critical", "支付平台组",
     "payment-core-6b8f5c-xk2lm",
     "支付核心接口延迟越过 SLO 红线",
     "POST /api/v1/pay P99 由 220ms 升至 5.8s，超时率 22%，网关侧重试流量翻倍。"),
    ("支付下单接口错误率超过 15%", "payment-core", "critical", "支付平台组",
     "payment-core-6b8f5c-qw7bn",
     "下单主链路错误率突破熔断阈值",
     "POST /api/v1/order/create 5 分钟错误率 17.3%，主要为连接池等待超时与缓存读取失败。"),
    ("订单接口 HTTP 502 比例激增", "order-api", "critical", "交易平台组",
     "order-api-58d4e1-mz3vq",
     "级联第三跳：订单接口对上游 502",
     "order-api 无状态实例 3/8 重启中，ingress 到订单接口的 502 比例 3 分钟内从 0.4% 升至 31%。"),
    ("订单接口创建订单超时失败", "order-api", "critical", "交易平台组",
     "order-api-58d4e1-pl6kd",
     "创建订单主流程大面积超时",
     "创建订单 P99 达 9.6s，超时熔断已触发，客户端重试风暴正在放大写入压力。"),
    ("交易服务 RPC 调用超时率上升", "trade-service", "critical", "交易平台组",
     "trade-service-3c2a9f-tg8yr",
     "交易服务对支付/账务的 RPC 超时级联扩散",
     "trade-service 调用 payment-core 超时率 28%，dubbo 线程池占用 92%，开始向账务链路传导。"),
    ("退款服务消息队列积压", "refund-service", "warning", "交易平台组",
     "refund-service-91e7b2-hj4wp",
     "退款补偿链路开始积压",
     "refund-topic 堆积 12.4 万条，消费延迟 25 分钟，退款时效 SLA 即将击穿。"),
    ("支付回调通知投递失败", "notify-service", "warning", "支付平台组",
     "notify-service-a5d1c8-kq9zr",
     "支付结果通知下游失败率上升",
     "回调重试队列投递失败率 9.8%，商户侧回调积压，需要关注对账延迟。"),
    ("风控服务调用失败率上升", "risk-control", "warning", "风控平台组",
     "risk-control-2f6g3h-bn5vc",
     "风控决策依赖支付核心数据，开始连锁受累",
     "风控规则引擎调用支付上下文接口失败率 13%，降级策略已切换为放行+事后复核模式。"),
    ("账户余额查询服务过载", "account-service", "critical", "账务平台组",
     "account-service-4h8j2k-lm0pq",
     "账务查询链路过载，余额展示开始降级",
     "余额查询 QPS 超容量 140%，P99 3.4s，只读从库连接已排队，前端已切换「余额刷新中」降级样式。"),
    ("支付网关上游熔断器开启", "payment-gateway", "critical", "支付平台组",
     "payment-gateway-7f9c6d-rs8tu",
     "级联顶点：网关对支付核心熔断，全链路进入半开状态",
     "sentinel 熔断器 payment-core 进入 OPEN，网关返回限流码比例 41%，建议立即扩容支付核心或切换备用链路。"),
]

# ---------------------------------------------------------------------------
# 场景数据：db-pool 主库连接池耗尽与慢查询
# ---------------------------------------------------------------------------
DB_POOL = [
    ("MySQL 主库连接池使用率达到 100%", "mysql-primary", "critical", "数据库组",
     "mysql-primary-01.prod.gengfu.local:3306",
     "主库连接池全面耗尽",
     "max_connections=2000，当前 Threads_connected=1998，连接队列排队严重。"),
    ("MySQL 主库活跃连接数超过上限", "mysql-primary", "critical", "数据库组",
     "mysql-primary-01.prod.gengfu.local:3306",
     "活跃连接超过安全水位",
     "Threads_running 持续 1200+，上下文切换开销放大，CPU sys 占比 38%。"),
    ("主库慢查询数量激增", "mysql-primary", "warning", "数据库组",
     "mysql-primary-01.prod.gengfu.local:3306",
     "慢查询激增拖垮连接池",
     "5 分钟慢查询（>1s）计数 3120 条，集中在流水表按商户号+时间范围的全扫查询。"),
    ("订单表锁等待超时", "order-db", "critical", "数据库组",
     "mysql-primary-02.prod.gengfu.local:3306",
     "行锁等待大量超时",
     "innodb_lock_wait_timeout 触发 890 次/分钟，订单表热点行被批量任务长期持有。"),
    ("主从复制延迟超过 60 秒", "mysql-replica", "warning", "数据库组",
     "mysql-replica-01.prod.gengfu.local:3306",
     "只读从库数据开始滞后",
     "Seconds_Behind_Master=67s 并持续扩大，从库读到的余额/状态可能过期。"),
    ("业务库连接池获取等待超时", "core-db", "critical", "数据库组",
     "core-db-proxy.prod.gengfu.local:3306",
     "代理层连接池等待队列打满",
     "db proxy 等待获取连接的 P99 达 3.1s，排队 4200，应用侧批量报获取连接超时。"),
    ("全表扫描告警：订单流水表", "order-db", "warning", "数据库组",
     "mysql-primary-02.prod.gengfu.local:3306",
     "订单流水表出现全表扫描",
     "select_count_scan 订单流水表 5 分钟 42 次，单次扫描 800 万行，疑似缺失联合索引。"),
    ("MySQL 查询吞吐超过容量水位", "mysql-primary", "warning", "数据库组",
     "mysql-primary-01.prod.gengfu.local:3306",
     "QPS 越过容量红线",
     "QPS 峰值 41000（容量水位 35000），建议开启只读分流或临时扩容。"),
    ("数据库磁盘 IO 使用率超过 90%", "mysql-primary", "warning", "数据库组",
     "mysql-primary-01.prod.gengfu.local:3306",
     "数据盘 IO 接近饱和",
     "nvme0n1 util 93%，iowait 18%，redo 与 binlog 刷盘互相争抢 IO。"),
    ("慢 SQL 单条执行超过 5 秒", "core-db", "critical", "数据库组",
     "mysql-primary-02.prod.gengfu.local:3306",
     "大事务/慢 SQL 逐条出现",
     "top 慢 SQL 执行 12.8s（对账汇总统计语句），未走索引且持有大量行锁。"),
    ("只读从库查询请求堆积", "mysql-replica", "warning", "数据库组",
     "mysql-replica-01.prod.gengfu.local:3306",
     "从库查询队列堆积",
     "从库 handler_read_rnd_next 激增，待执行查询队列 6.2 万，读扩散已影响报表链路。"),
    ("元数据锁阻塞写入流程", "order-db", "critical", "数据库组",
     "mysql-primary-02.prod.gengfu.local:3306",
     "DDL 引发元数据锁级联阻塞",
     "凌晨批量的 DDL 变更未结束，MDL 阻塞全部订单表写入，需要 DBA 立即 kill 或回滚变更。"),
]

# ---------------------------------------------------------------------------
# 场景数据：nightingale 夜莺业务组告警（夜莺风格 JSON，走 webhook 通道）
# (rule_name, severity_s, service, busigroup, summary, notify_users)
# ---------------------------------------------------------------------------
NIGHTINGALE = [
    ("接口可用性探测失败", "S1", "pay-openapi", "支付业务组",
     "拨测探针连续 3 个周期失败，可用性 97.2%（目标 99.95%）", ["王建国", "刘敏"]),
    ("网关 5xx 比例持续升高", "S1", "pay-gateway", "支付业务组",
     "网关 5xx 比例 5.7%（阈值 1%），上游支付核心贡献主要错误来源", ["王建国"]),
    ("缓存集群内存使用率超限", "S2", "middleware-cache", "基础架构组",
     "缓存集群内存使用率 91%（阈值 85%），逐出策略即将触发", ["赵磊"]),
    ("Nginx 入口 QPS 骤降", "S2", "ingress-nginx", "基础架构组",
     "入口 QPS 10 分钟内下降 63%，疑似上游服务故障导致流量提前止损", ["赵磊"]),
    ("下游依赖超时率上升", "S2", "pay-bff", "支付业务组",
     "BFF 聚合接口对下游依赖超时率 11%，熔断降级开关已自动打开", ["刘敏"]),
    ("K8s Pod 重启次数异常", "S1", "k8s-cluster-prod", "基础架构组",
     "pay 命名空间 15 分钟内 9 个 Pod 重启（OOMKilled 7 个），存活探针连环失败", ["赵磊"]),
    ("秒杀活动流量突增", "S2", "seckill-activity", "电商业务组",
     "秒杀场次开始前 10 分钟预热流量已超上届峰值 20%，建议提前扩容", ["陈涛"]),
    ("CDN 回源失败率上升", "S2", "cdn-edge", "基础架构组",
     "华东 CDN 节点回源失败率 6.3%（阈值 2%），源站负载偏高", ["赵磊"]),
    ("购物车服务错误率告警", "S1", "cart-service", "电商业务组",
     "加购/结算接口错误率 8.9%，依赖的优惠券服务超时为主要根因", ["陈涛"]),
    ("Flink 作业反压持续告警", "S3", "flink-rt-job", "数据平台组",
     "实时大屏作业反压 12 分钟，checkpoint 对齐超时，Kafka 源分区堆积", ["孙悦"]),
]

SEVERITY_S_TO_KEEP = {"S1": "critical", "S2": "warning", "S3": "info"}


# ---------------------------------------------------------------------------
# 载荷构造
# ---------------------------------------------------------------------------

def build_prometheus_alert(entry, storm_id, environment):
    """构造 Prometheus Alertmanager Webhook 载荷（{alerts:[...]}，单条 alert）。

    与 keep/providers/prometheus_provider/prometheus_provider.py 的
    _format_alert 对齐：labels.alertname 作为告警名，annotations.description/
    summary 作为描述，labels 键统一小写后挂为告警属性。
    """
    alertname, service, severity, team, instance, summary, description = entry
    labels = {
        "alertname": alertname,
        "service": service,
        "severity": severity,
        "environment": environment,
        "team": team,
        "instance": instance,
        "storm": STORM_LABEL,
        "storm_id": storm_id,
    }
    annotations = {
        "summary": summary,
        "description": description,
        "grafana_panel": "http://grafana.gengfu.local/d/paycore/trade-overview",
        "runbook": "https://wiki.gengfu.local/runbook/{}".format(alertname),
    }
    return {
        "receiver": "keep",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": labels,
                "annotations": annotations,
                "startsAt": time.strftime(
                    "%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - 30)
                ),
                "endsAt": "0001-01-01T00:00:00Z",
                "generatorURL": "http://prometheus.gengfu.local/graph",
                "fingerprint": uuid.uuid4().hex,
            }
        ],
    }


def build_nightingale_event(entry, storm_id, environment, seq):
    """构造夜莺（n9e）busigroup 业务组格式原生载荷。

    默认推送到原生端点 /alerts/event/nightingale（NightingaleProvider
    自动解析 rule_name/severity_s/is_recovered/trigger_time/labels）。
    顶层保留 Keep 友好字段（name/severity/status/service），labels 携带
    夜莺原生 busigroup 业务组标签。
    """
    rule_name, severity_s, service, busigroup, summary, notify_users = entry
    trigger_time = int(time.time()) - 60
    return {
        # --- Keep 友好顶层字段 ---
        "name": rule_name,
        "description": summary,
        "severity": SEVERITY_S_TO_KEEP.get(severity_s, "info"),
        "status": "firing",
        "service": service,
        "environment": environment,
        "source": ["nightingale"],
        # --- 夜莺原生字段 ---
        "event_id": 202600000000 + seq,
        "rule_id": 100 + (seq % 20),
        "rule_name": rule_name,
        "rule_note": summary,
        "severity_s": severity_s,
        "event_status": "triggering",
        "is_recovered": False,
        "trigger_time": trigger_time,
        "send_time": trigger_time + 5,
        "notify_users": notify_users,
        "labels": {
            "busigroup": busigroup,
            "service": service,
            "storm": STORM_LABEL,
            "storm_id": storm_id,
        },
    }


def to_generic_alert_payload(payload):
    """--source webhook 模式：补齐 AlertDto 必填/兼容字段。

    Bug 修复：绝不再推 /alerts/event/webhook —— webhook Provider 是出站通知
    Provider、未实现 _format_alert，推过去会在异步 process_event 里静默抛
    NotImplementedError 丢告警。改为推通用入口 POST /alerts/event，要求
    AlertDto 兼容字段：name/severity/status/description/service/environment/
    source=["webhook"]/labels/fingerprint（id 与 lastReceived 为必填）。
    """
    generic = dict(payload)
    generic.setdefault("id", str(generic.get("event_id") or uuid.uuid4().hex))
    generic.setdefault(
        "lastReceived",
        time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
    )
    generic["source"] = ["webhook"]
    generic.setdefault("fingerprint", uuid.uuid4().hex)
    return generic


def build_webhook_alert_from_prometheus(entry, storm_id, environment):
    """--source webhook 时，把 Prometheus 场景告警转成平铺 JSON。

    经 to_generic_alert_payload 补齐后推通用入口 /alerts/event。
    """
    alertname, service, severity, team, instance, summary, description = entry
    busigroup = "支付业务组" if service in (
        "payment-gateway", "payment-core", "order-api", "trade-service",
        "refund-service", "notify-service", "risk-control", "account-service",
        "redis-cache",
    ) else "数据库组"
    return {
        "name": alertname,
        "description": description,
        "severity": severity,
        "status": "firing",
        "service": service,
        "environment": environment,
        "source": ["webhook"],
        "event_id": int(time.time()),
        "rule_name": alertname,
        "event_status": "triggering",
        "is_recovered": False,
        "trigger_time": int(time.time()) - 60,
        "labels": {
            "busigroup": busigroup,
            "team": team,
            "instance": instance,
            "storm": STORM_LABEL,
            "storm_id": storm_id,
        },
        "annotations": {"summary": summary},
    }


def build_storm(args):
    """按场景与通道生成待发送的 (scenario, url, payload, 展示名) 列表。"""
    api_url = args.api_url.rstrip("/")
    storm_id = "drill-{}".format(uuid.uuid4().hex[:8])
    tasks = []

    scenarios = ["payment-cascade", "db-pool", "nightingale"] \
        if args.scenario == "all" else [args.scenario]

    prometheus_endpoint = api_url + "/alerts/event/prometheus"
    nightingale_endpoint = api_url + "/alerts/event/nightingale"
    # Bug 修复：--source webhook 改推通用入口 /alerts/event（AlertDto 兼容），
    # 绝不再推 /alerts/event/webhook（webhook Provider 未实现 _format_alert，
    # 推过去会在异步 process_event 里静默抛 NotImplementedError 丢告警）。
    generic_endpoint = api_url + "/alerts/event"

    for scenario in scenarios:
        if scenario == "payment-cascade":
            for entry in PAYMENT_CASCADE:
                if args.source == "webhook":
                    tasks.append((scenario, generic_endpoint,
                                  to_generic_alert_payload(
                                      build_webhook_alert_from_prometheus(
                                          entry, storm_id, args.environment)),
                                  entry[0]))
                else:
                    tasks.append((scenario, prometheus_endpoint,
                                  build_prometheus_alert(
                                      entry, storm_id, args.environment),
                                  entry[0]))
        elif scenario == "db-pool":
            for entry in DB_POOL:
                if args.source == "webhook":
                    tasks.append((scenario, generic_endpoint,
                                  to_generic_alert_payload(
                                      build_webhook_alert_from_prometheus(
                                          entry, storm_id, args.environment)),
                                  entry[0]))
                else:
                    tasks.append((scenario, prometheus_endpoint,
                                  build_prometheus_alert(
                                      entry, storm_id, args.environment),
                                  entry[0]))
        else:  # nightingale：夜莺业务组格式，固定走原生夜莺端点
            for seq, entry in enumerate(NIGHTINGALE, start=1):
                if args.source == "webhook":
                    tasks.append((scenario, generic_endpoint,
                                  to_generic_alert_payload(
                                      build_nightingale_event(
                                          entry, storm_id, args.environment,
                                          seq)),
                                  entry[0]))
                else:
                    tasks.append((scenario, nightingale_endpoint,
                                  build_nightingale_event(
                                      entry, storm_id, args.environment, seq),
                                  entry[0]))
    return storm_id, tasks


# ---------------------------------------------------------------------------
# HTTP（仅标准库 urllib）
# ---------------------------------------------------------------------------

def http_json(method, url, api_key, payload=None, group_id=None, timeout=15):
    """标准库 HTTP JSON 请求；返回 (status_code, body_text)。"""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-API-KEY": api_key,
    }
    if group_id:
        headers["X-Keep-Group-Id"] = group_id
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") \
        if payload is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        return -1, str(exc)


def check_health(args):
    status, body = http_json(
        "GET", args.api_url.rstrip("/") + "/healthcheck",
        args.api_key, group_id=args.group_id)
    if status == 200:
        print("[健康检查] OK  GET {}/healthcheck -> 200".format(
            args.api_url.rstrip("/")))
        return True
    print("[健康检查] 失败  status={} body={}".format(status, body[:200]),
          file=sys.stderr)
    return False


def create_rule_payload():
    """POST /rules 的 RuleCreateDto（keep/api/routes/rules.py:25-41）。

    注意：sqlQuery.sql 必填（rules.py:112-113 空值直接 400），这里用
    与 demo_mode.py 相同的 name LIKE 参数化写法；celQuery 与 sqlQuery
    语义一致，按告警名关键词匹配支付级联告警。
    """
    sql = "(" + " or ".join(
        "(name like :name_{})".format(i + 1)
        for i in range(len(DEMO_RULE_KEYWORDS))
    ) + ")"
    params = {
        "name_{}".format(i + 1): "%{}%".format(keyword)
        for i, keyword in enumerate(DEMO_RULE_KEYWORDS)
    }
    cel = " || ".join(
        '(name.contains("{}"))'.format(keyword)
        for keyword in DEMO_RULE_KEYWORDS
    )
    return {
        "sqlQuery": {"sql": sql, "params": params},
        "ruleName": DEMO_RULE_NAME,
        "celQuery": cel,
        "timeframeInSeconds": 86400,
        "timeUnit": "hours",
        "groupingCriteria": [],
        "groupDescription": "更夫演练规则：把支付链路级联告警（Redis 超时 -> "
                            "支付核心连接池打满 -> 订单接口 502）自动聚合成 "
                            "1 个 Incident。演练完请删除本规则。",
        "requireApprove": False,
        "resolveOn": "never",
        "createOn": "any",
        "threshold": 1,
        "assignee": None,
    }


def create_rule(args):
    """幂等创建演示关联规则：同名规则已存在则跳过不报错。"""
    url = args.api_url.rstrip("/") + "/rules"
    if args.dry_run:
        print("[创建规则] [dry-run] POST {}".format(url))
        print(json.dumps(create_rule_payload(), ensure_ascii=False, indent=2))
        return True

    # 幂等检查：GET /rules 比对规则名（规则对象 name 字段，见
    # keep/api/models/db/rule.py:36）。
    status, body = http_json("GET", url, args.api_key, group_id=args.group_id)
    if status == 200:
        try:
            existing = json.loads(body)
            if any(rule.get("name") == DEMO_RULE_NAME for rule in existing):
                print("[创建规则] 规则「{}」已存在，跳过创建".format(DEMO_RULE_NAME))
                return True
        except ValueError:
            print("[创建规则] /rules 响应解析失败，继续尝试直接创建", file=sys.stderr)
    else:
        print("[创建规则] 查询现有规则失败（HTTP {}），继续尝试直接创建".format(
            status), file=sys.stderr)

    status, body = http_json("POST", url, args.api_key,
                             payload=create_rule_payload(),
                             group_id=args.group_id)
    if status in (200, 201, 202):
        print("[创建规则] OK  POST /rules -> {}  规则名：{}".format(
            status, DEMO_RULE_NAME))
        return True
    print("[创建规则] 失败 status={} body={}".format(status, body[:300]),
          file=sys.stderr)
    return False


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="更夫中文微服务级联故障演练脚本（零依赖，仅标准库）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：\n"
               "  %(prog)s --dry-run --scenario all\n"
               "  %(prog)s --check-health --create-rule --scenario all\n"
               "  %(prog)s --scenario payment-cascade --delay 0.1\n"
               "  %(prog)s --source webhook --scenario nightingale\n",
    )
    parser.add_argument(
        "--api-url", dest="api_url",
        default=os.environ.get("KEEP_API_URL") or "http://localhost:8080",
        help="更夫后端地址（默认读 KEEP_API_URL 环境变量，兜底 http://localhost:8080）",
    )
    parser.add_argument(
        "--api-key", dest="api_key",
        default=os.environ.get("KEEP_API_KEY") or "keepappkey",
        help="API Key，经 X-API-KEY 头透传（默认读 KEEP_API_KEY 环境变量，兜底 keepappkey）",
    )
    parser.add_argument(
        "--group-id", dest="group_id", default=None,
        help="可选，透传 X-Keep-Group-Id，让告警/规则落在指定分组",
    )
    parser.add_argument(
        "--scenario", dest="scenario",
        choices=["payment-cascade", "db-pool", "nightingale", "all"],
        default="all",
        help="演练场景（默认 all，全部约 36 条）",
    )
    parser.add_argument(
        "--source", dest="source", choices=["auto", "prometheus", "webhook"],
        default="auto",
        help="推送通道（默认 auto）：auto=prometheus/db-pool 场景推 "
             "/alerts/event/prometheus、nightingale 场景推原生 "
             "/alerts/event/nightingale；prometheus=强制 Alertmanager "
             "{alerts:[...]} 格式（夜莺场景仍走原生夜莺端点）；"
             "webhook=全部推通用入口 /alerts/event（AlertDto 兼容字段，"
             "不再推没有 _format_alert 的 /alerts/event/webhook）",
    )
    parser.add_argument(
        "--delay", dest="delay", type=float, default=0.05,
        help="每批/条告警之间的间隔秒数（默认 0.05）",
    )
    parser.add_argument(
        "--dry-run", dest="dry_run", action="store_true",
        help="仅打印构造的 JSON 载荷和目标 URL，不发送任何 HTTP 请求",
    )
    parser.add_argument(
        "--check-health", dest="check_health", action="store_true",
        help="先请求 /healthcheck 确认服务在线（失败则退出）",
    )
    parser.add_argument(
        "--create-rule", dest="create_rule", action="store_true",
        help="可选：调 POST /rules 创建演示关联规则，把支付级联告警自动聚合成 "
             "1 个 Incident（同名规则已存在则跳过不报错）",
    )
    parser.add_argument("--environment", dest="environment", default="production",
                        help="告警 environment 标签（默认 production）")
    args = parser.parse_args()

    print("=" * 72)
    print("更夫中文级联故障演练  api_url={}  source={}  scenario={}".format(
        args.api_url, args.source, args.scenario))
    if args.group_id:
        print("分组透传：X-Keep-Group-Id={}".format(args.group_id))
    for scenario in (["payment-cascade", "db-pool", "nightingale"]
                     if args.scenario == "all" else [args.scenario]):
        print("-" * 72)
        print(SCENARIO_GUIDES[scenario])
    print("=" * 72)

    if args.check_health and not args.dry_run:
        if not check_health(args):
            print("服务不在线，已中止演练（可先用 --dry-run 检查载荷）")
            return 2
        print()

    if args.create_rule:
        if not create_rule(args):
            return 3
        print()

    storm_id, tasks = build_storm(args)
    print("本轮 storm_id={}  计划发送 {} 条告警{}  间隔 {}s\n".format(
        storm_id, len(tasks),
        "（dry-run，不发送）" if args.dry_run else "", args.delay))

    ok = fail = 0
    for index, (scenario, url, payload, display_name) in enumerate(
            tasks, start=1):
        if args.dry_run:
            print("[{}/{}] [{}] {} -> POST {}".format(
                index, len(tasks), scenario, display_name, url))
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            ok += 1
            continue
        status, body = http_json("POST", url, args.api_key,
                                 payload=payload, group_id=args.group_id)
        if status in (200, 201, 202):
            ok += 1
            print("[{}/{}] [{}] {} -> {} (HTTP {})".format(
                index, len(tasks), scenario, display_name,
                url.replace(args.api_url.rstrip("/"), ""), status))
        else:
            fail += 1
            print("[{}/{}] [{}] {} 失败 HTTP {} body={}".format(
                index, len(tasks), scenario, display_name, status,
                body[:200]), file=sys.stderr)
        if index < len(tasks) and args.delay > 0:
            time.sleep(args.delay)

    print("\n汇总：成功 {} 条，失败 {} 条，storm 标签={} storm_id={}".format(
        ok, fail, STORM_LABEL, storm_id))
    if args.create_rule and not args.dry_run:
        print("验收提示：Web 端确认支付级联告警已被规则「{}」聚合成 1 个 Incident；".format(
            DEMO_RULE_NAME))
    print("后续建议：演练结束后按标签 storm={} 清理演练告警，并删除演示规则「{}」。".format(
        STORM_LABEL, DEMO_RULE_NAME))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
