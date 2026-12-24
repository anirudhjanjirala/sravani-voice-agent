"""Runtime environment separation: development | testing | production.

Prevents locally simulated bookings from ever being misrepresented as real
hospital appointments in production mode.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

AppEnv = Literal["development", "testing", "production"]


@dataclass(frozen=True)
class EnvironmentConfig:
    env: AppEnv
    booking_api_url: str | None
    booking_api_configured: bool
    allow_local_simulation: bool

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def booking_mode(self) -> str:
        if self.is_production:
            return "PRODUCTION_LIVE" if self.booking_api_configured else "PRODUCTION_BACKEND_UNAVAILABLE"
        return "TESTING_SIMULATION" if self.env == "testing" else "DEVELOPMENT_SIMULATION"

    def public_summary(self) -> dict:
        return {
            "app_env": self.env,
            "booking_mode": self.booking_mode,
            "production_backend_connected": self.booking_api_configured,
            "local_simulation_allowed": self.allow_local_simulation,
        }


def get_environment_config() -> EnvironmentConfig:
    raw_env = (os.getenv("APP_ENV") or "development").strip().lower()
    if raw_env not in {"development", "testing", "production"}:
        raw_env = "development"
    api_url = (os.getenv("HOSPITAL_BOOKING_API_URL") or "").strip() or None
    api_key = (os.getenv("HOSPITAL_BOOKING_API_KEY") or "").strip() or None
    configured = bool(api_url and api_key)
    allow_sim = raw_env in {"development", "testing"}
    return EnvironmentConfig(
        env=raw_env,  # type: ignore[arg-type]
        booking_api_url=api_url,
        booking_api_configured=configured,
        allow_local_simulation=allow_sim,
    )
