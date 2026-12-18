"""
告警降噪与 MTTA/MTTR 效能运营大盘测试。

覆盖：
- compute_noise_reduction_metrics 纯函数（含零除、incidents=0 退化、负值防护）
- get_operations_analytics（7 天 / 30 天 / 空库 / days 钳制 / 组隔离）
- FastAPI TestClient GET /analytics/summary

数据库：内存 SQLite（StaticPool 共享连接），create_all 建表。
"""

import datetime
import importlib
from collections import Counter
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from keep.api.bl.analytics import (
    compute_noise_reduction_metrics,
    get_operations_analytics,
)
from keep.api.models.db.ack_record import AckRecord
from keep.api.models.db.alert import Alert, LastAlert
from keep.api.models.db.incident import Incident

TENANT = "keep-analytics"
BASE = datetime.datetime.utcnow()
H = timedelta(hours=1)


# ---------------------------------------------------------------------------
# Fixtures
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


def _alert(fingerprint, name, provider_type, when, group_id=None):
    return Alert(
        id=uuid4(),
        tenant_id=TENANT,
        timestamp=when,
        provider_type=provider_type,
        provider_id=provider_type,
        event={"name": name, "severity": "critical"},
        fingerprint=fingerprint,
        alert_hash=f"{fingerprint}-{when.isoformat()}",
        group_id=group_id,
    )


def _last_alert(alert, when, first_when, group_id=None):
    return LastAlert(
        tenant_id=alert.tenant_id,
        fingerprint=alert.fingerprint,
        alert_id=alert.id,
        timestamp=when,
        first_timestamp=first_when,
        alert_hash=alert.alert_hash,
        group_id=group_id,
    )


_INCIDENT_SEQ = iter(range(1, 1000))


def _incident(status, creation, start, end, name):
    # 显式 running_number：批量 flush 时 before_insert 监听器无法逐行自增
    return Incident(
        tenant_id=TENANT,
        running_number=next(_INCIDENT_SEQ),
        user_generated_name=name,
        user_summary=name,
        status=status,
        severity=5,
        creation_time=creation,
        start_time=start,
        end_time=end,
    )


def _ack(schedule_name, created, acked=None):
    return AckRecord(
        tenant_id=TENANT,
        schedule_name=schedule_name,
        alert_name="HighCPU",
        notified_member_name="张三",
        notified_phone="13800000000",
        notified_email="zhang@g.cn",
        created_at=created,
        acked_at=acked,
        acked_by="zhang@g.cn" if acked else None,
    )


@pytest.fixture(name="seeded_session")
def _seeded_session(session):
    """多天告警 + 去重 + Incident(含 MTTR) + AckRecord(多班次 MTTA 与积压)。"""

    # --- 告警：7 天窗口内 8 条原始事件 / 3 个指纹 ---
    cpu_alerts = [
        _alert("fp-cpu", "HighCPU", "prometheus", BASE - offset)
        for offset in (1 * H, 2 * H, 26 * H, 50 * H, 74 * H)
    ]
    mem_alerts = [
        _alert("fp-mem", "MemoryPressure", "prometheus", BASE - offset)
        for offset in (1 * H, 30 * H)
    ]
    disk_alerts = [_alert("fp-disk", "DiskFull", "grafana", BASE - 5 * H)]
    old_alerts = [
        _alert("fp-old", "OldAlert", "zabbix", BASE - 240 * H) for _ in range(3)
    ]
    ancient_alerts = [
        _alert("fp-ancient", "AncientAlert", "zabbix", BASE - 2400 * H)
    ]
    session.add_all(cpu_alerts + mem_alerts + disk_alerts + old_alerts + ancient_alerts)

    # --- 去重表：每指纹一行 ---
    session.add_all(
        [
            _last_alert(cpu_alerts[0], BASE - 1 * H, BASE - 74 * H),
            _last_alert(mem_alerts[0], BASE - 1 * H, BASE - 30 * H),
            _last_alert(disk_alerts[0], BASE - 5 * H, BASE - 5 * H),
            _last_alert(old_alerts[0], BASE - 240 * H, BASE - 240 * H),
            _last_alert(ancient_alerts[0], BASE - 2400 * H, BASE - 2400 * H),
        ]
    )

    # --- Incident：2 个已解决（MTTR 1h/2h）+ 1 个 firing + 1 个 10 天前的 ---
    session.add_all(
        [
            _incident(
                "resolved", BASE - 50 * H, BASE - 50 * H, BASE - 49 * H, "inc-cpu"
            ),
            _incident(
                "resolved", BASE - 74 * H, BASE - 74 * H, BASE - 72 * H, "inc-mem"
            ),
            _incident("firing", BASE - 1 * H, BASE - 1 * H, None, "inc-live"),
            _incident(
                "resolved", BASE - 240 * H, BASE - 240 * H, BASE - 239.5 * H, "inc-old"
            ),
        ]
    )

    # --- AckRecord：支付值班 3 条（2 认领 + 1 超时积压），网络值班 2 条 ---
    session.add_all(
        [
            _ack("支付值班", BASE - 1 * H, BASE - 1 * H + timedelta(minutes=2)),
            _ack("支付值班", BASE - 2 * H, BASE - 2 * H + timedelta(minutes=3)),
            _ack("支付值班", BASE - 2 * H),  # 超时未认领（2h > 30min）
            _ack("网络值班", BASE - timedelta(minutes=25),
                 BASE - timedelta(minutes=20)),  # MTTA 300s
            _ack("网络值班", BASE - timedelta(minutes=5)),  # 未认领但未超时
            _ack("老值班", BASE - 240 * H, BASE - 240 * H + timedelta(minutes=1)),
        ]
    )

    session.commit()
    return session


