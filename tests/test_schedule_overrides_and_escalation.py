"""
调班（Override）+ 自定义升级策略（EscalationPolicy）测试：

- apply_schedule_override：区间命中 / 过期 / 未开始 / 多条取最新 / aware 时间归一化
- compute_policy_escalation_target：多级 delay_minutes 匹配、rotation_next/member/all
- resolve_current_member / resolve_escalation_target：override 与 policy 集成 + 异常降级
- routes：Override CRUD + Escalation Policy CRUD + preview / list 扩展字段
- ack.py：无重复 /stats 路由
"""

import datetime
import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from keep.api.bl.schedules import (
    apply_schedule_override,
    compute_policy_escalation_target,
    resolve_current_member,
    resolve_escalation_target,
    resolve_member_with_override_for_time,
)
from keep.api.core.db import get_session
from keep.api.core.dependencies import SINGLE_TENANT_UUID
from keep.api.models.db.schedule import Schedule, ScheduleMember
from keep.api.models.db.schedule_override import EscalationPolicy, ScheduleOverride
from keep.identitymanager.authenticatedentity import AuthenticatedEntity
from keep.identitymanager.authverifierbase import AuthVerifierBase

NOW = datetime.datetime(2026, 12, 18, 12, 0, 0)


def _schedule():
    s = MagicMock(spec=Schedule)
    s.name = "支付值班"
    s.timezone = "Asia/Shanghai"
    s.rotation_type = "daily"
    s.rotation_starts_at = datetime.datetime(2026, 10, 19, 0, 0, 0)
    return s


def _members(*names):
    result = []
    for i, n in enumerate(names or ("张三", "李四", "王五")):
        m = MagicMock(spec=ScheduleMember)
        m.name = n
        m.phone = f"1380000000{i}"
        m.email = f"{n}@g.cn"
        m.position = i
        result.append(m)
    return result


def _override(start, end, name="赵六", created_at=None, ov_id=1, **kwargs):
    return ScheduleOverride(
        id=ov_id,
        tenant_id=SINGLE_TENANT_UUID,
        schedule_id=1,
        start_at=start,
        end_at=end,
        substitute_name=name,
        substitute_phone="13900000000",
        substitute_email=f"{name}@g.cn",
        override_type=kwargs.get("override_type", "swap"),
        reason=kwargs.get("reason", "临时调班"),
        created_at=created_at or datetime.datetime(2026, 12, 1, 0, 0, 0),
    )


