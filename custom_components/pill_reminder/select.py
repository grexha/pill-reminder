"""Select entity: choose a missed dose to mark as taken afterwards (dashboard)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import PillReminderConfigEntry
from .entity import MedicationEntity
from .validation import format_dose_time

PARALLEL_UPDATES = 0

# Shown when there is nothing to correct (a select always needs one option).
NONE_OPTION = {"de": "Keine verpasste Dosis", "en": "No missed dose"}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PillReminderConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up select entities."""
    manager = entry.runtime_data
    for med in manager.medications.values():
        async_add_entities(
            [MissedDoseSelect(manager, med, "missed_dose")], config_subentry_id=med.id
        )


class MissedDoseSelect(MedicationEntity, SelectEntity):
    """Missed doses of the last 30 days; 'Log missed dose' marks the chosen one as taken."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, *args: Any) -> None:
        """Initialize; Home Assistant reads the options before the first update."""
        super().__init__(*args)
        self._attr_options = []
        self._attr_current_option = None

    def _labels(self) -> dict[str, str]:
        """Option label -> dose id, newest first."""
        language = (self.hass.config.language or "en").split("-")[0]
        return {
            format_dose_time(record.scheduled, language): record.id
            for record in self.manager.missed_doses(self.med.id, dt_util.utcnow())
        }

    def _update_from_manager(self) -> None:
        labels = self._labels()
        if not labels:
            language = (self.hass.config.language or "en").split("-")[0]
            none = NONE_OPTION.get(language, NONE_OPTION["en"])
            self._attr_options = [none]
            self._attr_current_option = none
            self._attr_extra_state_attributes = {"person": self.manager.person, "dose_id": None}
            return
        self._attr_options = list(labels)
        chosen = self.manager.correction.get(self.med.id)
        current = next((label for label, dose_id in labels.items() if dose_id == chosen), None)
        self._attr_current_option = current or next(iter(labels))
        self._attr_extra_state_attributes = {
            "person": self.manager.person,
            "medication": self.med.name,
            "dose_id": labels[self._attr_current_option],
            "count": len(labels),
        }

    async def async_select_option(self, option: str) -> None:
        """Remember the chosen dose until 'Log missed dose' is pressed."""
        if (dose_id := self._labels().get(option)) is not None:
            self.manager.correction[self.med.id] = dose_id
        self._update_from_manager()
        self.async_write_ha_state()
