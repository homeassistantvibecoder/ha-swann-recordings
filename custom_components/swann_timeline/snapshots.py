"""Snapshots of the quiet times between clips: small files in one folder. No Home Assistant in here."""
import io
import os
from pathlib import Path
import shutil

try:
    from PIL import Image
except ImportError:   # then the timeline gets the full-size pictures
    Image = None

SMALL = (640, 360)


class Snapshots:
    """<folder>/<channel>/<unix seconds>.jpg, and a small copy <seconds>s.jpg for scrolling. Everything blocks (executor)."""

    def __init__(self, folder):
        self._folder = Path(folder)

    def _path(self, ch, t, small=False):
        return self._folder / str(int(ch)) / f"{int(t)}{'s' if small else ''}.jpg"

    def save(self, ch, t, jpeg):
        small = None
        if Image:
            with Image.open(io.BytesIO(jpeg)) as im:   # also refuses a broken picture
                im.draft("RGB", SMALL)
                im = im.convert("RGB")
                im.thumbnail(SMALL)
                im.save(out := io.BytesIO(), "JPEG", quality=70)
                small = out.getvalue()
        self._path(ch, t).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        for path, data in ((self._path(ch, t, True), small), (self._path(ch, t), jpeg)):   # the full one last: it is the one listed
            if data:
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.chmod(0o600)
                os.replace(tmp, path)

    def between(self, ch, a, b):
        """Unix seconds of the snapshots in [a, b), oldest first."""
        try:
            names = os.listdir(self._folder / str(int(ch)))
        except FileNotFoundError:
            return []
        return sorted(t for n in names if n[:-4].isdigit() and n.endswith(".jpg") and a <= (t := int(n[:-4])) < b)

    def read(self, ch, t, small):
        """The picture's bytes, or None."""
        for path in ((self._path(ch, t, True),) if small else ()) + (self._path(ch, t),):
            try:
                return path.read_bytes()
            except FileNotFoundError:
                pass
        return None

    def delete(self, ch, t):
        for small in (False, True):
            self._path(ch, t, small).unlink(missing_ok=True)

    def prune(self, before):
        """Delete snapshots older than `before`, and anything half written."""
        for path in self._folder.glob("*/*"):
            t = path.stem.removesuffix("s")
            if path.suffix == ".tmp" or (path.suffix == ".jpg" and t.isdigit() and int(t) < before):
                path.unlink(missing_ok=True)

    def close(self):
        """Nothing to stop."""

    def delete_all(self):
        shutil.rmtree(self._folder, ignore_errors=True)
