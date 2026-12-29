"""Data update coordinator for the Chengdu Water integration."""
from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.storage import Store

from .api import (
    ChengduWaterClient,
    WaterBillAuthError,
    WaterBillError,
)
from .const import CONF_OPENID, CONF_UTOKEN, DOMAIN

_LOGGER = logging.getLogger(__name__)


def _merge_history(
    data: dict[str, Any], cached: Any
) -> dict[str, Any]:
    """Keep bill detail records and monthly summaries as separate histories."""
    readings_by_date: dict[str, dict[str, Any]] = {}
    sources = (
        cached.get("readings", []) if isinstance(cached, dict) else [],
        data.get("readings", []),
    )
    for readings in sources:
        if not isinstance(readings, list):
            continue
        for reading in readings:
            if not isinstance(reading, dict):
                continue
            date = reading.get("date")
            if not isinstance(date, str):
                continue
            try:
                datetime.strptime(date, "%Y-%m-%d")
                usage = float(reading.get("usage", 0))
                cost = float(reading.get("cost", 0))
            except (TypeError, ValueError):
                continue
            readings_by_date[date] = {
                "date": date,
                "month": date[:7],
                "usage": usage,
                "cost": cost,
            }

    all_readings = sorted(
        readings_by_date.values(), key=lambda reading: reading["date"], reverse=True
    )
    monthly_by_month: dict[str, dict[str, Any]] = {}
    monthly_sources = (
        cached.get("monthly", {}) if isinstance(cached, dict) else {},
        data.get("monthly", {}),
    )
    for monthly in monthly_sources:
        if not isinstance(monthly, dict):
            continue
        for month, summary in monthly.items():
            if not isinstance(month, str) or not isinstance(summary, dict):
                continue
            try:
                datetime.strptime(month, "%Y-%m")
                usage = float(summary.get("usage", 0))
                cost = float(summary.get("cost", 0))
            except (TypeError, ValueError):
                continue
            monthly_by_month[month] = {
                **summary,
                "usage": usage,
                "cost": cost,
            }

    data["readings"] = all_readings
    data["monthly"] = {
        month: monthly_by_month[month]
        for month in sorted(monthly_by_month, reverse=True)
    }
    data["latest"] = all_readings[0] if all_readings else None
    return data


class ChengduWaterCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetch and hold the latest water bill data."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        openid: str,
        utoken: str,
        username: str,
        password: str,
        customer_code: str,
        scan_interval_hours: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{customer_code or openid}",
            update_interval=timedelta(hours=scan_interval_hours),
        )
        self.entry = entry
        self.user_number = customer_code
        self._client = ChengduWaterClient(
            openid,
            utoken,
            username,
            password,
        )
        self._store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
        self._reauth_started = False

    async def async_load_cached_data(self) -> None:
        """Restore the last successful bill data for a restart or reauthorization."""
        cached = await self._store.async_load()
        if isinstance(cached, dict) and cached:
            self.async_set_updated_data(cached)

    def _start_reauth(self) -> None:
        if self._reauth_started:
            return
        self._reauth_started = True
        entry_id = self.entry.entry_id
        self.hass.async_create_task(
            self.hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": "reauth", "entry_id": entry_id},
                data=dict(self.entry.data),
            )
        )

    def _persist_refreshed_auth(self) -> None:
        """Store SSO tokens if the client refreshed an expired authorization."""
        if (
            self.entry.data.get(CONF_OPENID) == self._client.openid
            and self.entry.data.get(CONF_UTOKEN) == self._client.utoken
        ):
            return
        self.hass.config_entries.async_update_entry(
            self.entry,
            data={
                **self.entry.data,
                CONF_OPENID: self._client.openid,
                CONF_UTOKEN: self._client.utoken,
            },
        )

    async def _async_update_data(self) -> dict[str, Any]:
        if self._reauth_started:
            cached = await self._store.async_load()
            if isinstance(cached, dict) and cached:
                return cached

        try:
            data = await self.hass.async_add_executor_job(
                self._client.query
            )
            self._reauth_started = False
            cached = await self._store.async_load()
            data = _merge_history(data, cached)
            await self._store.async_save(data)
            return data
        except WaterBillAuthError as err:
            cached = await self._store.async_load()
            if isinstance(cached, dict) and cached:
                self._start_reauth()
                _LOGGER.warning(
                    "Chengdu Water authorization expired; continuing with cached data: %s",
                    err,
                )
                return cached
            raise ConfigEntryAuthFailed(str(err)) from err
        except WaterBillError as err:
            raise UpdateFailed(f"查询水费失败: {err}") from err
        except Exception as err:  # noqa: BLE001
            raise UpdateFailed(f"查询水费失败: {err}") from err
        finally:
            self._persist_refreshed_auth()


ChengduWaterConfigEntry = ConfigEntry[ChengduWaterCoordinator]
