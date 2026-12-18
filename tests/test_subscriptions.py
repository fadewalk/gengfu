"""
个人告警订阅引擎测试。

覆盖：
- is_within_quiet_hours（同日 / 跨午夜 23:00~08:00 / 边界 / 非法格式 / 时区）
- match_subscription_cel（精确匹配 / labels / 不存在字段容错 / 语法错误容错）
- validate_subscription_cel
- dispatch_subscriptions_for_events（静默跳过 / 命中通知参数 / 飞书 at_emails vs
  钉钉企微 at_mobiles / provider 抛错不阻断 / provider_name 匹配与回退）
- 路由 CRUD + 越权（非本人非 admin 403）+ /validate-cel
- process_event 在 insert_events 之后调用订阅分发

数据库：内存 SQLite（StaticPool 共享连接），create_all 建表。
"""

import datetime
import importlib
from datetime import timedelta
from uuid import uuid4
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import trace as otel_trace
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from keep.api.bl.subscriptions import (
    _find_provider_row,
    dispatch_subscriptions_for_events,
    is_within_quiet_hours,
    match_subscription_cel,
    validate_subscription_cel,
)
from keep.api.models.alert import AlertDto
from keep.api.models.db.provider import Provider
from keep.api.models.db.subscription import AlertSubscription

TENANT = "keep-subscriptions"
ALICE = "alice@keep.local"
BOB = "bob@keep.local"
ADMIN = "root@keep.local"


# ---------------------------------------------------------------------------
# Fixtures & helpers
# ---------------------------------------------------------------------------


@pytest.fixture(name="engine")
def _engine():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture(name="session")
def _session(engine):
    with Session(engine) as session:
        yield session


def _dto(
    name="HighCPU",
    severity="critical",
    status="firing",
    service=None,
    environment=None,
    labels=None,
    source=None,
    description=None,
    fingerprint=None,
):
    return AlertDto(
        id=str(uuid4()),
        name=name,
        severity=severity,
        status=status,
        lastReceived=datetime.datetime.utcnow().isoformat(),
        service=service,
        environment=environment,
        labels=labels if labels is not None else {},
        source=source or ["prometheus"],
        description=description,
        fingerprint=fingerprint or f"fp-{name}",
    )


def _subscription(**overrides):
    base = dict(
        tenant_id=TENANT,
        user_email=ALICE,
        name="critical 订阅",
        cel='severity == "critical"',
        channel="dingtalk",
        provider_name="",
        at_mobiles="",
        at_emails="",
        quiet_hours_start=None,
        quiet_hours_end=None,
        enabled=True,
    )
    base.update(overrides)
    return AlertSubscription(**base)


def _provider_row(pid, name, ptype, installed_minutes_ago=0):
    return Provider(
        id=pid,
        tenant_id=TENANT,
        name=name,
        description="",
        type=ptype,
        installed_by=ADMIN,
        installation_time=datetime.datetime.utcnow()
        - timedelta(minutes=installed_minutes_ago),
        configuration_key=f"{TENANT}_{ptype}_{pid}",
        validatedScopes={},
        consumer=False,
        pulling_enabled=True,
        last_pull_time=None,
        provisioned=False,
        provider_metadata={},
    )


@pytest.fixture(name="seeded_providers")
def _seeded_providers(session):
    """dt-primary 先安装（回退首选），dt-secondary 后安装；另有 feishu/wecom/webhook。"""
    session.add_all(
        [
            _provider_row("dt-primary", "primary-bot", "dingtalk", installed_minutes_ago=60),
            _provider_row("dt-secondary", "secondary-bot", "dingtalk", installed_minutes_ago=30),
            _provider_row("dt-broken", "broken-bot", "dingtalk", installed_minutes_ago=90),
            _provider_row("fs-1", "fs-bot", "feishu", installed_minutes_ago=50),
            _provider_row("wc-1", "wc-bot", "wecom", installed_minutes_ago=50),
            _provider_row("wh-1", "wh-hook", "webhook", installed_minutes_ago=50),
        ]
    )
    session.commit()


class FakeProvider:
    def __init__(self, provider_id, notify_calls, raise_ids):
        self.provider_id = provider_id
        self._notify_calls = notify_calls
        self._raise_ids = raise_ids

    def notify(self, **kwargs):
        if self.provider_id in self._raise_ids:
            raise RuntimeError(f"notify boom: {self.provider_id}")
        self._notify_calls.append({"provider_id": self.provider_id, **kwargs})
        return {"ok": True}


