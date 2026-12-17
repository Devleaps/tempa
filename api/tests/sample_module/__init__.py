"""A module as an enterprise or cloud module would be written (TEMPA-318, docs/modules.md), registered by the
tests only: a route, a background loop, an MCP tool, settings, a migration and a menu item."""

import asyncio
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from mcp.server.mcpserver import Context
from pydantic_settings import BaseSettings, SettingsConfigDict

from tempa_api.auth.deps import PrincipalDep
from tempa_api.config import Settings
from tempa_api.mcp_server import READ, McpTools
from tempa_api.modules import API_VERSION, MenuItem, Module
from tempa_api.modules.loader import settings_dependency

MODULE_ID = "sample"


class SampleSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TEMPA_SAMPLE_", extra="ignore")

    greeting: str = "hello"


LOOP_STARTS: list[str] = []
"""Each start of the sample loop, with the greeting it got from its settings."""


async def sample_loop(settings: Settings, module_settings: BaseSettings | None) -> None:
    assert isinstance(module_settings, SampleSettings)
    LOOP_STARTS.append(module_settings.greeting)
    await asyncio.Event().wait()  # until the lifespan ends and cancels it


SampleSettingsDep = Annotated[BaseSettings, Depends(settings_dependency(MODULE_ID))]

router = APIRouter(prefix="/v1/sample", tags=["sample"])


@router.get("/greeting")
def greeting(principal: PrincipalDep, settings: SampleSettingsDep) -> dict[str, Any]:
    assert isinstance(settings, SampleSettings)
    return {"greeting": settings.greeting, "email": principal.email, "loop_starts": len(LOOP_STARTS)}


def mcp_tools(tools: McpTools) -> None:
    @tools.server.tool(annotations=READ)
    async def get_sample_greeting(ctx: Context) -> Any:
        """The sample module's greeting (tests only)."""
        return await tools.call(ctx, "GET", "/v1/sample/greeting")


MENU = MenuItem(
    section="governance",
    label="Sample",
    href="/sample",
    icon="flask",
    roles=("platform_owner",),
    feature="sample",
)

SAMPLE = Module(
    id=MODULE_ID,
    version="0.1.0",
    api_version=API_VERSION,
    routers=(router,),
    loops=(sample_loop,),
    mcp_tools=mcp_tools,
    settings=SampleSettings,
    migrations=Path(__file__).parent / "migrations",
    menu=(MENU,),
)
