"""HOM3 Music: read the tags inside your own audio files. ASCII-only.

Standard library only. Reads just enough of a file to name it: title,
artist, album, album artist, track and disc number, year, genre, duration
in seconds, and whether a cover picture is embedded. The picture itself is
read only when asked for (read_cover). Formats:
  MP3   ID3v2.2 / 2.3 / 2.4 and ID3v1; duration from the Xing/Info or VBRI
        header, else from the bit rate
  FLAC  STREAMINFO, Vorbis comments, PICTURE (an ID3 tag in front is skipped)
  Ogg   Vorbis and Opus (comments, METADATA_BLOCK_PICTURE, duration from the
        last page)
  MP4   .m4a / .mp4 audio: ilst items, mvhd duration, covr
  WAV   RIFF fmt/data duration, LIST INFO, an embedded id3 chunk
  AAC   raw .aac: an ID3 tag only
A damaged or unknown file never raises: what can be read is returned, and
the file name fills the gaps (guess_from_name).
"""
from __future__ import annotations

import base64
import io
import os
import re
import struct

AUDIO_TYPES = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".weba": "audio/webm",
}

MAX_TAG_BYTES = 16 * 1024 * 1024      # an ID3 tag read whole (unsynchronised tags)
MAX_COVER_BYTES = 8 * 1024 * 1024     # a cover larger than this is ignored
_FIELDS = ("title", "artist", "album", "albumartist", "track", "disc",
           "year", "genre", "duration", "cover")

GENRES = (
    "Blues", "Classic Rock", "Country", "Dance", "Disco", "Funk", "Grunge",
    "Hip-Hop", "Jazz", "Metal", "New Age", "Oldies", "Other", "Pop", "R&B",
    "Rap", "Reggae", "Rock", "Techno", "Industrial", "Alternative", "Ska",
    "Death Metal", "Pranks", "Soundtrack", "Euro-Techno", "Ambient",
    "Trip-Hop", "Vocal", "Jazz+Funk", "Fusion", "Trance", "Classical",
    "Instrumental", "Acid", "House", "Game", "Sound Clip", "Gospel", "Noise",
    "AlternRock", "Bass", "Soul", "Punk", "Space", "Meditative",
    "Instrumental Pop", "Instrumental Rock", "Ethnic", "Gothic", "Darkwave",
    "Techno-Industrial", "Electronic", "Pop-Folk", "Eurodance", "Dream",
    "Southern Rock", "Comedy", "Cult", "Gangsta", "Top 40", "Christian Rap",
    "Pop/Funk", "Jungle", "Native American", "Cabaret", "New Wave",
    "Psychedelic", "Rave", "Showtunes", "Trailer", "Lo-Fi", "Tribal",
    "Acid Punk", "Acid Jazz", "Polka", "Retro", "Musical", "Rock & Roll",
    "Hard Rock",
)


def empty() -> dict:
    return {"title": None, "artist": None, "album": None, "albumartist": None,
            "track": None, "disc": None, "year": None, "genre": None,
            "duration": None, "cover": False}


# --------------------------------------------------------------- helpers
def _clean(s) -> str | None:
    if s is None:
        return None
    if isinstance(s, bytes):
        s = s.decode("latin-1", "replace")
    s = s.replace("\x00", " ")
    s = "".join(ch for ch in s if ch >= " " or ch == "\t").strip()
    return s[:300] or None


def _num(s) -> int | None:
    """'3', '03/12', '3 of 12' -> 3."""
    if s is None:
        return None
    m = re.match(r"\s*(\d{1,4})", str(s))
    return int(m.group(1)) if m else None


def _year(s) -> int | None:
    m = re.search(r"(1[89]\d\d|20\d\d|21\d\d)", str(s or ""))
    return int(m.group(1)) if m else None


def _genre(s) -> str | None:
    s = _clean(s)
    if not s:
        return None
    m = re.fullmatch(r"\((\d{1,3})\)(.*)", s)
    if m:
        rest = m.group(2).strip()
        n = int(m.group(1))
        return rest or (GENRES[n] if n < len(GENRES) else None)
    if s.isdigit() and int(s) < len(GENRES):
        return GENRES[int(s)]
    return s


