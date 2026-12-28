"""Config flow for the Chengdu Water integration."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import callback

from .api import (
    WaterBillCaptchaError,
    WaterBillClient,
    WaterBillError,
    WaterBillOcrError,
    WaterBillQueryError,
)
from .const import (
    CONF_OCR_API_KEY,
    CONF_OCR_SECRET_KEY,
    CONF_SCAN_INTERVAL_HOURS,
    CONF_USER_NUMBER,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class ChengduWaterConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the config flow: user number + free Baidu OCR credentials."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            user_number = str(user_input[CONF_USER_NUMBER]).strip()
            ocr_api_key = str(user_input[CONF_OCR_API_KEY]).strip()
            ocr_secret_key = str(user_input[CONF_OCR_SECRET_KEY]).strip()

            if not (user_number.isdigit() and len(user_number) == 9):
                errors["base"] = "invalid_user_number"
            elif not ocr_api_key or not ocr_secret_key:
                errors["base"] = "invalid_ocr_credentials"
            else:
                client = WaterBillClient(ocr_api_key, ocr_secret_key)
                try:
                    await self.hass.async_add_executor_job(
                        client.query, user_number
                    )
                except WaterBillCaptchaError:
                    errors["base"] = "captcha_failed"
                except WaterBillOcrError as err:
                    _LOGGER.warning("OCR service error: %s", err)
                    errors["base"] = "ocr_failed"
                except WaterBillQueryError as err:
                    _LOGGER.warning("Water bill query failed: %s", err)
                    errors["base"] = "query_failed"
                except WaterBillError:
                    errors["base"] = "cannot_connect"
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Unexpected error validating user number")
                    errors["base"] = "cannot_connect"
                else:
                    await self.async_set_unique_id(user_number)
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=f"成都自来水 {user_number}",
                        data={
                            CONF_USER_NUMBER: user_number,
                            CONF_OCR_API_KEY: ocr_api_key,
                            CONF_OCR_SECRET_KEY: ocr_secret_key,
                        },
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USER_NUMBER): str,
                    vol.Required(CONF_OCR_API_KEY): str,
                    vol.Required(CONF_OCR_SECRET_KEY): str,
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        return ChengduWaterOptionsFlow()


class ChengduWaterOptionsFlow(config_entries.OptionsFlow):
    """Allow adjusting the polling interval and OCR credentials."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        errors: dict[str, str] = {}

        if user_input is not None:
            ocr_api_key = str(user_input[CONF_OCR_API_KEY]).strip()
            ocr_secret_key = str(user_input[CONF_OCR_SECRET_KEY]).strip()
            if not ocr_api_key or not ocr_secret_key:
                errors["base"] = "invalid_ocr_credentials"
            else:
                self.hass.config_entries.async_update_entry(
                    entry,
                    data={
                        **entry.data,
                        CONF_OCR_API_KEY: ocr_api_key,
                        CONF_OCR_SECRET_KEY: ocr_secret_key,
                    },
                )
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_create_entry(
                    data={
                        CONF_SCAN_INTERVAL_HOURS: int(
                            user_input[CONF_SCAN_INTERVAL_HOURS]
                        )
                    }
                )

        current_interval = entry.options.get(
            CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL_HOURS, default=current_interval
                    ): vol.All(vol.Coerce(int), vol.Range(min=1, max=48)),
                    vol.Required(
                        CONF_OCR_API_KEY,
                        default=entry.data.get(CONF_OCR_API_KEY, ""),
                    ): str,
                    vol.Required(
                        CONF_OCR_SECRET_KEY,
                        default=entry.data.get(CONF_OCR_SECRET_KEY, ""),
                    ): str,
                }
            ),
            errors=errors,
        )