class TestApplyScheduleOverride:
    def test_hit_returns_substitute(self):
        ov = _override(NOW - datetime.timedelta(hours=1), NOW + datetime.timedelta(hours=1))
        base = _members()[0]
        member, hit = apply_schedule_override(base, [ov], now=NOW)
        assert hit is ov
        assert member.name == "赵六"
        assert member.phone == "13900000000"
        assert member.position == -1  # 临时成员标记

    def test_expired_returns_base(self):
        ov = _override(NOW - datetime.timedelta(hours=2), NOW - datetime.timedelta(hours=1))
        base = _members()[0]
        member, hit = apply_schedule_override(base, [ov], now=NOW)
        assert hit is None
        assert member is base

    def test_not_started_returns_base(self):
        ov = _override(NOW + datetime.timedelta(hours=1), NOW + datetime.timedelta(hours=2))
        base = _members()[0]
        member, hit = apply_schedule_override(base, [ov], now=NOW)
        assert hit is None
        assert member is base

    def test_boundaries_start_inclusive_end_exclusive(self):
        ov = _override(NOW, NOW + datetime.timedelta(hours=1))
        assert apply_schedule_override(_members()[0], [ov], now=NOW)[1] is ov
        end = apply_schedule_override(
            _members()[0], [ov], now=NOW + datetime.timedelta(hours=1)
        )[1]
        assert end is None

    def test_multiple_active_takes_latest_created(self):
        older = _override(
            NOW - datetime.timedelta(hours=2), NOW + datetime.timedelta(hours=2),
            name="老替班", created_at=datetime.datetime(2026, 12, 1), ov_id=1,
        )
        newer = _override(
            NOW - datetime.timedelta(hours=1), NOW + datetime.timedelta(hours=1),
            name="新替班", created_at=datetime.datetime(2026, 12, 10), ov_id=2,
        )
        member, hit = apply_schedule_override(_members()[0], [older, newer], now=NOW)
        assert hit is newer
        assert member.name == "新替班"

    def test_aware_now_normalized_to_utc(self):
        # DB 存 UTC naive：12:00 UTC = 20:00 +08:00，aware 输入应归一化后命中
        ov = _override(NOW - datetime.timedelta(minutes=1), NOW + datetime.timedelta(minutes=1))
        aware_now = datetime.datetime(2026, 12, 18, 20, 0, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
        member, hit = apply_schedule_override(_members()[0], [ov], now=aware_now)
        assert hit is ov
        assert member.name == "赵六"

    def test_empty_overrides_returns_base(self):
        base = _members()[0]
        assert apply_schedule_override(base, [], now=NOW) == (base, None)
        assert apply_schedule_override(base, None, now=NOW) == (base, None)

    def test_resolve_member_with_override_for_time(self):
        ov = _override(NOW - datetime.timedelta(hours=1), NOW + datetime.timedelta(hours=1))
        member, hit = resolve_member_with_override_for_time(_schedule(), _members(), [ov], now=NOW)
        assert hit is ov and member.name == "赵六"
        member, hit = resolve_member_with_override_for_time(
            _schedule(), _members(), [ov], now=NOW + datetime.timedelta(hours=2)
        )
        assert hit is None and member.name == "张三"


class TestComputePolicyEscalationTarget:
    LEVELS = [
        {"level": 1, "delay_minutes": 15, "target_type": "rotation_next",
         "target_name": "", "target_phone": "", "target_email": ""},
        {"level": 2, "delay_minutes": 30, "target_type": "member",
         "target_name": "老板", "target_phone": "13900000000", "target_email": "boss@g.cn"},
        {"level": 3, "delay_minutes": 60, "target_type": "all",
         "target_name": "", "target_phone": "", "target_email": ""},
    ]

    def test_no_notice_targets_current_member(self):
        result = compute_policy_escalation_target(self.LEVELS, _members(), None, now=NOW)
        assert result["name"] == "张三"
        assert result["level"] == 0 and result["target_type"] == "current"

    def test_below_first_delay_targets_current(self):
        since = NOW - datetime.timedelta(minutes=10)
        result = compute_policy_escalation_target(self.LEVELS, _members(), since, now=NOW)
        assert result["name"] == "张三"

    def test_level1_rotation_next(self):
        since = NOW - datetime.timedelta(minutes=20)  # >=15 <30 → level 1
        result = compute_policy_escalation_target(self.LEVELS, _members(), since, now=NOW)
        assert result["name"] == "李四"  # members[1 % 3]
        assert result["level"] == 1 and result["target_type"] == "rotation_next"

    def test_level2_member_target(self):
        since = NOW - datetime.timedelta(minutes=40)  # >=30 <60 → level 2
        result = compute_policy_escalation_target(self.LEVELS, _members(), since, now=NOW)
        assert result["name"] == "老板"
        assert result["phone"] == "13900000000"
        assert result["email"] == "boss@g.cn"
        assert result["target_type"] == "member"

    def test_level3_all_marker(self):
        since = NOW - datetime.timedelta(minutes=90)  # >=60 → level 3
        result = compute_policy_escalation_target(self.LEVELS, _members(), since, now=NOW)
        assert result["name"] == "@all"
        assert result["target_type"] == "all"

    def test_rotation_next_wraps_around(self):
        levels = [
            {"level": 4, "delay_minutes": 15, "target_type": "rotation_next"},
        ]
        since = NOW - datetime.timedelta(minutes=20)
        result = compute_policy_escalation_target(levels, _members(), since, now=NOW)
        assert result["name"] == "李四"  # members[4 % 3] = members[1]

    def test_repeat_limit_clamps_level(self):
        since = NOW - datetime.timedelta(minutes=90)  # 命中 level 3
        result = compute_policy_escalation_target(
            self.LEVELS, _members(), since, now=NOW, repeat_limit=2
        )
        assert result["level"] == 2 and result["name"] == "老板"

    def test_no_members_returns_empty_fields(self):
        since = NOW - datetime.timedelta(minutes=90)
        result = compute_policy_escalation_target(self.LEVELS, [], since, now=NOW)
        assert result["name"] == ""

    def test_invalid_levels_fall_back_to_current(self):
        since = NOW - datetime.timedelta(minutes=90)
        result = compute_policy_escalation_target(
            [{"level": 1, "target_type": "rotation_next"}], _members(), since, now=NOW
        )
        assert result["name"] == "张三"


class TestResolveWithOverrideAndPolicy:
    def test_resolve_current_member_override_wins(self):
        ov = _override(
            NOW - datetime.timedelta(hours=1), NOW + datetime.timedelta(hours=1), name="顶班人"
        )
        ov_result = MagicMock()
        ov_result.all = lambda: [ov]
        with patch("keep.api.bl.schedules._get_session") as mock_sess:
            sess = MagicMock()
            sess.exec.side_effect = [
                MagicMock(first=lambda: _schedule()),
                MagicMock(all=lambda: _members()),
                ov_result,
            ]
            mock_sess.return_value = sess
            member = resolve_current_member("keep", "支付值班", now=NOW)
            assert member.name == "顶班人"

    def test_resolve_current_member_override_query_failure_degrades(self):
        """schedule_override 查询异常 → 静默降级回轮换成员，不抛异常。"""
        with patch("keep.api.bl.schedules._get_session") as mock_sess:
            sess = MagicMock()
            sess.exec.side_effect = [
                MagicMock(first=lambda: _schedule()),
                MagicMock(all=lambda: _members()),
                RuntimeError("no such table: schedule_override"),
            ]
            mock_sess.return_value = sess
            member = resolve_current_member("keep", "支付值班", now=NOW)
            assert member.name == "张三"

    def _policy_session(self, policy):
        policy_result = MagicMock()
        policy_result.first = lambda: policy
        return policy_result

    def test_resolve_escalation_target_consumes_policy(self):
        policy = MagicMock()
        policy.enabled = True
        policy.repeat_limit = 3
        policy.levels_json = json.dumps([
            {"level": 1, "delay_minutes": 15, "target_type": "member",
             "target_name": "老板", "target_phone": "13900000000", "target_email": "boss@g.cn"},
        ])
        record = MagicMock()
        record.created_at = NOW - datetime.timedelta(minutes=40)  # 默认升级会给李四
        record.acked_at = None
        with patch("keep.api.bl.schedules._get_session") as mock_sess:
            sess = MagicMock()
            sess.exec.side_effect = [
                MagicMock(first=lambda: _schedule()),
                MagicMock(all=lambda: _members()),
                MagicMock(first=lambda: record),
                self._policy_session(policy),
            ]
            mock_sess.return_value = sess
            result = resolve_escalation_target("keep", "支付值班", 30, now=NOW)
            assert result["name"] == "老板"

    def test_resolve_escalation_target_policy_failure_falls_back(self):
        """策略加载失败（如 mock 会话耗尽抛 StopIteration）→ 回落默认顺位升级。"""
        record = MagicMock()
        record.created_at = NOW - datetime.timedelta(minutes=40)
        record.acked_at = None
        with patch("keep.api.bl.schedules._get_session") as mock_sess:
            sess = MagicMock()
            sess.exec.side_effect = [
                MagicMock(first=lambda: _schedule()),
                MagicMock(all=lambda: _members()),
                MagicMock(first=lambda: record),
                StopIteration("session exhausted"),
            ]
            mock_sess.return_value = sess
            result = resolve_escalation_target("keep", "支付值班", 30, now=NOW)
            assert result["name"] == "李四"  # 默认升级：40min/30min → 第二顺位

    def test_resolve_escalation_target_disabled_policy_falls_back(self):
        policy = MagicMock()
        policy.enabled = False
        record = MagicMock()
        record.created_at = NOW - datetime.timedelta(minutes=40)
        record.acked_at = None
        with patch("keep.api.bl.schedules._get_session") as mock_sess:
            sess = MagicMock()
            sess.exec.side_effect = [
                MagicMock(first=lambda: _schedule()),
                MagicMock(all=lambda: _members()),
                MagicMock(first=lambda: record),
                self._policy_session(policy),
            ]
            mock_sess.return_value = sess
            result = resolve_escalation_target("keep", "支付值班", 30, now=NOW)
            assert result["name"] == "李四"


# ---------------------------------------------------------------------------
# Routes（TestClient + 依赖覆盖：auth verifier → 固定租户实体，get_session → db_session）
# ---------------------------------------------------------------------------


@pytest.fixture
def schedules_client(db_session):
    from keep.api.routes import ack as ack_routes
    from keep.api.routes import schedules as schedules_routes

    app = FastAPI()
    app.include_router(schedules_routes.router, prefix="/schedules")
    app.include_router(ack_routes.router, prefix="/ack")

    entity = AuthenticatedEntity(
        tenant_id=SINGLE_TENANT_UUID, email="tester@keephq.dev", role="admin"
    )
    # 覆盖所有路由上挂的 AuthVerifierBase 实例（无论 AUTH_TYPE 环境如何）
    for route in app.routes:
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            continue
        for dep in dependant.dependencies:
            if isinstance(dep.call, AuthVerifierBase):
                app.dependency_overrides[dep.call] = lambda: entity
    app.dependency_overrides[get_session] = lambda: db_session
    return TestClient(app)


@pytest.fixture
def schedule_in_db(db_session):
    schedule = Schedule(
        tenant_id=SINGLE_TENANT_UUID,
        name="支付值班",
        rotation_starts_at=datetime.datetime(2026, 10, 19, 0, 0, 0),
    )
    schedule.members = [
        ScheduleMember(name="张三", phone="13800000000", email="z@g.cn", position=0),
        ScheduleMember(name="李四", phone="13800000001", email="l@g.cn", position=1),
    ]
    db_session.add(schedule)
    db_session.commit()
    db_session.refresh(schedule)
    return schedule


class TestOverrideRoutes:
    def test_create_list_delete_override(self, schedules_client, schedule_in_db):
        now = datetime.datetime.utcnow()
        body = {
            "start_at": (now - datetime.timedelta(hours=1)).isoformat(),
            "end_at": (now + datetime.timedelta(hours=2)).isoformat(),
            "substitute_name": "赵六",
            "substitute_phone": "13900000000",
            "substitute_email": "zl@g.cn",
            "override_type": "holiday",
            "reason": "元旦值守",
        }
        resp = schedules_client.post(f"/schedules/{schedule_in_db.id}/overrides", json=body)
        assert resp.status_code == 200, resp.text
        override_id = resp.json()["id"]
        assert resp.json()["override"]["substitute_name"] == "赵六"

        resp = schedules_client.get(f"/schedules/{schedule_in_db.id}/overrides")
        assert resp.status_code == 200
        overrides = resp.json()["overrides"]
        assert len(overrides) == 1 and overrides[0]["id"] == override_id
        assert overrides[0]["override_type"] == "holiday"

        resp = schedules_client.delete(
            f"/schedules/{schedule_in_db.id}/overrides/{override_id}"
        )
        assert resp.status_code == 200 and resp.json() == {"deleted": override_id}

        resp = schedules_client.get(f"/schedules/{schedule_in_db.id}/overrides")
        assert resp.json()["overrides"] == []

    def test_create_override_rejects_inverted_window(self, schedules_client, schedule_in_db):
        now = datetime.datetime.utcnow()
        body = {
            "start_at": now.isoformat(),
            "end_at": (now - datetime.timedelta(hours=1)).isoformat(),
            "substitute_name": "赵六",
        }
        resp = schedules_client.post(f"/schedules/{schedule_in_db.id}/overrides", json=body)
        assert resp.status_code == 400

    def test_override_unknown_schedule_404(self, schedules_client):
        resp = schedules_client.get("/schedules/9999/overrides")
        assert resp.status_code == 404
        resp = schedules_client.post(
            "/schedules/9999/overrides",
            json={
                "start_at": "2026-12-18T00:00:00",
                "end_at": "2026-12-19T00:00:00",
                "substitute_name": "赵六",
            },
        )
        assert resp.status_code == 404

    def test_delete_missing_override_404(self, schedules_client, schedule_in_db):
        resp = schedules_client.delete(f"/schedules/{schedule_in_db.id}/overrides/424242")
        assert resp.status_code == 404

    def test_preview_marks_override(self, schedules_client, schedule_in_db):
        now = datetime.datetime.utcnow()
        resp = schedules_client.post(
            f"/schedules/{schedule_in_db.id}/overrides",
            json={
                "start_at": (now - datetime.timedelta(hours=1)).isoformat(),
                "end_at": (now + datetime.timedelta(hours=6)).isoformat(),
                "substitute_name": "赵六",
                "reason": "张三请假",
            },
        )
        assert resp.status_code == 200, resp.text
        resp = schedules_client.get(
            f"/schedules/{schedule_in_db.id}/preview", params={"days": 2}
        )
        assert resp.status_code == 200
        rotation = resp.json()["rotation"]
        assert rotation[0]["is_override"] is True
        assert rotation[0]["member"] == "赵六"
        assert rotation[0]["override_reason"] == "张三请假"
        assert rotation[1]["is_override"] is False
        assert rotation[1]["override_reason"] is None

    def test_list_schedules_includes_override_and_policy(
        self, schedules_client, schedule_in_db, db_session
    ):
        now = datetime.datetime.utcnow()
        db_session.add(
            EscalationPolicy(
                tenant_id=SINGLE_TENANT_UUID,
                schedule_id=schedule_in_db.id,
                name="支付升级",
                levels_json=json.dumps([
                    {"level": 1, "delay_minutes": 15, "target_type": "all"}
                ]),
            )
        )
        resp = schedules_client.post(
            f"/schedules/{schedule_in_db.id}/overrides",
            json={
                "start_at": (now - datetime.timedelta(hours=1)).isoformat(),
                "end_at": (now + datetime.timedelta(hours=2)).isoformat(),
                "substitute_name": "赵六",
            },
        )
        assert resp.status_code == 200

        resp = schedules_client.get("/schedules")
        assert resp.status_code == 200
        data = resp.json()["schedules"]
        assert len(data) == 1
        item = data[0]
        assert item["active_override"]["substitute_name"] == "赵六"
        assert item["current_oncall"] == "赵六"  # 调班生效期间顶替轮换结果
        assert item["escalation_policy"]["exists"] is True
        assert item["escalation_policy"]["name"] == "支付升级"
        assert item["escalation_policy"]["levels"][0]["target_type"] == "all"


class TestEscalationPolicyRoutes:
    def test_get_default_when_absent(self, schedules_client, schedule_in_db):
        resp = schedules_client.get(f"/schedules/{schedule_in_db.id}/escalation-policy")
        assert resp.status_code == 200
        data = resp.json()
        assert data["exists"] is False
        assert data["levels"] == []
        assert data["repeat_limit"] == 3

    def test_put_then_get_roundtrip(self, schedules_client, schedule_in_db):
        payload = {
            "name": "三级升级",
            "enabled": True,
            "repeat_limit": 2,
            "levels": [
                {"level": 1, "delay_minutes": 15, "target_type": "rotation_next"},
                {"level": 2, "delay_minutes": 30, "target_type": "member",
                 "target_name": "老板", "target_phone": "13900000000", "target_email": "boss@g.cn"},
                {"level": 3, "delay_minutes": 60, "target_type": "all"},
            ],
        }
        resp = schedules_client.put(
            f"/schedules/{schedule_in_db.id}/escalation-policy", json=payload
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["exists"] is True and data["name"] == "三级升级"
        assert len(data["levels"]) == 3 and data["repeat_limit"] == 2

        # upsert：再次 PUT 更新而非新建（schedule_id 唯一）
        payload["enabled"] = False
        resp = schedules_client.put(
            f"/schedules/{schedule_in_db.id}/escalation-policy", json=payload
        )
        assert resp.status_code == 200
        assert resp.json()["enabled"] is False

        resp = schedules_client.get(f"/schedules/{schedule_in_db.id}/escalation-policy")
        assert resp.json()["enabled"] is False
        assert resp.json()["levels"][1]["target_name"] == "老板"

    def test_put_rejects_bad_target_type(self, schedules_client, schedule_in_db):
        resp = schedules_client.put(
            f"/schedules/{schedule_in_db.id}/escalation-policy",
            json={"levels": [{"level": 1, "delay_minutes": 15, "target_type": "sms"}]},
        )
        assert resp.status_code == 400

    def test_put_rejects_member_without_name(self, schedules_client, schedule_in_db):
        resp = schedules_client.put(
            f"/schedules/{schedule_in_db.id}/escalation-policy",
            json={"levels": [{"level": 1, "delay_minutes": 15, "target_type": "member"}]},
        )
        assert resp.status_code == 400

    def test_policy_404_for_unknown_schedule(self, schedules_client):
        resp = schedules_client.get("/schedules/9999/escalation-policy")
        assert resp.status_code == 404


class TestAckStatsNoDuplicateRoute:
    def test_stats_route_registered_once(self):
        from keep.api.routes.ack import router as ack_router

        stats_routes = [
            route for route in ack_router.routes
            if getattr(route, "path", None) == "/stats"
        ]
        assert len(stats_routes) == 1, "ack.py 中 /stats 路由必须只有一个"

        paths = {route.path for route in ack_router.routes}
        assert "/status" in paths
        assert "/recent" in paths
        assert "/{token}" in paths

    def test_stats_endpoint_still_works(self, schedules_client):
        resp = schedules_client.get("/ack/stats", params={"schedule": "支付值班"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 0 and data["claimed"] == 0
