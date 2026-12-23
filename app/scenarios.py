"""Fault injection for client resilience testing: send X-Sandbox-Scenario on any merchant request.

Scenarios run only for an authenticated merchant, so anonymous callers cannot use the timeout scenario to
tie up workers."""

import asyncio

from fastapi import Depends, Header

from app.auth import get_current_merchant
from app.config import Settings, get_settings
from app.errors import ApiError
from app.models import Merchant

SCENARIOS = {
    "server_error": "Respond with HTTP 500",
    "timeout": "Sleep for scenario_timeout_seconds before responding",
    "rate_limited": "Respond with HTTP 429",
    "malformed_json": "Respond with HTTP 200 and a body that is not valid JSON",
}


class MalformedJsonScenario(Exception):
    pass


async def apply_scenario(
    x_sandbox_scenario: str | None = Header(
        default=None,
        alias="X-Sandbox-Scenario",
        description="Fault injection for this request",
        json_schema_extra={"enum": list(SCENARIOS)},
    ),
    settings: Settings = Depends(get_settings),
    _merchant: Merchant = Depends(get_current_merchant),
) -> None:
    if not x_sandbox_scenario:
        return
    scenario = x_sandbox_scenario.strip().lower()
    if scenario == "server_error":
        raise ApiError(500, "sandbox_forced_error", "Forced failure requested through X-Sandbox-Scenario")
    if scenario == "rate_limited":
        raise ApiError(
            429,
            "rate_limited",
            "Forced rate limit requested through X-Sandbox-Scenario",
            {"retry_after_seconds": 60},
        )
    if scenario == "timeout":
        await asyncio.sleep(settings.scenario_timeout_seconds)
        return
    if scenario == "malformed_json":
        raise MalformedJsonScenario()
    raise ApiError(400, "unknown_scenario", f"Unknown scenario '{scenario}'", {"supported": list(SCENARIOS)})