@pytest.fixture(name="api_client")
def _api_client(monkeypatch, seeded_session):
    """独立 FastAPI app + mock 认证 + 覆盖 get_session。"""
    from keep.identitymanager.authenticatedentity import AuthenticatedEntity
    from keep.identitymanager.identitymanagerfactory import IdentityManagerFactory

    fake_entity = AuthenticatedEntity(tenant_id=TENANT, email="analytics@test")

    def _fake_verifier(scopes):
        def _dependency():
            return fake_entity

        return _dependency

    monkeypatch.setattr(IdentityManagerFactory, "get_auth_verifier", _fake_verifier)

    import keep.api.routes.analytics as analytics_routes

    analytics_routes = importlib.reload(analytics_routes)

    from keep.api.core.db import get_session

    app = FastAPI()
    app.include_router(analytics_routes.router, prefix="/analytics")

    def _override_session():
        yield seeded_session

    app.dependency_overrides[get_session] = _override_session
    with TestClient(app) as client:
        yield client


# ---------------------------------------------------------------------------
# compute_noise_reduction_metrics（纯函数）
# ---------------------------------------------------------------------------


class TestComputeNoiseReductionMetrics:
    def test_basic(self):
        result = compute_noise_reduction_metrics(100, 20, 5)
        assert result["raw_alerts"] == 100
        assert result["unique_alerts"] == 20
        assert result["incidents_count"] == 5
        assert result["dedup_saved"] == 80
        assert result["noise_reduction_rate"] == 95.0  # 1 - 5/100
        assert result["dedup_compression_rate"] == 80.0  # 80/100
        assert result["overall_reduction_rate"] == 95.0
        assert result["overall_reduction_rate_note"] == "综合事件收敛降噪率"

    def test_zero_raw_alerts_no_division_error(self):
        result = compute_noise_reduction_metrics(0, 0, 0)
        assert result["dedup_saved"] == 0
        assert result["noise_reduction_rate"] == 0.0
        assert result["dedup_compression_rate"] == 0.0
        assert result["overall_reduction_rate"] == 0.0

    def test_incidents_zero_falls_back_to_unique(self):
        """incidents_count == 0（未开收敛）时退化为去重口径。"""
        result = compute_noise_reduction_metrics(200, 50, 0)
        assert result["noise_reduction_rate"] == 75.0  # 1 - 50/200
        assert result["dedup_compression_rate"] == 75.0
        # incidents=0 -> 1 - 0/200
        assert result["overall_reduction_rate"] == 100.0

    def test_negative_values_clamped(self):
        """unique/raw 异常输入不给负数。"""
        result = compute_noise_reduction_metrics(10, 30, 0)
        assert result["dedup_saved"] == 0
        assert result["noise_reduction_rate"] == 0.0
        assert result["dedup_compression_rate"] == 0.0

    def test_incidents_more_than_raw_clamped(self):
        result = compute_noise_reduction_metrics(10, 5, 25)
        assert result["noise_reduction_rate"] == 0.0
        assert result["overall_reduction_rate"] == 0.0


# ---------------------------------------------------------------------------
# get_operations_analytics
# ---------------------------------------------------------------------------


