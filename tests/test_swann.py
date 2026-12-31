"""The add-in in a real Home Assistant, with a pretend recorder."""
from datetime import datetime, timedelta
import io
from unittest.mock import patch

from PIL import Image
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.swann_timeline import _take_snapshots, recorder as rec
from custom_components.swann_timeline.const import DOMAIN
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import PASSWORD, USER

LOGIN = {"host": "127.0.0.1", "username": USER, "password": PASSWORD}
ENTRY = {**LOGIN, "cameras": {"camera.barn": 1, "camera.stable": 3}, "snapshots": True}
ROOT = f"media-source://{DOMAIN}"


@pytest.fixture
async def house(hass, recorder):
    """Home Assistant with the add-in set up, and clips from yesterday."""
    day = (dt_util.now() - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    recorder.clips[1] = [(day + timedelta(hours=9), day + timedelta(hours=9, seconds=38)), (day + timedelta(hours=20), day + timedelta(hours=20, seconds=150))]
    hass.states.async_set("camera.barn", "idle", {"friendly_name": "Barn Barn"})
    assert await async_setup_component(hass, "media_source", {})
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY, title="Swann Recordings")
    entry.add_to_hass(hass)

    async def fetch(self, ch, start, end):
        return b"\0\0\0\x20ftypisom" + f"{ch}:{end - start}".encode()

    with patch.object(rec.Clips, "_fetch", fetch):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry, day.date().isoformat()
        await hass.config_entries.async_unload(entry.entry_id)


async def _ask(client, kind, content=ROOT):
    await client.send_json_auto_id({"type": f"media_source/{kind}_media", "media_content_id": content})
    return await client.receive_json()


# -- setting it up --

async def _start(hass):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})


async def test_setup(hass, recorder):
    flow = await _start(hass)
    assert flow["step_id"] == "user" and flow["data_schema"]({"password": "x"})["host"] == ""   # no address of someone's home in here
    go = lambda data: hass.config_entries.flow.async_configure(flow["flow_id"], data)
    assert (await go({**LOGIN, "password": "wrong"}))["errors"] == {"base": "invalid_auth"}
    assert recorder.logins == 1   # one try per Submit
    step = await go(LOGIN)
    assert step["step_id"] == "cameras" and len(step["data_schema"].schema) == 17
    assert (await go({"snapshots": True}))["errors"] == {"base": "no_cameras"}
    assert (await go({"channel_1": "camera.barn", "channel_2": "camera.barn", "snapshots": True}))["errors"] == {"base": "camera_twice"}
    done = await go({"channel_1": "camera.barn", "channel_3": "camera.stable", "snapshots": True})
    assert done["type"] == "create_entry" and done["data"] == ENTRY
    await hass.async_block_till_done()
    assert (await _start(hass))["reason"] == "single_instance_allowed"


async def test_recorder_not_there(hass, monkeypatch, socket_enabled):
    monkeypatch.setattr("custom_components.swann_timeline.api.PORT", 9)
    flow = await _start(hass)
    assert (await hass.config_entries.flow.async_configure(flow["flow_id"], LOGIN))["errors"] == {"base": "cannot_connect"}


async def test_reconfigure(hass, house):
    entry, _ = house
    flow = await entry.start_reconfigure_flow(hass)
    step = await hass.config_entries.flow.async_configure(flow["flow_id"], LOGIN)
    suggested = {str(k): k.description["suggested_value"] for k in step["data_schema"].schema if str(k).startswith("channel")}
    assert {k: v for k, v in suggested.items() if v} == {"channel_1": "camera.barn", "channel_3": "camera.stable"}
    done = await hass.config_entries.flow.async_configure(flow["flow_id"], {"channel_2": "camera.barn", "snapshots": False})
    await hass.async_block_till_done()
    assert done["reason"] == "reconfigure_successful" and entry.data["cameras"] == {"camera.barn": 2} and entry.data["snapshots"] is False
    assert hass.data[DOMAIN][0] == {"camera.barn": 2}


# -- the media browser --

