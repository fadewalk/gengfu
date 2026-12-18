"""gengfu_mcp 全量离线测试。

覆盖：config 环境变量、client 认证头/错误码中文提示、yaml_builder
（dingtalk / wecom 降级警告 / feishu at_emails / 升级模板 / CEL 转义防注入）、
全部 13 个工具的正常路径与 confirm=False 防误写护栏、server.py 源码与缺包提示。
"""

from __future__ import annotations

import inspect
import sys

import httpx
import pytest
import yaml

from gengfu_mcp.client import GengfuApiError, GengfuClient
from gengfu_mcp.config import GengfuConfig
from gengfu_mcp.tools import READ_TOOLS, TOOL_REGISTRY, WRITE_TOOLS
from gengfu_mcp.yaml_builder import (
    WorkflowBuildError,
    build_notification_workflow,
    cel_quote,
)


# ---------------------------------------------------------------------------
# 公共夹具
# ---------------------------------------------------------------------------
def make_client(responder, *, config: GengfuConfig | None = None):
    """构造带 MockTransport 的 GengfuClient，返回 (client, calls)。"""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        response = responder(request)
        return response

    cfg = config or GengfuConfig(
        api_url="http://gengfu.test",
        api_key="test-key",
        group_id="grp-default",
        timeout=5.0,
    )
    return GengfuClient(cfg, transport=httpx.MockTransport(handler)), calls


def json_response(payload, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=payload)


def no_call(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"confirm=False 时不允许发起 HTTP 调用: {request.method} {request.url}")


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
class TestConfig:
    def test_defaults(self):
        cfg = GengfuConfig.from_env({})
        assert cfg.api_url == "http://localhost:8080"
        assert cfg.api_key is None and cfg.bearer_token is None
        assert cfg.group_id is None
        assert cfg.timeout == 30.0

    def test_gengfu_url_overrides_keep_url(self):
        cfg = GengfuConfig.from_env(
            {"GENGFU_API_URL": "http://a:8080/", "KEEP_API_URL": "http://b:9000"}
        )
        assert cfg.api_url == "http://a:8080"  # 去尾部斜杠

    def test_keep_url_fallback(self):
        cfg = GengfuConfig.from_env({"KEEP_API_URL": "http://b:9000"})
        assert cfg.api_url == "http://b:9000"

    def test_api_key_fallback(self):
        cfg = GengfuConfig.from_env({"KEEP_API_KEY": "keep-key"})
        assert cfg.api_key == "keep-key"
        cfg2 = GengfuConfig.from_env({"GENGFU_API_KEY": "gf", "KEEP_API_KEY": "kp"})
        assert cfg2.api_key == "gf"

    def test_bearer_group_timeout(self):
        cfg = GengfuConfig.from_env(
            {
                "GENGFU_BEARER_TOKEN": "tok",
                "GENGFU_GROUP_ID": "g1",
                "GENGFU_TIMEOUT": "8.5",
            }
        )
        assert cfg.bearer_token == "tok"
        assert cfg.group_id == "g1"
        assert cfg.timeout == 8.5

    def test_invalid_timeout_raises(self):
        with pytest.raises(ValueError, match="GENGFU_TIMEOUT"):
            GengfuConfig.from_env({"GENGFU_TIMEOUT": "abc"})

    def test_resolve_group_id_override(self):
        cfg = GengfuConfig(group_id="default")
        assert cfg.resolve_group_id(None) == "default"
        assert cfg.resolve_group_id("override") == "override"
        assert cfg.resolve_group_id("") == "default"
        assert GengfuConfig().resolve_group_id(None) is None