class TestGetOperationsAnalytics:
    def test_seven_days_window(self, seeded_session):
        result = get_operations_analytics(seeded_session, TENANT, days=7)

        assert result["days"] == 7
        # 降噪：8 原始 / 3 指纹 / 3 事件
        noise = result["noise_reduction"]
        assert noise["raw_alerts"] == 8
        assert noise["unique_alerts"] == 3
        assert noise["incidents_count"] == 3
        assert noise["dedup_saved"] == 5
        assert noise["noise_reduction_rate"] == 62.5  # 1 - 3/8
        assert noise["dedup_compression_rate"] == 62.5
        assert noise["overall_reduction_rate"] == 62.5
        assert result["alerts"] == {"total": 8, "unique_fingerprints": 3}

        # 事件：2 已解决 + 1 未解决，MTTR = (3600 + 7200) / 2
        assert result["incidents"]["total"] == 3
        assert result["incidents"]["resolved"] == 2
        assert result["incidents"]["unresolved"] == 1
        assert result["incidents"]["avg_mttr_seconds"] == 5400.0

        # 值班：5 通知 / 3 认领 / 1 超时，认领率 60%，平均 MTTA 200s
        oncall = result["oncall"]
        assert oncall["total_notifications"] == 5
        assert oncall["acked"] == 3
        assert oncall["timed_out_unacked"] == 1
        assert oncall["ack_rate"] == 60.0
        assert oncall["avg_mtta_seconds"] == 200.0  # (120+180+300)/3

        by_schedule = {s["schedule_name"]: s for s in oncall["by_schedule"]}
        assert by_schedule["支付值班"]["total_notifications"] == 3
        assert by_schedule["支付值班"]["acked"] == 2
        assert by_schedule["支付值班"]["timed_out_unacked"] == 1
        assert by_schedule["支付值班"]["ack_rate"] == 66.7
        assert by_schedule["支付值班"]["avg_mtta_seconds"] == 150.0
        assert by_schedule["网络值班"]["total_notifications"] == 2
        assert by_schedule["网络值班"]["acked"] == 1
        assert by_schedule["网络值班"]["timed_out_unacked"] == 0
        assert by_schedule["网络值班"]["ack_rate"] == 50.0
        assert by_schedule["网络值班"]["avg_mtta_seconds"] == 300.0
        # 排行：认领率高者优先
        assert oncall["by_schedule"][0]["schedule_name"] == "支付值班"

        # 每日趋势：7 个升序日期桶，告警总数守恒
        trend = result["daily_trend"]
        assert len(trend) == 7
        assert [b["date"] for b in trend] == sorted(b["date"] for b in trend)
        assert sum(b["alerts_count"] for b in trend) == 8
        assert sum(b["incidents_count"] for b in trend) == 3
        assert sum(b["acked_count"] for b in trend) == 3

        # 高频噪源 Top：HighCPU 5 次居首
        assert result["top_noisy_alerts"][0] == {
            "name": "HighCPU",
            "count": 5,
            "percentage": 62.5,
        }
        assert len(result["top_noisy_alerts"]) == 3

        # 来源分布
        providers = {
            p["provider_type"]: p for p in result["provider_distribution"]
        }
        assert providers["prometheus"]["count"] == 7
        assert providers["prometheus"]["percentage"] == 87.5
        assert providers["grafana"]["count"] == 1

    def test_thirty_days_window_includes_older_data(self, seeded_session):
        result = get_operations_analytics(seeded_session, TENANT, days=30)

        noise = result["noise_reduction"]
        assert noise["raw_alerts"] == 11  # +3 条 10 天前
        assert noise["unique_alerts"] == 4
        assert noise["incidents_count"] == 4
        assert noise["dedup_saved"] == 7
        # 1 - 4/11 = 63.636 -> 63.6
        assert noise["noise_reduction_rate"] == 63.6
        assert noise["dedup_compression_rate"] == 63.6

        assert result["incidents"]["resolved"] == 3
        assert result["incidents"]["avg_mttr_seconds"] == 4200.0  # (3600+7200+1800)/3

        oncall = result["oncall"]
        assert oncall["total_notifications"] == 6
        assert oncall["acked"] == 4
        assert oncall["ack_rate"] == 66.7
        assert oncall["avg_mtta_seconds"] == 165.0  # (120+180+300+60)/4

        # 趋势最多 30 天，数据守恒
        assert len(result["daily_trend"]) == 30
        assert sum(b["alerts_count"] for b in result["daily_trend"]) == 11

    def test_days_clamped(self, seeded_session):
        too_small = get_operations_analytics(seeded_session, TENANT, days=0)
        assert too_small["days"] == 1
        # 1 天窗口：今天 4 条告警（cpu x2 + mem + disk）
        assert too_small["noise_reduction"]["raw_alerts"] == 4

        too_big = get_operations_analytics(seeded_session, TENANT, days=365)
        assert too_big["days"] == 90
        # 100 天前的数据超出 90 天上限，依然被排除
        assert too_big["noise_reduction"]["raw_alerts"] == 11

    def test_daily_trend_bucketing_matches_seeded_timestamps(self, seeded_session):
        """按日归桶以时间戳为准（Python 端归桶，跨时区/方言/午夜边界稳定）。"""
        result = get_operations_analytics(seeded_session, TENANT, days=7)
        expected_alerts = Counter(
            (BASE - offset).strftime("%Y-%m-%d")
            for offset in (1 * H, 2 * H, 26 * H, 50 * H, 74 * H, 1 * H, 30 * H, 5 * H)
        )
        expected_acked: Counter = Counter()
        expected_mtta: dict[str, list[float]] = {}
        for created, mtta in (
            (BASE - 1 * H, 120.0),
            (BASE - 2 * H, 180.0),
            (BASE - timedelta(minutes=25), 300.0),
        ):
            day_key = created.strftime("%Y-%m-%d")
            expected_acked[day_key] += 1
            expected_mtta.setdefault(day_key, []).append(mtta)

        for bucket in result["daily_trend"]:
            day_key = bucket["date"]
            assert bucket["alerts_count"] == expected_alerts.get(day_key, 0)
            assert bucket["acked_count"] == expected_acked.get(day_key, 0)
            values = expected_mtta.get(day_key, [])
            expected_avg = round(sum(values) / len(values), 1) if values else 0.0
            assert bucket["mtta_seconds"] == expected_avg

    def test_empty_tenant_zero_safe(self, session):
        result = get_operations_analytics(session, "empty-tenant", days=7)

        noise = result["noise_reduction"]
        assert noise["raw_alerts"] == 0
        assert noise["unique_alerts"] == 0
        assert noise["incidents_count"] == 0
        assert noise["noise_reduction_rate"] == 0.0
        assert noise["dedup_compression_rate"] == 0.0
        assert noise["overall_reduction_rate"] == 0.0
        assert result["incidents"]["avg_mttr_seconds"] == 0.0
        assert result["oncall"]["total_notifications"] == 0
        assert result["oncall"]["ack_rate"] == 0.0
        assert result["oncall"]["avg_mtta_seconds"] == 0.0
        assert result["oncall"]["by_schedule"] == []
        assert len(result["daily_trend"]) == 7
        assert all(
            b["alerts_count"] == 0 and b["mtta_seconds"] == 0.0 for b in result["daily_trend"]
        )
        assert result["top_noisy_alerts"] == []
        assert result["provider_distribution"] == []


