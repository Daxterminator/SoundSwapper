"""Immagini dalla wiki di R.E.P.O. fatta dai giocatori (repo-2025horror.fandom.com).

Le immagini si scaricano al bisogno sul PC di chi usa il programma e restano in cache: non sono incluse nello zip.
Collegamento dei nomi:
  - mostri: stesso nome che si vede in gioco (unica eccezione nota: "Clown (Monster)");
  - oggetti di valore: tabella "All Valuables" della wiki (nome, immagine, luogo);
  - livelli: nomi dei luoghi (Manor -> Headman Manor, Arctic -> McJannek Station, ...);
  - oggetti del negozio: confronto per parole ("Grenade Human" <-> "Human Grenade").
"""
import difflib
import json
import os
import re
import time
import urllib.parse
import urllib.request

API = "https://repo-2025horror.fandom.com/api.php"
UA = {"User-Agent": "SoundSwapper/1.0 (strumento privato per R.E.P.O.)"}
# il server delle immagini blocca i collegamenti da fuori: va indicata la wiki come provenienza
IMG_HEADERS = {**UA, "Referer": "https://repo-2025horror.fandom.com/"}
MAX_AGE = 7 * 86400            # dopo una settimana riprova le immagini non trovate e aggiorna l'elenco
MAP_TITLES = {"manor": "Headman Manor", "arctic": "McJannek Station", "museum": "Museum of Human Art",
              "wizard": "Swiftbroom Academy", "shop": "Service Station", "arena": "Disposal Arena",
              "estrazione": "Extraction Point"}
LOCATION_TO_MAP = {"headman manor": "Manor", "mcjannek station": "Arctic", "museum of human art": "Museum",
                   "swiftbroom academy": "Wizard"}
_STOP = {"valuable", "the", "of", "a"}


