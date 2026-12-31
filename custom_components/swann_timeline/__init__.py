"""Swann Recordings: clips from the Swann recorder for the dashboard's camera timeline.

  GET /api/swann_timeline/recordings?camera=&from=&to=  -> { clips: [{ from, to, kind }], oldest }
  GET /api/swann_timeline/play?camera=&at=              -> { src, from, to }   (src is signed for an hour)
  GET /api/swann_timeline/clip/<camera>/<from>/<to>     -> the video
  GET /api/swann_timeline/snapshots?camera=&from=&to=   -> { every, shots: [t, ...] }
  GET /api/swann_timeline/snapshot/<camera>/<t>/<size>  -> the picture (size: small or full)
Admins only:
  POST /api/swann_timeline/hide  { camera, from, to, hidden: true|false }   take clips off the timeline for everyone, or put them back
       (/recordings also gives admins { hidden: [{ from, to, kind }] })
  DELETE /api/swann_timeline/snapshot/<camera>/<t>/full                     delete a snapshot for good
All times are Unix seconds. Everything needs a Home Assistant sign-in that may see that camera.
"""
import asyncio
from datetime import datetime, timedelta
from http import HTTPStatus
import logging
import re
import time

from aiohttp import web

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.camera import async_get_stream_image, get_camera_from_entity_id
from homeassistant.components.http import KEY_HASS, KEY_HASS_USER, HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .api import Refused
from .const import CONF_CAMERAS, CONF_SNAPSHOTS, DOMAIN, PART, SNAPSHOT_DAYS, SNAPSHOT_MINUTES
from .hidden import Hidden
from .media import Dvr9000Error
from .recorder import Busy, Clips, Searcher, piece
from .snapshots import Snapshots