# ---------------------------------------------------------------------------
# 组级隔离（X-Keep-Group-Id）
# ---------------------------------------------------------------------------


class TestGroupIsolation:
    @pytest.fixture(name="grouped_session")
    def _grouped_session(self, session):
        group_tenant = "keep-groups"
        now = datetime.datetime.utcnow()

        def _galert(fingerprint, group_id):
            alert = Alert(
                id=uuid4(),
                tenant_id=group_tenant,
                timestamp=now - 1 * H,
                provider_type="prometheus",
                provider_id="prometheus",
                event={"name": f"alert-{fingerprint}"},
                fingerprint=fingerprint,
                alert_hash=fingerprint,
                group_id=group_id,
            )
            session.add(alert)
            return alert

        def _glast(alert):
            session.add(
                LastAlert(
                    tenant_id=alert.tenant_id,
                    fingerprint=alert.fingerprint,
                    alert_id=alert.id,
                    timestamp=now - 1 * H,
                    first_timestamp=now - 1 * H,
                    alert_hash=alert.alert_hash,
                    group_id=alert.group_id,
                )
            )

        # 租户级 1 指纹 x2 事件；g1 两个指纹（2+1 事件）；g2 一个指纹（1 事件）
        _glast(_galert("fp-tenant-wide", None))
        _galert("fp-tenant-wide", None)
        _glast(_galert("fp-g1a", "g1"))
        _galert("fp-g1a", "g1")
        _glast(_galert("fp-g1b", "g1"))
        _glast(_galert("fp-g2", "g2"))
        session.commit()
        return session

    def test_no_group_context_sees_all(self, grouped_session):
        result = get_operations_analytics(grouped_session, "keep-groups", days=7)
        assert result["noise_reduction"]["raw_alerts"] == 6
        assert result["noise_reduction"]["unique_alerts"] == 4

    def test_selected_group_id_filters(self, grouped_session):
        """X-Keep-Group-Id=g1：租户级 + g1，g2 不可见。"""
        result = get_operations_analytics(
            grouped_session,
            "keep-groups",
            days=7,
            selected_group_id="g1",
        )
        assert result["noise_reduction"]["raw_alerts"] == 5  # 2 + 2 + 1
        assert result["noise_reduction"]["unique_alerts"] == 3  # tenant-wide + g1a + g1b

    def test_authenticated_entity_groups_filter(self, grouped_session):
        from keep.identitymanager.authenticatedentity import AuthenticatedEntity

        entity = AuthenticatedEntity(
            tenant_id="keep-groups", email="g2@keep.local", group_ids=["g2"]
        )
        result = get_operations_analytics(
            grouped_session, "keep-groups", days=7, authenticated_entity=entity
        )
        assert result["noise_reduction"]["raw_alerts"] == 3  # 2 tenant-wide + 1 g2
        assert result["noise_reduction"]["unique_alerts"] == 2

    def test_ackrecord_not_group_filtered(self, grouped_session):
        """AckRecord 无 group_id 字段，组过滤安全跳过。"""
        grouped_session.add(
            AckRecord(
                tenant_id="keep-groups",
                schedule_name="任意值班",
                created_at=datetime.datetime.utcnow() - 1 * H,
            )
        )
        grouped_session.commit()
        result = get_operations_analytics(
            grouped_session, "keep-groups", days=7, selected_group_id="g1"
        )
        assert result["oncall"]["total_notifications"] == 1


