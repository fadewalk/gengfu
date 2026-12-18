"""夜莺（Nightingale）原生 Provider 的防回归测试。

覆盖：
- ProvidersFactory 自动发现 nightingale provider
- 夜莺 v7/v8 原生载荷解析（severity 数字 1/2/3、is_recovered、tags 列表、
  busigroup 业务组、cluster 集群、trigger_time 秒/毫秒/ISO 三种格式）
- 恢复事件（is_recovered=True）生成与触发事件完全相同的 fingerprint，
  且 status == RESOLVED（保证告警自动闭合）
- tags_map 字典标签、{"events": [...]} 批量包装、{"event": {...}} 单包装
- 缺失字段容错与名称兜底链
- webhook_description / webhook_template 可被 .format 安全渲染
"""

import datetime
import hashlib

from keep.api.models.alert import AlertSeverity, AlertStatus
from keep.providers.base.base_provider import BaseProvider
from keep.providers.nightingale_provider.nightingale_provider import (
    NightingaleProvider,
)
from keep.providers.providers_factory import ProvidersFactory


def _native_event(**overrides) -> dict:
    """夜莺 v7/v8 原生风格事件；传 None 的键会被删除，便于构造恢复/缺失场景。"""
    event = {
        "event_id": 20261218000001,
        "rule_id": 101,
        "rule_name": "支付接口错误率过高",
        "rule_note": "支付网关 5 分钟错误率超过 5%",
        "severity": 1,
        "is_recovered": False,
        "event_status": "triggering",
        "busigroup": "支付平台",
        "cluster": "prod-bj",
        "tags": ["service=pay", "env=prod"],
        "trigger_time": 1765843200,
        "trigger_value": "7.8%",
    }
    event.update(overrides)
    return {key: value for key, value in event.items() if value is not None}


def _iso_utc(value: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))


# ----------------------------------------------------------------------
# 自动发现
# ----------------------------------------------------------------------


def test_provider_auto_discovery():
    provider_class = ProvidersFactory.get_provider_class("nightingale")
    assert provider_class is NightingaleProvider
    assert issubclass(provider_class, BaseProvider)
    assert provider_class.PROVIDER_CATEGORY == ["Monitoring"]
    assert provider_class.FINGERPRINT_FIELDS == ["fingerprint"]
    assert provider_class.provider_description


# ----------------------------------------------------------------------
# v7/v8 原生载荷
# ----------------------------------------------------------------------


def test_format_alert_v7_native_payload():
    alert = NightingaleProvider._format_alert(_native_event())[0]
    assert alert.name == "支付接口错误率过高"
    # severity=1 -> CRITICAL；is_recovered=False -> FIRING
    assert alert.severity == AlertSeverity.CRITICAL.value
    assert alert.status == AlertStatus.FIRING.value
    assert alert.source == ["nightingale"]
    # tags 里的 service 标签优先于 busigroup
    assert alert.service == "pay"
    # cluster 映射 environment
    assert alert.environment == "prod-bj"
    # 标签合并：tags + busigroup + cluster，键统一小写
    assert alert.labels["service"] == "pay"
    assert alert.labels["env"] == "prod"
    assert alert.labels["busigroup"] == "支付平台"
    assert alert.labels["cluster"] == "prod-bj"
    # 描述：rule_note + 触发值
    assert "支付网关 5 分钟错误率超过 5%" in alert.description
    assert "触发值: 7.8%" in alert.description
    # trigger_time（Unix 秒）转 UTC ISO 写入 lastReceived / startedAt
    expected = datetime.datetime.fromtimestamp(
        1765843200, tz=datetime.timezone.utc
    )
    assert _iso_utc(alert.lastReceived) == expected
    assert _iso_utc(alert.startedAt) == expected
    # 指纹为 32 位 md5（无 hash/fingerprint/id 字段时按规则稳定生成）
    assert len(alert.fingerprint) == 32
    int(alert.fingerprint, 16)  # 合法 md5 hex


def test_format_alert_trigger_time_milliseconds_matches_seconds():
    seconds = NightingaleProvider._format_alert(_native_event(trigger_time=1765843200))[0]
    millis = NightingaleProvider._format_alert(
        _native_event(trigger_time=1765843200000)
    )[0]
    assert millis.lastReceived == seconds.lastReceived
    assert millis.startedAt == seconds.startedAt


