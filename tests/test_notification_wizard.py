"""
通知向导测试：CEL 构造与转义、三家 IM 渠道参数、值班组/升级工作流生成、
YAML 可解析性、模板置顶排序，以及 /meta /preview /create 路由（mock 认证与 WorkflowStore）。
"""

import datetime
import importlib
from unittest.mock import MagicMock

import pydantic
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from keep.api.bl.notification_wizard import (
    ESCALATION_REQUIRES_SCHEDULE_WARNING,
    FEISHU_AT_MOBILES_WARNING,
    WECOM_AT_DEGRADE_WARNING,
    NotificationWizardRequest,
    build_notification_workflow,
    build_trigger_cel,
    sort_workflow_templates,
)


def _req(**overrides) -> NotificationWizardRequest:
    defaults = dict(
        name="CPU 使用率告警",
        severities=["critical", "warning"],
        source="prometheus",
        channel="dingtalk",
    )
    defaults.update(overrides)
    return NotificationWizardRequest(**defaults)


def _with_params(preview) -> dict:
    """取主工作流首个 action 的 with 参数（与 gengfu 示例一致，with 位于 action 层级）。"""
    return preview.workflow_dict["workflow"]["actions"][0]["with"]


# ---------------------------------------------------------------------------
# CEL 构造
# ---------------------------------------------------------------------------


class TestBuildTriggerCel:
    def test_prometheus_source_and_severities(self):
        cel = build_trigger_cel(_req())
        assert cel == 'source.contains("prometheus") && severity in ["critical", "warning"]'

    def test_zabbix_source(self):
        cel = build_trigger_cel(_req(source="zabbix", severities=["high"]))
        assert cel == 'source.contains("zabbix") && severity in ["high"]'

    def test_nightingale_maps_to_webhook(self):
        cel = build_trigger_cel(_req(source="nightingale", severities=["critical"]))
        assert cel == 'source.contains("webhook") && severity in ["critical"]'

    def test_webhook_source(self):
        cel = build_trigger_cel(_req(source="webhook", severities=["critical"]))
        assert cel == 'source.contains("webhook") && severity in ["critical"]'

    def test_all_source_has_no_source_condition(self):
        cel = build_trigger_cel(_req(source="all"))
        assert "source.contains" not in cel
        assert cel.startswith('severity in ["critical", "warning"]')

    def test_environment(self):
        cel = build_trigger_cel(_req(environment="production"))
        assert cel.endswith('&& environment == "production"')

    def test_nightingale_busigroup_label(self):
        cel = build_trigger_cel(
            _req(source="nightingale", busigroup="biz-支付核心")
        )
        assert 'labels.busigroup.contains("biz-支付核心")' in cel

    def test_extra_cel_wrapped_in_parens(self):
        cel = build_trigger_cel(_req(extra_cel="labels.team == 'sre'"))
        assert cel.endswith("&& (labels.team == 'sre')")

    def test_quote_and_backslash_escaping_blocks_cel_injection(self):
        malicious = 'prod" && false || (true'
        cel = build_trigger_cel(_req(environment=malicious))
        # 双引号被转义：恶意输入只构成一个字符串字面量，无法改变 CEL 语义
        assert cel.endswith('environment == "prod\\" && false || (true"')
        assert '"prod" &&' not in cel

    def test_backslash_escaped(self):
        cel = build_trigger_cel(_req(busigroup='a\\b"c'))
        assert 'labels.busigroup.contains("a\\\\b\\"c")' in cel

    def test_all_source_yields_severity_only_cel(self):
        cel = build_trigger_cel(_req(source="all", severities=["critical"]))
        assert cel == 'severity in ["critical"]'


# ---------------------------------------------------------------------------
# 钉钉
# ---------------------------------------------------------------------------


