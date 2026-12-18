"""
NightingaleProvider 提供了一种从夜莺（Nightingale）接收告警事件的方式。

夜莺（n9e）v6/v7/v8 的「通知规则」支持 HTTP 回调，安装本 Provider 后无需任何
认证配置即可获得专属 Webhook 地址（POST /alerts/event/nightingale），把该地址
填入夜莺「通知规则 → 回调地址」并携带 X-API-KEY 请求头即可接入。

兼容夜莺 v6/v7/v8 的常见事件 JSON 结构（单条事件 dict、{"event": {...}} 或
{"events": [...]} 包装），自动解析：
- 严重度：severity_s / severity（数字 1/2/3 或 critical/warning/info 或 S1/S2/S3）
- 状态：is_recovered（触发/恢复）或 event_status（triggering/firing/recovered/resolved）
- 业务组：busigroup（或 group_name / tags_map.busigroup）映射 service 与标签
- 集群：cluster 映射 environment 与标签
- 标签：合并 tags_map（dict）与 tags（["k=v", ...] 列表或 "k=v,..." 字符串）
- 指纹：触发与恢复（is_recovered=true）生成相同 fingerprint，恢复事件自动
  闭合更夫中的对应告警。
"""

import dataclasses
import datetime
import hashlib
import typing

import pydantic

from keep.api.i18n import t
from keep.api.models.alert import AlertDto, AlertSeverity, AlertStatus
from keep.contextmanager.contextmanager import ContextManager
from keep.providers.base.base_provider import BaseProvider
from keep.providers.models.provider_config import ProviderConfig

# 夜莺 trigger_time 的毫秒分界线：大于该值视为毫秒时间戳（否则是秒）。
_MILLISECOND_THRESHOLD = 10**12


@pydantic.dataclasses.dataclass
class NightingaleProviderAuthConfig:
    """夜莺接入配置：默认仅支持 Webhook 接入，无需任何必填字段。

    用户在更夫界面点「安装」即可获得夜莺专属 Webhook 地址。
    """

    webhook_secret: typing.Optional[str] = dataclasses.field(
        default=None,
        metadata={
            "required": False,
            "description": t("Webhook Secret"),
            "hint": t(
                "可选。填写后夜莺回调请求需携带相同的 X-Webhook-Secret 请求头，留空则不校验。"
            ),
            "sensitive": True,
        },
    )