@pytest.fixture(name="provider_factory_spy")
def _provider_factory_spy(monkeypatch):
    """打桩 ProvidersFactory：不触真实 secret manager / HTTP。"""
    from keep.providers.providers_factory import ProvidersFactory

    notify_calls = []
    config_calls = []
    raise_ids = set()

    def _get_provider_config(**kwargs):
        config_calls.append(kwargs)
        return {"authentication": {}}

    def _get_provider(
        context_manager, provider_id, provider_type, provider_config, **kwargs
    ):
        return FakeProvider(provider_id, notify_calls, raise_ids)

    monkeypatch.setattr(ProvidersFactory, "get_provider_config", _get_provider_config)
    monkeypatch.setattr(ProvidersFactory, "get_provider", _get_provider)

    return SimpleNamespace(
        notify_calls=notify_calls,
        config_calls=config_calls,
        raise_ids=raise_ids,
    )


@pytest.fixture(name="api")
def _api(monkeypatch, session):
    """独立 FastAPI app + 可切换身份的 mock 认证 + 覆盖 get_session。"""
    from keep.identitymanager.authenticatedentity import AuthenticatedEntity
    from keep.identitymanager.identitymanagerfactory import IdentityManagerFactory

    holder = {"entity": AuthenticatedEntity(tenant_id=TENANT, email=ALICE)}

    def _fake_verifier(scopes):
        def _dependency():
            return holder["entity"]

        return _dependency

    monkeypatch.setattr(IdentityManagerFactory, "get_auth_verifier", _fake_verifier)

    import keep.api.routes.subscriptions as subscriptions_routes

    subscriptions_routes = importlib.reload(subscriptions_routes)

    from keep.api.core.db import get_session

    app = FastAPI()
    app.include_router(subscriptions_routes.router, prefix="/subscriptions")

    def _override_session():
        yield session

    app.dependency_overrides[get_session] = _override_session
    with TestClient(app) as client:
        yield client, holder


# ---------------------------------------------------------------------------
# is_within_quiet_hours
# ---------------------------------------------------------------------------


class TestIsWithinQuietHours:
    def test_same_day_window(self):
        window = ("09:00", "18:00")
        assert is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 1, 12, 0))
        assert not is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 1, 8, 59))
        assert not is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 1, 20, 0))

    def test_same_day_boundaries(self):
        window = ("09:00", "18:00")
        # 起点含、终点不含
        assert is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 1, 9, 0))
        assert not is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 1, 18, 0))

    def test_cross_midnight_window(self):
        window = ("23:00", "08:00")
        assert is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 1, 23, 0))
        assert is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 1, 23, 59))
        assert is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 2, 0, 0))
        assert is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 2, 3, 30))
        assert is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 1, 7, 59))
        # 终点不含
        assert not is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 1, 8, 0))
        assert not is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 1, 12, 0))
        assert not is_within_quiet_hours(*window, now=datetime.datetime(2026, 1, 1, 22, 59))

    def test_invalid_or_missing_values(self):
        for start, end in (
            (None, None),
            (None, "08:00"),
            ("23:00", None),
            ("", "08:00"),
            ("24:00", "08:00"),
            ("09:60", "18:00"),
            ("0900", "1800"),
            ("abc", "08:00"),
            ("09:00", "09:00"),  # 零长时段视为未配置
        ):
            assert not is_within_quiet_hours(
                start, end, now=datetime.datetime(2026, 1, 1, 2, 0)
            )

    def test_naive_now_treated_as_local_tz(self):
        # naive 02:00 视为东八区本地时间 → 处于跨午夜静默时段
        assert is_within_quiet_hours(
            "23:00", "08:00", now=datetime.datetime(2026, 1, 1, 2, 0)
        )

    def test_aware_now_converted_to_tz(self):
        # UTC 20:00 == 上海 04:00 → 静默
        aware = datetime.datetime(2026, 1, 1, 20, 0, tzinfo=datetime.timezone.utc)
        assert is_within_quiet_hours("23:00", "08:00", now=aware)
        # UTC 10:00 == 上海 18:00 → 不在 09:00~18:00（终点不含）
        aware = datetime.datetime(2026, 1, 1, 10, 0, tzinfo=datetime.timezone.utc)
        assert not is_within_quiet_hours("09:00", "18:00", now=aware)

    def test_tz_name_respected(self):
        aware = datetime.datetime(2026, 1, 1, 10, 0, tzinfo=datetime.timezone.utc)
        # 按 UTC 本地时间 10:00 → 在 09:00~18:00 内
        assert is_within_quiet_hours("09:00", "18:00", now=aware, tz_name="UTC")
        # 按上海本地时间 18:00 → 不在
        assert not is_within_quiet_hours("09:00", "18:00", now=aware)