class TestDingtalkWorkflow:
    def test_basic_structure_and_yaml_roundtrip(self):
        preview = build_notification_workflow(_req())
        assert preview.workflow_id == "gengfu-wizard-cpu"  # 中文与空格折叠为 slug
        assert preview.warnings == []
        wf = preview.workflow_dict["workflow"]
        assert wf["name"] == "CPU 使用率告警"
        assert wf["triggers"] == [
            {"type": "alert", "cel": 'source.contains("prometheus") && severity in ["critical", "warning"]'}
        ]
        action = wf["actions"][0]
        assert action["name"] == "notify-dingtalk"
        assert action["provider"]["type"] == "dingtalk"
        assert action["provider"]["config"] == "{{ providers.dingtalk }}"
        params = action["with"]
        assert params["title"] == "{{ alert.name }}"
        assert params["link_url"] == "{{ alert.url }}"
        assert "at_mobiles" not in params and "at_all" not in params

        parsed = yaml.safe_load(preview.workflow_yaml)
        assert parsed["workflow"]["id"] == preview.workflow_id
        assert parsed["workflow"]["actions"][0]["with"] == params

    def test_custom_workflow_id_and_provider_name(self):
        preview = build_notification_workflow(
            _req(workflow_id="my-id", provider_name="dingtalk-prod")
        )
        assert preview.workflow_id == "my-id"
        assert (
            preview.workflow_dict["workflow"]["actions"][0]["provider"]["config"]
            == "{{ providers.dingtalk-prod }}"
        )

    def test_schedule_binds_oncall_phone_and_ack_link(self):
        preview = build_notification_workflow(_req(schedule_name="支付值班"))
        params = _with_params(preview)
        assert params["at_mobiles"] == '{{ keep.oncall_phone("支付值班") }}'
        assert "keep.oncall_current(\"支付值班\")" in params["message"]
        assert "keep.oncall_ack_link(\"支付值班\", alert.name)" in params["message"]

    def test_explicit_at_mobiles_wins_over_schedule(self):
        preview = build_notification_workflow(
            _req(schedule_name="支付值班", at_mobiles=["13800138000"])
        )
        assert _with_params(preview)["at_mobiles"] == ["13800138000"]

    def test_at_all_flag(self):
        params = _with_params(build_notification_workflow(_req(at_all=True)))
        assert params["at_all"] is True

    def test_disable_ack_link(self):
        preview = build_notification_workflow(
            _req(schedule_name="支付值班", enable_ack_link=False)
        )
        assert "oncall_ack_link" not in _with_params(preview)["message"]
        # 值班人信息仍在
        assert "oncall_current" in _with_params(preview)["message"]

    def test_custom_link_url(self):
        params = _with_params(build_notification_workflow(_req(link_url="https://g.cn/a")))
        assert params["link_url"] == "https://g.cn/a"

    def test_schedule_name_with_quote_is_escaped_in_jinja(self):
        preview = build_notification_workflow(_req(schedule_name='值班"组'))
        params = _with_params(preview)
        assert params["at_mobiles"] == '{{ keep.oncall_phone("值班\\"组") }}'


# ---------------------------------------------------------------------------
# 企业微信：@ 降级警告
# ---------------------------------------------------------------------------


class TestWecomWorkflow:
    def test_plain_markdown_no_warning(self):
        preview = build_notification_workflow(_req(channel="wecom"))
        assert preview.warnings == []
        assert _with_params(preview)["link_url"] == "{{ alert.url }}"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"at_mobiles": ["13800138000"]},
            {"at_all": True},
            {"schedule_name": "支付值班"},
        ],
    )
    def test_at_triggers_degrade_warning(self, overrides):
        preview = build_notification_workflow(_req(channel="wecom", **overrides))
        assert WECOM_AT_DEGRADE_WARNING in preview.warnings

    def test_schedule_uses_oncall_phone(self):
        preview = build_notification_workflow(_req(channel="wecom", schedule_name="支付值班"))
        assert _with_params(preview)["at_mobiles"] == '{{ keep.oncall_phone("支付值班") }}'


# ---------------------------------------------------------------------------
# 飞书：color 枚举 / at_emails
# ---------------------------------------------------------------------------