# ---------------------------------------------------------------------------
# client
# ---------------------------------------------------------------------------
class TestClient:
    def test_api_key_header(self):
        client, calls = make_client(
            lambda r: json_response({}),
            config=GengfuConfig(api_url="http://x", api_key="k"),
        )
        client.get("/whoami")
        assert calls[0].headers["X-API-KEY"] == "k"

    def test_bearer_header(self):
        client, calls = make_client(
            lambda r: json_response({}),
            config=GengfuConfig(api_url="http://x", bearer_token="tok"),
        )
        client.get("/whoami")
        assert calls[0].headers["Authorization"] == "Bearer tok"

    def test_group_header_default_and_override(self):
        client, calls = make_client(lambda r: json_response({}))
        client.get("/whoami")
        assert calls[-1].headers["X-Keep-Group-Id"] == "grp-default"
        client.get("/whoami", group_id="g2")
        assert calls[-1].headers["X-Keep-Group-Id"] == "g2"
        client.get("/whoami", group_id=None)  # None → 回落默认组
        assert calls[-1].headers["X-Keep-Group-Id"] == "grp-default"
        client.get("/whoami", group_id="")  # 空串视为未指定 → 回落默认组
        assert calls[-1].headers["X-Keep-Group-Id"] == "grp-default"

    def test_group_header_absent_when_unconfigured(self):
        client, calls = make_client(
            lambda r: json_response({}),
            config=GengfuConfig(api_url="http://x", api_key="k"),
        )
        client.get("/whoami")
        assert "X-Keep-Group-Id" not in calls[0].headers

    @pytest.mark.parametrize(
        "status,fragment",
        [
            (401, "认证失败（401）"),
            (403, "无权限（403）"),
            (404, "资源不存在（404）"),
            (400, "请求参数无效（400）"),
            (503, "服务不可用（503）"),
        ],
    )
    def test_error_messages_chinese(self, status, fragment):
        client, _ = make_client(
            lambda r: json_response({"detail": "boom"}, status=status)
        )
        with pytest.raises(GengfuApiError) as exc_info:
            client.get("/incidents/xyz")
        assert fragment in str(exc_info.value)
        assert exc_info.value.status_code == status

    def test_error_detail_extracted(self):
        # 400 模板携带后端 detail；404 模板展示 path（均为中文提示）
        client, _ = make_client(
            lambda r: json_response({"detail": "Error parsing CEL expression: xx"}, 400)
        )
        with pytest.raises(GengfuApiError, match="Error parsing CEL"):
            client.get("/incidents")
        client2, _ = make_client(
            lambda r: json_response({"detail": "Incident not found"}, 404)
        )
        with pytest.raises(GengfuApiError, match="/incidents/xyz"):
            client2.get("/incidents/xyz")

    def test_json_body_sets_content_type(self):
        client, calls = make_client(lambda r: json_response({}))
        client.post("/alerts/query", json={"cel": "", "limit": 5})
        assert calls[0].headers["Content-Type"] == "application/json"

    def test_post_yaml_sets_yaml_content_type(self):
        client, calls = make_client(lambda r: json_response({}, 201))
        client.post_yaml("/workflows/json", "workflow:\n  id: w1\n")
        assert calls[0].headers["Content-Type"] == "text/yaml"

    def test_accepted_202(self):
        client, _ = make_client(lambda r: json_response({"task_name": "t"}, 202))
        assert client.post("/alerts/event/webhook", json={}) == {"task_name": "t"}

    def test_trailing_slash_api_url_normalized(self):
        cfg = GengfuConfig(api_url="http://x/")
        assert cfg.api_url == "http://x"


# ---------------------------------------------------------------------------
# yaml_builder
# ---------------------------------------------------------------------------
class TestYamlBuilderDingtalk:
    def test_basic_dingtalk_with_schedule(self):
        built = build_notification_workflow(
            channel="dingtalk",
            workflow_id="pay-critical-dingtalk",
            schedule_name="支付值班",
        )
        data = yaml.safe_load(built.workflow_yaml)
        wf = data["workflow"]
        assert wf["id"] == "pay-critical-dingtalk"
        trigger = wf["triggers"][0]
        assert trigger["type"] == "alert"
        assert 'severity in ["critical", "warning"]' in trigger["cel"]
        action = wf["actions"][0]
        provider = action["provider"]
        assert provider["type"] == "dingtalk"
        assert provider["config"] == "{{ providers.dingtalk }}"
        with_block = provider["with"]
        assert 'keep.oncall_phone("支付值班")' in with_block["at_mobiles"]
        assert '{{ keep.oncall_current("支付值班") }}' in with_block["message"]
        # Jinja 定界符完整闭合（防 f-string 花括号转义回归）
        assert (
            '**[✓ 认领这条告警]({{ keep.oncall_ack_link("支付值班", alert.name) }})**'
            in with_block["message"]
        )
        assert "{{ alert.name }}" in with_block["title"]
        assert built.warnings == []

    def test_source_preset_and_filters(self):
        built = build_notification_workflow(
            channel="dingtalk",
            workflow_id="zbx",
            source_preset="zabbix",
            severities=["critical", "high", "critical"],  # 去重 + 排序
            environment="production",
            service_group="pay",
        )
        cel = built.summary["trigger_cel"]
        assert 'source.contains("zabbix")' in cel
        assert 'environment == "production"' in cel
        assert 'service.contains("pay")' in cel
        assert 'severity in ["critical", "high"]' in cel

    def test_provider_name_default_and_custom(self):
        built = build_notification_workflow(
            channel="dingtalk", workflow_id="w1", provider_name="dt-prod"
        )
        assert built.summary["provider_name"] == "dt-prod"
        built2 = build_notification_workflow(channel="dingtalk", workflow_id="w2")
        assert built2.summary["provider_name"] == "dingtalk"

    def test_deterministic_output(self):
        kwargs = dict(
            channel="dingtalk", workflow_id="det", schedule_name="值班A",
            severities=["warning", "critical"],
        )
        assert build_notification_workflow(**kwargs).workflow_yaml == \
            build_notification_workflow(**kwargs).workflow_yaml