# ---------------------------------------------------------------------------
# match_subscription_cel
# ---------------------------------------------------------------------------


class TestMatchSubscriptionCel:
    def test_exact_name_match(self):
        event = _dto(name="HighCPU")
        assert match_subscription_cel('name == "HighCPU"', event)
        assert not match_subscription_cel('name == "Other"', event)

    def test_severity_match_via_preprocess(self):
        event = _dto(severity="critical")
        assert match_subscription_cel('severity == "critical"', event)
        assert not match_subscription_cel('severity == "warning"', event)

    def test_status_match(self):
        assert match_subscription_cel('status == "firing"', _dto(status="firing"))
        assert match_subscription_cel('status == "resolved"', _dto(status="resolved"))
        assert not match_subscription_cel('status == "resolved"', _dto(status="firing"))

    def test_source_list_takes_first(self):
        event = _dto(source=["prometheus", "grafana"])
        assert match_subscription_cel('source == "prometheus"', event)
        assert not match_subscription_cel('source == "grafana"', event)

    def test_labels_match(self):
        event = _dto(labels={"team": "payments", "env": "prod"})
        assert match_subscription_cel('labels.team == "payments"', event)
        assert not match_subscription_cel('labels.team == "network"', event)

    def test_labels_missing_key_tolerated(self):
        # 不存在的 label key → 不命中且不抛异常
        assert not match_subscription_cel('labels.team == "x"', _dto(labels={}))
        assert not match_subscription_cel(
            'labels.team == "x"', _dto(labels={"other": "y"})
        )

    def test_nonexistent_field_tolerated(self):
        event = _dto()
        assert not match_subscription_cel('nonexistent_field == "x"', event)

    def test_syntax_error_tolerated(self):
        event = _dto()
        assert not match_subscription_cel('name == ', event)
        assert not match_subscription_cel('(((', event)
        assert not match_subscription_cel('', event)

    def test_combined_expression(self):
        event = _dto(
            name="HighCPU",
            severity="critical",
            labels={"team": "payments"},
            service="pay-api",
            environment="production",
        )
        expr = '(severity == "critical") && (labels.team == "payments")'
        assert match_subscription_cel(expr, event)
        assert not match_subscription_cel(
            '(severity == "critical") && (labels.team == "network")', event
        )
        assert match_subscription_cel('service == "pay-api"', event)
        assert match_subscription_cel('environment == "production"', event)


# ---------------------------------------------------------------------------
# validate_subscription_cel
# ---------------------------------------------------------------------------


class TestValidateSubscriptionCel:
    def test_valid_expressions(self):
        for expr in (
            'severity == "critical"',
            'name == "HighCPU" && status == "firing"',
            'labels.team == "payments"',
        ):
            valid, error = validate_subscription_cel(expr)
            assert valid, expr
            assert error is None

    def test_invalid_expressions(self):
        for expr in ('name == ', '(((', 'a &&& b'):
            valid, error = validate_subscription_cel(expr)
            assert not valid, expr
            assert error

    def test_empty_expression(self):
        valid, error = validate_subscription_cel("")
        assert not valid
        assert error


# ---------------------------------------------------------------------------
# dispatch_subscriptions_for_events
# ---------------------------------------------------------------------------