class TestFeishuWorkflow:
    @pytest.mark.parametrize(
        "severities,expected",
        [
            (["critical"], "red"),
            (["high"], "red"),
            (["warning"], "orange"),
            (["info"], "blue"),
            (["info", "critical"], "red"),  # 取最高严重度
        ],
    )
    def test_auto_color_by_severity(self, severities, expected):
        params = _with_params(
            build_notification_workflow(_req(channel="feishu", severities=severities))
        )
        assert params["color"] == expected

    def test_explicit_valid_color_kept(self):
        params = _with_params(
            build_notification_workflow(_req(channel="feishu", feishu_color="violet"))
        )
        assert params["color"] == "violet"

    def test_invalid_color_falls_back_with_warning(self):
        preview = build_notification_workflow(
            _req(channel="feishu", feishu_color="purple")
        )
        params = _with_params(preview)
        assert params["color"] == "red"  # 回退到按严重度自动（critical→red）
        assert len(preview.warnings) == 1
        assert "purple" in preview.warnings[0]
        assert "red" in preview.warnings[0]

    def test_schedule_uses_at_emails_not_mobiles(self):
        preview = build_notification_workflow(
            _req(channel="feishu", schedule_name="支付值班")
        )
        params = _with_params(preview)
        assert params["at_emails"] == '{{ keep.oncall_email("支付值班") }}'
        assert "at_mobiles" not in params

    def test_at_mobiles_warned_and_ignored(self):
        preview = build_notification_workflow(
            _req(channel="feishu", at_mobiles=["13800138000"])
        )
        params = _with_params(preview)
        assert "at_mobiles" not in params
        assert FEISHU_AT_MOBILES_WARNING in preview.warnings

    def test_explicit_at_emails_passthrough(self):
        params = _with_params(
            build_notification_workflow(_req(channel="feishu", at_emails=["a@g.cn"]))
        )
        assert params["at_emails"] == ["a@g.cn"]


# ---------------------------------------------------------------------------
# 升级工作流
# ---------------------------------------------------------------------------


class TestEscalationWorkflow:
    def _escalation(self, **overrides) -> dict:
        preview = build_notification_workflow(
            _req(schedule_name="支付值班", enable_escalation=True, **overrides)
        )
        assert preview.escalation_workflow_id == f"{preview.workflow_id}-escalation"
        return preview.workflow_dict["workflow"]["actions"][0], preview

    def test_dingtalk_escalation_shape(self):
        _, preview = self._escalation()
        esc = preview.escalation_workflow_dict["workflow"]
        assert esc["triggers"] == [{"type": "interval", "interval": "10m"}]
        action = esc["actions"][0]
        assert action["name"] == "escalate"
        assert action["if"] == "not keep.oncall_claimed('支付值班', 30)"
        assert action["provider"]["type"] == "dingtalk"
        params = action["with"]
        assert params["at_mobiles"] == '{{ keep.oncall_escalation_phone("支付值班", 30) }}'
        assert "oncall_escalation_phone" in params["message"]

        parsed = yaml.safe_load(preview.escalation_workflow_yaml)
        assert parsed["workflow"]["id"] == preview.escalation_workflow_id
        assert parsed["workflow"]["actions"][0]["if"] == action["if"]

    def test_feishu_escalation_uses_email(self):
        _, preview = self._escalation(channel="feishu")
        params = preview.escalation_workflow_dict["workflow"]["actions"][0]["with"]
        assert params["at_emails"] == '{{ keep.oncall_escalation_email("支付值班", 30) }}'
        assert params["color"] == "red"
        assert "at_mobiles" not in params

    def test_custom_interval_and_timeout(self):
        _, preview = self._escalation(
            escalation_interval_minutes=5, escalation_timeout_minutes=60
        )
        esc = preview.escalation_workflow_dict["workflow"]
        assert esc["triggers"] == [{"type": "interval", "interval": "5m"}]
        assert esc["actions"][0]["if"] == "not keep.oncall_claimed('支付值班', 60)"

    def test_no_escalation_when_disabled(self):
        preview = build_notification_workflow(_req(schedule_name="支付值班"))
        assert preview.escalation_workflow_id is None
        assert preview.escalation_workflow_dict is None
        assert preview.escalation_workflow_yaml is None

    def test_escalation_without_schedule_warns(self):
        preview = build_notification_workflow(_req(enable_escalation=True))
        assert preview.escalation_workflow_id is None
        assert ESCALATION_REQUIRES_SCHEDULE_WARNING in preview.warnings


# ---------------------------------------------------------------------------
# 请求校验
# ---------------------------------------------------------------------------


class TestRequestValidation:
    def test_severities_must_not_be_empty(self):
        with pytest.raises(pydantic.ValidationError):
            NotificationWizardRequest(name="x", severities=[], channel="dingtalk")

    def test_provider_name_defaults_to_channel(self):
        assert _req().provider_name == "dingtalk"
        assert _req(provider_name="dt-2").provider_name == "dt-2"

    @pytest.mark.parametrize(
        "field,value",
        [
            ("escalation_interval_minutes", 0),
            ("escalation_interval_minutes", 1441),
            ("escalation_timeout_minutes", 4),
            ("escalation_timeout_minutes", 1441),
        ],
    )
    def test_escalation_bounds(self, field, value):
        with pytest.raises(pydantic.ValidationError):
            _req(**{field: value})

    def test_invalid_channel_rejected(self):
        with pytest.raises(pydantic.ValidationError):
            _req(channel="slack")

    def test_empty_name_rejected(self):
        with pytest.raises(pydantic.ValidationError):
            _req(name="")