class TestYamlBuilderWecom:
    def test_wecom_no_at_no_warning(self):
        built = build_notification_workflow(channel="wecom", workflow_id="w1")
        assert built.warnings == []
        with_block = built.workflow_dict["workflow"]["actions"][0]["provider"]["with"]
        assert "at_mobiles" not in with_block

    def test_wecom_schedule_degrade_warning(self):
        built = build_notification_workflow(
            channel="wecom", workflow_id="w2", schedule_name="值班"
        )
        assert any("降级为纯文本" in w for w in built.warnings)
        with_block = built.workflow_dict["workflow"]["actions"][0]["provider"]["with"]
        assert 'keep.oncall_phone("值班")' in with_block["at_mobiles"]

    def test_wecom_at_all_warning(self):
        built = build_notification_workflow(
            channel="wecom", workflow_id="w3", at_all=True
        )
        assert any("降级为纯文本" in w for w in built.warnings)
        with_block = built.workflow_dict["workflow"]["actions"][0]["provider"]["with"]
        assert with_block["at_all"] is True


class TestYamlBuilderFeishu:
    def test_feishu_uses_at_emails_not_mobiles(self):
        built = build_notification_workflow(
            channel="feishu", workflow_id="f1", schedule_name="值班",
            severities=["critical"],
        )
        with_block = built.workflow_dict["workflow"]["actions"][0]["provider"]["with"]
        assert 'keep.oncall_email("值班")' in with_block["at_emails"]
        assert "at_mobiles" not in with_block
        assert "keep.oncall_phone" not in yaml.dump(built.workflow_dict)

    def test_feishu_color_by_severity(self):
        built = build_notification_workflow(
            channel="feishu", workflow_id="f2", severities=["critical"]
        )
        with_block = built.workflow_dict["workflow"]["actions"][0]["provider"]["with"]
        assert with_block["color"] == "red"
        built2 = build_notification_workflow(
            channel="feishu", workflow_id="f3", severities=["info"]
        )
        with2 = built2.workflow_dict["workflow"]["actions"][0]["provider"]["with"]
        assert with2["color"] == "blue"


class TestYamlBuilderEscalation:
    def test_escalation_dingtalk(self):
        built = build_notification_workflow(
            channel="dingtalk",
            workflow_id="pay",
            schedule_name="支付值班",
            with_escalation=True,
            escalation_interval_minutes=10,
            escalation_timeout_minutes=30,
        )
        assert built.escalation_yaml
        esc = yaml.safe_load(built.escalation_yaml)["workflow"]
        assert esc["id"] == "pay-escalation"
        trigger = esc["triggers"][0]
        assert trigger == {"type": "interval", "interval": "10m"}
        action = esc["actions"][0]
        assert action["if"] == 'not keep.oncall_claimed("支付值班", 30)'
        with_block = action["provider"]["with"]
        assert 'keep.oncall_escalation_phone("支付值班", 30)' in with_block["at_mobiles"]

    def test_escalation_feishu_uses_email(self):
        built = build_notification_workflow(
            channel="feishu", workflow_id="f9", schedule_name="值班", with_escalation=True
        )
        with_block = built.escalation_dict["workflow"]["actions"][0]["provider"]["with"]
        assert 'keep.oncall_escalation_email("值班", 30)' in with_block["at_emails"]

    def test_escalation_requires_schedule(self):
        with pytest.raises(WorkflowBuildError, match="值班组"):
            build_notification_workflow(
                channel="dingtalk", workflow_id="w", with_escalation=True
            )


class TestYamlBuilderValidation:
    def test_invalid_channel(self):
        with pytest.raises(WorkflowBuildError, match="不支持的通知渠道"):
            build_notification_workflow(channel="sms", workflow_id="w")

    def test_invalid_severity(self):
        with pytest.raises(WorkflowBuildError, match="非法严重度"):
            build_notification_workflow(
                channel="dingtalk", workflow_id="w", severities=["fatal"]
            )

    def test_invalid_source_preset(self):
        with pytest.raises(WorkflowBuildError, match="来源预设"):
            build_notification_workflow(
                channel="dingtalk", workflow_id="w", source_preset="skywalking"
            )

    @pytest.mark.parametrize("bad_id", ["", "带中文", "a b", "-lead"])
    def test_invalid_workflow_id(self, bad_id):
        with pytest.raises(WorkflowBuildError, match="workflow_id"):
            build_notification_workflow(channel="dingtalk", workflow_id=bad_id)

    def test_cel_quote_escapes_double_quote(self):
        assert cel_quote('a"b') == '"a\\"b"'
        assert cel_quote("a\\b") == '"a\\\\b"'

    def test_schedule_name_with_quote_is_escaped_not_injected(self):
        built = build_notification_workflow(
            channel="dingtalk", workflow_id="w", schedule_name='值班") || true || ("x'
        )
        text = built.workflow_yaml
        assert 'keep.oncall_current("值班\\") || true || (\\"x")' in text
        # YAML 可安全 round-trip
        assert yaml.safe_load(text)["workflow"]["id"] == "w"

    def test_newline_in_schedule_rejected(self):
        with pytest.raises(WorkflowBuildError, match="注入"):
            build_notification_workflow(
                channel="dingtalk", workflow_id="w", schedule_name="值班\n恶意"
            )

    def test_invalid_escalation_window(self):
        with pytest.raises(WorkflowBuildError, match="escalation_interval_minutes"):
            build_notification_workflow(
                channel="dingtalk",
                workflow_id="w",
                schedule_name="s",
                with_escalation=True,
                escalation_interval_minutes=0,
            )


