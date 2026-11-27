"""Collega ogni suono del gioco al suo "proprietario": mostro, oggetto di valore, livello o altro.

Il gioco non include la descrizione dei dati dei suoi componenti, quindi i componenti si leggono a mano:
  - la parte iniziale e' fissa: a quale GameObject appartiene, quale script, il nome;
  - gli elenchi di suoni hanno una forma riconoscibile: un numero N seguito da N riferimenti a clip audio.
Dal GameObject si risale la gerarchia fino al primo antenato con un nome riconoscibile
("Enemy - Duck", "Valuable Manor Music Box", "Module - Arctic - ...").
"""
import collections
import glob
import json
import os
import re
import struct
from array import array

CATEGORIES = ["mostri", "valori", "livelli", "varie"]
CAT_LABEL = {"mostri": "Mostri", "valori": "Oggetti di valore", "livelli": "Livelli e mappe", "varie": "Varie"}
MAPS = ("Manor", "Arctic", "Museum", "Wizard", "Desert", "Shop", "Arena", "Lobby", "Truck")
_MAPS_LOW = {m.lower(): m for m in MAPS}
_SKIP = re.compile(r"^(module - debug|start room - (recording|tutorial)|debug)", re.I)
_STRING = re.compile(rb"([\x04-\x40])\x00\x00\x00([A-Za-z][A-Za-z '\-\.!]{3,63})")
VERSION = 2


def _clean(name):
    return re.sub(r"\s*\(\d+\)$", "", name or "").strip()


def classify(name):
    """("skip") per le stanze di debug, (categoria, chiave, nome, gruppo) se il nome indica un proprietario, None se no."""
    n = _clean(name)
    if not n:
        return None
    if _SKIP.match(n):
        return "skip"
    m = re.match(r"^Enemy - (.+?)(?: Director| Local Camera| Heal Aura)?$", n)
    if m:
        return ("mostri", "enemy:" + m.group(1).lower(), m.group(1), None)
    if n.startswith("Enemy Valuable"):
        return ("valori", "orb", "Orbe dei mostri", "Mostri")
    if n.startswith("Surplus Valuable"):
        return ("valori", "surplus", "Surplus", "Surplus")
    m = re.match(r"^Valuable (.+)$", n)
    if m and not n.startswith("Valuable Discover"):
        rest = m.group(1)
        first = rest.split(" ", 1)
        group = _MAPS_LOW.get(first[0].lower())
        item = first[1] if group and len(first) > 1 else rest
        return ("valori", "val:" + rest.lower(), item, group or "Senza mappa")
    m = re.match(r"^Item (.+)$", n)
    if m:
        return ("varie", "item:" + m.group(1).lower(), m.group(1), "Oggetti del negozio")
    m = re.match(r"^(?:Module|Start Room) - ([A-Za-z]+)", n)
    if m:
        mp = _MAPS_LOW.get(m.group(1).lower(), m.group(1).capitalize())
        return ("livelli", "map:" + mp.lower(), mp, None)
    m = re.match(r"^Level - (.+)$", n)
    if m:
        mp = _MAPS_LOW.get(m.group(1).split(" ")[0].lower(), m.group(1))
        return ("livelli", "map:" + mp.lower(), mp, None)
    if n.startswith("Player"):
        return ("varie", "player", "Giocatore", "Giocatore")
    if re.match(r"^(Truck|Extraction|Cart)", n):
        return ("livelli", "map:truck" if n.startswith("Truck") else "map:extraction",
                "Truck" if n.startswith("Truck") else "Estrazione", None)
    return None


def _files(game):
    d = os.path.join(game, "REPO_Data")
    files = sorted(glob.glob(os.path.join(d, "*.assets")))
    files += sorted(f for f in glob.glob(os.path.join(d, "level*")) if "." not in os.path.basename(f))
    return files