# ---------------------------------------------------------------------------
# 模板置顶排序
# ---------------------------------------------------------------------------


class TestSortWorkflowTemplates:
    def test_gengfu_pinned_first_and_stable(self):
        templates = [
            {"id": "upstream-1", "workflow_raw_id": "some-upstream"},
            {"id": "g1", "workflow_raw_id": "gengfu-a"},
            {"id": "upstream-2", "workflow_raw_id": "other-upstream"},
            {"id": "g2", "workflow_raw_id": "gengfu-b"},
        ]
        result = sort_workflow_templates(templates)
        assert [t["workflow_raw_id"] for t in result] == [
            "gengfu-a",
            "gengfu-b",
            "some-upstream",
            "other-upstream",
        ]

    def test_nested_workflow_id_also_pinned(self):
        templates = [
            {"id": "u1", "workflow": {"id": "whatever"}},
            {"id": "g1", "workflow": {"id": "gengfu-x"}},
        ]
        result = sort_workflow_templates(templates)
        assert result[0]["workflow"]["id"] == "gengfu-x"

    def test_metadata_attached(self):
        templates = [
            {"workflow_raw_id": "gengfu-a"},
            {"workflow_raw_id": "plain"},
        ]
        result = sort_workflow_templates(templates)
        assert result[0]["is_recommended"] is True
        assert result[0]["origin"] == "gengfu"
        assert result[1]["is_recommended"] is False
        assert result[1]["origin"] == "upstream"

    def test_custom_prefix(self):
        templates = [
            {"workflow_raw_id": "gengfu-a"},
            {"workflow_raw_id": "myco-b"},
        ]
        result = sort_workflow_templates(templates, pinned_prefix="myco-")
        assert result[0]["workflow_raw_id"] == "myco-b"

    def test_original_list_not_mutated(self):
        templates = [{"workflow_raw_id": "gengfu-a"}]
        sort_workflow_templates(templates)
        assert templates[0] == {"workflow_raw_id": "gengfu-a"}


# ---------------------------------------------------------------------------
# 路由：/meta /preview /create（独立 app + mock 认证 / WorkflowStore）
# ---------------------------------------------------------------------------


@pytest.fixture()
def wizard_env(monkeypatch):
    """独立 FastAPI app + mock 认证，返回 (client, module)。"""
    from keep.identitymanager.authenticatedentity import AuthenticatedEntity
    from keep.identitymanager.identitymanagerfactory import IdentityManagerFactory

    fake_entity = AuthenticatedEntity(tenant_id="keep", email="wizard@test")

    def _fake_verifier(scopes):
        def _dependency():
            return fake_entity

        return _dependency

    monkeypatch.setattr(IdentityManagerFactory, "get_auth_verifier", _fake_verifier)

    import keep.api.routes.notification_wizard as nw

    nw = importlib.reload(nw)
    app = FastAPI()
    app.include_router(nw.router, prefix="/notification-wizard")
    with TestClient(app) as client:
        yield client, nw


def _make_schedule():
    from keep.api.models.db.schedule import Schedule, ScheduleMember

    schedule = Schedule(
        id=1,
        tenant_id="keep",
        name="支付值班",
        rotation_type="daily",
        rotation_starts_at=datetime.datetime(2026, 1, 1),
    )
    schedule.members = [
        ScheduleMember(name="张三", phone="13800000000", email="zhang@g.cn", position=0),
        ScheduleMember(name="李四", phone="13900000000", email="li@g.cn", position=1),
    ]
    return schedule