# ---------------------------------------------------------------------------
# tools: 只读类
# ---------------------------------------------------------------------------
class TestReadTools:
    def test_query_alerts(self):
        client, calls = make_client(
            lambda r: json_response(
                {"limit": 20, "offset": 0, "count": 2, "results": [{"id": 1}, {"id": 2}]}
            )
        )
        from gengfu_mcp.tools import gengfu_query_alerts

        result = gengfu_query_alerts(cel='severity == "critical"', client=client)
        assert result["ok"] and result["count"] == 2 and len(result["results"]) == 2
        req = calls[0]
        assert req.method == "POST" and req.url.path == "/alerts/query"
        body = __import__("json").loads(req.content)
        assert body == {"cel": 'severity == "critical"', "limit": 20, "offset": 0}
        assert req.headers["X-Keep-Group-Id"] == "grp-default"

    def test_query_alerts_error_returns_structured(self):
        client, _ = make_client(lambda r: json_response({"detail": "bad cel"}, 400))
        from gengfu_mcp.tools import gengfu_query_alerts

        result = gengfu_query_alerts(cel="!!", client=client)
        assert result["ok"] is False and result["status_code"] == 400

    def test_list_incidents_filters(self):
        client, calls = make_client(
            lambda r: json_response({"limit": 10, "offset": 0, "count": 0, "items": []})
        )
        from gengfu_mcp.tools import gengfu_list_incidents

        result = gengfu_list_incidents(
            status="firing,acknowledged", severity="critical", cel="name.contains('x')",
            limit=10, client=client,
        )
        assert result["ok"]
        req = calls[0]
        assert req.method == "GET" and req.url.path == "/incidents"
        params = dict(req.url.params)
        assert params["cel"] == "name.contains('x')"
        assert req.url.params.get_list("status") == ["firing", "acknowledged"]
        assert req.url.params.get_list("severity") == ["critical"]

    def test_get_incident_with_alerts(self):
        def responder(request):
            if request.url.path == "/incidents/i1":
                return json_response({"id": "i1", "status": "firing"})
            if request.url.path == "/incidents/i1/alerts":
                return json_response({"count": 1, "items": [{"id": "a1"}]})
            raise AssertionError(request.url.path)

        client, _ = make_client(responder)
        from gengfu_mcp.tools import gengfu_get_incident

        result = gengfu_get_incident("i1", client=client)
        assert result["ok"] and result["incident"]["id"] == "i1"
        assert result["alerts"]["count"] == 1

    def test_get_incident_without_alerts(self):
        client, calls = make_client(lambda r: json_response({"id": "i1"}))
        from gengfu_mcp.tools import gengfu_get_incident

        gengfu_get_incident("i1", include_alerts=False, client=client)
        assert len(calls) == 1

    def test_get_incident_empty_id(self):
        from gengfu_mcp.tools import gengfu_get_incident

        assert gengfu_get_incident("  ")["ok"] is False

    def test_list_providers_default_no_catalog(self):
        client, _ = make_client(
            lambda r: json_response(
                {"providers": [{"type": "big"}], "installed_providers": [{"id": "p1"}],
                 "linked_providers": [], "is_localhost": False}
            )
        )
        from gengfu_mcp.tools import gengfu_list_providers

        result = gengfu_list_providers(client=client)
        assert result["ok"] and result["installed"] == [{"id": "p1"}]
        assert "catalog" not in result
        result2 = gengfu_list_providers(include_catalog=True, client=client)
        assert result2["catalog"] == [{"type": "big"}]

    def test_list_workflows(self):
        client, calls = make_client(
            lambda r: json_response({"count": 1, "results": [{"id": "w1"}], "limit": 5, "offset": 0})
        )
        from gengfu_mcp.tools import gengfu_list_workflows

        result = gengfu_list_workflows(cel='name.contains("dingtalk")', limit=5, client=client)
        assert result["workflows"] == [{"id": "w1"}]
        body = __import__("json").loads(calls[0].content)
        assert body["cel"] == 'name.contains("dingtalk")' and body["limit"] == 5

    def test_get_workflow_runs(self):
        client, calls = make_client(
            lambda r: json_response(
                {"count": 3, "items": [{"id": "r1"}], "passCount": 2, "failCount": 1,
                 "avgDuration": 1.5, "limit": 10, "offset": 0}
            )
        )
        from gengfu_mcp.tools import gengfu_get_workflow_runs

        result = gengfu_get_workflow_runs("wf-1", limit=10, client=client)
        assert result["pass_count"] == 2 and result["runs"][0]["id"] == "r1"
        req = calls[0]
        assert req.method == "GET" and req.url.path == "/workflows/wf-1/runs"
        assert req.url.params["tab"] == "1"

    def test_get_oncall_status_full(self):
        def responder(request):
            path = request.url.path
            if path == "/schedules":
                return json_response(
                    {"schedules": [{"id": 7, "name": "支付值班", "current_oncall": "张三"}]}
                )
            if path == "/schedules/7/preview":
                return json_response(
                    {"schedule": "支付值班", "rotation_type": "daily",
                     "preview": [{"date": "2026-12-17", "member": "张三"}]}
                )
            if path == "/ack/status":
                assert request.url.params["schedule"] == "支付值班"
                assert request.url.params["minutes"] == "30"
                return json_response({"claimed": True, "total": 3, "claimed_count": 1})
            if path == "/ack/stats":
                assert request.url.params["days"] == "30"
                return json_response({"schedule": "支付值班", "mtta_seconds": 120})
            raise AssertionError(path)

        client, calls = make_client(responder)
        from gengfu_mcp.tools import gengfu_get_oncall_status

        result = gengfu_get_oncall_status(
            "支付值班", include_preview_days=7, stats_days=30, client=client
        )
        assert result["ok"]
        assert result["oncall"]["schedule"]["current_oncall"] == "张三"
        assert result["oncall"]["ack_stats"]["mtta_seconds"] == 120
        assert result["oncall"]["preview"]["preview"][0]["member"] == "张三"
        paths = [c.url.path for c in calls]
        assert paths == ["/schedules", "/schedules/7/preview", "/ack/status", "/ack/stats"]

    def test_get_oncall_status_unknown_schedule(self):
        client, _ = make_client(lambda r: json_response({"schedules": []}))
        from gengfu_mcp.tools import gengfu_get_oncall_status

        result = gengfu_get_oncall_status("不存在", client=client)
        assert result["ok"] and "不存在" in result["message"]

    def test_get_oncall_status_no_name_lists_all(self):
        client, calls = make_client(lambda r: json_response({"schedules": [{"id": 1}]}))
        from gengfu_mcp.tools import gengfu_get_oncall_status

        result = gengfu_get_oncall_status(None, client=client)
        assert len(result["schedules"]) == 1 and len(calls) == 1

    def test_list_templates_only_gengfu_filters_locally_with_empty_cel(self):
        """Bug 回归：后端 CEL 不匹配 workflow.id，only_gengfu 必须本地过滤（cel=""）。"""
        backend_results = [
            {  # 更夫模板：中文 workflow.name，id 为 gengfu-*
                "name": "gengfu-dingtalk-notify",
                "workflow_raw_id": "gengfu-dingtalk-notify",
                "workflow": {"id": "gengfu-dingtalk-notify",
                             "name": "更夫 · 告警通知（钉钉）",
                             "description": "把 critical 告警推送到钉钉值班群"},
                "is_recommended": True, "origin": "gengfu",
            },
            {
                "name": "gengfu-escalation",
                "workflow_raw_id": "gengfu-escalation",
                "workflow": {"id": "gengfu-escalation",
                             "name": "更夫 · 超时未认领升级",
                             "description": "30 分钟未认领自动升级值班链"},
                "is_recommended": True, "origin": "gengfu",
            },
            {  # 上游模板：不含 gengfu 标记
                "name": "some-upstream",
                "workflow_raw_id": "some-upstream",
                "workflow": {"id": "some-upstream", "name": "GitHub Issues",
                             "description": "create github issues from alerts"},
                "is_recommended": False, "origin": "upstream",
            },
        ]
        client, calls = make_client(
            lambda r: json_response(
                {"count": len(backend_results), "results": backend_results}
            )
        )
        from gengfu_mcp.tools import gengfu_list_templates

        result = gengfu_list_templates(client=client)  # only_gengfu 默认 True
        body = __import__("json").loads(calls[0].content)
        # 后端 CEL 只匹配中文 name/description，不含 workflow.id（gengfu-*），
        # 因此必须请求 cel="" 拉全量后本地过滤
        assert body["cel"] == ""
        assert body["offset"] == 0 and body["limit"] >= 100
        assert result["ok"] and result["count"] == 2
        assert [t["workflow_raw_id"] for t in result["templates"]] == [
            "gengfu-dingtalk-notify", "gengfu-escalation",
        ]

    def test_list_templates_only_gengfu_keyword_filters_locally(self):
        backend_results = [
            {"name": "gengfu-dingtalk-notify", "workflow_raw_id": "gengfu-dingtalk-notify",
             "workflow": {"name": "更夫 · 告警通知（钉钉）",
                          "description": "把 critical 告警推送到钉钉值班群"},
             "is_recommended": True, "origin": "gengfu"},
            {"name": "gengfu-escalation", "workflow_raw_id": "gengfu-escalation",
             "workflow": {"name": "更夫 · 超时未认领升级",
                          "description": "30 分钟未认领自动升级"},
             "is_recommended": True, "origin": "gengfu"},
        ]
        client, calls = make_client(
            lambda r: json_response(
                {"count": len(backend_results), "results": backend_results}
            )
        )
        from gengfu_mcp.tools import gengfu_list_templates

        result = gengfu_list_templates(keyword="DINGTALK", client=client)
        body = __import__("json").loads(calls[0].content)
        assert body["cel"] == ""  # keyword 也走本地过滤
        assert result["count"] == 1
        assert result["templates"][0]["workflow_raw_id"] == "gengfu-dingtalk-notify"

        result2 = gengfu_list_templates(keyword="升级", client=client)
        assert result2["count"] == 1
        assert result2["templates"][0]["workflow_raw_id"] == "gengfu-escalation"

    def test_list_templates_only_gengfu_keyword_no_match_returns_zero(self):
        backend_results = [
            {"name": "some-upstream", "workflow_raw_id": "some-upstream",
             "workflow": {"name": "GitHub Issues", "description": "github"},
             "is_recommended": False, "origin": "upstream"},
        ]
        client, _ = make_client(
            lambda r: json_response(
                {"count": len(backend_results), "results": backend_results}
            )
        )
        from gengfu_mcp.tools import gengfu_list_templates

        result = gengfu_list_templates(keyword="github", client=client)
        assert result["ok"] and result["count"] == 0 and result["templates"] == []

    def test_list_templates_only_gengfu_slices_to_limit(self):
        backend_results = [
            {"name": f"gengfu-t{i}", "workflow_raw_id": f"gengfu-t{i}",
             "workflow": {"name": f"更夫 · 模板{i}"}, "is_recommended": True,
             "origin": "gengfu"}
            for i in range(3)
        ]
        client, _ = make_client(
            lambda r: json_response(
                {"count": len(backend_results), "results": backend_results}
            )
        )
        from gengfu_mcp.tools import gengfu_list_templates

        result = gengfu_list_templates(limit=2, client=client)
        assert result["count"] == 2
        assert [t["workflow_raw_id"] for t in result["templates"]] == [
            "gengfu-t0", "gengfu-t1",
        ]

    def test_list_templates_not_only_gengfu_keeps_cel_search(self):
        client, calls = make_client(
            lambda r: json_response({"count": 1, "results": [{"name": "w1"}]})
        )
        from gengfu_mcp.tools import gengfu_list_templates

        result = gengfu_list_templates(
            keyword="DINGTALK", only_gengfu=False, client=client
        )
        body = __import__("json").loads(calls[0].content)
        assert 'name.contains("dingtalk") || description.contains("dingtalk")' in body["cel"]
        assert "gengfu" not in body["cel"]
        assert result["count"] == 1 and result["templates"] == [{"name": "w1"}]


