"""Config flow for FRITZ!Box presence backfill."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import probatio
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ADD_ANOTHER,
    CONF_DEVICE_TRACKERS,
    CONF_EXTRA_MACS,
    CONF_MERGE_MINUTES,
    CONF_NOTIFY_TARGET,
    CONF_PERSON,
    CONF_PERSONS,
    CONF_REMOVE_PERSON,
    CONF_ROTATION_UNSEEN,
    CONF_ROTATION_WINDOW,
    DEFAULT_HOST,
    DEFAULT_MERGE_MINUTES,
    DEFAULT_ROTATION_UNSEEN,
    DEFAULT_ROTATION_WINDOW,
    DOMAIN,
)
from .fritz_client import FritzLoginRejected, FritzUnreachable, verify_login
from .parser import parse_mac_list


def normalize_host(value: str) -> str:
    """Keep the host name and drop a pasted scheme or path."""
    host = value.strip()
    if "://" in host:
        host = host.split("://", 1)[1]
    host = host.split("/", 1)[0]
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host or DEFAULT_HOST


def _person_schema(
    *,
    merge_default: int,
    with_add: bool,
    existing: list[str],
    with_rotation: bool = False,
    notify_target: str = "",
    window_default: int = DEFAULT_ROTATION_WINDOW,
    unseen_default: int = DEFAULT_ROTATION_UNSEEN,
) -> probatio.Schema:
    schema: dict[Any, Any] = {
        probatio.Required(CONF_MERGE_MINUTES, default=merge_default): NumberSelector(
            NumberSelectorConfig(
                min=0,
                max=120,
                step=1,
                mode=NumberSelectorMode.BOX,
            )
        ),
        probatio.Required(CONF_PERSON): EntitySelector(EntitySelectorConfig(domain="person")),
        probatio.Optional(CONF_DEVICE_TRACKERS, default=[]): EntitySelector(
            EntitySelectorConfig(
                domain="device_tracker",
                integration="fritz",
                multiple=True,
            )
        ),
        probatio.Optional(CONF_EXTRA_MACS, default=""): TextSelector(),
    }
    if with_add:
        schema[probatio.Required(CONF_ADD_ANOTHER, default=False)] = bool
    if existing:
        schema[probatio.Optional(CONF_REMOVE_PERSON, default="")] = probatio.In(["", *existing])
    if with_rotation:
        schema[probatio.Optional(CONF_NOTIFY_TARGET, default=notify_target)] = TextSelector()
        schema[probatio.Optional(CONF_ROTATION_WINDOW, default=window_default)] = NumberSelector(
            NumberSelectorConfig(min=1, max=240, step=1, mode=NumberSelectorMode.BOX)
        )
        schema[probatio.Optional(CONF_ROTATION_UNSEEN, default=unseen_default)] = NumberSelector(
            NumberSelectorConfig(min=1, max=72, step=1, mode=NumberSelectorMode.BOX)
        )
    return probatio.Schema(schema)


def _apply_person_form(
    current: list[dict[str, Any]], user_input: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, str], int]:
    try:
        merge = int(user_input[CONF_MERGE_MINUTES])
    except (TypeError, ValueError, KeyError):
        merge = DEFAULT_MERGE_MINUTES
    remove = user_input.get(CONF_REMOVE_PERSON) or ""
    selected = user_input[CONF_PERSON]
    if selected == remove:
        persons = [item for item in current if item[CONF_PERSON] != remove]
        return persons, {}, merge
    raw_trackers = user_input.get(CONF_DEVICE_TRACKERS) or []
    if isinstance(raw_trackers, str):
        raw_trackers = [raw_trackers]
    macs, invalid = parse_mac_list(user_input.get(CONF_EXTRA_MACS, ""))
    if invalid:
        return current, {CONF_EXTRA_MACS: "invalid_mac"}, merge
    if not macs and not raw_trackers:
        return current, {"base": "no_macs"}, merge
    persons = [item for item in current if item[CONF_PERSON] not in {remove, selected}]
    persons.append(
        {
            CONF_PERSON: selected,
            CONF_DEVICE_TRACKERS: list(raw_trackers),
            CONF_EXTRA_MACS: macs,
        }
    )
    return persons, {}, merge


def _placeholders(persons: list[dict[str, Any]]) -> dict[str, str]:
    names = ", ".join(item[CONF_PERSON] for item in persons) or "-"
    return {"persons": names}


class AnwesenheitConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a FRITZ!Box login and the person to MAC mapping."""

    VERSION = 1

    def __init__(self) -> None:
        """Start with no collected persons."""
        self._host = DEFAULT_HOST
        self._username = ""
        self._password = ""
        self._persons: list[dict[str, Any]] = []
        self._merge = DEFAULT_MERGE_MINUTES

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> AnwesenheitOptionsFlow:
        """Return the options flow."""
        return AnwesenheitOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Collect the TR-064 login."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._host = normalize_host(user_input.get(CONF_HOST) or DEFAULT_HOST)
            self._username = user_input[CONF_USERNAME]
            self._password = user_input[CONF_PASSWORD]
            try:
                await self.hass.async_add_executor_job(
                    verify_login, self._host, self._username, self._password
                )
            except FritzLoginRejected:
                errors["base"] = "invalid_auth"
            except FritzUnreachable:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(self._host.lower())
                self._abort_if_unique_id_configured()
                return await self.async_step_persons()
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_HOST, default=DEFAULT_HOST): TextSelector(),
                    probatio.Required(CONF_USERNAME): TextSelector(
                        TextSelectorConfig(autocomplete="username")
                    ),
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): TextSelector(
                        TextSelectorConfig(
                            type=TextSelectorType.PASSWORD,
                            autocomplete="current-password",
                        )
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_persons(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Map persons to device trackers and extra MAC addresses."""
        errors: dict[str, str] = {}
        if user_input is not None:
            persons, errors, merge = _apply_person_form(self._persons, user_input)
            if not errors:
                self._persons = persons
                self._merge = merge
                if user_input.get(CONF_ADD_ANOTHER):
                    return await self.async_step_persons()
                return self.async_create_entry(
                    title=self._host,
                    data={
                        CONF_HOST: self._host,
                        CONF_USERNAME: self._username,
                        CONF_PASSWORD: self._password,
                    },
                    options={
                        CONF_MERGE_MINUTES: self._merge,
                        CONF_PERSONS: self._persons,
                    },
                )
        return self.async_show_form(
            step_id="persons",
            data_schema=_person_schema(
                merge_default=self._merge,
                with_add=True,
                existing=[],
            ),
            description_placeholders=_placeholders(self._persons),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start reauthentication after a rejected login."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the username and password again. One attempt only."""
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        assert entry is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            username = user_input[CONF_USERNAME]
            password = user_input[CONF_PASSWORD]
            try:
                await self.hass.async_add_executor_job(
                    verify_login, entry.data[CONF_HOST], username, password
                )
            except FritzLoginRejected:
                errors["base"] = "invalid_auth"
            except FritzUnreachable:
                errors["base"] = "cannot_connect"
            else:
                self.hass.config_entries.async_update_entry(
                    entry,
                    data={**entry.data, CONF_USERNAME: username, CONF_PASSWORD: password},
                )
                await self.hass.config_entries.async_reload(entry.entry_id)
                return self.async_abort(reason="reauth_successful")
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_USERNAME, default=entry.data.get(CONF_USERNAME, "")
                    ): TextSelector(TextSelectorConfig(autocomplete="username")),
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): TextSelector(
                        TextSelectorConfig(
                            type=TextSelectorType.PASSWORD,
                            autocomplete="current-password",
                        )
                    ),
                }
            ),
            errors=errors,
        )