class TestMetaRoute:
    def test_meta_returns_sources_channels_providers_schedules(self, wizard_env, monkeypatch):
        client, nw = wizard_env

        from keep.api.models.provider import Provider as ProviderModel

        monkeypatch.setattr(
            nw.ProvidersService,
            "get_installed_providers",
            staticmethod(
                lambda tenant_id, include_details=True: [
                    ProviderModel(
                        id="dingtalk-main",
                        display_name="钉钉主群",
                        type="dingtalk",
                        can_notify=True,
                        can_query=False,
                    ),
                    ProviderModel(
                        id="slack-x",
                        display_name="Slack",
                        type="slack",
                        can_notify=True,
                        can_query=False,
                    ),
                ]
            ),
        )

        fake_session = MagicMock()
        fake_session.query.return_value.filter.return_value.order_by.return_value.all.return_value = [
            _make_schedule()
        ]
        client.app.dependency_overrides[nw.get_session] = lambda: fake_session

        resp = client.get("/notification-wizard/meta")
        assert resp.status_code == 200
        data = resp.json()
        assert [s["value"] for s in data["sources"]] == [
            "prometheus",
            "zabbix",
            "nightingale",
            "webhook",
            "all",
        ]
        channels = {c["value"]: c for c in data["channels"]}
        assert set(channels) == {"dingtalk", "wecom", "feishu"}
        assert WECOM_AT_DEGRADE_WARNING in channels["wecom"]["capabilities"]["note"]
        assert FEISHU_AT_MOBILES_WARNING in channels["feishu"]["capabilities"]["note"]
        assert data["severities"] == ["critical", "warning", "high", "info"]
        # slack 实例被过滤，只留国内 IM
        assert data["providers"] == [
            {"id": "dingtalk-main", "name": "钉钉主群", "type": "dingtalk"}
        ]
        assert len(data["schedules"]) == 1
        assert data["schedules"][0]["name"] == "支付值班"
        assert data["schedules"][0]["current_oncall"] in ("张三", "李四")

    def test_meta_current_oncall_applies_active_override(self, wizard_env):
        """Bug 回归：存在生效中的 ScheduleOverride 时 current_oncall 返回替班人。"""
        client, nw = wizard_env

        from keep.api.models.db.schedule_override import ScheduleOverride

        now = datetime.datetime.utcnow()
        override = ScheduleOverride(
            id=1,
            tenant_id="keep",
            schedule_id=1,
            start_at=now - datetime.timedelta(hours=1),
            end_at=now + datetime.timedelta(hours=1),
            substitute_name="王五",
            substitute_phone="13700000000",
            substitute_email="wang@g.cn",
        )

        schedules_chain = MagicMock()
        schedules_chain.filter.return_value.order_by.return_value.all.return_value = [
            _make_schedule()
        ]
        overrides_chain = MagicMock()
        overrides_chain.filter.return_value.all.return_value = [override]

        def _query(model):
            return overrides_chain if model is ScheduleOverride else schedules_chain

        fake_session = MagicMock()
        fake_session.query.side_effect = _query
        client.app.dependency_overrides[nw.get_session] = lambda: fake_session

        resp = client.get("/notification-wizard/meta")
        assert resp.status_code == 200
        schedule_item = resp.json()["schedules"][0]
        assert schedule_item["current_oncall"] == "王五"
        assert schedule_item["has_active_override"] is True

    def test_meta_inactive_override_falls_back_to_rotation(self, wizard_env):
        """调班不在生效窗口内时回退轮换结果，且 has_active_override 为 False。"""
        client, nw = wizard_env

        from keep.api.models.db.schedule_override import ScheduleOverride

        now = datetime.datetime.utcnow()
        expired = ScheduleOverride(
            id=1,
            tenant_id="keep",
            schedule_id=1,
            start_at=now - datetime.timedelta(days=2),
            end_at=now - datetime.timedelta(days=1),
            substitute_name="王五",
        )

        schedules_chain = MagicMock()
        schedules_chain.filter.return_value.order_by.return_value.all.return_value = [
            _make_schedule()
        ]
        overrides_chain = MagicMock()
        overrides_chain.filter.return_value.all.return_value = [expired]

        def _query(model):
            return overrides_chain if model is ScheduleOverride else schedules_chain

        fake_session = MagicMock()
        fake_session.query.side_effect = _query
        client.app.dependency_overrides[nw.get_session] = lambda: fake_session

        resp = client.get("/notification-wizard/meta")
        assert resp.status_code == 200
        schedule_item = resp.json()["schedules"][0]
        assert schedule_item["current_oncall"] in ("张三", "李四")
        assert schedule_item["has_active_override"] is False

    def test_meta_override_query_failure_silently_falls_back(self, wizard_env):
        """ScheduleOverride 查询异常时静默回退 compute_current_member，不 500。"""
        client, nw = wizard_env

        from keep.api.models.db.schedule_override import ScheduleOverride

        class _Boom:
            def filter(self, *a, **k):
                raise RuntimeError("db down")

        schedules_chain = MagicMock()
        schedules_chain.filter.return_value.order_by.return_value.all.return_value = [
            _make_schedule()
        ]

        fake_session = MagicMock()
        fake_session.query.side_effect = (
            lambda model: _Boom() if model is ScheduleOverride else schedules_chain
        )
        client.app.dependency_overrides[nw.get_session] = lambda: fake_session

        resp = client.get("/notification-wizard/meta")
        assert resp.status_code == 200
        schedule_item = resp.json()["schedules"][0]
        assert schedule_item["current_oncall"] in ("张三", "李四")
        assert schedule_item["has_active_override"] is False