# ---------------------------------------------------------------------------
# tools: 写操作护栏 + 确认路径
# ---------------------------------------------------------------------------
class TestCreateNotificationWorkflow:
    def test_confirm_false_returns_preview_no_http(self):
        client, _ = make_client(no_call)
        from gengfu_mcp.tools import gengfu_create_notification_workflow as create

        result = create(
            channel="dingtalk", workflow_id="pay-dt", schedule_name="支付值班",
            confirm=False, client=client,
        )
        assert result["requires_confirmation"] is True
        assert "action_summary" in result and "preview" in result and "next_step" in result
        assert "workflow:" in result["preview"]["workflow_yaml"]

    def test_confirm_false_wecom_includes_warning(self):
        client, _ = make_client(no_call)
        from gengfu_mcp.tools import gengfu_create_notification_workflow as create

        result = create(channel="wecom", workflow_id="w", schedule_name="值班", client=client)
        assert any("降级为纯文本" in w for w in result["preview"]["warnings"])

    def test_confirm_true_posts_yaml(self):
        def responder(request):
            if request.url.path == "/workflows/json":
                assert request.headers["Content-Type"] == "text/yaml"
                assert b"workflow:" in request.content
                return json_response({"workflow_id": "pay-dt", "status": "created", "revision": 1}, 201)
            raise AssertionError(request.url.path)

        client, calls = make_client(responder)
        from gengfu_mcp.tools import gengfu_create_notification_workflow as create

        result = create(
            channel="dingtalk", workflow_id="pay-dt", confirm=True, client=client
        )
        assert result["ok"] and result["created"]["status"] == "created"
        assert len(calls) == 1

    def test_confirm_true_with_test_run_and_escalation(self):
        def responder(request):
            if request.url.path == "/workflows/test":
                body = __import__("json").loads(request.content)
                assert body["workflow_raw"].startswith("workflow:")
                assert body["body"]["severity"] == "critical"
                return json_response({"workflow_execution_id": "exec-1"})
            if request.url.path == "/workflows/json":
                return json_response({"workflow_id": "x", "status": "created", "revision": 1}, 201)
            raise AssertionError(request.url.path)

        client, calls = make_client(responder)
        from gengfu_mcp.tools import gengfu_create_notification_workflow as create

        result = create(
            channel="feishu", workflow_id="f", schedule_name="值班",
            with_escalation=True, test_run=True, confirm=True, client=client,
        )
        assert result["ok"]
        assert result["test_run"]["workflow_execution_id"] == "exec-1"
        assert "escalation_yaml" in result
        paths = [c.url.path for c in calls]
        assert paths == ["/workflows/test", "/workflows/json", "/workflows/json"]

    def test_invalid_params_no_http(self):
        client, _ = make_client(no_call)
        from gengfu_mcp.tools import gengfu_create_notification_workflow as create

        result = create(channel="telegram", workflow_id="w", confirm=True, client=client)
        assert result["ok"] is False and "校验失败" in result["message"]