def _get(**q):
    q["format"] = "json"
    req = urllib.request.Request(API + "?" + urllib.parse.urlencode(q), headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def _load(path, default):
    try:
        with open(path, encoding="utf8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def _save(path, data):
    with open(path + ".tmp", "w", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(path + ".tmp", path)


def _tokens(s):
    return [t for t in re.sub(r"[^a-z0-9 ]", " ", s.lower().replace(".", "")).split() if t not in _STOP]


def catalog(cache_dir, force=False):
    """Elenco delle pagine della wiki per categoria + tabella degli oggetti di valore. In cache per una settimana."""
    path = os.path.join(cache_dir, "catalog.json")
    data = _load(path, None)
    if data and not force and time.time() - data.get("ts", 0) < MAX_AGE:
        return data
    cats = {}
    for c in ("Monsters", "Valuables", "Items", "Melee Weapons", "Ranged Weapons", "Locations"):
        members = _get(action="query", list="categorymembers", cmtitle="Category:" + c, cmlimit="500")
        cats[c] = [m["title"] for m in members["query"]["categorymembers"] if m.get("ns") == 0]
    wikitext = _get(action="parse", page="Valuables", prop="wikitext")["parse"]["wikitext"]["*"]
    valuables = {}
    for row in re.findall(r"\{\{ValuablesTableRow(.*?)\}\}", wikitext, re.S):
        fields = dict(re.findall(r"^\|(\w+)=(.*)$", row, re.M))
        if fields.get("item"):
            valuables[fields["item"].strip()] = {"image": fields.get("image", "").strip(),
                                                 "location": fields.get("location", "").strip()}
    data = {"ts": time.time(), "cats": cats, "valuables": valuables}
    _save(path, data)
    return data


def _best(name, titles, strict=False):
    """Titolo della wiki che corrisponde al nome: uguale, oppure con tutte le parole in comune, oppure molto simile.
    strict: le parole del titolo devono stare tutte nel nome (evita "Gun Shockwave" -> "Shockwave Grenade")."""
    if not titles:
        return None
    low = {t.lower(): t for t in titles}
    if name.lower() in low:
        return low[name.lower()]
    nt = set(_tokens(name))
    best, score = None, 0.0
    for t in titles:
        tt = set(_tokens(t))
        if not tt or not nt:
            continue
        inter = len(nt & tt)
        s = 0.0
        if inter and (inter == len(tt) or (inter == len(nt) and not strict)):
            s = 0.8 + 0.2 * inter / max(len(nt), len(tt))
        else:
            s = difflib.SequenceMatcher(None, "".join(sorted(nt)), "".join(sorted(tt))).ratio() * 0.85
        if s > score:
            best, score = t, s
    return best if score >= 0.72 else None


def match(key, owner, data):
    """Titolo della pagina (o file immagine) della wiki per un proprietario, o None."""
    cats, name, cat = data["cats"], owner["name"], owner["cat"]
    if cat == "mostri":
        mons = cats.get("Monsters", [])
        for t in (name, name + " (Monster)"):
            if t in mons:
                return ("page", t)
        return None
    if cat == "livelli":
        t = MAP_TITLES.get(name.lower())
        return ("page", t) if t else None
    if cat == "valori":
        if key == "orb":
            return ("page", "Enemy Valuable")
        if key in ("surplus", "break", "valori:altri"):
            return None
        item = _best(name, list(data["valuables"]))
        if item and data["valuables"][item]["image"]:
            return ("file", data["valuables"][item]["image"], item)
        t = _best(name, cats.get("Valuables", []))
        return ("page", t) if t else None
    if cat == "varie" and key.startswith("item:"):
        pool = cats.get("Items", []) + cats.get("Melee Weapons", []) + cats.get("Ranged Weapons", [])
        t = _best(re.sub(r"^(gun|melee|item)\s+", "", name, flags=re.I), pool, strict=True)
        return ("page", t) if t else None
    return None


def valuable_map(owner, data):
    """Mappa (Manor, Arctic, ...) di un oggetto di valore secondo la wiki, o None."""
    item = _best(owner["name"], list(data["valuables"]))
    if not item:
        return None
    return LOCATION_TO_MAP.get(data["valuables"][item]["location"].lower())


def _thumb_urls(pages, files, size=256):
    urls = {}
    for i in range(0, len(pages), 40):
        d = _get(action="query", prop="pageimages", piprop="thumbnail", pithumbsize=str(size), redirects="1",
                 titles="|".join(pages[i:i + 40]))
        q = d.get("query", {})
        back = {r["to"]: r["from"] for r in q.get("redirects", [])}
        back.update({n["to"]: n["from"] for n in q.get("normalized", [])})
        for p in q.get("pages", {}).values():
            src = (p.get("thumbnail") or {}).get("source")
            if src:
                urls[("page", back.get(p["title"], p["title"]))] = src
    for i in range(0, len(files), 40):
        d = _get(action="query", prop="imageinfo", iiprop="url", iiurlwidth=str(size),
                 titles="|".join("File:" + f for f in files[i:i + 40]))
        q = d.get("query", {})
        back = {n["to"]: n["from"] for n in q.get("normalized", [])}
        for p in q.get("pages", {}).values():
            info = (p.get("imageinfo") or [{}])[0]
            src = info.get("thumburl") or info.get("url")
            if src:
                title = back.get(p["title"], p["title"])
                urls[("file", title[5:] if title.startswith("File:") else title)] = src
    return urls


def ensure_images(owners, cache_dir, progress=None):
    """Scarica le immagini mancanti. Ritorna {chiave proprietario: percorso immagine}."""
    os.makedirs(cache_dir, exist_ok=True)
    data = catalog(cache_dir)
    idx_path = os.path.join(cache_dir, "images.json")
    idx = _load(idx_path, {})
    now = time.time()
    todo = {}
    for key, o in owners.items():
        rec = idx.get(key)
        if rec and rec.get("file") and os.path.isfile(os.path.join(cache_dir, rec["file"])):
            continue
        if rec and not rec.get("file") and now - rec.get("ts", 0) < MAX_AGE:
            continue
        m = match(key, o, data)
        if m:
            todo[key] = m
        else:
            idx[key] = {"file": None, "ts": now}
    if todo:
        urls = _thumb_urls(sorted({m[1] for m in todo.values() if m[0] == "page"}),
                           sorted({m[1] for m in todo.values() if m[0] == "file"}))
        for i, (key, m) in enumerate(sorted(todo.items())):
            if progress:
                progress(i, len(todo), owners[key]["name"])
            url = urls.get((m[0], m[1]))
            fname = None
            if url:
                fname = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_") + ".img"
                try:
                    req = urllib.request.Request(url, headers=IMG_HEADERS)
                    with urllib.request.urlopen(req, timeout=20) as r, open(os.path.join(cache_dir, fname), "wb") as f:
                        f.write(r.read())
                except Exception:  # noqa: BLE001
                    fname = None
            idx[key] = {"file": fname, "title": m[1], "ts": now}
        _save(idx_path, idx)
    elif idx:
        _save(idx_path, idx)
    if progress:
        progress(1, 1, "")
    return {k: os.path.join(cache_dir, r["file"]) for k, r in idx.items()
            if r.get("file") and os.path.isfile(os.path.join(cache_dir, r["file"]))}
