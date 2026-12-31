"""Clips an admin took off the timeline. They stay on the recorder, which can't delete single clips."""
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN


class Hidden:
    """Stretches of time per camera, [from, to) in Unix seconds. A clip that touches one isn't listed or played, for anyone."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store = Store(hass, 1, f"{DOMAIN}.hidden", private=True)
        self._spans = {}

    async def load(self):
        self._spans = await self._store.async_load() or {}

    def of(self, camera, a, b):
        """The hidden stretches that touch [a, b)."""
        return [(s, e) for s, e in self._spans.get(camera, []) if s < b and e > a]

    def covers(self, camera, t):
        return any(s <= t < e for s, e in self._spans.get(camera, []))

    async def change(self, camera, a, b, hide):
        """Hide [a, b), or show everything again that touches it."""
        rest = [[s, e] for s, e in self._spans.get(camera, []) if not (s < b and e > a)]
        if hide:
            old = self.of(camera, a, b)
            rest.append([min([a, *(s for s, _ in old)]), max([b, *(e for _, e in old)])])
        self._spans = {**self._spans, camera: sorted(rest)}
        await self._store.async_save(self._spans)

    async def delete_all(self):
        await self._store.async_remove()

    def close(self):
        """Nothing to stop."""
