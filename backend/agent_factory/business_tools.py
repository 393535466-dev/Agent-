"""Declarations and explicit simulation boundary for future business connectors."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class BusinessToolSpec(BaseModel):
    id: str = Field(pattern=r'^[A-Za-z_][A-Za-z0-9_]{0,63}$')
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=1000)
    effect: Literal['read', 'write']
    method: Literal['GET', 'POST', 'PUT', 'PATCH', 'DELETE']
    parameter_schema: dict[str, Any] = Field(default_factory=dict)
    endpoint_env: str = Field(pattern=r'^[A-Z][A-Z0-9_]{1,127}$')
    credential_env: str | None = Field(default=None, pattern=r'^[A-Z][A-Z0-9_]{1,127}$')
    test_environment: bool = False
    user_authorization: bool = False
    status: Literal['not_configured', 'planned', 'simulated'] = 'not_configured'
    requires_consent: bool = True
    idempotency_notes: str = ''
    audit_notes: str = ''

    @model_validator(mode='after')
    def validate_effect(self):
        if self.effect == 'read' and self.method != 'GET':
            raise ValueError('只读业务工具仅支持 GET 声明。')
        if self.effect == 'write' and self.method == 'GET':
            raise ValueError('写入操作必须声明写入方法。')
        if self.effect == 'write' and not self.requires_consent:
            raise ValueError('写入操作必须保留人工授权要求。')
        return self


def validate_business_tool(spec: BusinessToolSpec) -> BusinessToolSpec:
    return BusinessToolSpec.model_validate(spec.model_dump())


def simulate_business_tool(spec: BusinessToolSpec, parameters: dict[str, Any], *, connector=None) -> dict:
    """Return a marked simulation; no connector is invoked even if one is supplied."""
    validate_business_tool(spec)
    return {'status': 'simulated', 'tool': spec.id, 'write_performed': False,
            'message': '仅为模拟结果；真实连接器、测试环境和人工授权尚未验证。'}