def _pptr_arrays(raw):
    """Elenchi (fileID, pathID) che hanno la forma "N + N riferimenti", dopo la parte fissa del componente."""
    if len(raw) < 48:
        return None, None, []
    go_pid = struct.unpack_from("<q", raw, 4)[0]
    nlen = struct.unpack_from("<i", raw, 28)[0]
    if not 0 <= nlen < len(raw):
        return None, go_pid, []
    name = raw[32:32 + nlen].decode("utf-8", "ignore")
    off = (32 + nlen + 3) // 4 * 4
    body = raw[off:]
    w = array("i", body[: len(body) // 4 * 4])
    return name, go_pid, w


def build(game, index, progress=None):
    clip_by = {(e["file"].lower(), e["pid"]): n for n, e in index.items()}
    votes = collections.defaultdict(collections.Counter)
    owners = {}
    files = _files(game)
    import UnityPy

    for fi, path in enumerate(files):
        if progress:
            progress(fi, len(files), os.path.basename(path))
        try:
            env = UnityPy.load(path)
        except Exception:  # noqa: BLE001
            continue
        objs = {o.path_id: o for o in env.objects}
        if not objs:
            continue
        fname = os.path.basename(path).lower()
        ext = [os.path.basename(e.path).lower() for e in next(iter(objs.values())).assets_file.externals]
        go_owner, go_read = {}, {}

        def read_go(pid):
            if pid not in go_read:
                o = objs.get(pid)
                try:
                    go_read[pid] = o.read() if o is not None and o.type.name == "GameObject" else None
                except Exception:  # noqa: BLE001
                    go_read[pid] = None
            return go_read[pid]

        def father_of(g):
            for comp in g.m_Component:
                ptr = getattr(comp, "component", comp)
                c = objs.get(ptr.path_id)
                if c is not None and c.type.name in ("Transform", "RectTransform"):
                    try:
                        t = c.read()
                    except Exception:  # noqa: BLE001
                        return None
                    if t.m_Father.path_id == 0:
                        return None
                    f = objs.get(t.m_Father.path_id)
                    try:
                        return f.read().m_GameObject.path_id if f is not None else None
                    except Exception:  # noqa: BLE001
                        return None
            return None

        def owner_for(pid):
            if pid in go_owner:
                return go_owner[pid]
            chain, cur, res = [], pid, None
            for _ in range(48):
                g = read_go(cur)
                if g is None:
                    break
                chain.append(cur)
                c = classify(g.m_Name)
                if c == "skip":
                    res = "skip"
                    break
                if c:
                    res = c
                    break
                nxt = father_of(g)
                if nxt is None:
                    break
                cur = nxt
            for p in chain:
                go_owner[p] = res
            return res

        for o in objs.values():
            if o.type.name != "MonoBehaviour":
                continue
            try:
                raw = o.get_raw_data()
            except Exception:  # noqa: BLE001
                continue
            name, go_pid, w = _pptr_arrays(raw)
            if not w:
                continue
            clips = []
            L, i = len(w), 0
            while i < L - 3:
                n = w[i]
                if 1 <= n <= 64 and i + 3 * n < L:
                    found = []
                    for k in range(n):
                        fid = w[i + 1 + 3 * k]
                        pid = (w[i + 2 + 3 * k] & 0xFFFFFFFF) | (w[i + 3 + 3 * k] << 32)
                        f = fname if fid == 0 else (ext[fid - 1] if 0 < fid <= len(ext) else None)
                        c = clip_by.get((f, pid)) if f else None
                        if not c:
                            break
                        found.append(c)
                    if len(found) == n:
                        clips += found
                        i += 1 + 3 * n
                        continue
                i += 1
            if not clips:
                continue
            own = owner_for(go_pid) if go_pid else classify(name)
            if not own or own == "skip":
                continue
            cat, key, disp, group = own
            owners.setdefault(key, {"cat": cat, "name": disp, "internal": disp, "group": group})
            for c in clips:
                votes[c][key] += 1

        if fname == "resources.assets":
            _enemy_display_names(objs, owners)
    if progress:
        progress(len(files), len(files), "")

    prio = {c: i for i, c in enumerate(["mostri", "valori", "varie", "livelli"])}
    clip_owner = {}
    for clip, cnt in votes.items():
        best = sorted(cnt.items(), key=lambda kv: (prio[owners[kv[0]]["cat"]], -kv[1]))[0][0]
        clip_owner[clip] = best
    for clip in index:
        if clip not in clip_owner:
            key, info = _guess(clip, owners)
            owners.setdefault(key, info)
            clip_owner[clip] = key
    return {"version": VERSION, "owners": owners, "clip_owner": clip_owner}


def _enemy_display_names(objs, owners):
    """Il componente principale di ogni mostro contiene il nome che si vede in gioco (Duck -> Apex Predator)."""
    for o in objs.values():
        if o.type.name != "GameObject":
            continue
        c = classify(o.peek_name())
        if not c or c == "skip" or c[0] != "mostri" or c[1] not in owners:
            continue
        try:
            g = o.read()
        except Exception:  # noqa: BLE001
            continue
        for comp in g.m_Component:
            ptr = getattr(comp, "component", comp)
            mb = objs.get(ptr.path_id)
            if mb is None or mb.type.name != "MonoBehaviour":
                continue
            raw = mb.get_raw_data()
            for m in _STRING.finditer(raw[28:]):
                n, s = m.group(1)[0], m.group(2)
                if len(s) >= n:
                    owners[c[1]]["name"] = s[:n].decode()
                    break
            if owners[c[1]]["name"] != owners[c[1]]["internal"]:
                break


def _guess(clip, owners):
    """Per i suoni senza proprietario trovato nei file: categoria dedotta dal nome."""
    low = clip.lower()
    toks = re.split(r"[\s_]+", low)
    if low.startswith("enemy valuable"):
        return "orb", {"cat": "valori", "name": "Orbe dei mostri", "internal": "Orb", "group": "Mostri"}
    if low.startswith("enemy near"):
        return "enemy:generic", {"cat": "mostri", "name": "Suoni comuni dei mostri", "internal": "Generic", "group": None}
    if toks[0] == "player":
        return "player", {"cat": "varie", "name": "Giocatore", "internal": "Giocatore", "group": "Giocatore"}
    if toks[0] == "surplus":
        return "surplus", {"cat": "valori", "name": "Surplus", "internal": "Surplus", "group": "Surplus"}
    if re.match(r"^(.+?) - (?:break|impact|destroy)", low) or toks[0] in ("phys", "physics"):
        # suoni di urto e rottura per materiale (vetro, metallo, legno...): condivisi da molti oggetti
        return "break", {"cat": "valori", "name": "Rotture e impatti", "internal": "Break", "group": "Generici"}
    if toks[0] == "enemy" and len(toks) > 1:
        for key, o in owners.items():
            if o["cat"] == "mostri" and low.startswith("enemy " + o["internal"].lower()):
                return key, o
        return "enemy:" + toks[1], {"cat": "mostri", "name": toks[1].capitalize(), "internal": toks[1].capitalize(), "group": None}
    if toks[0] in ("valuable", "surplus"):
        return "valori:altri", {"cat": "valori", "name": "Altri oggetti", "internal": "Altri", "group": "Senza mappa"}
    for t in toks:
        if t in _MAPS_LOW:
            mp = _MAPS_LOW[t]
            return "map:" + t, {"cat": "livelli", "name": mp, "internal": mp, "group": None}
    if re.match(r"^(level music|ambience|msc|arena|door|extraction|truck|lobby)", low):
        return "map:generale", {"cat": "livelli", "name": "Musiche e ambienti", "internal": "Generale", "group": None}
    if re.match(r"^(ui|menu|cosmetic|result screen|tutorial)", low):
        return "ui", {"cat": "varie", "name": "Interfaccia e menu", "internal": "UI", "group": "Interfaccia"}
    if re.match(r"^(footstep|phys|material)", low):
        return "passi", {"cat": "varie", "name": "Passi e materiali", "internal": "Passi", "group": "Giocatore"}
    if toks[0] == "scare":
        return "map:spaventi", {"cat": "livelli", "name": "Spaventi", "internal": "Scare", "group": None}
    if toks[0] == "explosion":
        return "esplosioni", {"cat": "varie", "name": "Esplosioni", "internal": "Explosion", "group": "Altro"}
    if toks[0] == "untitled":
        return "senzanome", {"cat": "varie", "name": "Senza nome", "internal": "Untitled", "group": "Altro"}
    if re.match(r"^(player|item|weapon)", low):
        return "player", {"cat": "varie", "name": "Giocatore", "internal": "Giocatore", "group": "Giocatore"}
    return "altro", {"cat": "varie", "name": "Altro", "internal": "Altro", "group": "Altro"}