class TestDispatchSubscriptions:
    def test_no_subscriptions_fast_path(self, session, provider_factory_spy):
        stats = dispatch_subscriptions_for_events(TENANT, [_dto()], session=session)
        assert stats == {"matched": 0, "sent": 0, "skipped_quiet": 0, "errors": 0}
        # 未实例化任何 provider
        assert provider_factory_spy.config_calls == []

    def test_quiet_hours_skips_notification(
        self, session, seeded_providers, provider_factory_spy
    ):
        session.add(
            _subscription(quiet_hours_start="23:00", quiet_hours_end="08:00")
        )
        session.commit()
        stats = dispatch_subscriptions_for_events(
            TENANT,
            [_dto()],
            session=session,
            now=datetime.datetime(2026, 1, 1, 2, 0),
        )
        assert stats == {"matched": 0, "sent": 0, "skipped_quiet": 1, "errors": 0}
        assert provider_factory_spy.notify_calls == []

    def test_quiet_hours_boundary_end_exclusive(
        self, session, seeded_providers, provider_factory_spy
    ):
        session.add(
            _subscription(quiet_hours_start="23:00", quiet_hours_end="08:00")
        )
        session.commit()
        # 08:00 整点不在静默时段 → 正常推送
        stats = dispatch_subscriptions_for_events(
            TENANT,
            [_dto()],
            session=session,
            now=datetime.datetime(2026, 1, 1, 8, 0),
        )
        assert stats["skipped_quiet"] == 0
        assert stats["sent"] == 1

    def test_matched_dingtalk_uses_at_mobiles(
        self, session, seeded_providers, provider_factory_spy
    ):
        session.add(
            _subscription(
                channel="dingtalk",
                at_mobiles="13800000000, 13900000000",
            )
        )
        session.commit()

        firing = _dto(name="HighCPU", severity="critical", status="firing")
        resolved_low = _dto(name="DiskFull", severity="low", status="resolved")
        stats = dispatch_subscriptions_for_events(TENANT, [firing, resolved_low], session=session)

        assert stats == {"matched": 1, "sent": 1, "skipped_quiet": 0, "errors": 0}
        assert len(provider_factory_spy.notify_calls) == 1
        call = provider_factory_spy.notify_calls[0]
        # provider_name 为空 → 取安装时间最早的 dingtalk 实例
        assert call["provider_id"] == "dt-broken"  # 90 分钟前安装，早于 primary(60)
        assert call["title"] == "[firing] HighCPU"
        assert "HighCPU" in call["message"]
        assert "DiskFull" not in call["message"]  # low 未命中 critical 条件
        assert call["at_mobiles"] == ["13800000000", "13900000000"]
        assert "at_emails" not in call

    def test_provider_name_preferred_over_first_installed(
        self, session, seeded_providers, provider_factory_spy
    ):
        session.add(_subscription(channel="dingtalk", provider_name="secondary-bot"))
        session.commit()
        dispatch_subscriptions_for_events(TENANT, [_dto()], session=session)
        assert provider_factory_spy.notify_calls[0]["provider_id"] == "dt-secondary"

    def test_feishu_uses_at_emails_and_color(
        self, session, seeded_providers, provider_factory_spy
    ):
        session.add(
            _subscription(
                channel="feishu",
                at_emails="a@keep.local,b@keep.local",
                at_mobiles="13800000000",
            )
        )
        session.commit()
        stats = dispatch_subscriptions_for_events(TENANT, [_dto()], session=session)
        assert stats["sent"] == 1
        call = provider_factory_spy.notify_calls[0]
        assert call["provider_id"] == "fs-1"
        # 飞书按邮箱 @，手机号被忽略
        assert call["at_emails"] == ["a@keep.local", "b@keep.local"]
        assert "at_mobiles" not in call
        assert call["color"] == "red"  # critical

    def test_wecom_uses_at_mobiles(self, session, seeded_providers, provider_factory_spy):
        session.add(
            _subscription(channel="wecom", at_mobiles="13800000000")
        )
        session.commit()
        stats = dispatch_subscriptions_for_events(TENANT, [_dto()], session=session)
        assert stats["sent"] == 1
        call = provider_factory_spy.notify_calls[0]
        assert call["provider_id"] == "wc-1"
        assert call["at_mobiles"] == ["13800000000"]
        assert "at_emails" not in call

    def test_webhook_receives_body_payload(
        self, session, seeded_providers, provider_factory_spy
    ):
        session.add(_subscription(channel="webhook"))
        session.commit()
        events = [
            _dto(name="HighCPU", severity="critical"),
            _dto(name="LowDisk", severity="critical", fingerprint="fp-lowdisk"),
        ]
        stats = dispatch_subscriptions_for_events(TENANT, events, session=session)
        assert stats == {"matched": 1, "sent": 1, "skipped_quiet": 0, "errors": 0}
        call = provider_factory_spy.notify_calls[0]
        assert call["provider_id"] == "wh-1"
        assert set(call.keys()) == {"provider_id", "body"}
        body = call["body"]
        assert body["title"].startswith("[2条告警]")
        assert "HighCPU" in body["message"] and "LowDisk" in body["message"]
        assert len(body["events"]) == 2
        assert body["events"][0]["name"] == "HighCPU"

    def test_provider_error_does_not_break_others(
        self, session, seeded_providers, provider_factory_spy
    ):
        provider_factory_spy.raise_ids.add("dt-broken")
        session.add_all(
            [
                _subscription(name="broken-sub", provider_name="broken-bot"),
                _subscription(name="good-sub", provider_name="primary-bot"),
            ]
        )
        session.commit()
        stats = dispatch_subscriptions_for_events(TENANT, [_dto()], session=session)
        assert stats == {"matched": 2, "sent": 1, "skipped_quiet": 0, "errors": 1}
        notified_ids = {c["provider_id"] for c in provider_factory_spy.notify_calls}
        assert notified_ids == {"dt-primary"}

    def test_no_provider_installed_counts_error(
        self, session, provider_factory_spy
    ):
        # 渠道无任何已安装实例
        session.add(_subscription(channel="dingtalk"))
        session.commit()
        stats = dispatch_subscriptions_for_events(TENANT, [_dto()], session=session)
        assert stats == {"matched": 1, "sent": 0, "skipped_quiet": 0, "errors": 1}

    def test_disabled_subscription_ignored(
        self, session, seeded_providers, provider_factory_spy
    ):
        session.add(_subscription(enabled=False))
        session.commit()
        stats = dispatch_subscriptions_for_events(TENANT, [_dto()], session=session)
        assert stats == {"matched": 0, "sent": 0, "skipped_quiet": 0, "errors": 0}

    def test_cel_not_matching_any_event(
        self, session, seeded_providers, provider_factory_spy
    ):
        session.add(_subscription(cel='name == "Nope"'))
        session.commit()
        stats = dispatch_subscriptions_for_events(TENANT, [_dto()], session=session)
        assert stats == {"matched": 0, "sent": 0, "skipped_quiet": 0, "errors": 0}

    def test_filters_non_alert_dto_and_empty(self, session, provider_factory_spy):
        stats = dispatch_subscriptions_for_events(
            TENANT, [{"raw": True}, "not-a-dto"], session=session
        )
        assert stats == {"matched": 0, "sent": 0, "skipped_quiet": 0, "errors": 0}
        stats = dispatch_subscriptions_for_events(TENANT, [], session=session)
        assert stats == {"matched": 0, "sent": 0, "skipped_quiet": 0, "errors": 0}

    def test_resolved_events_pushed_with_status_marked(
        self, session, seeded_providers, provider_factory_spy
    ):
        # 默认不过滤 resolved：firing/resolved 都推送并在标题/正文标注
        session.add(_subscription(cel='name == "HighCPU"'))
        session.commit()
        firing = _dto(name="HighCPU", status="firing")
        resolved = _dto(name="HighCPU", status="resolved", fingerprint="fp-resolved")
        stats = dispatch_subscriptions_for_events(TENANT, [firing, resolved], session=session)
        assert stats["matched"] == 1
        call = provider_factory_spy.notify_calls[0]
        assert call["title"].startswith("[2条告警]")
        assert "[firing] HighCPU" in call["message"]
        assert "[resolved] HighCPU" in call["message"]


