"""The Chengdu Water integration."""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.event import async_track_time_interval
from datetime import timedelta
from .const import (
    CONF_SCAN_INTERVAL_HOURS,
    CONF_OPENID,
    CONF_UTOKEN,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DEFAULT_KEEPALIVE_INTERVAL_MINUTES,
)
from .coordinator import ChengduWaterConfigEntry, ChengduWaterCoordinator

PLATFORMS = ["sensor"]


async def async_setup_entry(
    hass: HomeAssistant, entry: ChengduWaterConfigEntry
) -> bool:
    """Set up Chengdu Water from a config entry."""
    openid = str(entry.data.get(CONF_OPENID, "")).strip()
    utoken = str(entry.data.get(CONF_UTOKEN, "")).strip()
    if not openid or not utoken:
        raise ConfigEntryNotReady(
            "缺少微信授权信息，请删除并重新添加集成完成扫码登录"
        )

    scan_interval = entry.options.get(
        CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS
    )
    coordinator = ChengduWaterCoordinator(
        hass,
        entry,
        openid,
        utoken,
        str(entry.data.get("customer_code", "")),
        scan_interval,
    )
    await coordinator.async_load_cached_data()
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    async def _async_keepalive(now) -> None:
        del now
        await coordinator.async_keepalive()

    unsubscribe_keepalive = async_track_time_interval(
        hass,
        _async_keepalive,
        timedelta(minutes=DEFAULT_KEEPALIVE_INTERVAL_MINUTES),
    )
    entry.async_on_unload(unsubscribe_keepalive)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ChengduWaterConfigEntry
) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
