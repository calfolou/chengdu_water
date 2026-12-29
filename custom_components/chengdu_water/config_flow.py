"""Config flow for the Chengdu Water integration."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import callback

from .api import (
    ChengduWaterClient,
    WaterBillAuthError,
    WaterBillError,
)
from .const import (
    CONF_OPENID,
    CONF_SCAN_INTERVAL_HOURS,
    CONF_UTOKEN,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class ChengduWaterConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Create an entry through WeChat QR authorization."""

    VERSION = 2

    def __init__(self) -> None:
        super().__init__()
        self._session_id = ""
        self._polling_secret = ""
        self._qr_code_url = ""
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
        del user_input
        try:
            data = await self.hass.async_add_executor_job(
                ChengduWaterClient.create_qrcode_session
            )
        except WaterBillAuthError as err:
            return self.async_abort(reason="qr_create_failed", description_placeholders={"error": str(err)})
        except Exception as err:
            _LOGGER.warning("Failed to create Chengdu Water QR session: %s", err)
            return self.async_abort(reason="qr_create_failed", description_placeholders={"error": str(err)})

        self._session_id = str(data.get("session_id") or "")
        self._polling_secret = str(data.get("polling_secret") or "")
        self._qr_code_url = str(data.get("qr_code_url") or "")
        if not self._session_id or not self._polling_secret or not self._qr_code_url:
            return self.async_abort(reason="qr_create_failed")

        return await self.async_step_qr()

    async def async_step_qr(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                result = await self.hass.async_add_executor_job(
                    ChengduWaterClient.poll_qrcode_status,
                    self._session_id,
                    self._polling_secret,
                )
            except Exception as err:
                _LOGGER.exception("Failed to poll Chengdu Water QR status")
                errors["base"] = "qr_poll_failed"
            else:
                status = str(
                    result.get("status")
                    or result.get("scanStatus")
                    or result.get("scan_state")
                    or "waiting"
                )
                openid = str(result.get("openid") or result.get("openId") or result.get("wechatOpenid") or "")
                utoken = str(result.get("token") or result.get("utoken") or "")

                if status == "authorized":
                    if not openid or not utoken:
                        errors["base"] = "qr_incomplete"
                    else:
                        client = ChengduWaterClient(openid, utoken)
                        try:
                            customers = await self.hass.async_add_executor_job(
                                client.get_bound_customers
                            )
                            if not customers:
                                raise WaterBillAuthError(
                                    "当前微信未绑定用水户号，请先在成水查询交费页面绑定"
                                )
                            customer = customers[0]
                            customer_code = str(
                                customer.get("cusNo")
                                or customer.get("sCid")
                                or customer.get("customerCode")
                                or ""
                            )
                            if not customer_code:
                                raise WaterBillAuthError("无法读取绑定的用水户号")
                        except WaterBillAuthError as err:
                            errors["base"] = "not_bound"
                            _LOGGER.warning("Chengdu Water account not bound: %s", err)
                        except Exception as err:
                            _LOGGER.exception(
                                "Chengdu Water authorization validation failed"
                            )
                            errors["base"] = "cannot_connect"
                        else:
                            if self._reauth_entry is not None:
                                self.hass.config_entries.async_update_entry(
                                    self._reauth_entry,
                                    data={
                                        CONF_OPENID: openid,
                                        CONF_UTOKEN: utoken,
                                        "customer_code": customer_code,
                                    },
                                )
                                await self.hass.config_entries.async_reload(
                                    self._reauth_entry.entry_id
                                )
                                return self.async_abort(reason="reauth_successful")

                            await self.async_set_unique_id(openid)
                            self._abort_if_unique_id_configured()
                            return self.async_create_entry(
                                title=f"成都自来水 {customer_code}",
                                data={
                                    CONF_OPENID: openid,
                                    CONF_UTOKEN: utoken,
                                    "customer_code": customer_code,
                                },
                            )
                elif status == "expired":
                    errors["base"] = "qr_expired"
                elif status == "scanned":
                    errors["base"] = "qr_scanned"
                else:
                    errors["base"] = "qr_waiting"

        return self.async_show_form(
            step_id="qr",
            data_schema=vol.Schema(
                {
                    vol.Required("confirm_scan", default=False): bool,
                }
            ),
            description_placeholders={"qr_code_url": self._qr_code_url},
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