_LOGGER = logging.getLogger(__name__)
_VIEWS = f"{DOMAIN}_views"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up from the setup form. The recorder is only asked for clips when someone opens the timeline."""
    login = (entry.data[CONF_HOST], entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD], dt_util.get_default_time_zone())
    # The cache folder isn't part of Home Assistant's backups, so a week of pictures doesn't end up in each of them.
    shots = Snapshots(hass.config.cache_path(DOMAIN))
    hidden = Hidden(hass)
    await hidden.load()
    cameras = dict(entry.data[CONF_CAMERAS])   # camera -> channel
    entry.runtime_data = (cameras, Searcher(*login), Clips(*login), shots, hidden)
    hass.data[DOMAIN] = entry.runtime_data
    if not hass.data.get(_VIEWS):   # views can't be taken away again, so only once
        hass.data[_VIEWS] = True
        for view in (RecordingsView, PlayView, ClipView, SnapshotsView, SnapshotView, HideView):
            hass.http.register_view(view())

    async def take(now: datetime) -> None:
        await _take_snapshots(hass, cameras if entry.data[CONF_SNAPSHOTS] else {}, shots)

    entry.async_on_unload(async_track_time_change(hass, take, minute=list(range(0, 60, SNAPSHOT_MINUTES)), second=5))
    return True


async def _take_snapshots(hass: HomeAssistant, cameras: dict[str, int], shots: Snapshots) -> None:
    """One picture of each camera, and out with the ones that are too old."""
    for camera, ch in cameras.items():
        try:
            async with asyncio.timeout(30):
                # Wait for the next frame: after a quiet spell Home Assistant would hand out the previous picture again.
                jpeg = await async_get_stream_image(get_camera_from_entity_id(hass, camera), wait_for_next_keyframe=True)
            if jpeg:
                await hass.async_add_executor_job(shots.save, ch, time.time(), jpeg)
        except (HomeAssistantError, TimeoutError, OSError) as err:   # camera offline, no picture, disk full
            _LOGGER.debug("No snapshot of %s: %s: %s", camera, type(err).__name__, err)
    try:
        await hass.async_add_executor_job(shots.prune, time.time() - SNAPSHOT_DAYS * 86400)
    except OSError as err:
        _LOGGER.warning("Old snapshots couldn't be deleted: %s", err)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Sign out and stop."""
    hass.data.pop(DOMAIN, None)
    for part in entry.runtime_data[1:]:
        await hass.async_add_executor_job(part.close)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Removed for good: the pictures go too."""
    await hass.async_add_executor_job(Snapshots(hass.config.cache_path(DOMAIN)).delete_all)
    await Hidden(hass).delete_all()


class _View(HomeAssistantView):
    requires_auth = True

    async def get(self, request: web.Request, **where: str) -> web.StreamResponse:
        return await self._handle(request, self.answer, where.pop("camera", None) or request.query.get("camera", ""), where)

    async def _change(self, request, answer, camera, where) -> web.StreamResponse:
        """For admins only, checked here and not just in the dashboard."""
        if not request[KEY_HASS_USER].is_admin:
            return self.json_message("Only for admins", HTTPStatus.FORBIDDEN)
        return await self._handle(request, answer, camera, where)

    async def _handle(self, request, answer, camera, where) -> web.StreamResponse:
        hass = request.app[KEY_HASS]
        cameras, *parts = hass.data.get(DOMAIN) or ({},)
        if camera not in cameras:
            return self.json_message("Not found", HTTPStatus.NOT_FOUND)
        if not request[KEY_HASS_USER].permissions.check_entity(camera, POLICY_READ):
            raise Unauthorized(entity_id=camera)
        try:
            return await answer(hass, request, camera, cameras[camera], *parts, **where)
        except (KeyError, TypeError, ValueError, OverflowError):
            return self.json_message("Bad request", HTTPStatus.BAD_REQUEST)
        except Busy:
            return self.json_message("Busy", HTTPStatus.SERVICE_UNAVAILABLE)
        except (OSError, TimeoutError, Refused, Dvr9000Error) as err:
            _LOGGER.warning("The recorder didn't answer: %s: %s", type(err).__name__, err)
            return self.json_message("The recorder didn't answer", HTTPStatus.BAD_GATEWAY)


class RecordingsView(_View):
    url = f"/api/{DOMAIN}/recordings"
    name = f"api:{DOMAIN}:recordings"

    async def answer(self, hass, request, camera, ch, searcher, clips, shots, hidden):
        a, b = float(request.query["from"]), float(request.query["to"])
        if not 0 < b - a <= 3 * 86400:
            raise ValueError
        found = await hass.async_add_executor_job(searcher.between, ch, a, b)
        oldest, stale = searcher.known_oldest(ch)
        if stale:   # takes a few seconds: the next request will have it
            hass.async_create_background_task(self._look_up(hass, searcher, ch), f"{DOMAIN} oldest clip")
        rows = [{"from": s, "to": e, "kind": "motion"} for s, e in found]
        gone = [bool(hidden.of(camera, s, e)) for s, e in found]
        out = {"clips": [c for c, h in zip(rows, gone) if not h], "oldest": oldest}
        if request[KEY_HASS_USER].is_admin:
            out["hidden"] = [c for c, h in zip(rows, gone) if h]
        return self.json(out)


    async def _look_up(self, hass, searcher, ch):
        try:
            await hass.async_add_executor_job(searcher.oldest, ch)
        except (OSError, Refused) as err:
            _LOGGER.debug("Oldest clip not found: %s", err)


class PlayView(_View):
    url = f"/api/{DOMAIN}/play"
    name = f"api:{DOMAIN}:play"

    async def answer(self, hass, request, camera, ch, searcher, clips, shots, hidden):
        at = float(request.query["at"])
        hit = await hass.async_add_executor_job(searcher.at, ch, at)
        if not hit or hidden.of(camera, *hit):
            return self.json_message("Nothing recorded", HTTPStatus.NOT_FOUND)
        a, b = piece(*hit, at)
        clips.get(ch, a, b)   # start fetching; the video request joins in
        src = async_sign_path(hass, f"/api/{DOMAIN}/clip/{camera}/{a}/{b}", timedelta(hours=1))
        return self.json({"src": src, "from": a, "to": b})


class ClipView(_View):
    url = f"/api/{DOMAIN}/clip/{{camera}}/{{start}}/{{end}}"
    name = f"api:{DOMAIN}:clip"

    async def answer(self, hass, request, camera, ch, searcher, clips, shots, hidden, start, end):
        a, b = int(start), int(end)
        if not 0 < b - a <= PART + 5:
            raise ValueError
        if hidden.of(camera, a, b):
            return self.json_message("Not found", HTTPStatus.NOT_FOUND)
        async with asyncio.timeout(75):
            # shield: someone leaving must not cancel a clip that another viewer waits for
            data = await asyncio.shield(asyncio.wrap_future(clips.get(ch, a, b)))
        n, headers = len(data), {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store"}
        r = re.fullmatch(r"bytes=(\d*)-(\d*)", request.headers.get("Range", ""))
        if not r or not (r[1] or r[2]):
            return web.Response(body=data, content_type="video/mp4", headers=headers)
        first = int(r[1]) if r[1] else max(0, n - int(r[2]))
        last = min(int(r[2]), n - 1) if r[1] and r[2] else n - 1
        if first >= n or first > last:
            return web.Response(status=416, headers={"Content-Range": f"bytes */{n}"})
        headers["Content-Range"] = f"bytes {first}-{last}/{n}"
        return web.Response(status=206, body=data[first:last + 1], content_type="video/mp4", headers=headers)


class SnapshotsView(_View):
    url = f"/api/{DOMAIN}/snapshots"
    name = f"api:{DOMAIN}:snapshots"

    async def answer(self, hass, request, camera, ch, searcher, clips, shots, hidden):
        a, b = float(request.query["from"]), float(request.query["to"])
        if not 0 < b - a <= 3 * 86400:
            raise ValueError
        found = await hass.async_add_executor_job(shots.between, ch, a, b)
        return self.json({"every": SNAPSHOT_MINUTES * 60, "shots": [t for t in found if not hidden.covers(camera, t)]})


class SnapshotView(_View):
    url = f"/api/{DOMAIN}/snapshot/{{camera}}/{{at}}/{{size}}"
    name = f"api:{DOMAIN}:snapshot"

    async def answer(self, hass, request, camera, ch, searcher, clips, shots, hidden, at, size):
        if size not in ("small", "full"):
            raise ValueError
        data = await hass.async_add_executor_job(shots.read, ch, int(at), size == "small") if not hidden.covers(camera, int(at)) else None
        if data is None:
            return self.json_message("Not found", HTTPStatus.NOT_FOUND)
        return web.Response(body=data, content_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    async def delete(self, request: web.Request, camera: str, **where: str) -> web.StreamResponse:
        return await self._change(request, self._delete, camera, where)

    async def _delete(self, hass, request, camera, ch, searcher, clips, shots, hidden, at, size):
        await hass.async_add_executor_job(shots.delete, ch, int(at))
        return self.json({"deleted": int(at)})


class HideView(_View):
    url = f"/api/{DOMAIN}/hide"
    name = f"api:{DOMAIN}:hide"

    async def get(self, request: web.Request) -> web.StreamResponse:
        return self.json_message("Use POST", HTTPStatus.METHOD_NOT_ALLOWED)

    async def post(self, request: web.Request) -> web.StreamResponse:
        try:
            body = await request.json()
            camera = body["camera"]
        except (KeyError, TypeError, ValueError):
            return self.json_message("Bad request", HTTPStatus.BAD_REQUEST)
        return await self._change(request, self._hide, camera, {"body": body})

    async def _hide(self, hass, request, camera, ch, searcher, clips, shots, hidden, body):
        a, b, hide = float(body["from"]), float(body["to"]), body["hidden"]
        if not 0 < b - a <= 86400 or not isinstance(hide, bool):
            raise ValueError
        await hidden.change(camera, a, b, hide)
        return self.json({"hidden": hide})
