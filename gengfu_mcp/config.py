"""更夫 MCP 配置：统一从环境变量读取，支持 KEEP_* 旧变量回退。

环境变量：
- ``GENGFU_API_URL``（回退 ``KEEP_API_URL``，默认 ``http://localhost:8080``）
- ``GENGFU_API_KEY``（回退 ``KEEP_API_KEY``）：以 ``X-API-KEY`` 头认证
- ``GENGFU_BEARER_TOKEN``：以 ``Authorization: Bearer`` 头认证（优先于 API Key 展示）
- ``GENGFU_GROUP_ID``：默认业务组，注入 ``X-Keep-Group-Id`` 头（调用级可覆盖）
- ``GENGFU_TIMEOUT``：HTTP 超时秒数，默认 30.0
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional

DEFAULT_API_URL = "http://localhost:8080"
DEFAULT_TIMEOUT = 30.0

_UNSET = object()


def _first_env(*names: str, default: str | None = None) -> str | None:
    """按顺序返回第一个非空环境变量值。"""
    for name in names:
        value = os.environ.get(name)
        if value is not None and value.strip() != "":
            return value.strip()
    return default


@dataclass(frozen=True)
class GengfuConfig:
    """更夫 API 连接配置（不可变，可安全注入到 Client）。"""

    api_url: str = DEFAULT_API_URL
    api_key: Optional[str] = None
    bearer_token: Optional[str] = None
    group_id: Optional[str] = None
    timeout: float = DEFAULT_TIMEOUT
    source: dict = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        if not self.api_url:
            object.__setattr__(self, "api_url", DEFAULT_API_URL)
        else:
            object.__setattr__(self, "api_url", self.api_url.strip().rstrip("/"))
        try:
            timeout = float(self.timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"GENGFU_TIMEOUT 必须是数字，当前值: {self.timeout!r}") from exc
        if timeout <= 0:
            timeout = DEFAULT_TIMEOUT
        object.__setattr__(self, "timeout", timeout)

    @classmethod
    def from_env(cls, environ: dict | None = None) -> "GengfuConfig":
        """从环境变量（或显式传入的映射）构造配置。

        Args:
            environ: 显式环境映射（测试用）；缺省读 ``os.environ``。
        """
        env = os.environ if environ is None else environ
        source = {"api_url": None, "api_key": None, "timeout": None}

        api_url = None
        for name in ("GENGFU_API_URL", "KEEP_API_URL"):
            if env.get(name, "").strip():
                api_url = env[name].strip()
                source["api_url"] = name
                break

        api_key = None
        for name in ("GENGFU_API_KEY", "KEEP_API_KEY"):
            if env.get(name, "").strip():
                api_key = env[name].strip()
                source["api_key"] = name
                break

        bearer = env.get("GENGFU_BEARER_TOKEN", "").strip() or None
        group_id = env.get("GENGFU_GROUP_ID", "").strip() or None
        timeout_raw = env.get("GENGFU_TIMEOUT", "").strip()
        timeout = DEFAULT_TIMEOUT
        if timeout_raw:
            source["timeout"] = "GENGFU_TIMEOUT"
            try:
                timeout = float(timeout_raw)
            except ValueError as exc:
                raise ValueError(
                    f"GENGFU_TIMEOUT 必须是数字，当前值: {timeout_raw!r}"
                ) from exc

        return cls(
            api_url=api_url or DEFAULT_API_URL,
            api_key=api_key,
            bearer_token=bearer,
            group_id=group_id,
            timeout=timeout,
            source=source,
        )

    @property
    def has_auth(self) -> bool:
        return bool(self.api_key or self.bearer_token)

    @property
    def auth_summary(self) -> str:
        if self.bearer_token:
            return "Authorization: Bearer"
        if self.api_key:
            return "X-API-KEY"
        return "未配置认证（X-API-KEY / Bearer 二选一）"

    def resolve_group_id(self, override: Optional[str] = None) -> Optional[str]:
        """调用级 group_id 覆盖默认值；空串视为未指定。"""
        if override is not None and override.strip():
            return override.strip()
        return self.group_id