# ---------------------------------------------------------------------------
# _find_provider_row：按实例名 / 实例 ID（含 UUID）精确匹配
# ---------------------------------------------------------------------------


class TestFindProviderRow:
    def test_match_by_name(self, session, seeded_providers):
        sub = _subscription(provider_name="secondary-bot")
        assert _find_provider_row(TENANT, sub, session).id == "dt-secondary"

    def test_match_by_id(self, session, seeded_providers):
        sub = _subscription(provider_name="dt-primary")
        assert _find_provider_row(TENANT, sub, session).id == "dt-primary"

    def test_match_by_uuid_id_and_type_scoping(self, session):
        # Provider 有 (tenant_id, name) 唯一约束，故两类实例用不同实例名
        ding_uuid = str(uuid4())
        feishu_uuid = str(uuid4())
        session.add_all(
            [
                _provider_row(ding_uuid, "uuid-ding", "dingtalk", installed_minutes_ago=60),
                _provider_row(feishu_uuid, "uuid-feishu", "feishu", installed_minutes_ago=30),
            ]
        )
        session.commit()
        # 按 UUID 实例 ID 精确匹配
        sub = _subscription(provider_name=ding_uuid)
        assert _find_provider_row(TENANT, sub, session).id == ding_uuid
        # 按实例名匹配
        sub = _subscription(provider_name="uuid-ding")
        assert _find_provider_row(TENANT, sub, session).id == ding_uuid
        # 其他类型实例的 ID 不命中 dingtalk 订阅（限定 type == channel）→ 回退首个 dingtalk 实例
        sub = _subscription(provider_name=feishu_uuid)
        assert _find_provider_row(TENANT, sub, session).id == ding_uuid

    def test_miss_falls_back_to_first_installed(self, session, seeded_providers):
        sub = _subscription(provider_name="ghost-bot")
        assert _find_provider_row(TENANT, sub, session).id == "dt-broken"

    def test_empty_provider_name_falls_back(self, session, seeded_providers):
        sub = _subscription(provider_name="")
        assert _find_provider_row(TENANT, sub, session).id == "dt-broken"

    def test_no_provider_of_channel_returns_none(self, session):
        sub = _subscription(channel="webhook")
        assert _find_provider_row(TENANT, sub, session) is None