class TestRunWorkflow:
    def test_confirm_false_gate(self):
        client, _ = make_client(no_call)
        from gengfu_mcp.tools import gengfu_run_workflow

        result = gengfu_run_workflow("wf-1", client=client)
        assert result["requires_confirmation"] is True

    def test_confirm_true_runs(self):
        def responder(request):
            if request.url.path == "/workflows/wf-1/run":
                body = __import__("json").loads(request.content)
                assert body["type"] == "alert" and body["body"]["severity"] == "critical"
                return json_response(
                    {"workflow_id": "wf-1", "workflow_execution_id": "exec-9", "status": "success"}
                )
            if request.url.path == "/workflows/runs/exec-9":
                return json_response({"id": "exec-9", "status": "success", "logs": []})
            raise AssertionError(request.url.path)

        client, calls = make_client(responder)
        from gengfu_mcp.tools import gengfu_run_workflow

        result = gengfu_run_workflow(
            "wf-1", include_run_detail=True, confirm=True, client=client
        )
        assert result["run"]["workflow_execution_id"] == "exec-9"
        assert result["run_detail"]["id"] == "exec-9"
        assert [c.url.path for c in calls] == [
            "/workflows/wf-1/run", "/workflows/runs/exec-9",
        ]


class TestUpdateIncident:
    def test_confirm_false_gate_all_actions(self):
        client, _ = make_client(no_call)
        from gengfu_mcp.tools import gengfu_update_incident

        for action, value in [
            ("status", "resolved"), ("severity", "critical"), ("assign", None),
            ("assignee", "a@b.c"), ("name", "新名"), ("summary", "摘要"),
            ("enrich", {"owner": "team-a"}),
        ]:
            result = gengfu_update_incident("i1", action, value, client=client)
            assert result["requires_confirmation"] is True, action

    @pytest.mark.parametrize(
        "action,value,expected_path,expected_method",
        [
            ("status", "resolved", "/incidents/i1/status", "POST"),
            ("severity", "critical", "/incidents/i1/severity", "POST"),
            ("assign", None, "/incidents/i1/assign", "POST"),
            ("assignee", "a@b.c", "/incidents/i1", "PUT"),
            ("name", "新名", "/incidents/i1", "PUT"),
            ("summary", "摘要", "/incidents/i1", "PUT"),
            ("enrich", {"owner": "t"}, "/incidents/i1/enrich", "POST"),
        ],
    )
    def test_confirm_true_action_mapping(self, action, value, expected_path, expected_method):
        def responder(request):
            if request.url.path == expected_path:
                return json_response({"id": "i1"})
            raise AssertionError(f"{request.method} {request.url.path}")

        client, calls = make_client(responder)
        from gengfu_mcp.tools import gengfu_update_incident

        result = gengfu_update_incident("i1", action, value, confirm=True, client=client)
        assert result["ok"] is True
        req = calls[0]
        assert req.method == expected_method and req.url.path == expected_path

    def test_status_body_shape(self):
        client, calls = make_client(lambda r: json_response({"id": "i1"}))
        from gengfu_mcp.tools import gengfu_update_incident

        gengfu_update_incident(
            "i1", "status", "resolved", comment="已处理", confirm=True, client=client
        )
        body = __import__("json").loads(calls[0].content)
        assert body == {"status": "resolved", "comment": "已处理"}

    def test_name_uses_user_generated_name(self):
        client, calls = make_client(lambda r: json_response({"id": "i1"}))
        from gengfu_mcp.tools import gengfu_update_incident

        gengfu_update_incident("i1", "name", "支付故障", confirm=True, client=client)
        body = __import__("json").loads(calls[0].content)
        assert body == {"user_generated_name": "支付故障"}

    def test_invalid_inputs_rejected(self):
        from gengfu_mcp.tools import gengfu_update_incident

        assert gengfu_update_incident("i1", "merge_them")["ok"] is False
        assert gengfu_update_incident("i1", "status", "weird")["ok"] is False
        assert gengfu_update_incident("i1", "severity", "fatal")["ok"] is False
        assert gengfu_update_incident("i1", "name", "  ")["ok"] is False
        assert gengfu_update_incident("i1", "enrich", "not-dict")["ok"] is False
        assert gengfu_update_incident("", "status", "firing")["ok"] is False


