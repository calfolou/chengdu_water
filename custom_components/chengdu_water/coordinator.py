"""Data update coordinator for the Chengdu Water integration."""
from __future__ import annotations

from datetime import timedelta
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
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class ChengduWaterCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetch and hold the latest water bill data."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        openid: str,
        utoken: str,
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
        self._client = ChengduWaterClient(openid, utoken)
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
                "chengdu_water",
                context={"source": "reauth", "entry_id": entry_id},
                data=dict(self.entry.data),
            )
        )

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            data = await self.hass.async_add_executor_job(
                self._client.query
            )
            self._reauth_started = False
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

    async def async_keepalive(self) -> bool:
        """Run a lightweight authenticated request without refreshing all bill data."""
        try:
            active = await self.hass.async_add_executor_job(
                self._client.keepalive
            )
            if active:
                self._reauth_started = False
            return active
        except WaterBillAuthError as err:
            _LOGGER.warning("Chengdu Water keepalive authorization failed: %s", err)
            self._start_reauth()
            return False
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Chengdu Water keepalive failed: %s", err)
            return False


ChengduWaterConfigEntry = ConfigEntry[ChengduWaterCoordinator]