def _merge(base: dict, more: dict) -> dict:
    for k in _FIELDS:
        if base.get(k) in (None, "", False) and more.get(k) not in (None, ""):
            base[k] = more[k]
    return base


def _syncsafe(b: bytes) -> int:
    return (b[0] << 21) | (b[1] << 14) | (b[2] << 7) | b[3]


def _deunsync(b: bytes) -> bytes:
    return b.replace(b"\xff\x00", b"\xff")


def _sniff_mime(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _pic(data: bytes) -> tuple | None:
    if not data or len(data) > MAX_COVER_BYTES:
        return None
    mime = _sniff_mime(data)
    return (data, mime) if mime else None


# ------------------------------------------------------------------ ID3v2
def _id3_text(payload: bytes) -> str | None:
    if not payload:
        return None
    enc, body = payload[0], payload[1:]
    try:
        if enc == 0:
            s = body.decode("latin-1")
        elif enc == 1:
            s = body.decode("utf-16")
        elif enc == 2:
            s = body.decode("utf-16-be")
        elif enc == 3:
            s = body.decode("utf-8", "replace")
        else:
            s = payload.decode("latin-1")
    except (UnicodeDecodeError, ValueError):
        s = body.decode("latin-1", "replace")
    parts = [p for p in s.split("\x00") if p.strip()]
    return _clean(" / ".join(parts)) if parts else None


def _id3_picture(fid: str, payload: bytes) -> tuple | None:
    """APIC (v2.3/2.4) or PIC (v2.2) -> (picture type, image bytes)."""
    if len(payload) < 4:
        return None
    enc = payload[0]
    if fid == "PIC":
        i = 4                                   # enc, 3-byte format
    else:
        z = payload.find(b"\x00", 1)            # mime, latin-1
        if z < 0:
            return None
        i = z + 1
    ptype = payload[i] if i < len(payload) else 0
    i += 1
    if enc in (1, 2):                            # UTF-16 description: \x00\x00
        j = i
        while j + 1 < len(payload):
            if payload[j] == 0 and payload[j + 1] == 0:
                break
            j += 2
        i = j + 2
    else:
        z = payload.find(b"\x00", i)
        i = (z + 1) if z >= 0 else len(payload)
    return ptype, payload[i:]


_ID3_MAP = {
    "TIT2": "title", "TT2": "title",
    "TPE1": "artist", "TP1": "artist",
    "TALB": "album", "TAL": "album",
    "TPE2": "albumartist", "TP2": "albumartist",
    "TRCK": "track", "TRK": "track",
    "TPOS": "disc", "TPA": "disc",
    "TYER": "year", "TYE": "year", "TDRC": "year", "TDOR": "year",
    "TCON": "genre", "TCO": "genre",
}


def _id3v2(f, want_cover=False, lyrics=None):
    """Returns (tags, tag_end_offset, cover) for an ID3v2 tag at the file's
    current position, or (None, start, None) when there is none. lyrics: a
    list that takes the words of each lyrics frame (USLT), when given."""
    start = f.tell()
    h = f.read(10)
    if len(h) < 10 or h[:3] != b"ID3" or h[3] not in (2, 3, 4):
        f.seek(start)
        return None, start, None
    ver, flags = h[3], h[5]
    size = _syncsafe(h[6:10])
    end = start + 10 + size + (10 if (ver == 4 and flags & 0x10) else 0)
    tags = empty()
    covers = []
    if flags & 0x80 and ver < 4:                 # whole-tag unsynchronisation
        body = _deunsync(f.read(min(size, MAX_TAG_BYTES)))
        src, base = io.BytesIO(body), 0
        limit = len(body)
    else:
        src, base, limit = f, start + 10, size
    pos = 0
    if flags & 0x40:                             # extended header
        src.seek(base + pos)
        eh = src.read(4)
        if len(eh) == 4:
            pos += (_syncsafe(eh) if ver == 4 else struct.unpack(">I", eh)[0] + 4)
    hlen = 6 if ver == 2 else 10
    while pos + hlen <= limit:
        src.seek(base + pos)
        fh = src.read(hlen)
        if len(fh) < hlen or fh[0] == 0:
            break
        if ver == 2:
            fid = fh[:3].decode("latin-1", "replace")
            fsize = (fh[3] << 16) | (fh[4] << 8) | fh[5]
            fflags = 0
        else:
            fid = fh[:4].decode("latin-1", "replace")
            raw = fh[4:8]
            if ver == 4 and not any(b & 0x80 for b in raw):
                fsize = _syncsafe(raw)
            else:
                fsize = struct.unpack(">I", raw)[0]
            fflags = fh[9]
        if not re.fullmatch(r"[A-Z0-9]{3,4}", fid) or fsize <= 0 or pos + hlen + fsize > limit:
            break
        pos += hlen
        is_pic = fid in ("APIC", "PIC")
        is_lyr = lyrics is not None and fid in ("USLT", "ULT")
        if fid in _ID3_MAP or (is_pic and want_cover) or is_lyr:
            src.seek(base + pos)
            payload = src.read(min(fsize, MAX_TAG_BYTES))
            if ver == 4:
                if fflags & 0x01:                # data length indicator
                    payload = payload[4:]
                if fflags & 0x02:                # frame unsynchronisation
                    payload = _deunsync(payload)
                if fflags & 0x0C:                # compressed / encrypted: skip
                    payload = b""
            if is_pic:
                p = _id3_picture(fid, payload)
                if p:
                    covers.append(p)
            elif is_lyr:
                words = _id3_lyrics(payload)
                if words:
                    lyrics.append(words)
            else:
                key = _ID3_MAP[fid]
                val = _id3_text(payload)
                if val and tags.get(key) is None:
                    tags[key] = val
        if is_pic:
            tags["cover"] = True
        pos += fsize
    tags["track"] = _num(tags["track"])
    tags["disc"] = _num(tags["disc"])
    tags["year"] = _year(tags["year"])
    tags["genre"] = _genre(tags["genre"])
    cover = None
    if covers:
        front = [c for c in covers if c[0] == 3] or covers
        cover = _pic(front[0][1])
    f.seek(end)
    return tags, end, cover


def _id3v1(f, size: int) -> dict:
    if size < 128:
        return {}
    f.seek(size - 128)
    b = f.read(128)
    if b[:3] != b"TAG":
        return {}
    t = empty()
    t["title"] = _clean(b[3:33])
    t["artist"] = _clean(b[33:63])
    t["album"] = _clean(b[63:93])
    t["year"] = _year(b[93:97].decode("latin-1", "replace"))
    if b[125] == 0 and b[126] != 0:
        t["track"] = b[126]
    if b[127] < len(GENRES):
        t["genre"] = GENRES[b[127]]
    return t


# ------------------------------------------------------------------- MP3
_BR = {
    (1, 1): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (1, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (1, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (2, 1): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (2, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_SR = {1: (44100, 48000, 32000), 2: (22050, 24000, 16000), 25: (11025, 12000, 8000)}


def _mp3_duration(f, audio_start: int, size: int, has_v1: bool) -> float | None:
    f.seek(audio_start)
    buf = f.read(65536)
    i = 0
    while i + 4 <= len(buf):
        if buf[i] == 0xFF and (buf[i + 1] & 0xE0) == 0xE0:
            b1, b2, b3 = buf[i + 1], buf[i + 2], buf[i + 3]
            vbits, lbits = (b1 >> 3) & 3, (b1 >> 1) & 3
            bri, sri = (b2 >> 4) & 15, (b2 >> 2) & 3
            if vbits != 1 and lbits != 0 and bri not in (0, 15) and sri != 3:
                ver = {3: 1, 2: 2, 0: 25}[vbits]
                layer = 4 - lbits
                rate = _SR[ver][sri]
                table = _BR[(1, layer)] if ver == 1 else _BR[(2, 1 if layer == 1 else 2)]
                kbps = table[bri]
                spf = 384 if layer == 1 else (1152 if (layer == 2 or ver == 1) else 576)
                mono = ((b3 >> 6) & 3) == 3
                side = (17 if mono else 32) if ver == 1 else (9 if mono else 17)
                x = i + 4 + side
                frames = None
                if buf[x:x + 4] in (b"Xing", b"Info") and len(buf) >= x + 12:
                    fl = struct.unpack(">I", buf[x + 4:x + 8])[0]
                    if fl & 1:
                        frames = struct.unpack(">I", buf[x + 8:x + 12])[0]
                elif buf[i + 36:i + 40] == b"VBRI" and len(buf) >= i + 54:
                    frames = struct.unpack(">I", buf[i + 50:i + 54])[0]
                if frames:
                    return round(frames * spf / float(rate), 2)
                if kbps:
                    audio = size - (audio_start + i) - (128 if has_v1 else 0)
                    return round(max(audio, 0) * 8 / (kbps * 1000.0), 2)
                return None
        i += 1
    return None


def _read_mp3(f, size: int, want_cover: bool):
    f.seek(0)
    tags, end, cover = _id3v2(f, want_cover)
    tags = tags or empty()
    v1 = _id3v1(f, size)
    _merge(tags, v1)
    tags["duration"] = _mp3_duration(f, end, size, bool(v1))
    return tags, cover


def _read_aac(f, size: int, want_cover: bool):
    f.seek(0)
    tags, end, cover = _id3v2(f, want_cover)
    return (tags or empty()), cover


# ----------------------------------------------------------- Vorbis comments
_VC_MAP = {"TITLE": "title", "ARTIST": "artist", "ALBUM": "album",
           "ALBUMARTIST": "albumartist", "ALBUM ARTIST": "albumartist",
           "TRACKNUMBER": "track", "DISCNUMBER": "disc", "DATE": "year",
           "YEAR": "year", "GENRE": "genre"}


def _flac_picture_block(b: bytes) -> tuple | None:
    try:
        ptype = struct.unpack(">I", b[0:4])[0]
        ml = struct.unpack(">I", b[4:8])[0]
        i = 8 + ml
        dl = struct.unpack(">I", b[i:i + 4])[0]
        i += 4 + dl + 16
        n = struct.unpack(">I", b[i:i + 4])[0]
        return ptype, b[i + 4:i + 4 + n]
    except (struct.error, IndexError):
        return None


def _vorbis_comments(b: bytes, want_cover: bool):
    tags = empty()
    covers = []
    try:
        vl = struct.unpack("<I", b[0:4])[0]
        i = 4 + vl
        n = struct.unpack("<I", b[i:i + 4])[0]
        i += 4
        for _ in range(min(n, 4096)):
            ln = struct.unpack("<I", b[i:i + 4])[0]
            i += 4
            item = b[i:i + ln]
            i += ln
            k, _sep, v = item.partition(b"=")
            key = k.decode("ascii", "replace").upper()
            if key == "METADATA_BLOCK_PICTURE":
                tags["cover"] = True
                if want_cover:
                    try:
                        p = _flac_picture_block(base64.b64decode(v))
                    except (ValueError, TypeError):
                        p = None
                    if p:
                        covers.append(p)
                continue
            if key in ("COVERART",):
                tags["cover"] = True
                continue
            field = _VC_MAP.get(key)
            if field and tags.get(field) is None:
                tags[field] = _clean(v.decode("utf-8", "replace"))
    except (struct.error, IndexError):
        pass
    tags["track"] = _num(tags["track"])
    tags["disc"] = _num(tags["disc"])
    tags["year"] = _year(tags["year"])
    tags["genre"] = _genre(tags["genre"])
    cover = None
    if covers:
        front = [c for c in covers if c[0] == 3] or covers
        cover = _pic(front[0][1])
    return tags, cover


# ------------------------------------------------------------------- FLAC
def _read_flac(f, size: int, want_cover: bool):
    f.seek(0)
    pre, end, pre_cover = _id3v2(f, want_cover)
    f.seek(end)
    if f.read(4) != b"fLaC":
        return (pre or empty()), pre_cover
    tags = empty()
    covers = []
    duration = None
    while True:
        h = f.read(4)
        if len(h) < 4:
            break
        last, btype = h[0] & 0x80, h[0] & 0x7F
        blen = (h[1] << 16) | (h[2] << 8) | h[3]
        here = f.tell()
        if btype == 0 and blen >= 18:
            si = f.read(blen)
            b = si[10:18]
            rate = (b[0] << 12) | (b[1] << 4) | (b[2] >> 4)
            total = ((b[3] & 0x0F) << 32) | struct.unpack(">I", b[4:8])[0]
            if rate and total:
                duration = round(total / float(rate), 2)
        elif btype == 4:
            vc, _c = _vorbis_comments(f.read(min(blen, MAX_TAG_BYTES)), False)
            _merge(tags, vc)
        elif btype == 6:
            tags["cover"] = True
            if want_cover and blen <= MAX_COVER_BYTES + 4096:
                p = _flac_picture_block(f.read(blen))
                if p:
                    covers.append(p)
        f.seek(here + blen)
        if last or blen < 0:
            break
    tags["duration"] = duration
    if pre:
        _merge(tags, pre)
    cover = None
    if covers:
        front = [c for c in covers if c[0] == 3] or covers
        cover = _pic(front[0][1])
    return tags, (cover or pre_cover)


# -------------------------------------------------------------------- Ogg
def _ogg_packets(f, limit: int):
    """First three packets of the first logical stream (bounded read)."""
    f.seek(0)
    packets, cur, serial, read = [], b"", None, 0
    while len(packets) < 3 and read < limit:
        h = f.read(27)
        if len(h) < 27 or h[:4] != b"OggS":
            break
        nseg = h[26]
        segs = f.read(nseg)
        body = f.read(sum(segs))
        read += 27 + nseg + len(body)
        sn = struct.unpack("<I", h[14:18])[0]
        if serial is None:
            serial = sn
        if sn != serial:
            continue
        i = 0
        for s in segs:
            cur += body[i:i + s]
            i += s
            if s < 255:
                packets.append(cur)
                cur = b""
                if len(packets) >= 3:
                    break
    return packets, serial


def _ogg_last_granule(f, size: int, serial) -> int | None:
    span = min(size, 256 * 1024)
    f.seek(size - span)
    buf = f.read(span)
    j = len(buf)
    while True:
        j = buf.rfind(b"OggS", 0, j)
        if j < 0 or j + 27 > len(buf):
            return None
        g = struct.unpack("<q", buf[j + 6:j + 14])[0]
        sn = struct.unpack("<I", buf[j + 14:j + 18])[0]
        if (serial is None or sn == serial) and g > 0:
            return g


def _read_ogg(f, size: int, want_cover: bool):
    packets, serial = _ogg_packets(f, 4 * 1024 * 1024)
    tags, cover = empty(), None
    if not packets:
        return tags, None
    ident = packets[0]
    rate, preskip, opus = None, 0, False
    if ident[:7] == b"\x01vorbis" and len(ident) >= 16:
        rate = struct.unpack("<I", ident[12:16])[0]
    elif ident[:8] == b"OpusHead" and len(ident) >= 12:
        opus, rate = True, 48000
        preskip = struct.unpack("<H", ident[10:12])[0]
    if len(packets) > 1:
        c = packets[1]
        if c[:7] == b"\x03vorbis":
            tags, cover = _vorbis_comments(c[7:], want_cover)
        elif c[:8] == b"OpusTags":
            tags, cover = _vorbis_comments(c[8:], want_cover)
    g = _ogg_last_granule(f, size, serial)
    if rate and g:
        tags["duration"] = round(max(g - (preskip if opus else 0), 0) / float(rate), 2)
    return tags, cover


# -------------------------------------------------------------------- MP4
_MP4_CONTAINERS = {b"moov", b"udta", b"ilst", b"trak", b"mdia"}
_MP4_TEXT = {b"\xa9nam": "title", b"\xa9ART": "artist", b"\xa9alb": "album",
             b"aART": "albumartist", b"\xa9day": "year", b"\xa9gen": "genre"}


def _atoms(f, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        h = f.read(8)
        if len(h) < 8:
            return
        size, kind = struct.unpack(">I", h[:4])[0], h[4:8]
        hdr = 8
        if size == 1:
            ext = f.read(8)
            if len(ext) < 8:
                return
            size, hdr = struct.unpack(">Q", ext)[0], 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            return
        yield kind, pos + hdr, pos + size
        pos += size


def _mp4_data(f, start: int, end: int) -> tuple:
    """(type code, payload) of the first 'data' atom inside an ilst item."""
    for kind, s, e in _atoms(f, start, end):
        if kind == b"data" and e - s >= 8:
            f.seek(s)
            head = f.read(8)
            code = struct.unpack(">I", head[:4])[0] & 0xFFFFFF
            return code, s + 8, e
    return None, 0, 0


def _read_mp4(f, size: int, want_cover: bool):
    tags = empty()
    cover = None

    def walk(start, end, depth):
        nonlocal cover
        for kind, s, e in _atoms(f, start, end):
            if kind == b"mvhd":
                f.seek(s)
                b = f.read(32)
                if b and b[0] == 1 and len(b) >= 32:
                    scale = struct.unpack(">I", b[20:24])[0]
                    dur = struct.unpack(">Q", b[24:32])[0]
                elif len(b) >= 20:
                    scale = struct.unpack(">I", b[12:16])[0]
                    dur = struct.unpack(">I", b[16:20])[0]
                else:
                    scale = dur = 0
                if scale:
                    tags["duration"] = round(dur / float(scale), 2)
            elif kind == b"meta":
                walk(s + 4, e, depth + 1)          # full box: version + flags
            elif kind in _MP4_CONTAINERS and depth < 6:
                walk(s, e, depth + 1)
            elif kind in _MP4_TEXT:
                code, ds, de = _mp4_data(f, s, e)
                if code is not None and de - ds <= 4096:
                    f.seek(ds)
                    key = _MP4_TEXT[kind]
                    if tags.get(key) is None:
                        tags[key] = _clean(f.read(de - ds).decode("utf-8", "replace"))
            elif kind in (b"trkn", b"disk"):
                code, ds, de = _mp4_data(f, s, e)
                if code is not None and de - ds >= 4:
                    f.seek(ds)
                    b = f.read(de - ds)
                    n = struct.unpack(">H", b[2:4])[0]
                    tags["track" if kind == b"trkn" else "disc"] = n or None
            elif kind == b"gnre":
                code, ds, de = _mp4_data(f, s, e)
                if code is not None and de - ds >= 2:
                    f.seek(ds)
                    n = struct.unpack(">H", f.read(2))[0] - 1
                    if 0 <= n < len(GENRES) and tags["genre"] is None:
                        tags["genre"] = GENRES[n]
            elif kind == b"covr":
                tags["cover"] = True
                if want_cover and cover is None:
                    code, ds, de = _mp4_data(f, s, e)
                    if code is not None and de - ds <= MAX_COVER_BYTES:
                        f.seek(ds)
                        cover = _pic(f.read(de - ds))

    walk(0, size, 0)
    tags["year"] = _year(tags["year"])
    tags["genre"] = _genre(tags["genre"])
    return tags, cover


# -------------------------------------------------------------------- WAV
_INFO = {b"INAM": "title", b"IART": "artist", b"IPRD": "album",
         b"ICRD": "year", b"IGNR": "genre", b"ITRK": "track", b"IPRT": "track"}


def _read_wav(f, size: int, want_cover: bool):
    tags, cover = empty(), None
    f.seek(0)
    h = f.read(12)
    if h[:4] != b"RIFF" or h[8:12] != b"WAVE":
        return tags, None
    byte_rate, data_size = None, None
    pos = 12
    while pos + 8 <= size:
        f.seek(pos)
        ch = f.read(8)
        if len(ch) < 8:
            break
        cid, clen = ch[:4], struct.unpack("<I", ch[4:8])[0]
        if cid == b"fmt " and clen >= 16:
            fmt = f.read(16)
            byte_rate = struct.unpack("<I", fmt[8:12])[0]
        elif cid == b"data":
            data_size = min(clen, size - pos - 8)
        elif cid == b"LIST" and clen >= 4 and clen <= 1024 * 1024:
            body = f.read(clen)
            if body[:4] == b"INFO":
                i = 4
                while i + 8 <= len(body):
                    sid, sl = body[i:i + 4], struct.unpack("<I", body[i + 4:i + 8])[0]
                    val = body[i + 8:i + 8 + sl]
                    key = _INFO.get(sid)
                    if key and tags.get(key) is None:
                        tags[key] = _clean(val.split(b"\x00")[0].decode("utf-8", "replace"))
                    i += 8 + sl + (sl & 1)
        elif cid in (b"id3 ", b"ID3 ") and clen <= MAX_TAG_BYTES:
            blob = io.BytesIO(f.read(clen))
            t, _e, c = _id3v2(blob, want_cover)
            if t:
                _merge(tags, t)
                cover = cover or c
        pos += 8 + clen + (clen & 1)
    if byte_rate and data_size:
        tags["duration"] = round(data_size / float(byte_rate), 2)
    tags["track"] = _num(tags["track"])
    tags["year"] = _year(tags["year"])
    tags["genre"] = _genre(tags["genre"])
    return tags, cover


# --------------------------------------------------------------- dispatch
_READERS = {".mp3": _read_mp3, ".flac": _read_flac, ".ogg": _read_ogg,
            ".oga": _read_ogg, ".opus": _read_ogg, ".m4a": _read_mp4,
            ".mp4": _read_mp4, ".wav": _read_wav, ".aac": _read_aac}


def _read(path, want_cover: bool):
    ext = os.path.splitext(str(path))[1].lower()
    reader = _READERS.get(ext)
    if reader is None:
        return empty(), None
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            return reader(f, size, want_cover)
    except Exception:          # a damaged file must never stop a scan
        return empty(), None


def read_tags(path) -> dict:
    tags, _cover = _read(path, False)
    out = empty()
    _merge(out, tags)
    out["cover"] = bool(tags.get("cover"))
    return out


def read_cover(path) -> tuple | None:
    """(bytes, mime) of the embedded picture, front cover first, or None."""
    _tags, cover = _read(path, True)
    return cover


# ----------------------------------------------------------------- lyrics
MAX_LYRICS_CHARS = 100000
_VC_LYRICS = ("LYRICS", "UNSYNCEDLYRICS", "UNSYNCED LYRICS", "SYNCEDLYRICS")


def lyrics_text(s) -> str | None:
    """Words as plain text: one kind of line end, no control characters."""
    if not s:
        return None
    s = str(s).replace("\r\n", "\n").replace("\r", "\n")
    s = "".join(ch for ch in s if ch == "\n" or ch == "\t" or (ch >= " " and ch != "\x7f"))
    s = s.strip("\n")
    return s[:MAX_LYRICS_CHARS] if s.strip() else None


def _id3_lyrics(payload: bytes) -> str | None:
    """A USLT frame: text encoding, a 3-letter language, a description that
    ends at a terminator, then the words."""
    if len(payload) < 5:
        return None
    enc, body = payload[0], payload[4:]
    if enc in (1, 2):
        i = 0
        while i + 1 < len(body) and not (body[i] == 0 and body[i + 1] == 0):
            i += 2
        words = body[i + 2:]
    else:
        i = body.find(b"\x00")
        words = body[i + 1:] if i >= 0 else body
    try:
        if enc == 0:
            s = words.decode("latin-1")
        elif enc == 1:
            s = words.decode("utf-16")
        elif enc == 2:
            s = words.decode("utf-16-be")
        else:
            s = words.decode("utf-8", "replace")
    except (UnicodeDecodeError, ValueError):
        s = words.decode("latin-1", "replace")
    return lyrics_text(s.replace("\x00", ""))


def _vc_lyrics(b: bytes) -> str | None:
    try:
        vl = struct.unpack("<I", b[0:4])[0]
        i = 4 + vl
        n = struct.unpack("<I", b[i:i + 4])[0]
        i += 4
        for _ in range(min(n, 4096)):
            ln = struct.unpack("<I", b[i:i + 4])[0]
            i += 4
            item = b[i:i + ln]
            i += ln
            k, _sep, v = item.partition(b"=")
            if k.decode("ascii", "replace").upper() in _VC_LYRICS:
                words = lyrics_text(v.decode("utf-8", "replace"))
                if words:
                    return words
    except (struct.error, IndexError):
        pass
    return None


def _mp4_lyrics(f, size: int) -> str | None:
    found = []

    def walk(start, end, depth):
        for kind, s, e in _atoms(f, start, end):
            if found:
                return
            if kind == b"meta":
                walk(s + 4, e, depth + 1)
            elif kind in _MP4_CONTAINERS and depth < 6:
                walk(s, e, depth + 1)
            elif kind == b"\xa9lyr":
                code, ds, de = _mp4_data(f, s, e)
                if code is not None and 0 < de - ds <= 1024 * 1024:
                    f.seek(ds)
                    words = lyrics_text(f.read(de - ds).decode("utf-8", "replace"))
                    if words:
                        found.append(words)

    walk(0, size, 0)
    return found[0] if found else None


def read_lyrics(path) -> str | None:
    """The words a song carries in its own tags, or None: an ID3 lyrics
    frame (MP3, AAC, a FLAC with an ID3 tag), a LYRICS or UNSYNCEDLYRICS
    comment (FLAC, Ogg Vorbis, Opus), the lyrics atom (M4A). Bounded reads;
    a damaged file gives None."""
    ext = os.path.splitext(str(path))[1].lower()
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if ext in (".mp3", ".aac"):
                found = []
                _id3v2(f, False, found)
                return found[0] if found else None
            if ext == ".flac":
                found = []
                _pre, end, _cover = _id3v2(f, False, found)
                f.seek(end)
                if f.read(4) == b"fLaC":
                    while True:
                        h = f.read(4)
                        if len(h) < 4:
                            break
                        last, btype = h[0] & 0x80, h[0] & 0x7F
                        blen = (h[1] << 16) | (h[2] << 8) | h[3]
                        here = f.tell()
                        if btype == 4:
                            words = _vc_lyrics(f.read(min(blen, MAX_TAG_BYTES)))
                            if words:
                                return words
                        f.seek(here + blen)
                        if last:
                            break
                return found[0] if found else None
            if ext in (".ogg", ".oga", ".opus"):
                packets, _serial = _ogg_packets(f, 4 * 1024 * 1024)
                if len(packets) > 1:
                    c = packets[1]
                    if c[:7] == b"\x03vorbis":
                        return _vc_lyrics(c[7:])
                    if c[:8] == b"OpusTags":
                        return _vc_lyrics(c[8:])
                return None
            if ext in (".m4a", ".mp4"):
                return _mp4_lyrics(f, size)
    except Exception:          # a damaged file must never stop the player
        return None
    return None


_TRACKNO = re.compile(r"^\s*(?:(\d{1,2})[-.](\d{1,3})|(\d{1,3}))(?:\s*[-._)]\s*|\s+)(?=\S)")


def guess_from_name(path, parents=()) -> dict:
    """'01 - Artist - Title.mp3' in Artist/Album/ -> what the name tells.
    parents: folder names between the library root and the file, nearest
    last (so parents[-1] is the album folder in Artist/Album/)."""
    stem = os.path.splitext(os.path.basename(str(path)))[0]
    stem = stem.replace("_", " ").strip()
    t = empty()
    m = _TRACKNO.match(stem)
    if m:
        t["track"] = int(m.group(2) or m.group(3))
        if m.group(1):
            t["disc"] = int(m.group(1))
        stem = stem[m.end():]
    parts = [p.strip() for p in stem.split(" - ") if p.strip()]
    if len(parts) >= 2:
        t["artist"] = _clean(parts[0])
        t["title"] = _clean(" - ".join(parts[1:]))
    else:
        t["title"] = _clean(stem) or _clean(os.path.basename(str(path)))
    if parents:
        t["album"] = _clean(parents[-1])
        if len(parents) >= 2 and not t["artist"]:
            t["artist"] = _clean(parents[-2])
    return t


def describe(path, parents=()) -> dict:
    """Tags, then the name for whatever the tags left empty."""
    tags = read_tags(path)
    return _merge(tags, guess_from_name(path, parents))