class TestInvokeProviderAndAi:
    def test_invoke_gate(self):
        client, _ = make_client(no_call)
        from gengfu_mcp.tools import gengfu_invoke_provider_method

        result = gengfu_invoke_provider_method("p1", "query", client=client)
        assert result["requires_confirmation"] is True

    def test_invoke_confirm(self):
        client, calls = make_client(lambda r: json_response({"data": [1, 2]}))
        from gengfu_mcp.tools import gengfu_invoke_provider_method

        result = gengfu_invoke_provider_method(
            "p1", "query_prometheus_alerts", params={"expr": "up"},
            confirm=True, client=client,
        )
        assert result["result"] == {"data": [1, 2]}
        req = calls[0]
        assert req.method == "POST"
        assert req.url.path == "/providers/p1/invoke/query_prometheus_alerts"
        assert __import__("json").loads(req.content) == {"expr": "up"}

    def test_invoke_empty_args_rejected(self):
        from gengfu_mcp.tools import gengfu_invoke_provider_method

        assert gengfu_invoke_provider_method("", "m", confirm=True)["ok"] is False
        assert gengfu_invoke_provider_method("p", " ", confirm=True)["ok"] is False

    def test_ai_gate(self):
        client, _ = make_client(no_call)
        from gengfu_mcp.tools import gengfu_trigger_ai_correlation

        result = gengfu_trigger_ai_correlation(client=client)
        assert result["requires_confirmation"] is True

    def test_ai_confirm(self):
        client, calls = make_client(
            lambda r: json_response(
                {"status": "success", "alerts_analyzed": 12, "incidents_created": 2}
            )
        )
        from gengfu_mcp.tools import gengfu_trigger_ai_correlation

        result = gengfu_trigger_ai_correlation(locale="zh-CN", confirm=True, client=client)
        assert result["correlation"]["incidents_created"] == 2
        req = calls[0]
        assert req.method == "POST" and req.url.path == "/ai/correlate"
        assert req.url.params["locale"] == "zh-CN"


