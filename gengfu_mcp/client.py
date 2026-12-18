"""更夫 API 同步 HTTP 客户端（基于 httpx.Client）。

- 统一注入认证头（``X-API-KEY`` 或 ``Authorization: Bearer``）与 ``X-Keep-Group-Id``；
- 调用级可用 ``group_id`` 覆盖默认业务组；
- 非 2xx 响应统一抛 :class:`GengfuApiError`，附中文错误提示；
- 支持注入 ``httpx.MockTransport`` 做完整离线测试。
"""

from __future__ import annotations

from typing import Any, Optional, Sequence

import httpx

from gengfu_mcp.config import GengfuConfig

__all__ = ["GengfuClient", "GengfuApiError"]

USER_AGENT = "gengfu-mcp/0.1.0"

# 中文错误提示（按 HTTP 状态码）
_STATUS_MESSAGES: dict[int, str] = {
    400: "请求参数无效（400）：{detail}",
    401: "认证失败（401）：X-API-KEY / Bearer Token 无效或缺失",
    403: "无权限（403）：凭证缺少所需 scope，或无权访问该资源/业务组",
    404: "资源不存在（404）：{path} 未找到（请检查 ID 与 X-Keep-Group-Id）",
    422: "请求体校验失败（422）：{detail}",
    429: "请求过于频繁（429）：{detail}",
    500: "更夫服务端内部错误（500）：{detail}",
    502: "网关错误（502）：更夫后端不可达",
    503: "服务不可用（503）：更夫后端未启动或正在维护",
}


class GengfuApiError(RuntimeError):
    """更夫 API 非 2xx 响应异常（附中文提示）。"""

    def __init__(
        self,
        status_code: int,
        detail: str,
        method: str,
        path: str,
        group_id: Optional[str] = None,
    ) -> None:
        template = _STATUS_MESSAGES.get(
            status_code, "请求失败（HTTP {code}）：{detail}"
        )
        message = template.format(detail=detail or "无详细信息", path=path, code=status_code)
        if group_id:
            message = f"{message}（业务组: {group_id}）"
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail
        self.method = method
        self.path = path
        self.group_id = group_id


def _extract_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        for key in ("detail", "message", "error"):
            if payload.get(key):
                return str(payload[key])
        return str(payload)[:300]
    text = (response.text or "").strip()
    return text[:300] if text else ""


class GengfuClient:
    """更夫（Keep 兼容）API 同步客户端。

    Args:
        config: :class:`GengfuConfig`；缺省 ``GengfuConfig.from_env()``。
        transport: 可选 ``httpx`` Transport（测试注入 ``MockTransport``）。
    """

    def __init__(
        self,
        config: Optional[GengfuConfig] = None,
        *,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self._owns_client = True
        if isinstance(config, GengfuClient):  # 防御性：误传 client
            raise TypeError("请传 GengfuConfig，而不是 GengfuClient")
        self.config = config or GengfuConfig.from_env()
        if transport is not None:
            self._http = httpx.Client(
                transport=transport,
                timeout=self.config.timeout,
                headers={"User-Agent": USER_AGENT},
            )
        else:
            self._http = httpx.Client(
                base_url=self.config.api_url,
                timeout=self.config.timeout,
                headers={"User-Agent": USER_AGENT},
            )

    # ------------------------------------------------------------------
    def _build_headers(
        self,
        group_id: Optional[str],
        content_type: Optional[str],
        extra: Optional[dict],
    ) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.config.api_key:
            headers["X-API-KEY"] = self.config.api_key
        if self.config.bearer_token:
            headers["Authorization"] = f"Bearer {self.config.bearer_token}"
        resolved_group = self.config.resolve_group_id(group_id)
        if resolved_group:
            headers["X-Keep-Group-Id"] = resolved_group
        if content_type:
            headers["Content-Type"] = content_type
        if extra:
            headers.update({k: v for k, v in extra.items() if v is not None})
        return headers

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict | list] = None,
        json: Any = None,
        content: Optional[str | bytes] = None,
        group_id: Optional[str] = None,
        headers: Optional[dict] = None,
        ok_status: Sequence[int] = (200, 201, 202, 204),
    ) -> Any:
        """发请求并解析 JSON 响应；非预期状态码抛 :class:`GengfuApiError`。"""
        url = path if path.startswith(("http://", "https://")) else path
        if not path.startswith(("http://", "https://")):
            url = f"{self.config.api_url}{path if path.startswith('/') else '/' + path}"
        content_type = None
        if json is not None:
            content_type = "application/json"
        elif isinstance(content, (str, bytes)):
            content_type = "text/yaml"
        merged = self._build_headers(group_id, content_type, headers)
        try:
            response = self._http.request(
                method.upper(),
                url,
                params=params,
                json=json,
                content=content,
                headers=merged,
            )
        except httpx.ConnectError as exc:
            raise GengfuApiError(
                503, f"无法连接更夫服务 {self.config.api_url}: {exc}", method, path
            ) from exc
        except httpx.TimeoutException as exc:
            raise GengfuApiError(
                503, f"请求超时（{self.config.timeout}s）: {exc}", method, path
            ) from exc
        if response.status_code not in ok_status:
            raise GengfuApiError(
                response.status_code,
                _extract_detail(response),
                method.upper(),
                path,
                self.config.resolve_group_id(group_id),
            )
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            return response.text

    # 便捷方法 -----------------------------------------------------------
    def get(self, path: str, *, params=None, **kwargs) -> Any:
        return self.request("GET", path, params=params, **kwargs)

    def post(self, path: str, *, json=None, params=None, **kwargs) -> Any:
        return self.request("POST", path, params=params, json=json, **kwargs)

    def post_yaml(self, path: str, yaml_text: str, **kwargs) -> Any:
        """以 raw YAML body 提交（对应 POST /workflows/json）。"""
        return self.request("POST", path, content=yaml_text, **kwargs)

    def put(self, path: str, *, json=None, **kwargs) -> Any:
        return self.request("PUT", path, json=json, **kwargs)

    def delete(self, path: str, **kwargs) -> Any:
        return self.request("DELETE", path, **kwargs)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "GengfuClient":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