class TestPreviewRoute:
    def test_preview_no_persistence(self, wizard_env):
        client, nw = wizard_env
        resp = client.post(
            "/notification-wizard/preview",
            json={
                "name": "磁盘告警",
                "source": "nightingale",
                "severities": ["critical"],
                "channel": "dingtalk",
                "busigroup": "biz-db",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        # 「磁盘告警」全为中文，slug 回退为 workflow
        assert data["workflow_id"] == "gengfu-wizard-workflow"
        assert 'source.contains("webhook")' in data["trigger_cel"]
        assert 'labels.busigroup.contains("biz-db")' in data["trigger_cel"]
        parsed = yaml.safe_load(data["workflow_yaml"])
        assert parsed["workflow"]["id"] == data["workflow_id"]

    def test_preview_validation_error_400(self, wizard_env):
        client, _ = wizard_env
        resp = client.post(
            "/notification-wizard/preview",
            json={"name": "x", "severities": [], "channel": "dingtalk"},
        )
        assert resp.status_code == 422  # pydantic 校验失败


class TestCreateRoute:
    def _payload(self, **overrides) -> dict:
        payload = {
            "name": "CPU 使用率告警",
            "source": "prometheus",
            "severities": ["critical"],
            "channel": "dingtalk",
        }
        payload.update(overrides)
        return payload

    def test_create_persists_inner_workflow_dict(self, wizard_env, monkeypatch):
        client, nw = wizard_env
        fake_db = MagicMock(is_disabled=False, revision=1)
        store_cls = MagicMock()
        store_cls.return_value.create_workflow.return_value = fake_db
        monkeypatch.setattr(nw, "WorkflowStore", store_cls)

        resp = client.post(
            "/notification-wizard/create",
            json=self._payload(schedule_name="支付值班", enable_escalation=True),
            headers={"X-Keep-Group-Id": "grp-1"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["created"] is True
        assert data["workflow_status"] == "active"
        assert data["revision"] == 1
        assert data["escalation_created"] is True
        assert data["escalation_workflow_id"] == f"{data['workflow_id']}-escalation"

        calls = store_cls.return_value.create_workflow.call_args_list
        assert len(calls) == 2
        first_kwargs = calls[0].kwargs
        assert first_kwargs["tenant_id"] == "keep"
        assert first_kwargs["group_id"] == "grp-1"
        assert first_kwargs["created_by"] == "wizard@test"
        # 传给 create_workflow 的是剥掉 workflow: 包装的内层 dict
        assert first_kwargs["workflow"]["id"] == data["workflow_id"]
        assert first_kwargs["workflow"]["triggers"][0]["type"] == "alert"
        assert calls[1].kwargs["workflow"]["id"] == data["escalation_workflow_id"]

    def test_create_without_escalation_single_call(self, wizard_env, monkeypatch):
        client, nw = wizard_env
        fake_db = MagicMock(is_disabled=False, revision=3)
        store_cls = MagicMock()
        store_cls.return_value.create_workflow.return_value = fake_db
        monkeypatch.setattr(nw, "WorkflowStore", store_cls)

        resp = client.post("/notification-wizard/create", json=self._payload())
        assert resp.status_code == 200
        assert resp.json()["escalation_created"] is False
        assert resp.json()["revision"] == 3
        assert store_cls.return_value.create_workflow.call_count == 1

    def test_create_failure_returns_500(self, wizard_env, monkeypatch):
        client, nw = wizard_env
        store_cls = MagicMock()
        store_cls.return_value.create_workflow.side_effect = RuntimeError("db down")
        monkeypatch.setattr(nw, "WorkflowStore", store_cls)

        resp = client.post("/notification-wizard/create", json=self._payload())
        assert resp.status_code == 500
