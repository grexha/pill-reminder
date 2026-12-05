"""Correcting missed doses: notification action, mark_taken with `scheduled`, dashboard."""

from __future__ import annotations

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.pill_reminder.const import DOMAIN
from custom_components.pill_reminder.dashboard import async_build_dashboard

from .conftest import MED_ID, local, setup

STATUS = "sensor.ramipril_status"
TAKEN = "button.ramipril_taken"


async def _tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, *times) -> None:
    """Advance the clock step by step (timers are armed by earlier timers)."""
    for when in times:
        freezer.move_to(when)
        async_fire_time_changed(hass, when)
        await hass.async_block_till_done()


MISS_MORNING = (local(8, 0, 1), local(9, 0, 1))  # 08:00 dose due, then missed (late 60 min)


def _eid(hass: HomeAssistant, domain: str, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)
    assert entity_id, unique_id
    return entity_id


def _record(entry, hour: int):
    """The dose of 2 Nov at `hour` (local)."""
    scheduled = dt_util.as_utc(local(hour))
    return next(r for r in entry.runtime_data.history.records() if r.scheduled == scheduled)


async def test_missed_notification_taken_after_all(
    hass: HomeAssistant, berlin: FrozenDateTimeFactory, phone_calls: list[ServiceCall], entry
) -> None:
    """'Taken after all' in the missed message logs the dose at its scheduled time."""
    await setup(hass, entry)
    await _tick(hass, berlin, *MISS_MORNING)
    assert hass.states.get(STATUS).state == "missed"

    missed = next(c for c in phone_calls if "❌" in c.data["title"])
    actions = missed.data["data"]["actions"]
    assert [a["title"] for a in actions] == ["Taken after all"]
    assert actions[0]["action"].startswith("PR_TAKEN_LATE::")
    missed_tag = missed.data["data"]["tag"]

    hass.bus.async_fire("mobile_app_notification_action", {"action": actions[0]["action"]})
    await hass.async_block_till_done()

    assert hass.states.get(STATUS).state == "taken"
    record = _record(entry, 8)
    assert record.status == "taken"
    assert record.resolved_at == record.scheduled
    assert record.source == "notification"
    clears = [c for c in phone_calls if c.data["message"] == "clear_notification"]
    assert missed_tag in [c.data["data"]["tag"] for c in clears]

    # Pressing it again changes nothing
    hass.bus.async_fire("mobile_app_notification_action", {"action": actions[0]["action"]})
    await hass.async_block_till_done()
    assert _record(entry, 8).resolved_at == record.scheduled


async def test_mark_taken_with_scheduled_outside_window(
    hass: HomeAssistant, berlin: FrozenDateTimeFactory, phone_calls, entry
) -> None:
    """With `scheduled`, the intake may be later than the confirmation window."""
    await setup(hass, entry)
    await _tick(hass, berlin, *MISS_MORNING, local(12, 0))
    assert hass.states.get(STATUS).state == "missed"

    # Without `scheduled`, 11:30 is outside the window of the 08:00 dose
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "mark_taken",
            {"entity_id": TAKEN, "taken_at": "2026-11-02 11:30:00"},
            blocking=True,
        )

    await hass.services.async_call(
        DOMAIN,
        "mark_taken",
        {"entity_id": TAKEN, "scheduled": "2026-11-02 08:00:00", "taken_at": "2026-11-02 11:30:00"},
        blocking=True,
    )
    await hass.async_block_till_done()
    record = _record(entry, 8)
    assert record.status == "taken"
    assert dt_util.as_local(record.resolved_at) == local(11, 30)
    assert record.source == "service"

    # Only `scheduled`: the scheduled time counts as intake time
    await _tick(hass, berlin, local(20, 0, 1), local(21, 0, 1), local(21, 30))
    await hass.services.async_call(
        DOMAIN,
        "mark_taken",
        {"entity_id": TAKEN, "scheduled": "2026-11-02 20:00:00"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert _record(entry, 20).resolved_at == dt_util.as_utc(local(20))


@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({"scheduled": "2026-11-02 08:15:00"}, "no_such_dose"),  # not an intake time
        ({"scheduled": "2026-11-01 08:00:00"}, "no_such_dose"),  # before the medication existed
        ({"scheduled": "2026-11-03 08:00:00"}, "dose_in_future"),
        (
            {"scheduled": "2026-11-02 08:00:00", "taken_at": "2026-11-02 13:00:00"},
            "taken_in_future",
        ),
    ],
)
async def test_mark_taken_with_scheduled_errors(
    hass: HomeAssistant, berlin: FrozenDateTimeFactory, phone_calls, entry, data, key
) -> None:
    """Invalid corrections are rejected with a clear message."""
    await setup(hass, entry)
    await _tick(hass, berlin, *MISS_MORNING, local(12, 0))
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "mark_taken", {"entity_id": TAKEN, **data}, blocking=True
        )
    assert err.value.translation_key == key


async def test_dashboard_correction(
    hass: HomeAssistant, berlin: FrozenDateTimeFactory, phone_calls, entry
) -> None:
    """Choose a missed dose in the dashboard and mark it as taken."""
    await setup(hass, entry)
    select = _eid(hass, "select", f"{MED_ID}_missed_dose")
    button = _eid(hass, "button", f"{MED_ID}_correct_dose")
    assert hass.states.get(select).state == "No missed dose"

    await _tick(hass, berlin, *MISS_MORNING, local(20, 0, 1), local(21, 0, 1))  # both missed
    state = hass.states.get(select)
    assert state.attributes["options"] == ["Mon 11/02 20:00", "Mon 11/02 08:00"]
    assert state.state == "Mon 11/02 20:00"  # newest first

    await hass.services.async_call(
        "select", "select_option", {"entity_id": select, "option": "Mon 11/02 08:00"}, blocking=True
    )
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    await hass.async_block_till_done()
    morning = _record(entry, 8)
    assert morning.status == "taken"
    assert morning.resolved_at == morning.scheduled
    assert morning.source == "dashboard"
    assert _record(entry, 20).status == "missed"
    assert hass.states.get(select).attributes["options"] == ["Mon 11/02 20:00"]

    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    await hass.async_block_till_done()
    assert _record(entry, 20).status == "taken"
    assert hass.states.get(select).state == "No missed dose"

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    assert err.value.translation_key == "no_missed_dose"

    # The manage tab shows both rows in the medication's card
    config = await async_build_dashboard(hass)
    assert select in str(config["views"][-1]) and button in str(config["views"][-1])


async def test_german_labels(
    hass: HomeAssistant, berlin: FrozenDateTimeFactory, phone_calls, entry
) -> None:
    """Dose labels and the missed-message button follow the system language."""
    hass.config.language = "de"
    await setup(hass, entry)
    await _tick(hass, berlin, *MISS_MORNING)
    select = _eid(hass, "select", f"{MED_ID}_missed_dose")
    assert hass.states.get(select).attributes["options"] == ["Mo 02.11. 08:00"]
    missed = next(c for c in phone_calls if "❌" in c.data["title"])
    assert missed.data["data"]["actions"][0]["title"] == "Doch genommen"
