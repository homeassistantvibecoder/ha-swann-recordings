# Swann Recordings for Home Assistant

Browse and play the recordings on a Swann DVR in Home Assistant's **media browser**. Everything stays on your home network:
no cloud, no extra program, and no port to open.

## What you get

- **Media > Swann Recordings**: a folder per camera, a folder per day, and the clips of that day. On my recorder a clip starts in 2 to 3 seconds.
- **Snapshots** (optional): a picture of each camera every 15 minutes, kept for 7 days, to see the quiet times between clips.
- **Hidden clips**: admins can hide a clip for everyone (through the API below). The recording stays on the recorder.
- **An API** for people who build their own dashboard cards.

It only reads from the recorder. It can't delete recordings or change settings there, and clips are never written to disk.

## Will it work with my recorder?

It has been used with **one** recorder: a Swann **DVR8-4580V**, with 1080p H.264 cameras that record on motion, on Home Assistant 2026.12.

Recorders built on the same RaySharp platform may work too, if their web page is on port 85 and they accept the phone app's
connection on port 9000. H.265 video isn't supported. If you try another model, please open an issue and say how it went.

## Before you start

- Your cameras have to be in Home Assistant already, for example with the **Generic Camera** integration and the recorder's RTSP address.
  This add-in uses them for the names, for who may see what, and for the snapshots.
- You need the recorder's **own** login, not the one of the Swann app.
- The recorder and Home Assistant have to be in the same time zone.

## Install

1. In HACS, open the menu, choose **Custom repositories**, and add `https://github.com/homeassistantvibecoder/ha-swann-recordings` as an **Integration**.
   Or copy `custom_components/swann_timeline` into your `custom_components` folder.
2. Restart Home Assistant.
3. Go to **Settings > Devices & services > Add integration > Swann Recordings**.
4. Enter the recorder's address and login. After a few wrong tries the recorder may lock the account for a while.
5. Pick the Home Assistant camera for each channel of the recorder, and choose whether you want snapshots.

You can change all of this later with **Reconfigure**.

## Good to know

- The login is kept in Home Assistant's own storage, like the login of any other integration.
- Playing a clip needs access to that camera in Home Assistant. The *lists* of clip times aren't checked per camera.
- Longer recordings are handed out a minute at a time. With recording around the clock, that is a long list.
- Snapshots go in Home Assistant's cache folder, which isn't in its backups. They take about 20 MB a day per 1080p camera.
  Removing the integration deletes them, and the list of hidden clips.
- One recorder per Home Assistant.
- Shared as is, by a hobbyist with one of these recorders.

## API for dashboard cards

All of it needs a Home Assistant sign-in that may see the camera. Times are Unix seconds.

| Request | Answer |
|---|---|
| `GET /api/swann_timeline/recordings?camera=&from=&to=` | `{ clips: [{ from, to, kind }], oldest }`, at most 3 days at once |
| `GET /api/swann_timeline/play?camera=&at=` | `{ src, from, to }`: the clip at that time; `src` works for an hour |
| `GET /api/swann_timeline/snapshots?camera=&from=&to=` | `{ every, shots: [t, ...] }` |
| `GET /api/swann_timeline/snapshot/<camera>/<t>/<small or full>` | the picture |
| `POST /api/swann_timeline/hide` with `{ camera, from, to, hidden }` | admins: hide clips, or show them again |
| `DELETE /api/swann_timeline/snapshot/<camera>/<t>/full` | admins: delete a snapshot |

## Tests

`pip install pytest-homeassistant-custom-component pillow`, then `pytest`. They use a pretend recorder.

## Thanks and license

The part that fetches video from the recorder comes from [DVR Bridge](https://github.com/Forcky/dvr-bridge) by Forcky. If you'd rather
have a separate web page for your recorder, look at that project. Built with help from Claude Code.

Licensed under the [AGPL-3.0](LICENSE), like DVR Bridge; see [NOTICE](NOTICE). Not affiliated with or endorsed by Swann or RaySharp.