def test_format_alert_trigger_time_iso_string():
    alert = NightingaleProvider._format_alert(
        _native_event(trigger_time="2026-12-18T08:30:00+08:00")
    )[0]
    expected = datetime.datetime(2026, 12, 18, 0, 30, tzinfo=datetime.timezone.utc)
    assert _iso_utc(alert.lastReceived) == expected
    assert _iso_utc(alert.startedAt) == expected


# ----------------------------------------------------------------------
# 恢复事件：相同 fingerprint + RESOLVED
# ----------------------------------------------------------------------


def test_recovery_event_same_fingerprint_and_resolved():
    trigger = NightingaleProvider._format_alert(_native_event())[0]
    # 恢复事件：事件 id / 触发时间 / 触发值都变了，指纹必须保持一致
    recovery = NightingaleProvider._format_alert(
        _native_event(
            event_id=20261218000002,
            is_recovered=True,
            trigger_time=1765846800,
            trigger_value="0.0%",
        )
    )[0]
    assert trigger.status == AlertStatus.FIRING.value
    assert recovery.status == AlertStatus.RESOLVED.value
    assert recovery.fingerprint == trigger.fingerprint
    assert recovery.is_recovered is True


def test_recovery_via_event_status_string():
    # 无 is_recovered 时按 event_status 兜底
    alert = NightingaleProvider._format_alert(
        _native_event(is_recovered=None, event_status="recovered")
    )[0]
    assert alert.status == AlertStatus.RESOLVED.value


def test_fingerprint_prefers_nightingale_hash_field():
    trigger = NightingaleProvider._format_alert(
        _native_event(hash="n9e-hash-abc")
    )[0]
    recovery = NightingaleProvider._format_alert(
        _native_event(hash="n9e-hash-abc", is_recovered=True)
    )[0]
    assert trigger.fingerprint == "n9e-hash-abc"
    assert recovery.fingerprint == "n9e-hash-abc"