class AnwesenheitOptionsFlow(OptionsFlowWithReload):
    """Change the person mapping and the merge window."""

    def __init__(self) -> None:
        """Hold the mapping while the user adds more than one person."""
        self._persons: list[dict[str, Any]] | None = None
        self._merge = DEFAULT_MERGE_MINUTES

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit one person, or remove one."""
        if self._persons is None:
            self._persons = [
                dict(item) for item in self.config_entry.options.get(CONF_PERSONS, [])
            ]
            self._merge = int(
                self.config_entry.options.get(CONF_MERGE_MINUTES, DEFAULT_MERGE_MINUTES)
            )
        errors: dict[str, str] = {}
        if user_input is not None:
            self._persons, errors, self._merge = _apply_person_form(self._persons, user_input)
            if not errors and not user_input.get(CONF_ADD_ANOTHER):
                return self.async_create_entry(
                    data={
                        CONF_MERGE_MINUTES: self._merge,
                        CONF_PERSONS: self._persons,
                        CONF_NOTIFY_TARGET: (user_input.get(CONF_NOTIFY_TARGET) or "").strip(),
                        CONF_ROTATION_WINDOW: int(
                            user_input.get(CONF_ROTATION_WINDOW, DEFAULT_ROTATION_WINDOW)
                        ),
                        CONF_ROTATION_UNSEEN: int(
                            user_input.get(CONF_ROTATION_UNSEEN, DEFAULT_ROTATION_UNSEEN)
                        ),
                    }
                )
        return self.async_show_form(
            step_id="init",
            data_schema=_person_schema(
                merge_default=self._merge,
                with_add=True,
                existing=[item[CONF_PERSON] for item in self._persons],
                with_rotation=True,
                notify_target=self.config_entry.options.get(CONF_NOTIFY_TARGET, ""),
                window_default=int(
                    self.config_entry.options.get(CONF_ROTATION_WINDOW, DEFAULT_ROTATION_WINDOW)
                ),
                unseen_default=int(
                    self.config_entry.options.get(CONF_ROTATION_UNSEEN, DEFAULT_ROTATION_UNSEEN)
                ),
            ),
            description_placeholders=_placeholders(self._persons),
            errors=errors,
        )
