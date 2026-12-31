"""Searching the recorder and fetching clips from it. No Home Assistant in here, so it can be tested by itself."""
import asyncio
import calendar
from collections import OrderedDict
from datetime import datetime, timedelta
import threading
import time

from . import mp4
from .api import Refused, Swann
from .const import PART
from .media import MainSession, PlaybackStream

MEDIA_PORT = 9000
KEEP_BYTES = 64 << 20   # finished clips kept in memory ...
KEEP_SECONDS = 600      # ... and for how long
LOCKOUT = 900           # after a refused login, leave the recorder alone this long


def piece(s, e, at):
    """The part of the clip [s, e) that has `at`: at most PART long, without a tiny last one. Whole seconds."""
    a = s + PART * (max(0, at - s) // PART)
    b = min(e, a + PART)
    if e - b < 5:
        b = e
    return int(a), int(b)


class Busy(Exception):
    """Too many clips asked for at once."""


class Searcher:
    """Which clips exist. One shared sign-in; everything here blocks (executor)."""

    def __init__(self, host, user, password, tz):
        self._new = lambda: Swann(host, user, password)
        self._tz, self._lock, self._web, self._blocked = tz, threading.Lock(), None, 0
        self._days, self._first = {}, {}

    def _epoch(self, d, t):
        return datetime.strptime(d + t, "%m/%d/%Y%H:%M:%S").replace(tzinfo=self._tz).timestamp()

    def _search(self, ch, first, last):
        with self._lock:   # one question at a time; the recorder is a small machine
            if time.time() < self._blocked:
                raise Refused("waiting after a refused login")
            for _ in range(2):
                if not self._web:
                    web = self._new()
                    try:
                        web.login()
                    except Refused:
                        self._blocked = time.time() + LOCKOUT
                        raise
                    self._web = web
                if (got := self._web.search(ch, first, last)) is not None:
                    return got
                self._web = None   # the sign-in ran out: once more with a new one
            raise OSError("the recorder's search failed")

    def day(self, ch, d):
        """[(from, to)] in Unix seconds for one house day, oldest first."""
        hit = self._days.get((ch, d))
        if hit and time.time() - hit[0] < (20 if d >= datetime.now(self._tz).date() else 1800):
            return hit[1]
        clips = sorted({(self._epoch(x["start_date"], x["start_time"]), self._epoch(x["end_date"], x["end_time"]))
                        for x in self._search(ch, d, d)})
        clips = [c for c in clips if c[1] > c[0]]
        if len(self._days) > 200:
            self._days.clear()
        self._days[(ch, d)] = (time.time(), clips)
        return clips

    def between(self, ch, a, b):
        d, last, out = datetime.fromtimestamp(a, self._tz).date(), datetime.fromtimestamp(b - 1, self._tz).date(), []
        while d <= last:
            out += [c for c in self.day(ch, d) if a <= c[0] < b]
            d += timedelta(days=1)
        return out

    def at(self, ch, t):
        """The clip playing at `t`, or the next one that day."""
        d = datetime.fromtimestamp(t, self._tz).date()
        near = self.day(ch, d - timedelta(days=1))[-1:] + self.day(ch, d)   # one may run past midnight
        return next((c for c in near if c[1] > t), None)

    def known_oldest(self, ch):
        """(start of the oldest clip or None, whether it is time to look it up again)."""
        at, found = self._first.get(ch, (0, None))
        return found, time.time() - at > 6 * 3600

    def oldest(self, ch):
        """Look up the oldest clip, a month at a time (a few seconds)."""
        self._first[ch] = (time.time(), self._first.get(ch, (0, None))[1])   # so only one lookup runs
        m, found = datetime.now(self._tz).date().replace(day=1), None
        for back in range(36):
            got = self._search(ch, m, m.replace(day=calendar.monthrange(m.year, m.month)[1]))
            if got:
                found = min(self._epoch(x["start_date"], x["start_time"]) for x in got)
            elif back:   # this month may still be empty
                break
            m = (m - timedelta(days=1)).replace(day=1)
        self._first[ch] = (time.time(), found)
        return found

    def close(self):
        with self._lock:
            if self._web:
                self._web.logout()
                self._web = None


class Clips:
    """Fetches clips as MP4, at most two at once and each only once. Runs on its own thread, so unpacking a
    20 MB clip doesn't hold up Home Assistant's event loop."""

    def __init__(self, host, user, password, tz):
        self._host, self._login, self._tz = host, (user, password), tz
        self._lock, self._items, self._main = threading.Lock(), OrderedDict(), None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="swann_timeline", daemon=True)
        self._thread.start()

    def _run(self):
        asyncio.set_event_loop(self._loop)
        self._slots = asyncio.Semaphore(2)
        self._loop.run_forever()
        self._loop.close()

    def get(self, ch, start, end):
        """A concurrent future with the MP4 bytes."""
        key = (ch, start, end)
        with self._lock:
            f = self._items.get(key)
            if f and not (f.done() and (f.cancelled() or f.exception())):
                self._items.move_to_end(key)
                return f
            if sum(not x.done() for x in self._items.values()) >= 6:
                raise Busy
            f = self._items[key] = asyncio.run_coroutine_threadsafe(self._fetch(*key), self._loop)
        f.add_done_callback(lambda f: self._loop.call_soon_threadsafe(self._finished, key, f))
        return f

    def _finished(self, key, f):
        if f.cancelled() or f.exception():
            return self._drop(key, f)
        self._loop.call_later(KEEP_SECONDS, self._drop, key, f)
        with self._lock:
            done = [(k, len(x.result())) for k, x in self._items.items() if x.done() and not x.cancelled() and not x.exception()]
            total = sum(n for _, n in done)
            for k, n in done[:-1]:
                if total <= KEEP_BYTES:
                    break
                del self._items[k]
                total -= n

    def _drop(self, key, f):
        with self._lock:
            if self._items.get(key) is f:
                del self._items[key]

    async def _fetch(self, ch, start, end):
        async with self._slots:
            if not self._main:
                self._main = MainSession(self._host, MEDIA_PORT, *self._login, idle_close=60, auth_lockout=LOCKOUT)
            local = lambda t: datetime.fromtimestamp(t, self._tz).replace(tzinfo=None)
            sid = await self._main.acquire()
            try:
                stream = await PlaybackStream.open(self._host, MEDIA_PORT, sid, ch - 1, local(start), local(end), lambda _: None)
                try:
                    async with asyncio.timeout(60):
                        frames = [(f.ts_us, f.data) async for f in stream.frames()]
                finally:
                    await stream.aclose()
            finally:
                self._main.release()
            return mp4.build(frames)

    def close(self):
        """Hang up and stop the thread (blocking)."""
        async def bye():
            if self._main:
                await self._main.close()
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        try:
            asyncio.run_coroutine_threadsafe(bye(), self._loop).result(10)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(5)