def test_stable_fingerprint_formula():
    """指纹回退公式：md5(rule_id:rule_name:busigroup:cluster:sorted_tags)。"""
    event = _native_event()
    alert = NightingaleProvider._format_alert(event)[0]
    labels = {
        "service": "pay",
        "env": "prod",
        "busigroup": "支付平台",
        "cluster": "prod-bj",
    }
    sorted_tags = ",".join(f"{k}={v}" for k, v in sorted(labels.items()))
    seed = f"{event['rule_id']}:{event['rule_name']}:{event['busigroup']}:{event['cluster']}:{sorted_tags}"
    assert alert.fingerprint == hashlib.md5(seed.encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------
# 严重度 / 状态映射
# ----------------------------------------------------------------------


def test_severity_variants():
    cases = [
        ({"severity": 1}, AlertSeverity.CRITICAL.value),
        ({"severity": 2}, AlertSeverity.WARNING.value),
        ({"severity": 3}, AlertSeverity.INFO.value),
        ({"severity": "critical"}, AlertSeverity.CRITICAL.value),
        ({"severity": "warning"}, AlertSeverity.WARNING.value),
        ({"severity": "info"}, AlertSeverity.INFO.value),
        ({"severity_s": "S1"}, AlertSeverity.CRITICAL.value),
        ({"severity_s": "S2"}, AlertSeverity.WARNING.value),
        ({"severity_s": "S3"}, AlertSeverity.INFO.value),
        # severity_s 优先于 severity
        ({"severity_s": "S2", "severity": 1}, AlertSeverity.WARNING.value),
        # 全部缺失 -> INFO
        ({"severity": None}, AlertSeverity.INFO.value),
    ]
    for overrides, expected in cases:
        alert = NightingaleProvider._format_alert(_native_event(**overrides))[0]
        assert alert.severity == expected, overrides


# ----------------------------------------------------------------------
# 标签提取：tags_map / busigroup 兜底 / service 回退
# ----------------------------------------------------------------------


def test_tags_map_dict_and_busigroup_fallbacks():
    alert = NightingaleProvider._format_alert(
        _native_event(
            rule_name="主机磁盘使用率过高",
            tags=None,
            tags_map={"ident": "web-01", "busigroup": "基础架构组"},
            busigroup=None,
            cluster=None,
        )
    )[0]
    # tags_map（dict）标签写入小写 labels
    assert alert.labels["ident"] == "web-01"
    # busigroup 缺失时从 tags_map 兜底，并映射为 service 与标签
    assert alert.labels["busigroup"] == "基础架构组"
    assert alert.service == "基础架构组"
    # 无 cluster -> environment 兜底 unknown
    assert alert.environment == "unknown"


def test_tags_comma_separated_string():
    alert = NightingaleProvider._format_alert(
        _native_event(tags="service=order, env=prod")
    )[0]
    assert alert.labels["service"] == "order"
    assert alert.labels["env"] == "prod"


def test_group_name_field_maps_to_busigroup():
    alert = NightingaleProvider._format_alert(
        _native_event(busigroup=None, group_name="数据平台组", tags=None)
    )[0]
    assert alert.service == "数据平台组"
    assert alert.labels["busigroup"] == "数据平台组"


# ----------------------------------------------------------------------
# 包装结构：{"events": [...]} / {"event": {...}}
# ----------------------------------------------------------------------


def test_events_batch_wrapper():
    alerts = NightingaleProvider._format_alert(
        {
            "events": [
                _native_event(),
                _native_event(
                    event_id=20261218000009,
                    rule_id=102,
                    rule_name="订单接口 P99 延迟过高",
                    severity=2,
                ),
            ]
        }
    )
    assert len(alerts) == 2
    assert alerts[0].name == "支付接口错误率过高"
    assert alerts[0].severity == AlertSeverity.CRITICAL.value
    assert alerts[1].name == "订单接口 P99 延迟过高"
    assert alerts[1].severity == AlertSeverity.WARNING.value


def test_event_single_wrapper():
    alerts = NightingaleProvider._format_alert({"event": _native_event()})
    assert len(alerts) == 1
    assert alerts[0].name == "支付接口错误率过高"
    assert alerts[0].status == AlertStatus.FIRING.value


def test_empty_events_wrapper_returns_empty_list():
    assert NightingaleProvider._format_alert({"events": []}) == []


# ----------------------------------------------------------------------
# 缺失字段容错
# ----------------------------------------------------------------------


def test_missing_fields_fallbacks():
    alert = NightingaleProvider._format_alert({})[0]
    assert alert.name == "Nightingale Alert"
    assert alert.status == AlertStatus.FIRING.value
    assert alert.severity == AlertSeverity.INFO.value
    assert alert.environment == "unknown"
    assert alert.service is None
    assert alert.source == ["nightingale"]
    assert alert.fingerprint  # 空载荷也能稳定生成指纹
    assert alert.lastReceived  # 时间兜底为当前时间
    # 描述兜底为告警名，避免下游模板渲染出 None
    assert alert.description == "Nightingale Alert"


def test_name_fallback_chain():
    # rule_name 缺失时回退 name，再回退 alertname
    alert = NightingaleProvider._format_alert(
        _native_event(rule_name=None, name="磁盘 IO 饱和")
    )[0]
    assert alert.name == "磁盘 IO 饱和"
    alert = NightingaleProvider._format_alert(
        _native_event(rule_name=None, name=None, alertname="CPU 高负载")
    )[0]
    assert alert.name == "CPU 高负载"


# ----------------------------------------------------------------------
# Webhook 模板
# ----------------------------------------------------------------------


def test_webhook_description_and_template_renderable():
    format_kwargs = dict(
        keep_webhook_api_url="https://keep.example.com/alerts/event/nightingale",
        api_key="keep-api-key",
        keep_webhook_api_url_with_auth="https://keep:keep-api-key@keep.example.com/alerts/event/nightingale",
    )
    template = NightingaleProvider.webhook_template.format(**format_kwargs)
    assert "https://keep.example.com/alerts/event/nightingale" in template
    assert "X-API-KEY: keep-api-key" in template
    # 字面量 JSON 花括号正确转义为单花括号
    assert '{"event": {...}}' in template
    description = NightingaleProvider.webhook_description.format(**format_kwargs)
    assert "夜莺" in description
