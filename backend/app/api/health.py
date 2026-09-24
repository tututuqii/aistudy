"""健康检查接口。

前端在页面加载时调用本接口判断后端是否可用。
本接口不得依赖数据库或模型，必须始终能快速返回。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """健康检查响应体。"""

    status: str = Field(description="服务状态，正常时为 ok")
    version: str = Field(description="后端版本号")
    service: str = Field(description="服务标识")
    cloud_ready: bool = Field(
        description="云端兜底是否已启用（开关 + 密钥都就绪）；与本地可用性无关"
    )


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="健康检查",
    description="返回服务存活状态与版本号，供前端探活使用。",
)
async def health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    return HealthResponse(
        status="ok",
        version=settings.app_version,
        service="ai-study-companion",
        cloud_ready=settings.cloud_ready,
    )