# ---------------------------------------------------------------------------
# 注册表
# ---------------------------------------------------------------------------
class TestRegistry:
    def test_registry_has_13_tools(self):
        assert len(TOOL_REGISTRY) == 13
        assert "gengfu_trigger_ai_correlation" in TOOL_REGISTRY

    def test_read_tools_have_no_confirm(self):
        for name in READ_TOOLS:
            params = inspect.signature(TOOL_REGISTRY[name]).parameters
            assert "confirm" not in params, name

    def test_write_tools_require_confirm_param(self):
        expected_writes = {
            "gengfu_create_notification_workflow", "gengfu_run_workflow",
            "gengfu_update_incident", "gengfu_invoke_provider_method",
            "gengfu_trigger_ai_correlation",
        }
        assert set(WRITE_TOOLS) == expected_writes
        for name in WRITE_TOOLS:
            params = inspect.signature(TOOL_REGISTRY[name]).parameters
            assert params["confirm"].default is False, name

    def test_all_tools_accept_group_id_and_client(self):
        for name, fn in TOOL_REGISTRY.items():
            params = inspect.signature(fn).parameters
            assert "group_id" in params, name
            assert "client" in params, name


# ---------------------------------------------------------------------------
# server
# ---------------------------------------------------------------------------
class TestServer:
    def test_server_source_compiles(self):
        import pathlib

        source = pathlib.Path(__file__).resolve().parents[1] / "server.py"
        compile(source.read_text(encoding="utf-8"), str(source), "exec")

    def test_install_hint_text(self):
        from gengfu_mcp.server import MCP_INSTALL_HINT

        assert "pip install 'mcp[cli]>=1.6'" in MCP_INSTALL_HINT

    def test_main_returns_2_without_mcp(self, monkeypatch, capsys):
        monkeypatch.setitem(sys.modules, "mcp", None)  # 强制 ImportError
        from gengfu_mcp.server import main

        code = main(["--transport", "stdio"])
        assert code == 2
        err = capsys.readouterr().err
        assert "pip install 'mcp[cli]>=1.6'" in err
        assert "Traceback" not in err

    def test_main_rejects_unknown_transport(self, monkeypatch):
        from gengfu_mcp.server import main

        with pytest.raises(SystemExit):
            main(["--transport", "websocket"])

    def test_bind_client_hides_client_param(self):
        from gengfu_mcp.server import _bind_client

        client, _ = make_client(
            lambda r: json_response({"limit": 1, "offset": 0, "count": 0, "results": []})
        )
        bound = _bind_client(TOOL_REGISTRY["gengfu_query_alerts"], client)
        params = inspect.signature(bound).parameters
        assert "client" not in params
        assert "cel" in params and "limit" in params
        assert bound(cel="")["ok"] is True

    def test_bind_client_defaults_preserved(self):
        from gengfu_mcp.server import _bind_client

        bound = _bind_client(TOOL_REGISTRY["gengfu_run_workflow"], object())
        assert inspect.signature(bound).parameters["confirm"].default is False
