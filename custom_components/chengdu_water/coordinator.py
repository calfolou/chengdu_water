"""Data update coordinator for the Chengdu Water integration."""
from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import ChengduWaterClient, WaterBillError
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
        self.user_number = customer_code
        self._client = ChengduWaterClient(openid, utoken)

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await self.hass.async_add_executor_job(
                self._client.query
            )
        except WaterBillError as err:
            raise UpdateFailed(f"查询水费失败: {err}") from err
        except Exception as err:  # noqa: BLE001
            raise UpdateFailed(f"查询水费失败: {err}") from err


ChengduWaterConfigEntry = ConfigEntry[ChengduWaterCoordinator]
