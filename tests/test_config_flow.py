"""Config and options flows."""

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.anwesenheit_nachtrag.const import DOMAIN
from custom_components.anwesenheit_nachtrag.fritz_client import (
    FritzLoginRejected,
    FritzUnreachable,
)

MAC_A = "02:00:00:00:00:01"
MAC_B = "02:00:00:00:00:02"


def _person_input(person: str, mac: str, *, add_another: bool, trackers: list[str] | None = None):
    return {
        "merge_minutes": 3,
        "person": person,
        "device_trackers": trackers or [],
        "extra_macs": mac,
        "add_another": add_another,
    }


async def test_user_flow_maps_two_persons(hass: HomeAssistant, mock_fritz) -> None:
    """Host, login, and two person mappings are stored. The password stays in data."""
    _login, fetch = mock_fritz
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "http://fritz.box/ui", "username": "boxuser", "password": "box-secret"},
    )
    assert result["step_id"] == "persons"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        _person_input(
            "person.alice",
            MAC_A,
            add_another=True,
            trackers=["device_tracker.phone"],
        ),
    )
    assert result["step_id"] == "persons"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        _person_input("person.bob", MAC_B, add_another=False),
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "host": "fritz.box",
        "username": "boxuser",
        "password": "box-secret",
    }
    persons = {item["person"]: item for item in result["options"]["persons"]}
    assert persons["person.alice"]["extra_macs"] == [MAC_A]
    assert persons["person.alice"]["device_trackers"] == ["device_tracker.phone"]
    assert persons["person.bob"]["extra_macs"] == [MAC_B]
    assert "password" not in result["options"]
    await hass.async_block_till_done()
    assert fetch.called


async def test_invalid_auth_and_mac(hass: HomeAssistant, mock_fritz) -> None:
    """A rejected login and a bad MAC stay on the form."""
    login, _fetch = mock_fritz
    login.side_effect = FritzLoginRejected("login rejected")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "fritz.box", "username": "boxuser", "password": "box-secret"},
    )
    assert result["errors"]["base"] == "invalid_auth"

    login.side_effect = FritzUnreachable("unreachable")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "fritz.box", "username": "boxuser", "password": "box-secret"},
    )
    assert result["errors"]["base"] == "cannot_connect"

    login.side_effect = None
    login.return_value = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "fritz.box", "username": "boxuser", "password": "box-secret"},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        _person_input("person.alice", "not-a-mac", add_another=False),
    )
    assert result["errors"]["extra_macs"] == "invalid_mac"


async def test_options_flow_adds_a_person(hass: HomeAssistant, mock_fritz) -> None:
    """Options can add another person without dropping the one already stored."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "fritz.box", "username": "boxuser", "password": "box-secret"},
        options={
            "merge_minutes": 3,
            "persons": [
                {
                    "person": "person.alice",
                    "device_trackers": [],
                    "extra_macs": [MAC_A],
                }
            ],
        },
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "merge_minutes": 5,
            "person": "person.bob",
            "device_trackers": ["device_tracker.tablet"],
            "extra_macs": MAC_B,
            "add_another": False,
            "remove_person": "",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    stored = {item["person"]: item for item in entry.options["persons"]}
    assert set(stored) == {"person.alice", "person.bob"}
    assert stored["person.bob"]["extra_macs"] == [MAC_B]
    assert entry.options["merge_minutes"] == 5
