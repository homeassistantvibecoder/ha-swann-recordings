"""Swann clips and snapshots in Home Assistant's media browser: camera > day > clips (and that day's snapshots).

Identifiers: <camera> | <camera>/<YYYY-MM-DD> | <camera>/<YYYY-MM-DD>/snapshots | <camera>/clip/<from>/<to> | <camera>/snapshot/<t>
Playing goes through the same pages as the dashboard's timeline (__init__.py), so hidden clips stay hidden here too.
"""
from datetime import date, datetime, time, timedelta

from homeassistant.components.media_player import BrowseError, MediaClass, MediaType
from homeassistant.components.media_source import BrowseMediaSource, MediaSource, MediaSourceItem, PlayMedia, Unresolvable
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .api import Refused
from .const import DOMAIN, PART, SNAPSHOT_DAYS
from .recorder import Busy, piece


async def async_get_media_source(hass: HomeAssistant) -> MediaSource:
    return SwannMediaSource(hass)


class SwannMediaSource(MediaSource):
    name = "Swann Recordings"

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(DOMAIN)
        self._hass = hass

    def _parts(self):
        if not (parts := self._hass.data.get(DOMAIN)):
            raise BrowseError("Swann Recordings isn't set up")
        return parts

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        cameras = self._parts()[0]
        try:
            match (item.identifier or "").split("/"):
                case [""]:
                    return self._folder("", self.name, [await self._camera(c, False) for c in cameras])
                case [camera] if camera in cameras:
                    return await self._camera(camera, True)
                case [camera, day] if camera in cameras:
                    return await self._day(camera, date.fromisoformat(day))
                case [camera, day, "snapshots"] if camera in cameras:
                    return await self._snapshots(camera, date.fromisoformat(day), True)
        except (ValueError, OverflowError) as err:
            raise BrowseError("No such folder") from err
        except (OSError, Refused) as err:
            raise BrowseError("The recorder didn't answer") from err
        raise BrowseError("No such folder")

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        if not (parts := self._hass.data.get(DOMAIN)):
            raise Unresolvable("Swann Recordings isn't set up")
        cameras, _, clips, _, hidden = parts
        try:
            match (item.identifier or "").split("/"):
                case [camera, "clip", start, end] if camera in cameras:
                    a, b = int(start), int(end)
                    if 0 < b - a <= PART + 5 and not hidden.of(camera, a, b):
                        try:
                            clips.get(cameras[camera], a, b)   # start fetching; the video request joins in
                        except Busy:
                            pass
                        return PlayMedia(f"/api/{DOMAIN}/clip/{camera}/{a}/{b}", "video/mp4")
                case [camera, "snapshot", at] if camera in cameras and not hidden.covers(camera, int(at)):
                    return PlayMedia(f"/api/{DOMAIN}/snapshot/{camera}/{int(at)}/full", "image/jpeg")
        except ValueError:
            pass
        raise Unresolvable("No such recording")

    # -- folders --

    def _folder(self, identifier, title, children=None, thumbnail=None, kind=MediaClass.DIRECTORY):
        return BrowseMediaSource(
            domain=DOMAIN, identifier=identifier or None, title=title, media_class=MediaClass.DIRECTORY, media_content_type=MediaType.VIDEO,
            can_play=False, can_expand=True, children=children, children_media_class=kind, thumbnail=thumbnail)

    def _file(self, identifier, title, image=False, thumbnail=None):
        return BrowseMediaSource(
            domain=DOMAIN, identifier=identifier, title=title, media_class=MediaClass.IMAGE if image else MediaClass.VIDEO,
            media_content_type=MediaType.IMAGE if image else MediaType.VIDEO, can_play=True, can_expand=False, thumbnail=thumbnail)

    def _title(self, camera):
        """The camera's name in Home Assistant."""
        state = self._hass.states.get(camera)
        words = (state.name if state else camera.split(".")[1].replace("_", " ").title()).split()
        half = len(words) // 2
        return " ".join(words[:half] if half and words[:half] == words[half:] else words)   # "Barn Barn": device and camera named alike

    async def _camera(self, camera, days):
        """A camera's folder; with its days, newest first, back to the oldest clip."""
        title = self._title(camera)
        newest = (await self._shots(camera, dt_util.now().date(), 2))[-1:]
        thumbnail = f"/api/{DOMAIN}/snapshot/{camera}/{newest[0]}/small" if newest else None
        if not days:
            return self._folder(camera, title, thumbnail=thumbnail)
        cameras, searcher, *_ = self._parts()
        ch = cameras[camera]
        oldest, stale = searcher.known_oldest(ch)
        if stale or not oldest:
            oldest = await self._hass.async_add_executor_job(searcher.oldest, ch) or oldest
        today = dt_util.now().date()
        first = min(today - timedelta(days=SNAPSHOT_DAYS), dt_util.as_local(dt_util.utc_from_timestamp(oldest)).date() if oldest else today)
        return self._folder(camera, title, [
            self._folder(f"{camera}/{d.isoformat()}", self._name(d)) for d in (today - timedelta(days=i) for i in range((today - first).days + 1))])

    async def _day(self, camera, day):
        cameras, searcher, _, _, hidden = self._parts()
        a, b = self._span(day)
        children = []
        for s, e in reversed(await self._hass.async_add_executor_job(searcher.between, cameras[camera], a, b)):
            if hidden.of(camera, s, e):
                continue
            pieces, at = [piece(s, e, s)], s
            while pieces[-1][1] < int(e):
                at += PART
                pieces.append(piece(s, e, at))
            for i, (x, y) in enumerate(pieces, 1):
                part = f" (part {i} of {len(pieces)})" if len(pieces) > 1 else ""
                children.append(self._file(f"{camera}/clip/{x}/{y}", f"{self._clock(x)} · {y - x} sec{part}"))
        if await self._shots(camera, day):
            children.insert(0, await self._snapshots(camera, day, False))
        return self._folder(f"{camera}/{day.isoformat()}", self._name(day), children, kind=MediaClass.VIDEO)

    async def _snapshots(self, camera, day, inside):
        found = (await self._shots(camera, day))[::-1]
        small = lambda t: f"/api/{DOMAIN}/snapshot/{camera}/{t}/small"
        children = [self._file(f"{camera}/snapshot/{t}", self._clock(t), True, small(t)) for t in found] if inside else None
        return self._folder(f"{camera}/{day.isoformat()}/snapshots", f"Snapshots ({len(found)})", children, small(found[0]) if found else None, MediaClass.IMAGE)

    async def _shots(self, camera, day, days=1):
        """The snapshots of the `days` days up to `day`, oldest first."""
        cameras, _, _, shots, hidden = self._parts()
        a, b = self._span(day - timedelta(days=days - 1))[0], self._span(day)[1]
        return [t for t in await self._hass.async_add_executor_job(shots.between, cameras[camera], a, b) if not hidden.covers(camera, t)]

    # -- times at the house --

    def _span(self, day):
        midnight = lambda d: datetime.combine(d, time(), dt_util.get_default_time_zone()).timestamp()
        return midnight(day), midnight(day + timedelta(days=1))

    def _clock(self, t):
        return dt_util.as_local(dt_util.utc_from_timestamp(t)).strftime("%-I:%M:%S %p")

    def _name(self, day):
        ago = (dt_util.now().date() - day).days
        return {0: "Today", 1: "Yesterday"}.get(ago) or day.strftime("%A, %B %-d")