# ---------------------------------------------------------------------------
# 路由：GET /analytics/summary
# ---------------------------------------------------------------------------


class TestAnalyticsSummaryRoute:
    def test_summary_returns_full_dashboard(self, api_client):
        response = api_client.get("/analytics/summary", params={"days": 7})
        assert response.status_code == 200
        payload = response.json()

        assert payload["days"] == 7
        for key in (
            "noise_reduction",
            "alerts",
            "incidents",
            "oncall",
            "daily_trend",
            "top_noisy_alerts",
            "provider_distribution",
        ):
            assert key in payload

        assert payload["noise_reduction"]["raw_alerts"] == 8
        assert payload["incidents"]["avg_mttr_seconds"] == 5400.0
        assert payload["oncall"]["avg_mtta_seconds"] == 200.0
        assert len(payload["daily_trend"]) == 7

    def test_summary_group_header_isolation(self, api_client, seeded_session):
        # 补一条 g1 组的告警（含 LastAlert），验证 X-Keep-Group-Id 生效
        now = datetime.datetime.utcnow()
        grouped_alert = _alert("fp-grouped", "GroupedAlert", "grafana", now - 1 * H)
        grouped_alert.tenant_id = TENANT
        grouped_alert.group_id = "g1"
        seeded_session.add(grouped_alert)
        seeded_session.add(
            LastAlert(
                tenant_id=TENANT,
                fingerprint="fp-grouped",
                alert_id=grouped_alert.id,
                timestamp=now - 1 * H,
                first_timestamp=now - 1 * H,
                alert_hash=grouped_alert.alert_hash,
                group_id="g1",
            )
        )
        seeded_session.commit()

        response_all = api_client.get("/analytics/summary", params={"days": 7})
        assert response_all.status_code == 200
        assert response_all.json()["noise_reduction"]["raw_alerts"] == 9

        response_g1 = api_client.get(
            "/analytics/summary",
            params={"days": 7},
            headers={"X-Keep-Group-Id": "g1"},
        )
        assert response_g1.status_code == 200
        payload_g1 = response_g1.json()
        # 租户级 8 条 + g1 组 1 条
        assert payload_g1["noise_reduction"]["raw_alerts"] == 9
        assert payload_g1["noise_reduction"]["unique_alerts"] == 4

        response_other = api_client.get(
            "/analytics/summary",
            params={"days": 7},
            headers={"X-Keep-Group-Id": "group-does-not-exist"},
        )
        assert response_other.status_code == 200
        # 选中其它组 -> 只剩租户级（group_id 为空）数据
        assert response_other.json()["noise_reduction"]["raw_alerts"] == 8

    def test_summary_default_days(self, api_client):
        response = api_client.get("/analytics/summary")
        assert response.status_code == 200
        assert response.json()["days"] == 7
