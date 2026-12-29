"""The Chengdu Water integration."""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed

from .const import (
    CONF_SCAN_INTERVAL_HOURS,
    CONF_OPENID,
    CONF_PASSWORD,
    CONF_USERNAME,
    CONF_UTOKEN,
    DEFAULT_SCAN_INTERVAL_HOURS,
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
        raise ConfigEntryAuthFailed(
            "缺少市民云授权信息，请重新输入天府市民云用户名和密码"
        )

    scan_interval = entry.options.get(
        CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS
    )
    coordinator = ChengduWaterCoordinator(
        hass,
        entry,
        openid,
        utoken,
        str(entry.data.get(CONF_USERNAME, "")),
        str(entry.data.get(CONF_PASSWORD, "")),
        str(entry.data.get("customer_code", "")),
        scan_interval,
    )
    await coordinator.async_load_cached_data()
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ChengduWaterConfigEntry
) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
