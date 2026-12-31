"""The setup form: the recorder's address and its own login, then which camera is on which channel."""
import logging

import probatio

from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigFlow
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig

from .api import Refused, Swann
from .const import CHANNELS, CONF_CAMERAS, CONF_SNAPSHOTS, DOMAIN

_LOGGER = logging.getLogger(__name__)


def _try(host, user, password):
    web = Swann(host, user, password)
    web.login()
    web.logout()


class SwannTimelineFlow(ConfigFlow, domain=DOMAIN):
    """One try at the recorder per Submit, so a wrong password can't lock it by itself."""

    VERSION = 1

    def __init__(self) -> None:
        self._login = {}

    async def _ask_login(self, step, user_input, old):
        errors = {}
        if user_input is not None:
            try:
                await self.hass.async_add_executor_job(_try, user_input[CONF_HOST], user_input[CONF_USERNAME], user_input[CONF_PASSWORD])
            except Refused:
                errors["base"] = "invalid_auth"
            except OSError as err:
                _LOGGER.warning("Couldn't reach the recorder: %s", err)
                errors["base"] = "cannot_connect"
            else:
                self._login = user_input
                return await self.async_step_cameras()
        old = user_input or old
        return self.async_show_form(step_id=step, errors=errors, data_schema=probatio.Schema({
            probatio.Required(CONF_HOST, default=old.get(CONF_HOST, "")): str,
            probatio.Required(CONF_USERNAME, default=old.get(CONF_USERNAME, "admin")): str,
            probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
        }))

    async def async_step_user(self, user_input=None):
        """Set it up."""
        return await self._ask_login("user", user_input, {})

    async def async_step_reconfigure(self, user_input=None):
        """Change the address, login or cameras later."""
        return await self._ask_login("reconfigure", user_input, self._get_reconfigure_entry().data)

    async def async_step_cameras(self, user_input=None):
        """Which Home Assistant camera is on which channel of the recorder."""
        again = self.source == SOURCE_RECONFIGURE
        errors = {}
        if user_input is not None:
            chosen = {f"channel_{n}": n for n in range(1, CHANNELS + 1) if user_input.get(f"channel_{n}")}
            cameras = {user_input[key]: n for key, n in chosen.items()}
            if not cameras:
                errors["base"] = "no_cameras"
            elif len(cameras) < len(chosen):
                errors["base"] = "camera_twice"
            else:
                data = {**self._login, CONF_CAMERAS: cameras, CONF_SNAPSHOTS: user_input[CONF_SNAPSHOTS]}
                if again:
                    return self.async_update_reload_and_abort(self._get_reconfigure_entry(), data=data)
                return self.async_create_entry(title="Swann Recordings", data=data)
        saved = self._get_reconfigure_entry().data if again else {}
        old = user_input or {f"channel_{n}": camera for camera, n in saved.get(CONF_CAMERAS, {}).items()}
        fields = {
            probatio.Optional(f"channel_{n}", description={"suggested_value": old.get(f"channel_{n}")}): EntitySelector(EntitySelectorConfig(domain="camera"))
            for n in range(1, CHANNELS + 1)
        }
        fields[probatio.Required(CONF_SNAPSHOTS, default=(user_input or saved).get(CONF_SNAPSHOTS, True))] = bool
        return self.async_show_form(step_id="cameras", errors=errors, data_schema=probatio.Schema(fields))
