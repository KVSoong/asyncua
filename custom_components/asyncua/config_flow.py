"""Config flow for Asyncua component."""

from __future__ import annotations

from typing import Any

from homeassistant import config_entries

from .const import CONF_HUB_ID, DOMAIN


class AsyncuaConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle YAML import for asyncua."""

    VERSION = 1

    async def async_step_import(
        self,
        import_config: dict[str, Any],
    ) -> config_entries.ConfigFlowResult:
        """Import one asyncua hub from YAML."""
        entry = await self.async_set_unique_id(import_config[CONF_HUB_ID])
        if entry is not None:
            # Replace the data instead of merging it, so options removed from
            # YAML (credentials, security, ...) are removed here as well.
            if self.hass.config_entries.async_update_entry(entry, data=import_config):
                if entry.state in (
                    config_entries.ConfigEntryState.LOADED,
                    config_entries.ConfigEntryState.SETUP_RETRY,
                ):
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return self.async_abort(reason="already_configured")
        return self.async_create_entry(
            title=import_config[CONF_HUB_ID],
            data=import_config,
        )