# ---------------------------------------------------------------------------
# 路由：CRUD + 越权 + validate-cel
# ---------------------------------------------------------------------------


def _create_payload(**overrides):
    base = dict(
        name="critical 订阅",
        cel='severity == "critical"',
        channel="dingtalk",
        provider_name="",
        at_mobiles="13800000000",
        at_emails="",
        quiet_hours_start=None,
        quiet_hours_end=None,
        enabled=True,
    )
    base.update(overrides)
    return base


class TestSubscriptionRoutes:
    def test_create_and_list_own(self, api, session):
        client, holder = api
        response = client.post("/subscriptions", json=_create_payload())
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["id"] is not None
        assert body["user_email"] == ALICE
        assert body["channel"] == "dingtalk"

        rows = session.exec(select(AlertSubscription)).all()
        assert len(rows) == 1
        assert rows[0].tenant_id == TENANT

        listed = client.get("/subscriptions")
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()] == [body["id"]]

    def test_create_with_quiet_hours(self, api):
        client, _ = api
        response = client.post(
            "/subscriptions",
            json=_create_payload(quiet_hours_start="23:00", quiet_hours_end="08:00"),
        )
        assert response.status_code == 200, response.text
        assert response.json()["quiet_hours_start"] == "23:00"

    def test_create_validations(self, api):
        client, _ = api
        # 非法渠道
        assert (
            client.post("/subscriptions", json=_create_payload(channel="sms")).status_code
            == 400
        )
        # 非法 CEL
        assert (
            client.post("/subscriptions", json=_create_payload(cel="name ==")).status_code
            == 400
        )
        # 非法静默时段格式
        assert (
            client.post(
                "/subscriptions",
                json=_create_payload(quiet_hours_start="9900", quiet_hours_end="08:00"),
            ).status_code
            == 400
        )
        # 只提供一端
        assert (
            client.post(
                "/subscriptions",
                json=_create_payload(quiet_hours_start="23:00"),
            ).status_code
            == 400
        )

    def test_create_accepts_list_and_null_payload_shapes(self, api, session):
        # 前端/MCP 传数组或 null 也不应 422
        client, _ = api
        response = client.post(
            "/subscriptions",
            json=_create_payload(
                provider_name=None,
                at_mobiles=["13800138000", "13900139000"],
                at_emails=[],
            ),
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["provider_name"] == ""
        assert body["at_mobiles"] == "13800138000,13900139000"
        assert body["at_emails"] == ""

        row = session.exec(select(AlertSubscription)).one()
        assert row.provider_name == ""
        assert row.at_mobiles == "13800138000,13900139000"
        assert row.at_emails == ""

    def test_create_normalizes_string_at_targets(self, api):
        client, _ = api
        response = client.post(
            "/subscriptions",
            json=_create_payload(at_mobiles=" 13800138000 ， 13900139000 "),
        )
        assert response.status_code == 200, response.text
        assert response.json()["at_mobiles"] == "13800138000,13900139000"

    def test_update_accepts_empty_list_and_null_provider(self, api, session):
        client, _ = api
        sub_id = client.post(
            "/subscriptions",
            json=_create_payload(provider_name="primary-bot", at_mobiles="13800000000"),
        ).json()["id"]

        response = client.put(
            f"/subscriptions/{sub_id}",
            json={"at_mobiles": [], "provider_name": None},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["at_mobiles"] == ""
        assert body["provider_name"] == ""
        # 未涉及字段保持原值
        assert body["name"] == "critical 订阅"

        row = session.exec(select(AlertSubscription)).one()
        assert row.at_mobiles == ""
        assert row.provider_name == ""

    def test_list_isolation_and_all_users_admin_only(self, api):
        client, holder = api
        assert client.post("/subscriptions", json=_create_payload(name="alice-sub")).status_code == 200

        # bob 看不到 alice 的订阅
        holder["entity"] = holder["entity"].__class__(
            tenant_id=TENANT, email=BOB
        )
        assert client.get("/subscriptions").json() == []

        # bob 非 admin：all_users 被拒
        assert client.get("/subscriptions", params={"all_users": True}).status_code == 403

        # admin 可查全租户
        holder["entity"] = holder["entity"].__class__(
            tenant_id=TENANT, email=ADMIN, role="admin"
        )
        response = client.get("/subscriptions", params={"all_users": True})
        assert response.status_code == 200
        assert [item["name"] for item in response.json()] == ["alice-sub"]

    def test_update_permissions_and_effect(self, api):
        client, holder = api
        sub_id = client.post("/subscriptions", json=_create_payload()).json()["id"]

        # 非本人非 admin → 403
        holder["entity"] = holder["entity"].__class__(tenant_id=TENANT, email=BOB)
        response = client.put(
            f"/subscriptions/{sub_id}", json={"cel": 'name == "X"'}
        )
        assert response.status_code == 403

        # 本人更新
        holder["entity"] = holder["entity"].__class__(tenant_id=TENANT, email=ALICE)
        response = client.put(
            f"/subscriptions/{sub_id}",
            json={"cel": 'name == "NewName"', "enabled": False},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["cel"] == 'name == "NewName"'
        assert body["enabled"] is False
        assert body["name"] == "critical 订阅"  # 未更新字段保持

        # admin 可更新他人订阅
        holder["entity"] = holder["entity"].__class__(
            tenant_id=TENANT, email=ADMIN, role="admin"
        )
        response = client.put(f"/subscriptions/{sub_id}", json={"name": "admin-edited"})
        assert response.status_code == 200
        assert response.json()["name"] == "admin-edited"

    def test_update_validations_and_404(self, api):
        client, _ = api
        sub_id = client.post("/subscriptions", json=_create_payload()).json()["id"]
        assert (
            client.put(f"/subscriptions/{sub_id}", json={"cel": "((("}).status_code
            == 400
        )
        assert (
            client.put(f"/subscriptions/{sub_id}", json={"channel": "sms"}).status_code
            == 400
        )
        assert (
            client.put(f"/subscriptions/{sub_id}", json={"quiet_hours_start": "23:00"}).status_code
            == 400
        )
        assert client.put("/subscriptions/99999", json={"name": "x"}).status_code == 404

    def test_delete_permissions(self, api):
        client, holder = api
        sub_id = client.post("/subscriptions", json=_create_payload()).json()["id"]

        holder["entity"] = holder["entity"].__class__(tenant_id=TENANT, email=BOB)
        assert client.delete(f"/subscriptions/{sub_id}").status_code == 403

        holder["entity"] = holder["entity"].__class__(tenant_id=TENANT, email=ALICE)
        assert client.delete(f"/subscriptions/{sub_id}").status_code == 200
        assert client.get("/subscriptions").json() == []
        assert client.delete(f"/subscriptions/{sub_id}").status_code == 404

    def test_toggle(self, api):
        client, holder = api
        sub_id = client.post("/subscriptions", json=_create_payload()).json()["id"]

        assert client.post(f"/subscriptions/{sub_id}/toggle").json()["enabled"] is False
        assert client.post(f"/subscriptions/{sub_id}/toggle").json()["enabled"] is True

        holder["entity"] = holder["entity"].__class__(tenant_id=TENANT, email=BOB)
        assert client.post(f"/subscriptions/{sub_id}/toggle").status_code == 403

    def test_validate_cel_endpoint(self, api):
        client, _ = api
        ok = client.post("/subscriptions/validate-cel", json={"cel": 'name == "X"'})
        assert ok.status_code == 200
        assert ok.json() == {"valid": True, "error": None}

        bad = client.post("/subscriptions/validate-cel", json={"cel": "name =="})
        assert bad.status_code == 200
        assert bad.json()["valid"] is False
        assert bad.json()["error"]


# ---------------------------------------------------------------------------
# process_event 挂钩：订阅分发在 insert_events 之后被调用
# ---------------------------------------------------------------------------


def _run_handle_formatted_events(monkeypatch, session, dispatch_impl, events):
    import keep.api.tasks.process_event_task as pet

    order = []

    def _fake_save_to_db(*args, **kwargs):
        order.append("save_to_db")
        formatted = args[4]
        return list(formatted)

    class _FakeDeduplicator:
        def __init__(self, tenant_id):
            pass

        def get_deduplication_rules(self, **kwargs):
            return []

        def apply_deduplication(self, event, rules, last_hashes):
            return event

    class _FakeWorkflowManager:
        @staticmethod
        def get_instance():
            return _FakeWorkflowManager()

        def insert_events(self, tenant_id, events):
            order.append("insert_events")

    class _FakeElasticClient:
        enabled = False

        def __init__(self, tenant_id=None):
            pass

    dispatch_calls = []

    def _fake_dispatch(tenant_id, events, session=None, now=None):
        order.append("dispatch")
        dispatch_calls.append(
            {"tenant_id": tenant_id, "events": list(events), "session": session}
        )
        return dispatch_impl() if callable(dispatch_impl) else dispatch_impl

    monkeypatch.setattr(pet, "__save_to_db", _fake_save_to_db)
    monkeypatch.setattr(pet, "AlertDeduplicator", _FakeDeduplicator)
    monkeypatch.setattr(pet, "get_last_alert_hashes_by_fingerprints", lambda *a, **k: {})
    monkeypatch.setattr(pet, "WorkflowManager", _FakeWorkflowManager)
    monkeypatch.setattr(pet, "ElasticClient", _FakeElasticClient)
    monkeypatch.setattr(pet, "dispatch_subscriptions_for_events", _fake_dispatch)
    monkeypatch.setattr(pet, "KEEP_MAINTENANCE_WINDOWS_ENABLED", False)
    monkeypatch.setattr(pet, "KEEP_ALERT_FIELDS_ENABLED", False)
    monkeypatch.setattr(pet, "KEEP_CORRELATION_ENABLED", False)

    tracer = otel_trace.get_tracer("test-subscriptions")
    pet.__handle_formatted_events(
        TENANT,
        "prometheus",
        session,
        [],
        events,
        tracer,
        provider_id="prometheus",
        notify_client=False,
    )
    return order, dispatch_calls


def test_process_event_dispatches_subscriptions_after_insert_events(
    monkeypatch, session
):
    events = [_dto(name="HighCPU"), _dto(name="MemPressure", severity="warning")]
    order, dispatch_calls = _run_handle_formatted_events(
        monkeypatch, session, {"matched": 1, "sent": 1, "skipped_quiet": 0, "errors": 0}, events
    )
    # 分发位于 insert_events 之后（且在 save_to_db 之后）
    assert order == ["save_to_db", "insert_events", "dispatch"]
    assert len(dispatch_calls) == 1
    call = dispatch_calls[0]
    assert call["tenant_id"] == TENANT
    assert call["session"] is session
    # 传入分发的是 AlertDto 列表本身
    assert all(isinstance(e, AlertDto) for e in call["events"])
    assert [e.name for e in call["events"]] == ["HighCPU", "MemPressure"]


def test_process_event_subscription_dispatch_failure_does_not_raise(
    monkeypatch, session
):
    def _boom():
        raise RuntimeError("subscription engine exploded")

    order, dispatch_calls = _run_handle_formatted_events(
        monkeypatch, session, _boom, [_dto()]
    )
    assert order == ["save_to_db", "insert_events", "dispatch"]
    assert len(dispatch_calls) == 1