async def test_browse_and_play(hass, house, hass_ws_client, hass_client):
    _, day = house
    ws = await hass_ws_client(hass)
    top = (await _ask(ws, "browse"))["result"]["children"]
    assert [c["title"] for c in top] == ["Barn", "Stable"]
    days = (await _ask(ws, "browse", f"{ROOT}/camera.barn"))["result"]["children"]
    assert [d["title"] for d in days[:2]] == ["Today", "Yesterday"]
    clips = (await _ask(ws, "browse", f"{ROOT}/camera.barn/{day}"))["result"]["children"]
    assert [c["title"].split(" · ")[1] for c in clips] == ["60 sec (part 1 of 3)", "60 sec (part 2 of 3)", "30 sec (part 3 of 3)", "38 sec"]
    assert clips[-1]["title"] == "9:00:00 AM · 38 sec"
    web = await hass_client()
    for clip in clips:
        found = (await _ask(ws, "resolve", clip["media_content_id"]))["result"]
        answer = await web.get(found["url"])
        assert found["mime_type"] == "video/mp4" and answer.status == 200 and (await answer.read())[4:8] == b"ftyp"
    part = await web.get(found["url"], headers={"Range": "bytes=4-7"})
    assert part.status == 206 and await part.read() == b"ftyp"
    assert not (await _ask(ws, "browse", f"{ROOT}/camera.someone_elses"))["success"]
    assert not (await _ask(ws, "resolve", f"{ROOT}/camera.barn/clip/1/9999"))["success"]


async def test_needs_a_sign_in(hass, house, hass_client_no_auth):
    web = await hass_client_no_auth()
    assert (await web.get(f"/api/{DOMAIN}/recordings?camera=camera.barn&from=1&to=2")).status == 401


async def test_cards_and_hiding(hass, house, hass_client, hass_read_only_access_token, hass_client_no_auth):
    _, day = house
    start = dt_util.as_timestamp(dt_util.start_of_local_day(datetime.fromisoformat(day)))
    web, base = await hass_client(), f"/api/{DOMAIN}"
    lists = f"{base}/recordings?camera=camera.barn&from={start}&to={start + 86400}"
    first, second = (await (await web.get(lists)).json())["clips"]
    assert second["to"] - second["from"] == 150
    at = f"{base}/play?camera=camera.barn&at={first['from'] + 5}"
    playing = await (await web.get(at)).json()
    assert (await web.get(playing["src"])).status == 200
    hide = {"camera": "camera.barn", "from": first["from"], "to": first["to"], "hidden": True}
    guest = {"Authorization": f"Bearer {hass_read_only_access_token}"}
    assert (await (await hass_client_no_auth()).post(f"{base}/hide", json=hide, headers=guest)).status == 403
    assert (await web.post(f"{base}/hide", json=hide)).status == 200
    assert (await (await web.get(lists)).json())["clips"] == [second]
    assert (await web.get(at)).status == 404 and (await web.get(playing["src"])).status == 404
    assert (await web.get(lists.replace("barn", "attic"))).status == 404


# -- snapshots --

async def test_snapshots(hass, house, hass_client, tmp_path):
    from custom_components.swann_timeline.snapshots import Snapshots
    Image.new("RGB", (1920, 1080), (40, 90, 60)).save(jpeg := io.BytesIO(), "JPEG")
    asked = []

    async def picture(camera, wait_for_next_keyframe=False):
        asked.append(camera)
        return jpeg.getvalue()

    shots = Snapshots(tmp_path / "shots")
    with patch("custom_components.swann_timeline.async_get_stream_image", picture), patch("custom_components.swann_timeline.get_camera_from_entity_id", lambda h, e: e):
        await _take_snapshots(hass, ENTRY["cameras"], shots)
        assert asked == ["camera.barn", "camera.stable"] and len(shots.between(1, 0, 9e9)) == len(shots.between(3, 0, 9e9)) == 1
        await _take_snapshots(hass, {}, shots)   # switched off: no pictures are taken
        assert len(asked) == 2
    t = shots.between(1, 0, 9e9)[0]
    assert Image.open(io.BytesIO(shots.read(1, t, True))).size == (640, 360)


# -- the recorder is left alone after a refused login --

def test_refused_login_is_not_repeated():
    tries = []

    class Refusing:
        def login(self):
            tries.append(1)
            raise rec.Refused("no")

    s = rec.Searcher("h", "u", "p", dt_util.UTC)
    s._new = Refusing
    for _ in range(4):
        with pytest.raises(rec.Refused):
            s.day(1, datetime(2026, 1, 2).date())
    assert len(tries) == 1
