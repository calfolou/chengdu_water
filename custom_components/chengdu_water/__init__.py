"""The Chengdu Water integration."""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import (
    CONF_OCR_API_KEY,
    CONF_OCR_SECRET_KEY,
    CONF_SCAN_INTERVAL_HOURS,
    CONF_USER_NUMBER,
    DEFAULT_SCAN_INTERVAL_HOURS,
)
from .coordinator import ChengduWaterConfigEntry, ChengduWaterCoordinator

PLATFORMS = ["sensor"]


async def async_setup_entry(
    hass: HomeAssistant, entry: ChengduWaterConfigEntry
) -> bool:
    """Set up Chengdu Water from a config entry."""
    ocr_api_key = str(entry.data.get(CONF_OCR_API_KEY, "")).strip()
    ocr_secret_key = str(entry.data.get(CONF_OCR_SECRET_KEY, "")).strip()
    if not ocr_api_key or not ocr_secret_key:
        raise ConfigEntryNotReady(
            "缺少百度 OCR API Key/Secret Key，请在集成选项中填写后重试"
        )

    scan_interval = entry.options.get(
        CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS
    )
    coordinator = ChengduWaterCoordinator(
        hass,
        entry,
        entry.data[CONF_USER_NUMBER],
        ocr_api_key,
        ocr_secret_key,
        scan_interval,
    )
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ChengduWaterConfigEntry
) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
