"""更夫 MCP 精选工具集（13 个，全部返回结构化 dict，中文 docstring）。

设计要点：
- 只读/排查类工具直接放行；
- 变更/执行类工具强制 ``confirm: bool = False`` 安全护栏：未确认时**绝不**
  调写接口，返回 ``{"requires_confirmation": True, "action_summary": ...,
  "preview": ..., "next_step": ...}``；
- 所有工具均可注入 :class:`GengfuClient`（配合 ``httpx.MockTransport``
  可完整离线测试）；
- ``TOOL_REGISTRY`` 统一导出，server 层据此注册到 FastMCP。

接口对齐（源自 keep/api/routes/*.py 实测路由）：
- POST /alerts/query（cel/limit/offset；X-Keep-Group-Id）
- GET  /incidents（cel/limit/offset/status/severity；X-Keep-Group-Id）
- GET  /incidents/{id}、GET /incidents/{id}/alerts
- PUT  /incidents/{id}（user_generated_name/assignee/user_summary）
- POST /incidents/{id}/status|severity|assign|enrich、POST /incidents/merge
- GET  /providers（include_hidden）、POST /providers/install
- POST /providers/{id}/invoke/{method}（body 为 kwargs dict）
- POST /workflows/query、POST /workflows/json（raw YAML body）
- POST /workflows/test（{"workflow_raw": ...}）、POST /workflows/{id}/run
- GET  /workflows/{id}/runs、GET /workflows/runs/{execution_id}
- POST /workflows/templates/query（cel 作用于 name=模板 id 小写/description）
- GET  /schedules、GET /schedules/{id}/preview
- GET  /ack/status?schedule=&minutes=、GET /ack/stats?schedule=&days=
- POST /ai/correlate?locale=
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from gengfu_mcp.client import GengfuApiError, GengfuClient
from gengfu_mcp.yaml_builder import (
    WorkflowBuildError,
    build_notification_workflow,
)

__all__ = ["TOOL_REGISTRY", "READ_TOOLS", "WRITE_TOOLS"]


def _client_or_new(client: Optional[GengfuClient]) -> GengfuClient:
    return client if client is not None else GengfuClient()


def _confirmation(
    action_summary: str, preview: dict, next_step: str
) -> dict:
    """构造未确认时的安全护栏响应。"""
    return {
        "requires_confirmation": True,
        "action_summary": action_summary,
        "preview": preview,
        "next_step": next_step,
    }


def _err(exc: Exception) -> dict:
    """异常转结构化 dict（MCP 工具不裸抛，便于 Agent 阅读）。"""
    payload: dict[str, Any] = {
        "ok": False,
        "error": type(exc).__name__,
        "message": str(exc),
    }
    if isinstance(exc, GengfuApiError):
        payload["status_code"] = exc.status_code
        payload["path"] = exc.path
    return payload


# ===========================================================================
# 只读 / 排查类（安全放开）
# ===========================================================================
def gengfu_query_alerts(
    cel: str = "",
    limit: int = 20,
    offset: int = 0,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """按 CEL 查询更夫告警（POST /alerts/query）。

    Args:
        cel: CEL 过滤表达式，如 ``severity == "critical" && environment == "production"``；
            留空返回全部最新告警。
        limit: 返回条数（默认 20，建议 ≤100）。
        offset: 分页偏移。
        group_id: 业务组 ID（覆盖 GENGFU_GROUP_ID 默认值，注入 X-Keep-Group-Id）。
    """
    limit = max(1, min(int(limit), 1000))
    offset = max(0, int(offset))
    body: dict[str, Any] = {"limit": limit, "offset": offset}
    if cel and cel.strip():
        body["cel"] = cel.strip()
    try:
        result = _client_or_new(client).post(
            "/alerts/query", json=body, group_id=group_id
        )
        return {
            "ok": True,
            "count": result.get("count"),
            "limit": limit,
            "offset": offset,
            "results": result.get("results", []),
        }
    except GengfuApiError as exc:
        return _err(exc)


def gengfu_list_incidents(
    status: Optional[str] = None,
    severity: Optional[str] = None,
    cel: str = "",
    limit: int = 20,
    offset: int = 0,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """查询事件列表（GET /incidents），可按状态/严重度/CEL 过滤。

    Args:
        status: 状态过滤（firing/resolved/acknowledged/merged），多个用逗号分隔。
        severity: 严重度过滤（critical/high/warning/info/low），多个用逗号分隔。
        cel: CEL 过滤表达式（与 status/severity 可叠加）。
        limit/offset: 分页。
        group_id: 业务组 ID（覆盖默认值）。
    """
    params: dict[str, Any] = {
        "limit": max(1, min(int(limit), 100)),
        "offset": max(0, int(offset)),
    }
    if status and status.strip():
        params["status"] = [s.strip() for s in status.split(",") if s.strip()]
    if severity and severity.strip():
        params["severity"] = [s.strip() for s in severity.split(",") if s.strip()]
    if cel and cel.strip():
        params["cel"] = cel.strip()
    try:
        result = _client_or_new(client).get(
            "/incidents", params=params, group_id=group_id
        )
        return {
            "ok": True,
            "count": result.get("count"),
            "limit": params["limit"],
            "offset": params["offset"],
            "incidents": result.get("items", []),
        }
    except GengfuApiError as exc:
        return _err(exc)


def gengfu_get_incident(
    incident_id: str,
    include_alerts: bool = True,
    alerts_limit: int = 25,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """查询单个事件详情，可选附带关联告警（GET /incidents/{id}[/alerts]）。

    Args:
        incident_id: 事件 UUID。
        include_alerts: 是否同时拉取关联告警（默认 True）。
        alerts_limit: 关联告警条数上限。
        group_id: 业务组 ID。
    """
    incident_id = (incident_id or "").strip()
    if not incident_id:
        return {"ok": False, "message": "incident_id 不能为空"}
    try:
        c = _client_or_new(client)
        incident = c.get(f"/incidents/{incident_id}", group_id=group_id)
        payload: dict[str, Any] = {"ok": True, "incident": incident}
        if include_alerts:
            alerts = c.get(
                f"/incidents/{incident_id}/alerts",
                params={"limit": max(1, min(int(alerts_limit), 100)), "offset": 0},
                group_id=group_id,
            )
            payload["alerts"] = {
                "count": alerts.get("count"),
                "results": alerts.get("items", []),
            }
        return payload
    except GengfuApiError as exc:
        return _err(exc)


def gengfu_list_providers(
    include_catalog: bool = False,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """列出已安装集成（GET /providers）：installed/linked 两类，可选附目录。

    Args:
        include_catalog: 是否附带可安装目录（providers 字段，较大会默认裁剪）。
        group_id: 业务组 ID。
    """
    try:
        result = _client_or_new(client).get(
            "/providers", params={"include_hidden": "false"}, group_id=group_id
        )
        payload: dict[str, Any] = {
            "ok": True,
            "installed": result.get("installed_providers", []),
            "linked": result.get("linked_providers", []),
        }
        if include_catalog:
            payload["catalog"] = result.get("providers", [])
        return payload
    except GengfuApiError as exc:
        return _err(exc)


def gengfu_list_workflows(
    cel: str = "",
    limit: int = 20,
    offset: int = 0,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """查询工作流列表（POST /workflows/query）。

    Args:
        cel: CEL 过滤，如 ``name.contains("dingtalk")``。
        limit/offset: 分页。
        group_id: 业务组 ID。
    """
    body: dict[str, Any] = {
        "limit": max(1, min(int(limit), 100)),
        "offset": max(0, int(offset)),
    }
    if cel and cel.strip():
        body["cel"] = cel.strip()
    try:
        result = _client_or_new(client).post(
            "/workflows/query", json=body, group_id=group_id
        )
        return {
            "ok": True,
            "count": result.get("count"),
            "workflows": result.get("results", []),
        }
    except GengfuApiError as exc:
        return _err(exc)


def gengfu_get_workflow_runs(
    workflow_id: str,
    limit: int = 10,
    offset: int = 0,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """查询某工作流的执行历史与通过率（GET /workflows/{id}/runs）。

    Args:
        workflow_id: 工作流 ID。
        limit: 执行记录条数。
        group_id: 业务组 ID。
    """
    workflow_id = (workflow_id or "").strip()
    if not workflow_id:
        return {"ok": False, "message": "workflow_id 不能为空"}
    try:
        result = _client_or_new(client).get(
            f"/workflows/{workflow_id}/runs",
            params={
                "tab": 1,
                "limit": max(1, min(int(limit), 100)),
                "offset": max(0, int(offset)),
            },
            group_id=group_id,
        )
        return {
            "ok": True,
            "count": result.get("count"),
            "pass_count": result.get("passCount"),
            "fail_count": result.get("failCount"),
            "avg_duration": result.get("avgDuration"),
            "runs": result.get("items", []),
        }
    except GengfuApiError as exc:
        return _err(exc)


def gengfu_get_oncall_status(
    schedule_name: Optional[str] = None,
    include_preview_days: int = 0,
    stats_days: int = 30,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """值班综合状态（GET /schedules + /schedules/{id}/preview + /ack/status + /ack/stats）。

    Args:
        schedule_name: 值班组名称；缺省返回全部值班组概览。
        include_preview_days: 排班预览天数（0 不预览，最大 62）。
        stats_days: 认领统计（MTTA/认领率）回看天数，默认 30。
        group_id: 业务组 ID。
    """
    try:
        c = _client_or_new(client)
        listing = c.get("/schedules", group_id=group_id)
        schedules = listing.get("schedules", [])
        payload: dict[str, Any] = {"ok": True, "schedules": schedules}
        if not schedule_name:
            return payload
        matched = [
            s for s in schedules if s.get("name") == schedule_name.strip()
        ]
        if not matched:
            payload["message"] = (
                f"值班组「{schedule_name}」不存在，现有: "
                + ", ".join(s.get("name", "?") for s in schedules)
            )
            return payload
        schedule = matched[0]
        schedule_id = schedule.get("id")
        detail: dict[str, Any] = {"schedule": schedule}
        if include_preview_days and schedule_id is not None:
            detail["preview"] = c.get(
                f"/schedules/{schedule_id}/preview",
                params={"days": max(1, min(int(include_preview_days), 62))},
                group_id=group_id,
            )
        detail["ack_status"] = c.get(
            "/ack/status",
            params={"schedule": schedule_name.strip(), "minutes": 30},
            group_id=group_id,
        )
        detail["ack_stats"] = c.get(
            "/ack/stats",
            params={
                "schedule": schedule_name.strip(),
                "days": max(1, min(int(stats_days), 365)),
            },
            group_id=group_id,
        )
        payload["oncall"] = detail
        return payload
    except GengfuApiError as exc:
        return _err(exc)


def gengfu_list_templates(
    keyword: str = "",
    only_gengfu: bool = True,
    limit: int = 20,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """查询内置工作流模板（POST /workflows/templates/query）。

    Bug 修复：后端 CEL 只在中文 workflow.name（「更夫 · ...」）与 description 上
    匹配、不含 workflow.id（gengfu-*），因此 only_gengfu=True 不能再用
    name.contains("gengfu") 做后端过滤（会返回 0 条）。改为请求 cel=""
    （后端已把 gengfu-* 置顶并附 is_recommended/origin 字段），本地按
    origin/is_recommended/workflow_raw_id 前缀精确过滤后切片。

    Args:
        keyword: 关键词（only_gengfu=True 时本地匹配 id/名称/描述，不区分
            大小写；only_gengfu=False 时仍走后端 CEL 搜索）。
        only_gengfu: 只看更夫官方模板（本地精确过滤），默认 True。
        limit: 返回条数。
        group_id: 业务组 ID。
    """
    kw = (keyword or "").strip().lower()
    safe_limit = max(1, min(int(limit), 100))

    def _keyword_match(item: dict) -> bool:
        if not kw:
            return True
        haystacks = [
            str(item.get("workflow_raw_id") or ""),
            str(item.get("name") or ""),
            str(item.get("description") or ""),
        ]
        # 中文模板名/描述嵌套在 workflow dict 里（顶层 name 是 workflow id）
        workflow = item.get("workflow")
        if isinstance(workflow, dict):
            haystacks += [
                str(workflow.get("name") or ""),
                str(workflow.get("description") or ""),
            ]
        return any(kw in h.lower() for h in haystacks)

    def _is_gengfu(item: dict) -> bool:
        # 后端 sort_workflow_templates 已为 gengfu-* 模板打标
        return bool(
            item.get("origin") == "gengfu"
            or item.get("is_recommended")
            or str(item.get("workflow_raw_id") or item.get("name") or "").startswith(
                "gengfu-"
            )
        )

    if only_gengfu:
        # 后端 CEL 不匹配 workflow.id（gengfu-*），拉全量首页后本地过滤
        body: dict[str, Any] = {
            "limit": max(safe_limit, 100),
            "offset": 0,
            "cel": "",
        }
    else:
        conds: list[str] = []
        if kw:
            from gengfu_mcp.yaml_builder import cel_quote

            conds.append(
                f"name.contains({cel_quote(kw)}) || description.contains({cel_quote(kw)})"
            )
        body = {
            "limit": safe_limit,
            "offset": 0,
            "cel": " && ".join(conds) if conds else None,
        }
    try:
        result = _client_or_new(client).post(
            "/workflows/templates/query", json=body, group_id=group_id
        )
        items = list(result.get("results", []) or [])
        if only_gengfu:
            items = [it for it in items if _is_gengfu(it) and _keyword_match(it)]
            items = items[:safe_limit]
        return {
            "ok": True,
            "count": len(items),
            "templates": items,
        }
    except GengfuApiError as exc:
        return _err(exc)


# ===========================================================================
# 变更 / 执行类（confirm 安全护栏）
# ===========================================================================
def gengfu_create_notification_workflow(
    channel: str,
    workflow_id: str,
    workflow_name: str = "",
    source_preset: str = "all",
    severities: Optional[list[str]] = None,
    environment: str = "",
    service_group: str = "",
    provider_name: str = "",
    schedule_name: str = "",
    include_ack_link: bool = True,
    at_all: bool = False,
    with_escalation: bool = False,
    escalation_interval_minutes: int = 10,
    escalation_timeout_minutes: int = 30,
    test_run: bool = False,
    confirm: bool = False,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """生成（并可落库/试运行）一条告警通知工作流。

    渠道 dingtalk/wecom/feishu；支持来源预设、严重度多选、环境/业务组过滤、
    绑定值班组（oncall 函数 + 认领链接）与配套超时升级工作流。
    ``confirm=False`` 只返回 YAML 预览与警告，绝不写库；
    ``confirm=True`` 调 POST /workflows/json（raw YAML）创建/更新，
    ``test_run=True`` 时先经 POST /workflows/test 试运行校验。
    """
    try:
        built = build_notification_workflow(
            channel=channel,
            workflow_id=workflow_id,
            workflow_name=workflow_name,
            source_preset=source_preset,
            severities=severities,
            environment=environment,
            service_group=service_group,
            provider_name=provider_name,
            schedule_name=schedule_name,
            include_ack_link=include_ack_link,
            at_all=at_all,
            with_escalation=with_escalation,
            escalation_interval_minutes=escalation_interval_minutes,
            escalation_timeout_minutes=escalation_timeout_minutes,
        )
    except WorkflowBuildError as exc:
        return {"ok": False, "message": f"工作流参数校验失败：{exc}"}

    summary = f"创建通知工作流 {built.summary['workflow_id']}（渠道 {channel}，"
    summary += f"触发 CEL: {built.summary['trigger_cel']}"
    if schedule_name:
        summary += f"，绑定值班组 {schedule_name}"
    summary += ")"

    if not confirm:
        preview: dict[str, Any] = {
            "workflow_yaml": built.workflow_yaml,
            "warnings": built.warnings,
            "summary": built.summary,
        }
        if built.escalation_yaml:
            preview["escalation_yaml"] = built.escalation_yaml
        return _confirmation(
            summary,
            preview,
            "确认无误后带 confirm=True 重新调用即可落库"
            + ("（可同时 test_run=True 先试运行）" if test_run else ""),
        )

    try:
        c = _client_or_new(client)
        test_result: dict[str, Any] | None = None
        if test_run:
            top_sev = built.summary["severities"][0]
            test_result = c.post(
                "/workflows/test",
                json={
                    "workflow_raw": built.workflow_yaml,
                    "type": "alert",
                    "body": {
                        "name": "更夫 MCP 试运行告警",
                        "severity": top_sev,
                        "environment": environment or "test",
                        "source": ["webhook"],
                        "description": "gengfu-mcp 试运行",
                    },
                },
                group_id=group_id,
            )
        created = c.post_yaml(
            "/workflows/json", built.workflow_yaml, group_id=group_id
        )
        payload: dict[str, Any] = {
            "ok": True,
            "created": created,
            "workflow_yaml": built.workflow_yaml,
            "warnings": built.warnings,
            "summary": built.summary,
        }
        if test_result is not None:
            payload["test_run"] = test_result
        if built.escalation_yaml:
            payload["escalation_created"] = c.post_yaml(
                "/workflows/json", built.escalation_yaml, group_id=group_id
            )
            payload["escalation_yaml"] = built.escalation_yaml
        return payload
    except GengfuApiError as exc:
        return _err(exc)


def gengfu_run_workflow(
    workflow_id: str,
    event_payload: Optional[dict] = None,
    event_type: str = "alert",
    include_run_detail: bool = False,
    confirm: bool = False,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """手动触发一次工作流（POST /workflows/{id}/run），返回 execution_id。

    Args:
        workflow_id: 工作流 ID。
        event_payload: 模拟事件体（如 {"name": "...", "severity": "critical"}）；
            缺省用最小测试告警。
        event_type: 事件类型 alert/incident（默认 alert）。
        include_run_detail: 触发后立即拉取 GET /workflows/runs/{execution_id}
            的执行详情（状态/日志/结果）。
        confirm: 必须显式 True 才会真正执行。
    """
    workflow_id = (workflow_id or "").strip()
    if not workflow_id:
        return {"ok": False, "message": "workflow_id 不能为空"}
    body = {
        "type": event_type or "alert",
        "body": event_payload
        or {
            "name": "更夫 MCP 手动触发",
            "severity": "critical",
            "environment": "test",
            "source": ["webhook"],
            "description": "gengfu-mcp manual run",
        },
    }
    if not confirm:
        return _confirmation(
            f"手动运行工作流 {workflow_id}",
            {"endpoint": f"POST /workflows/{workflow_id}/run", "payload": body},
            "确认后带 confirm=True 重新调用",
        )
    try:
        c = _client_or_new(client)
        result = c.post(
            f"/workflows/{workflow_id}/run", json=body, group_id=group_id
        )
        payload: dict[str, Any] = {"ok": True, "run": result}
        execution_id = result.get("workflow_execution_id")
        if include_run_detail and execution_id:
            payload["run_detail"] = c.get(
                f"/workflows/runs/{execution_id}", group_id=group_id
            )
        return payload
    except GengfuApiError as exc:
        return _err(exc)


_INCIDENT_STATUS = ("firing", "resolved", "acknowledged", "merged", "deleted")
_INCIDENT_SEVERITY = ("critical", "high", "warning", "info", "low")


def gengfu_update_incident(
    incident_id: str,
    action: str,
    value: Any = None,
    comment: str = "",
    confirm: bool = False,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """更新事件（状态/严重度/指派/命名/摘要/enrich），适配 incidents 实际端点。

    action 取值与对应端点：
    - ``status`` → POST /incidents/{id}/status，value ∈ firing/resolved/acknowledged；
    - ``severity`` → POST /incidents/{id}/severity，value ∈ critical/high/warning/info/low；
    - ``assign`` → POST /incidents/{id}/assign（认领给自己，无需 value）；
    - ``assignee`` → PUT /incidents/{id}，value 为指派人邮箱；
    - ``name`` → PUT /incidents/{id}，value 为新名称（user_generated_name）；
    - ``summary`` → PUT /incidents/{id}，value 为新摘要（user_summary）；
    - ``enrich`` → POST /incidents/{id}/enrich，value 为 {字段: 值} dict。

    Args:
        confirm: 必须显式 True 才会真正写入。
        comment: status/severity 变更附带的备注。
    """
    incident_id = (incident_id or "").strip()
    action = (action or "").strip().lower()
    if not incident_id:
        return {"ok": False, "message": "incident_id 不能为空"}
    endpoint_map = {
        "status": f"POST /incidents/{incident_id}/status",
        "severity": f"POST /incidents/{incident_id}/severity",
        "assign": f"POST /incidents/{incident_id}/assign",
        "assignee": f"PUT /incidents/{incident_id}",
        "name": f"PUT /incidents/{incident_id}",
        "summary": f"PUT /incidents/{incident_id}",
        "enrich": f"POST /incidents/{incident_id}/enrich",
    }
    if action not in endpoint_map:
        return {
            "ok": False,
            "message": f"不支持的 action {action!r}，合法值: {sorted(endpoint_map)}",
        }
    if action == "status" and value not in _INCIDENT_STATUS:
        return {
            "ok": False,
            "message": f"非法状态 {value!r}，合法值: {list(_INCIDENT_STATUS)}",
        }
    if action == "severity" and value not in _INCIDENT_SEVERITY:
        return {
            "ok": False,
            "message": f"非法严重度 {value!r}，合法值: {list(_INCIDENT_SEVERITY)}",
        }
    if action in ("name", "summary", "assignee") and not (
        isinstance(value, str) and value.strip()
    ):
        return {"ok": False, "message": f"action={action} 需要非空字符串 value"}
    if action == "enrich" and not isinstance(value, dict):
        return {"ok": False, "message": "action=enrich 需要 dict 形式 value"}

    if not confirm:
        body_preview: dict[str, Any]
        if action == "status":
            body_preview = {"status": value, "comment": comment or None}
        elif action == "severity":
            body_preview = {"severity": value, "comment": comment or None}
        elif action == "assign":
            body_preview = None
        elif action == "assignee":
            body_preview = {"assignee": value}
        elif action == "name":
            body_preview = {"user_generated_name": value}
        elif action == "summary":
            body_preview = {"user_summary": value}
        else:
            body_preview = {"enrichments": value, "force": False}
        return _confirmation(
            f"更新事件 {incident_id}: action={action}, value={value!r}",
            {"endpoint": endpoint_map[action], "body": body_preview},
            "确认后带 confirm=True 重新调用",
        )

    try:
        c = _client_or_new(client)
        if action == "status":
            result = c.post(
                f"/incidents/{incident_id}/status",
                json={"status": value, "comment": comment or None},
                group_id=group_id,
            )
        elif action == "severity":
            result = c.post(
                f"/incidents/{incident_id}/severity",
                json={"severity": value, "comment": comment or None},
                group_id=group_id,
            )
        elif action == "assign":
            result = c.post(
                f"/incidents/{incident_id}/assign", json={}, group_id=group_id
            )
            return {"ok": True, "result": "assigned (202)", "incident_id": incident_id}
        elif action == "assignee":
            result = c.put(
                f"/incidents/{incident_id}",
                json={"assignee": value},
                group_id=group_id,
            )
        elif action == "name":
            result = c.put(
                f"/incidents/{incident_id}",
                json={"user_generated_name": value},
                group_id=group_id,
            )
        elif action == "summary":
            result = c.put(
                f"/incidents/{incident_id}",
                json={"user_summary": value},
                group_id=group_id,
            )
        else:  # enrich
            result = c.post(
                f"/incidents/{incident_id}/enrich",
                json={"enrichments": value, "force": False},
                group_id=group_id,
                ok_status=(200, 201, 202),
            )
            return {"ok": True, "result": "enriched (202)", "incident_id": incident_id}
        return {"ok": True, "incident": result, "incident_id": incident_id}
    except GengfuApiError as exc:
        return _err(exc)


def gengfu_invoke_provider_method(
    provider_id: str,
    method: str,
    params: Optional[dict] = None,
    confirm: bool = False,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """调用已安装集成的自定义方法（POST /providers/{id}/invoke/{method}）。

    用于排障（如查询 Prometheus/Zabbix 现场数据）。因需 write:providers
    权限且可能对外部系统产生副作用，同样受 confirm 护栏保护。

    Args:
        provider_id: 集成实例 ID。
        method: 方法名（如 ``query_prometheus_alerts`` / ``get_host_groups``）。
        params: 方法关键字参数 dict。
    """
    provider_id = (provider_id or "").strip()
    method = (method or "").strip()
    if not provider_id or not method:
        return {"ok": False, "message": "provider_id 与 method 均不能为空"}
    if not confirm:
        return _confirmation(
            f"调用集成 {provider_id} 的方法 {method}()",
            {
                "endpoint": f"POST /providers/{provider_id}/invoke/{method}",
                "params": params or {},
            },
            "确认后带 confirm=True 重新调用（注意可能对外部系统产生副作用）",
        )
    try:
        result = _client_or_new(client).post(
            f"/providers/{provider_id}/invoke/{method}",
            json=params or {},
            group_id=group_id,
        )
        return {"ok": True, "result": result}
    except GengfuApiError as exc:
        return _err(exc)


def gengfu_trigger_ai_correlation(
    locale: str = "zh-CN",
    confirm: bool = False,
    group_id: Optional[str] = None,
    client: Optional[GengfuClient] = None,
) -> dict:
    """手动触发 AI 告警关联（POST /ai/correlate），对未分组告警做 LLM 聚类。

    Args:
        locale: AI 输出语言（默认 zh-CN）。
        confirm: 必须显式 True 才真正触发（会创建/更新事件，属写操作）。
    """
    if not confirm:
        return _confirmation(
            "手动触发 AI 告警关联（write:alert，可能新建事件）",
            {"endpoint": "POST /ai/correlate", "params": {"locale": locale}},
            "确认后带 confirm=True 重新调用",
        )
    try:
        result = _client_or_new(client).post(
            "/ai/correlate", params={"locale": locale}, group_id=group_id
        )
        return {"ok": True, "correlation": result}
    except GengfuApiError as exc:
        return _err(exc)


# ===========================================================================
# 注册表
# ===========================================================================
TOOL_REGISTRY: dict[str, Callable[..., dict]] = {
    "gengfu_query_alerts": gengfu_query_alerts,
    "gengfu_list_incidents": gengfu_list_incidents,
    "gengfu_get_incident": gengfu_get_incident,
    "gengfu_list_providers": gengfu_list_providers,
    "gengfu_list_workflows": gengfu_list_workflows,
    "gengfu_get_workflow_runs": gengfu_get_workflow_runs,
    "gengfu_get_oncall_status": gengfu_get_oncall_status,
    "gengfu_list_templates": gengfu_list_templates,
    "gengfu_create_notification_workflow": gengfu_create_notification_workflow,
    "gengfu_run_workflow": gengfu_run_workflow,
    "gengfu_update_incident": gengfu_update_incident,
    "gengfu_invoke_provider_method": gengfu_invoke_provider_method,
    "gengfu_trigger_ai_correlation": gengfu_trigger_ai_correlation,
}

READ_TOOLS = tuple(
    name
    for name in TOOL_REGISTRY
    if name
    in {
        "gengfu_query_alerts",
        "gengfu_list_incidents",
        "gengfu_get_incident",
        "gengfu_list_providers",
        "gengfu_list_workflows",
        "gengfu_get_workflow_runs",
        "gengfu_get_oncall_status",
        "gengfu_list_templates",
    }
)

WRITE_TOOLS = tuple(name for name in TOOL_REGISTRY if name not in READ_TOOLS)
