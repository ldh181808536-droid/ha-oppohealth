"""Config flow for OPPO Health (OPPO 健康) integration."""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Mapping

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    OppoHealthAuthError,
    OppoHealthClient,
    OppoHealthError,
    decode_token_user_id,
)
from .const import (
    CONF_DEVICE_ID,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)


def _user_schema(default_device: str = "") -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_TOKEN): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
            vol.Optional(CONF_DEVICE_ID, default=default_device): selector.TextSelector(),
        }
    )


class OppoHealthConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for OPPO Health."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            device_id = (user_input.get(CONF_DEVICE_ID) or "").strip()
            client = OppoHealthClient(
                async_get_clientsession(self.hass), token, device_id
            )
            try:
                await client.validate()
            except OppoHealthAuthError:
                errors["base"] = "invalid_auth"
            except OppoHealthError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected error during validation")
                errors["base"] = "unknown"
            else:
                uid = decode_token_user_id(token) or hashlib.sha256(
                    token.encode()
                ).hexdigest()[:12]
                await self.async_set_unique_id(uid)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"OPPO 健康 ({uid})",
                    data={CONF_TOKEN: token, CONF_DEVICE_ID: device_id},
                )
        return self.async_show_form(
            step_id="user", data_schema=_user_schema(), errors=errors
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]):
        """Triggered when token expires."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None):
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            device_id = (user_input.get(CONF_DEVICE_ID) or entry.data.get(CONF_DEVICE_ID, "")).strip()
            client = OppoHealthClient(
                async_get_clientsession(self.hass), token, device_id
            )
            try:
                await client.validate()
            except OppoHealthAuthError:
                errors["base"] = "invalid_auth"
            except OppoHealthError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data={**entry.data, CONF_TOKEN: token, CONF_DEVICE_ID: device_id},
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_user_schema(entry.data.get(CONF_DEVICE_ID, "")),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return OppoHealthOptionsFlow()


class OppoHealthOptionsFlow(config_entries.OptionsFlow):
    """Options flow: scan interval."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        interval = self.config_entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL, default=interval
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=MIN_SCAN_INTERVAL,
                            max=MAX_SCAN_INTERVAL,
                            step=60,
                            mode=selector.NumberSelectorMode.BOX,
                            unit_of_measurement="秒",
                        )
                    )
                }
            ),
        )