class NightingaleProvider(BaseProvider):
    """从夜莺（Nightingale）接收告警到更夫。"""

    PROVIDER_DISPLAY_NAME = "Nightingale"
    PROVIDER_CATEGORY = ["Monitoring"]
    PROVIDER_TAGS = ["alert"]
    PROVIDER_ICON = "nightingale-icon.png"
    WEBHOOK_INSTALLATION_REQUIRED = True

    provider_description = t(
        "接入夜莺（Nightingale v6/v7/v8）告警事件，自动解析业务组、集群与恢复状态。"
    )

    webhook_description = t(
        "夜莺（Nightingale）「通知规则」支持 HTTP 回调。安装本 Provider 后"
        "（无需填写认证信息），把下方 Webhook 地址填入夜莺「通知规则 → 回调地址」，"
        "并在请求头携带 X-API-KEY 即可接入。"
    )
    webhook_template = """夜莺（Nightingale v6/v7/v8）接入配置：

1. 更夫侧：安装本 Provider（无需填写任何认证信息，直接点「安装」），获得夜莺专属 Webhook 地址：
   POST {keep_webhook_api_url}

2. 夜莺侧：进入「告警管理 -> 通知规则」（v6 为「通知媒介」），新建或编辑通知规则，通知媒介选择 http：
   - 请求方式：POST
   - 回调地址：{keep_webhook_api_url}
   - 请求头：X-API-KEY: {api_key}
   - 请求体：保留夜莺默认事件 JSON（无需修改）

3. 保存后在夜莺触发一条测试告警，到更夫「告警」页确认事件已接入。

兼容性说明：
- 夜莺 v6/v7/v8 的事件 JSON 均可解析：单条事件、{{"event": {{...}}}} 或 {{"events": [{{...}}]}} 包装。
- 触发与恢复事件指纹一致，恢复（is_recovered=true）会自动闭合更夫中的对应告警。
- 也可以使用带认证信息的地址：{keep_webhook_api_url_with_auth}
"""

    # 夜莺严重度映射：数字 1/2/3、字符串 critical/warning/info、S1/S2/S3 三种风格。
    SEVERITIES_MAP = {
        "1": AlertSeverity.CRITICAL,
        "2": AlertSeverity.WARNING,
        "3": AlertSeverity.INFO,
        "critical": AlertSeverity.CRITICAL,
        "warning": AlertSeverity.WARNING,
        "info": AlertSeverity.INFO,
        "s1": AlertSeverity.CRITICAL,
        "s2": AlertSeverity.WARNING,
        "s3": AlertSeverity.INFO,
    }

    # 夜莺状态映射（is_recovered 缺失时按 event_status/status 兜底）。
    STATUS_MAP = {
        "triggering": AlertStatus.FIRING,
        "firing": AlertStatus.FIRING,
        "recovered": AlertStatus.RESOLVED,
        "resolved": AlertStatus.RESOLVED,
    }

    FINGERPRINT_FIELDS = ["fingerprint"]

    def __init__(
        self, context_manager: ContextManager, provider_id: str, config: ProviderConfig
    ):
        super().__init__(context_manager, provider_id, config)

    def validate_config(self):
        """夜莺 Provider 仅支持 Webhook 接入，配置无必填字段。"""
        self.authentication_config = NightingaleProviderAuthConfig(
            **self.config.authentication
        )

    def dispose(self):
        """无需清理任何资源。"""
        return

    def notify(self, **kwargs):
        """夜莺 Provider 是纯接收型 Provider，不支持 notify()。"""
        raise NotImplementedError(t("Nightingale provider does not support notify()"))

    # ------------------------------------------------------------------
    # 告警格式化：兼容夜莺 v6/v7/v8 的常见 JSON 结构
    # ------------------------------------------------------------------

    @staticmethod
    def _format_alert(
        event: dict, provider_instance: "BaseProvider" = None
    ) -> list[AlertDto]:
        """把夜莺事件 JSON 格式化为更夫告警。

        支持单条事件 dict、{"event": {...}} 单包装与 {"events": [...]} 批量包装。
        """
        return [
            NightingaleProvider._build_alert_dto(evt)
            for evt in NightingaleProvider._extract_events(event)
        ]

    @staticmethod
    def _extract_events(event) -> list[dict]:
        """展开夜莺常见 JSON 包装，返回事件 dict 列表（忽略非法元素）。"""
        if isinstance(event, list):
            events = event
        elif isinstance(event, dict):
            if isinstance(event.get("events"), list):
                events = event["events"]
            elif isinstance(event.get("event"), dict):
                events = [event["event"]]
            else:
                events = [event]
        else:
            events = []
        return [evt for evt in events if isinstance(evt, dict)]

    @staticmethod
    def _build_alert_dto(evt: dict) -> AlertDto:
        """把单条夜莺事件格式化为更夫 AlertDto。"""
        # 名称：rule_name -> name -> alertname -> 默认值
        name = (
            evt.get("rule_name")
            or evt.get("name")
            or evt.get("alertname")
            or "Nightingale Alert"
        )

        # 严重度与状态
        severity = NightingaleProvider._parse_severity(evt)
        status = NightingaleProvider._parse_status(evt)

        # 标签：合并 labels / tags_map / tags，统一小写键
        labels = NightingaleProvider._collect_labels(evt)

        # 业务组：busigroup / group_name / tags_map.busigroup / labels.busigroup
        tags_map = evt.get("tags_map")
        busigroup = (
            evt.get("busigroup")
            or evt.get("group_name")
            or (tags_map.get("busigroup") if isinstance(tags_map, dict) else None)
            or labels.get("busigroup")
        )
        # 集群
        cluster = evt.get("cluster") or labels.get("cluster")
        if busigroup:
            labels["busigroup"] = str(busigroup)
        if cluster:
            labels["cluster"] = str(cluster)

        # service：优先显式 service / service 标签，其次业务组
        service = (
            evt.get("service")
            or labels.get("service")
            or (str(busigroup) if busigroup else None)
        )
        # environment：优先显式 environment，其次集群，兜底 unknown
        environment = (
            evt.get("environment")
            or labels.get("environment")
            or cluster
            or "unknown"
        )

        # 触发时间：Unix 秒/毫秒或 ISO 字符串，统一转 UTC ISO
        trigger_time_iso = NightingaleProvider._parse_trigger_time(
            evt.get("trigger_time")
        )
        last_received = (
            trigger_time_iso
            or datetime.datetime.now(tz=datetime.timezone.utc).isoformat()
        )

        # 描述：rule_note / description / annotations.summary + 触发值
        annotations = evt.get("annotations")
        note = (
            evt.get("rule_note")
            or evt.get("description")
            or (annotations.get("summary") if isinstance(annotations, dict) else None)
        )
        description_parts = [str(note)] if note else []
        trigger_value = evt.get("trigger_value")
        if trigger_value is not None and str(trigger_value) != "":
            description_parts.append(f"触发值: {trigger_value}")
        description = "\n".join(description_parts) or str(name)

        # 指纹：优先夜莺自带 hash / fingerprint / id，否则按规则稳定生成，
        # 保证触发与恢复事件指纹一致、恢复自动闭合。
        fingerprint = NightingaleProvider._build_fingerprint(
            evt, labels, busigroup, cluster
        )
        alert_id = str(
            evt.get("id") or evt.get("event_id") or evt.get("eventid") or fingerprint
        )

        alert_kwargs = dict(
            id=alert_id,
            name=str(name),
            status=status,
            severity=severity,
            lastReceived=last_received,
            startedAt=trigger_time_iso,
            environment=str(environment),
            service=str(service) if service is not None else None,
            description=description,
            source=["nightingale"],
            labels=labels,
            fingerprint=fingerprint,
            payload=evt,
        )
        # 透传恢复标记，便于工作流 CEL/模板直接判断 is_recovered
        if isinstance(evt.get("is_recovered"), bool):
            alert_kwargs["is_recovered"] = evt["is_recovered"]
        # 夜莺回调里可能带跳转链接
        url = evt.get("url") or evt.get("link_url")
        if url:
            alert_kwargs["url"] = str(url)
        return AlertDto(**alert_kwargs)

    @staticmethod
    def _parse_severity(evt: dict) -> AlertSeverity:
        """解析夜莺严重度：severity_s 优先，其次 severity。"""
        raw = evt.get("severity_s")
        if raw is None:
            raw = evt.get("severity")
        if raw is None:
            return AlertSeverity.INFO
        return NightingaleProvider.SEVERITIES_MAP.get(
            str(raw).strip().lower(), AlertSeverity.INFO
        )

    @staticmethod
    def _parse_status(evt: dict) -> AlertStatus:
        """解析夜莺状态：is_recovered 优先，其次 event_status / status。"""
        is_recovered = evt.get("is_recovered")
        if isinstance(is_recovered, str):
            is_recovered = is_recovered.strip().lower() == "true"
        if isinstance(is_recovered, bool):
            return AlertStatus.RESOLVED if is_recovered else AlertStatus.FIRING
        raw_status = evt.get("event_status") or evt.get("status")
        if isinstance(raw_status, str):
            return NightingaleProvider.STATUS_MAP.get(
                raw_status.strip().lower(), AlertStatus.FIRING
            )
        return AlertStatus.FIRING

    @staticmethod
    def _collect_labels(evt: dict) -> dict:
        """合并 labels / tags_map / tags 到小写键标签字典。

        tags 支持 ["k=v", ...] 列表或 "k=v,k2=v2" 逗号分隔字符串。
        """
        labels: dict[str, str] = {}
        for source in ("labels", "tags_map"):
            raw = evt.get(source)
            if isinstance(raw, dict):
                for key, value in raw.items():
                    value_str = NightingaleProvider._stringify_label_value(value)
                    if value_str is not None:
                        labels[str(key).strip().lower()] = value_str
        tags = evt.get("tags")
        kv_pairs: dict[str, str] = {}
        if isinstance(tags, list):
            for item in tags:
                if isinstance(item, str):
                    kv_pairs.update(NightingaleProvider._parse_kv_string(item))
        elif isinstance(tags, str):
            kv_pairs.update(NightingaleProvider._parse_kv_string(tags))
        for key, value in kv_pairs.items():
            labels[key.strip().lower()] = value
        return labels

    @staticmethod
    def _parse_kv_string(raw: str) -> dict:
        """解析 "k=v, k2=v2" 风格字符串为 dict（值里允许包含 '='）。"""
        pairs: dict[str, str] = {}
        for chunk in raw.split(","):
            chunk = chunk.strip()
            if not chunk or "=" not in chunk:
                continue
            key, _, value = chunk.partition("=")
            key = key.strip()
            if key:
                pairs[key] = value.strip()
        return pairs

    @staticmethod
    def _stringify_label_value(value) -> typing.Optional[str]:
        """标签值统一转字符串（bool 转 true/false）。"""
        if value is None:
            return None
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)

    @staticmethod
    def _parse_trigger_time(raw) -> typing.Optional[str]:
        """trigger_time 支持 Unix 秒/毫秒时间戳或 ISO 字符串，统一转 UTC ISO。"""
        if raw is None:
            return None
        if isinstance(raw, (int, float)):
            timestamp = float(raw)
        elif isinstance(raw, str):
            text = raw.strip()
            if not text:
                return None
            if text.isdigit():
                timestamp = float(text)
            else:
                # ISO 字符串（兼容 Z / +08:00 等时区写法）
                try:
                    dt = datetime.datetime.fromisoformat(
                        text.replace("Z", "+00:00")
                    )
                except ValueError:
                    return None
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                return dt.astimezone(tz=datetime.timezone.utc).isoformat()
        else:
            return None
        # 大于毫秒分界线的按毫秒时间戳处理
        if timestamp >= _MILLISECOND_THRESHOLD:
            timestamp = timestamp / 1000.0
        try:
            dt = datetime.datetime.fromtimestamp(
                timestamp, tz=datetime.timezone.utc
            )
        except (OverflowError, OSError, ValueError):
            return None
        return dt.isoformat()

    @staticmethod
    def _build_fingerprint(evt: dict, labels: dict, busigroup, cluster) -> str:
        """生成指纹：优先 hash / fingerprint / id，否则按规则稳定 md5。

        稳定 md5 只依赖 rule_id / rule_name / busigroup / cluster / 排序标签，
        触发与恢复（is_recovered=true）事件生成相同指纹，自动闭合告警。
        """
        for key in ("hash", "fingerprint", "id"):
            value = evt.get(key)
            if value:
                return str(value)
        sorted_tags = ",".join(
            f"{key}={value}" for key, value in sorted(labels.items())
        )
        seed = "{}:{}:{}:{}:{}".format(
            evt.get("rule_id"),
            evt.get("rule_name"),
            busigroup,
            cluster,
            sorted_tags,
        )
        return hashlib.md5(seed.encode("utf-8")).hexdigest()


if __name__ == "__main__":
    # 演示：本地直接运行时格式化一条夜莺样例事件
    import json

    sample = {
        "event_id": 20261218000001,
        "rule_id": 101,
        "rule_name": "支付接口错误率过高",
        "rule_note": "支付网关 5 分钟错误率超过 5%",
        "severity": 1,
        "is_recovered": False,
        "busigroup": "支付平台",
        "cluster": "prod-bj",
        "tags": ["service=pay", "env=prod"],
        "trigger_time": int(datetime.datetime.now().timestamp()) - 60,
        "trigger_value": "7.8%",
    }
    alerts = NightingaleProvider._format_alert(sample)
    print(json.dumps(alerts[0].dict(), ensure_ascii=False, indent=2, default=str))
