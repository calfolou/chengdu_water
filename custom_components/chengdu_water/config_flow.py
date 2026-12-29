"""Config flow for the Chengdu Water integration."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import callback
from homeassistant.helpers import selector

from .api import (
    ChengduWaterClient,
    WaterBillAuthError,
    WaterBillCaptchaError,
    WaterBillInvalidCredentialsError,
)
from .const import (
    CONF_OPENID,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL_HOURS,
    CONF_USERNAME,
    CONF_UTOKEN,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class ChengduWaterConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Create an entry through city SSO username/password authorization."""

    VERSION = 2

    def __init__(self) -> None:
        super().__init__()
        self._reauth_entry: config_entries.ConfigEntry | None = None

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        del entry_data
        entry_id = self.context.get("entry_id")
        self._reauth_entry = (
            self.hass.config_entries.async_get_entry(entry_id)
            if entry_id
            else None
        )
        return await self.async_step_user()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            username = str(user_input[CONF_USERNAME]).strip()
            password = str(user_input[CONF_PASSWORD])
            if not username or not password:
                errors["base"] = "invalid_auth"
            else:
                client = ChengduWaterClient("", "", username, password)
                try:
                    await self.hass.async_add_executor_job(client.login)
                except WaterBillCaptchaError:
                    errors["base"] = "captcha_required"
                except WaterBillInvalidCredentialsError:
                    errors["base"] = "invalid_auth"
                except WaterBillAuthError as err:
                    _LOGGER.warning("Chengdu Water SSO authorization failed: %s", err)
                    errors["base"] = "cannot_connect"
                except Exception:
                    _LOGGER.exception("Chengdu Water SSO authorization failed")
                    errors["base"] = "cannot_connect"
                else:
                    try:
                        customers = await self.hass.async_add_executor_job(
                            client.get_bound_customers
                        )
                    except Exception:
                        _LOGGER.exception(
                            "Chengdu Water account validation failed"
                        )
                        errors["base"] = "cannot_connect"
                    else:
                        if not customers:
                            errors["base"] = "not_bound"
                        else:
                            customer = customers[0]
                            customer_code = str(
                                customer.get("cusNo")
                                or customer.get("sCid")
                                or customer.get("customerCode")
                                or ""
                            )
                            if not customer_code:
                                errors["base"] = "cannot_connect"
                            else:
                                entry_data = {
                                    CONF_USERNAME: username,
                                    CONF_PASSWORD: password,
                                    CONF_OPENID: client.openid,
                                    CONF_UTOKEN: client.utoken,
                                    "customer_code": customer_code,
                                }
                                if self._reauth_entry is not None:
                                    self.hass.config_entries.async_update_entry(
                                        self._reauth_entry,
                                        data=entry_data,
                                    )
                                    await self.hass.config_entries.async_reload(
                                        self._reauth_entry.entry_id
                                    )
                                    return self.async_abort(
                                        reason="reauth_successful"
                                    )

                                await self.async_set_unique_id(client.openid)
                                self._abort_if_unique_id_configured()
                                return self.async_create_entry(
                                    title=f"成都自来水 {customer_code}",
                                    data=entry_data,
                                )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME): str,
                    vol.Required(CONF_PASSWORD): selector.TextSelector(
                        selector.TextSelectorConfig(
                            type=selector.TextSelectorType.PASSWORD
                        )
                    ),
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        del config_entry
        return ChengduWaterOptionsFlow()


class ChengduWaterOptionsFlow(config_entries.OptionsFlow):
    """Allow adjusting the polling interval."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_SCAN_INTERVAL_HOURS: int(
                        user_input[CONF_SCAN_INTERVAL_HOURS]
                    )
                }
            )

        current_interval = self.config_entry.options.get(
            CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL_HOURS, default=current_interval
                    ): vol.All(vol.Coerce(int), vol.Range(min=1, max=48))
                }
            ),
        )
