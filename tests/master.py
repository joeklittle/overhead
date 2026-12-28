"""Reads an Atmos master (three files: NAME.atmos, NAME.atmos.metadata, NAME.atmos.audio) as a stranger would,
and says what is wrong with it.

    python tests/master.py NAME.atmos

It shares no code with the engine. Needs numpy and PyYAML.
"""
import os
import struct
import sys

import numpy as np
import yaml

BED = ["L", "R", "C", "LFE", "Lss", "Rss", "Lrs", "Rrs"]   # number 3 in scBedConfiguration
WARPS = ("normal", "warping", "ProLogicIIx", "LoRo")
SYSTEMS = [s + "Surrounds" + h + "Heights" for h in ("No", "Some", "Many") for s in ("No", "Some", "Many")]


def sound(path):
    """The head of a CAF file, where its samples begin, and its faults."""
    faults, out = [], {}
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        if f.read(8) != b"caff\0\1\0\0":
            return {}, ["the sound is not a CAF file"]
        while f.tell() < size:
            head = f.read(12)
            if len(head) < 12:
                faults.append("%d stray bytes after the sound" % len(head))
                break
            name, length = struct.unpack(">4sq", head)
            at = f.tell()
            if (name == b"desc") != (at == 20):
                faults.append("the description is not the first part of the CAF file")
            if name == b"desc":
                rate, code, form, packet, frames, tracks, bits = struct.unpack(">d4sIIIII", f.read(32))
                if length != 32 or code != b"lpcm" or form not in (0, 2) or frames != 1 or packet != tracks * bits // 8:
                    faults.append("CAF description: %d bytes, %s, flags %d, %d bytes and %d samples a packet" % (length, code, form, packet, frames))
                out.update(rate=rate, tracks=tracks, bits=bits, packet=packet, big=form == 0)
            end = at + length
            if name == b"data" and out and length >= 4:
                edits = int.from_bytes(f.read(4), "big")
                if edits:
                    faults.append("the sound was edited %d times" % edits)
                if end != size:
                    faults.append("the sound should end at byte %d, the file ends at %d" % (end, size))
                if (length - 4) % out["packet"]:
                    faults.append("the last sample is not complete")
                out.update(at=at + 4, frames=(length - 4) // out["packet"])
            if length < 0 or end > size:
                faults.append("a part of the CAF file has %d bytes, but only %d follow" % (length, size - at))
                break
            f.seek(end)
    if not out.get("frames"):
        faults.append("the CAF file holds no sound")
    if out.get("bits") != 24 or out.get("rate") != 48000:
        faults.append("%s bits at %s Hz" % (out.get("bits"), out.get("rate")))
    return out, faults


def text(path):
    """A YAML file with every value as it stands there, and faults in its letters."""
    raw = open(path, "rb").read()
    faults = [what for bad, what in ((raw[:3] == b"\xef\xbb\xbf", "byte order mark"), (b"\r" in raw, "line ends with CR"),
                                     (b"\t" in raw, "tabs"), (not raw.endswith(b"\n"), "last line is not ended")) if bad]
    return yaml.load(raw.decode("utf-8"), yaml.BaseLoader), ["%s: %s" % (os.path.basename(path), w) for w in faults]


def number(v, low, high):
    try:
        return low <= float(v) <= high
    except (TypeError, ValueError):
        return False


def differ(given, wanted):
    """What stands otherwise in a part of the text than it should."""
    return ["%s: %s" % (k, given.get(k)) for k, ok in wanted.items() if given.get(k) not in ok]


def read(path):
    """What the master holds. Everything that breaks a rule is listed under "faults"."""
    name, folder = os.path.basename(path), os.path.dirname(path) or "."
    root, faults = text(path)
    shows = root.get("presentations") or []
    if root.get("version") != "0.5.1" or len(shows) != 1:
        return {"faults": faults + ["version %s with %d presentations" % (root.get("version"), len(shows))]}
    show = shows[0]
    faults += differ(show, {"type": ["home"], "simplified": ["false"], "metadata": [name + ".metadata"], "audio": [name + ".audio"],
                            "warpMode": WARPS, "fps": ["23.976", "24", "25", "29.97", "29.97df", "30"], "scBedConfiguration": [["3"]]})
    if not number(show.get("offset"), 0, 0):
        faults.append("offset: %s" % show.get("offset"))
    if not show.get("creationTool") or "dolby" in show["creationTool"].lower():
        faults.append("made by: %s" % show.get("creationTool"))

    # the tracks: the bed first, then the objects
    beds, objects = show.get("bedInstances") or [], show.get("objects") or []
    bed = [(c.get("channel"), c.get("ID")) for b in beds for c in b.get("channels") or []]
    if len(beds) != 1 or bed != [(c, str(i)) for i, c in enumerate(BED)]:
        faults.append("bed: %s" % bed)
    if [o.get("ID") for o in objects] != [str(10 + n) for n in range(len(objects))]:
        faults.append("objects: %s" % objects)
    trims = show.get("trimMode") or {}
    for system, t in trims.items():  # no autoTrim: the encoder for DTS:X stops at it
        if system not in SYSTEMS or set(t) - {"centerTrim", "surroundTrim", "heightTrim"} or not all(number(v, -12, 12) for v in t.values()):
            faults.append("trim for %s: %s" % (system, t))

    # what each track does, once, from its first sample on
    ids = [i for _, i in bed] + [o.get("ID") for o in objects]
    places, more = text(os.path.join(folder, name + ".metadata"))
    faults += more
    events = places.get("events") or []
    if [e.get("ID") for e in events] != ids:
        faults.append("tracks %s, but events for %s" % (ids, [e.get("ID") for e in events]))
    where = {}
    for e in events:
        wanted = {"samplePos": ["0"], "active": ["true"], "importance": ["1"], "gain": ["0"], "rampLength": ["0"], "trimBypass": ["false"], "headTrackMode": ["undefined"]}
        if e.get("ID") in ids[:len(bed)]:
            wanted.update(pos=[None], binauralRenderMode=["off"])  # older programs cannot open a bed with another mode
        else:
            wanted.update(snap=["false"], elevation=["true"], zones=["all"], size=["0"], decorr=["0"], dialog=["-1"], music=["-1"], screenFactor=["0"], depthFactor=["0.25"], binauralRenderMode=["undefined"])
            p = e.get("pos") or []
            if len(p) == 3 and all(number(v, low, 1) for v, low in zip(p, (-1, -1, 0))):
                where[e.get("ID")] = tuple(float(v) for v in p)
            else:
                faults.append("track %s is at %s" % (e.get("ID"), p))
        faults += ["track %s, %s" % (e.get("ID"), d) for d in differ(e, wanted)]

    audio, more = sound(os.path.join(folder, name + ".audio"))
    faults += more
    if audio.get("tracks") != len(ids):
        faults.append("%d tracks are described, the sound has %s" % (len(ids), audio.get("tracks")))
    if not number(places.get("sampleRate"), audio.get("rate", 0), audio.get("rate", 0)):
        faults.append("the texts say %s Hz, the sound %s" % (places.get("sampleRate"), audio.get("rate")))
    others = [n for n in os.listdir(folder) if n.startswith(name + ".") and n[len(name):] not in (".metadata", ".audio")]
    if others:
        faults.append("more files with its name: %s" % others)
    return dict(audio, faults=faults, names=[c for c, _ in bed] + [o.get("description") for o in objects], ceiling=[where.get(i) for i in ids[len(bed):]],
                warp=show.get("warpMode"), trims={k: (t.get("surroundTrim"), t.get("heightTrim")) for k, t in trims.items()}, tool=show.get("creationTool"))


def samples(path, start=0, count=None):
    """The sound of a master as whole 24-bit numbers, one row per track."""
    m, _ = sound(path + ".audio")
    count = m["frames"] - start if count is None else count
    with open(path + ".audio", "rb") as f:
        f.seek(m["at"] + start * m["packet"])
        b = np.frombuffer(f.read(count * m["packet"]), np.uint8).reshape(-1, m["tracks"], 3)
    high, low = (0, 2) if m["big"] else (2, 0)
    whole = b[..., high].astype(np.int8).astype(np.int32)  # the first byte holds the sign
    for byte in (1, low):
        whole <<= 8
        whole |= b[..., byte]
    return whole.T


if __name__ == "__main__":
    found = read(sys.argv[1])
    print("\n".join("%-8s %s" % (k, v) for k, v in found.items() if k != "faults"))
    print("\n".join("FAULT    " + f for f in found["faults"]) or "nothing wrong")
    sys.exit(1 if found["faults"] else 0)
