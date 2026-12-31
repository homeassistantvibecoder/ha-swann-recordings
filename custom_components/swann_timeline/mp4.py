"""Put the recorder's H.264 frames into an ordinary MP4 (index first), without re-encoding. Stdlib only."""
import re, struct


def _nals(data):
    marks = [(m.start(), m.end()) for m in re.finditer(b"\0\0\1", data)]
    for i, (_, s) in enumerate(marks):
        nal = data[s:marks[i + 1][0] if i + 1 < len(marks) else len(data)]
        nal = nal.rstrip(b"\0")   # the 4th zero of the next start code (a NAL never ends in 0)
        if nal:
            yield nal


class _Bits:
    def __init__(self, b):
        self.v, self.n, self.p = int.from_bytes(b, "big"), len(b) * 8, 0
    def u(self, k):
        self.p += k
        return (self.v >> (self.n - self.p)) & ((1 << k) - 1)
    def ue(self):
        z = 0
        while not self.u(1):
            z += 1
        return (1 << z) - 1 + (self.u(z) if z else 0)
    def se(self):
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


def sps_size(sps):
    b = _Bits(sps.replace(b"\0\0\3", b"\0\0")[1:])
    profile = b.u(8); b.u(16); b.ue()
    chroma = 1
    if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128):
        chroma = b.ue()
        if chroma == 3: b.u(1)
        b.ue(); b.ue(); b.u(1)
        if b.u(1):
            for i in range(8 if chroma != 3 else 12):
                if b.u(1):
                    last = nxt = 8
                    for _ in range(16 if i < 6 else 64):
                        if nxt: nxt = (last + b.se()) % 256
                        last = nxt or last
    b.ue()
    poc = b.ue()
    if poc == 0: b.ue()
    elif poc == 1:
        b.u(1); b.se(); b.se()
        for _ in range(b.ue()): b.se()
    b.ue(); b.u(1)
    w, h = (b.ue() + 1) * 16, b.ue() + 1
    frame = b.u(1)
    h *= 16 * (2 - frame)
    if not frame: b.u(1)
    b.u(1)
    if b.u(1):
        l, r, t, o = b.ue(), b.ue(), b.ue(), b.ue()
        cx, cy = (2 if chroma in (1, 2) else 1), (2 if chroma == 1 else 1) * (2 - frame)
        w -= (l + r) * cx; h -= (t + o) * cy
    return w, h


def _box(kind, *parts):
    body = b"".join(parts)
    return struct.pack(">I4s", len(body) + 8, kind) + body


_full = lambda kind, *p, v=0, f=0: _box(kind, struct.pack(">I", v << 24 | f), *p)
_MATRIX = struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
SCALE = 90000


def build(frames):
    """frames: [(microseconds, Annex B bytes)] -> MP4 bytes. Starts at the first keyframe."""
    sps = pps = None
    samples, keys, times = [], [], []
    for us, data in frames:
        keep, key = [], False
        for nal in _nals(data):
            t = nal[0] & 31
            if t == 7: sps = sps or nal
            elif t == 8: pps = pps or nal
            elif t in (1, 5):
                key |= t == 5
                keep.append(struct.pack(">I", len(nal)) + nal)
        if not keep or not (sps and pps) or (not samples and not key):
            continue
        samples.append(b"".join(keep)); times.append(us)
        if key: keys.append(len(samples))
    if not samples:
        raise ValueError("no video")
    # Durations come from the recorder's own clock; a jump (or one going backwards) counts as a normal frame.
    ticks = [round((b - a) * SCALE / 1e6) if 0 < b - a < 2_000_000 else SCALE // 15 for a, b in zip(times, times[1:])]
    ticks.append(ticks[-1] if ticks else SCALE // 15)
    total = sum(ticks)
    w, h = sps_size(sps)
    stts = []
    for d in ticks:
        if stts and stts[-1][1] == d: stts[-1][0] += 1
        else: stts.append([1, d])
    avcc = _box(b"avcC", bytes([1, sps[1], sps[2], sps[3], 0xFF, 0xE1]), struct.pack(">H", len(sps)), sps, b"\1", struct.pack(">H", len(pps)), pps)
    avc1 = _box(b"avc1", bytes(6), struct.pack(">H", 1), bytes(16), struct.pack(">HHIIIH", w, h, 0x480000, 0x480000, 0, 1), bytes(32), struct.pack(">Hh", 24, -1), avcc)
    ftyp = _box(b"ftyp", b"isom", struct.pack(">I", 512), b"isomiso2avc1mp41")

    def moov(offset):
        stbl = _box(b"stbl",
            _full(b"stsd", struct.pack(">I", 1), avc1),
            _full(b"stts", struct.pack(">I", len(stts)), *(struct.pack(">II", *x) for x in stts)),
            _full(b"stss", struct.pack(f">I{len(keys)}I", len(keys), *keys)),
            _full(b"stsc", struct.pack(">IIII", 1, 1, len(samples), 1)),
            _full(b"stsz", struct.pack(f">II{len(samples)}I", 0, len(samples), *map(len, samples))),
            _full(b"stco", struct.pack(">II", 1, offset)))
        minf = _box(b"minf", _full(b"vmhd", bytes(8), f=1), _box(b"dinf", _full(b"dref", struct.pack(">I", 1), _full(b"url ", f=1))), stbl)
        mdia = _box(b"mdia", _full(b"mdhd", struct.pack(">IIIIHH", 0, 0, SCALE, total, 0x55C4, 0)), _full(b"hdlr", bytes(4), b"vide", bytes(12), b"Video\0"), minf)
        tkhd = _full(b"tkhd", struct.pack(">IIIII", 0, 0, 1, 0, total), bytes(16), _MATRIX, struct.pack(">II", w << 16, h << 16), f=3)
        mvhd = _full(b"mvhd", struct.pack(">IIIIIH", 0, 0, SCALE, total, 0x10000, 0x100), bytes(10), _MATRIX, bytes(24), struct.pack(">I", 2))
        return _box(b"moov", mvhd, _box(b"trak", tkhd, mdia))

    head = len(ftyp) + len(moov(0)) + 8
    size = sum(map(len, samples))
    return b"".join([ftyp, moov(head), struct.pack(">I4s", size + 8, b"mdat"), *samples])
