"""Logica di Sound Swapper: scansione clip, conversione, pitch, esportazione/importazione pacchetti."""
import base64
import glob
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib
from datetime import datetime

APP_NAME = "SoundSwapper"
APP_VERSION = "2.4.0"   # aumentala a ogni versione che condividi: finisce nel nome dello zip
APPDIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)
TMPDIR = os.path.join(tempfile.gettempdir(), APP_NAME)
os.makedirs(APPDIR, exist_ok=True)
os.makedirs(TMPDIR, exist_ok=True)

DEPENDENCIES = [
    "BepInEx-BepInExPack-5.4.2305",
    "loaforc-loaforcsSoundAPI-2.0.13",
]
REPO_APPID = "3241660"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DEFAULT_ENTRY = {
    "src": "",
    "start": 0.0,
    "end": None,
    "mono": False,
    "normalize": False,
    "gain_db": 0.0,
    "pitch_st": 0.0,
    "keep_duration": True,
    "distance": False,   # effetto "sentito da lontano" (per i clip global): riverbero + acuti attenuati
    "reverb": 1.0,       # quantita' di riverbero dell'effetto lontano: 1 = come l'originale, 0 = niente
}


# ---------------------------------------------------------------- utilità
def safe_name(text):
    return re.sub(r"[^A-Za-z0-9_]+", "_", text).strip("_") or "x"


def fmt_time(sec):
    if sec is None:
        return "-"
    sec = max(0, float(sec))
    return f"{int(sec // 60)}:{sec % 60:04.1f}"


def parse_time(text):
    """'2:00', '1:30.5', '75' -> secondi (float). Stringa vuota -> None."""
    text = (text or "").strip().replace(",", ".")
    if not text:
        return None
    if ":" in text:
        parts = text.split(":")
        total = 0.0
        for p in parts:
            total = total * 60 + float(p)
        return total
    return float(text)


def ffmpeg_exe():
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def run_ffmpeg(args, capture_info=False):
    cmd = [ffmpeg_exe(), "-y", "-hide_banner"] + ([] if capture_info else ["-loglevel", "error"]) + args
    p = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
    if p.returncode != 0 and not capture_info:
        raise RuntimeError(p.stderr.strip() or "ffmpeg ha fallito")
    return p


def probe_duration(path):
    p = run_ffmpeg(["-i", path], capture_info=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", p.stderr)
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def measure_mean_volume(path):
    p = run_ffmpeg(["-i", path, "-af", "volumedetect", "-f", "null", "NUL"], capture_info=True)
    m = re.search(r"mean_volume:\s*(-?[\d.]+)\s*dB", p.stderr)
    return float(m.group(1)) if m else None


def measure_level(path):
    """(valore, unita'): LUFS integrato; None se il clip e' troppo breve per la misura."""
    dur = wav_duration(path) or probe_duration(path) or 0
    if dur < 1.0:
        return None, "LUFS"
    p = run_ffmpeg(["-i", path, "-af", "ebur128=peak=true", "-f", "null", "NUL"], capture_info=True)
    m = re.findall(r"\bI:\s+(-?[\d.]+) LUFS", p.stderr)
    if m and float(m[-1]) > -69:
        return float(m[-1]), "LUFS"
    return None, "LUFS"


def measure_pair(new_path, orig_path):
    """Livelli (nuovo, originale, unita') confrontabili: LUFS se entrambi misurabili, altrimenti volume medio."""
    n, _ = measure_level(new_path)
    o, _ = measure_level(orig_path)
    if n is not None and o is not None:
        return n, o, "LUFS"
    return measure_mean_volume(new_path), measure_mean_volume(orig_path), "dB"


# ---------------------------------------------------------------- impostazioni
def _json_load(path, default):
    try:
        with open(path, encoding="utf8") as f:
            return json.load(f)
    except Exception:
        return default


def _json_save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_settings():
    return _json_load(os.path.join(APPDIR, "settings.json"), {})


def save_settings(s):
    _json_save(os.path.join(APPDIR, "settings.json"), s)


def new_project():
    return {"name": "MioPackSuoni", "author": "Utente", "version": "1.0.0", "notes": "", "replacements": {}}


def resource_dir():
    """Cartella con gli asset (dentro l'exe o accanto ai sorgenti)."""
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def _resolve_sources(project):
    """Rende assoluti i percorsi relativi agli asset e ritrova i suoni precaricati se la cartella e' stata spostata."""
    assets = os.path.join(resource_dir(), "assets")
    for e in project.get("replacements", {}).values():
        src = e.get("src", "")
        if src and not os.path.isabs(src):
            e["src"] = os.path.normpath(os.path.join(assets, src))
        elif src and not os.path.isfile(src):
            cand = os.path.join(assets, "preload", os.path.basename(src))
            if os.path.isfile(cand):
                e["src"] = cand
    return project


def load_project():
    p = _json_load(os.path.join(APPDIR, "project.json"), None)
    if p is None:  # primo avvio: progetto precaricato (se presente nell'app)
        p = _json_load(os.path.join(resource_dir(), "assets", "default_project.json"), None)
    base = new_project()
    if isinstance(p, dict):
        base.update(p)
    return _resolve_sources(base)


def save_project(p):
    _json_save(os.path.join(APPDIR, "project.json"), p)


def bump_version(v):
    parts = (v.split(".") + ["0", "0", "0"])[:3]
    try:
        parts[2] = str(int(parts[2]) + 1)
    except ValueError:
        parts[2] = "1"
    return ".".join(parts)


# ---------------------------------------------------------------- ricerca gioco
def find_game():
    libs = []
    for steam in (r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"):
        vdf = os.path.join(steam, "steamapps", "libraryfolders.vdf")
        if os.path.isfile(vdf):
            libs.append(steam)
            try:
                text = open(vdf, encoding="utf8", errors="ignore").read()
                libs += [m.replace("\\\\", "\\") for m in re.findall(r'"path"\s+"([^"]+)"', text)]
            except OSError:
                pass
    for letter in "CDEFGHIJ":
        libs += [f"{letter}:\\SteamLibrary", f"{letter}:\\Steam", f"{letter}:\\Program Files (x86)\\Steam"]
    seen = set()
    for lib in libs:
        if lib.lower() in seen:
            continue
        seen.add(lib.lower())
        game = os.path.join(lib, "steamapps", "common", "REPO")
        if os.path.isdir(os.path.join(game, "REPO_Data")):
            return game
    return ""


# ---------------------------------------------------------------- scansione clip
def _data_dir(game):
    return os.path.join(game, "REPO_Data")


def _asset_files(game):
    d = _data_dir(game)
    files = sorted(glob.glob(os.path.join(d, "*.assets")))
    files += sorted(f for f in glob.glob(os.path.join(d, "level*")) if "." not in os.path.basename(f))
    gm = os.path.join(d, "globalgamemanagers")
    if os.path.isfile(gm):
        files.append(gm)
    files += sorted(glob.glob(os.path.join(d, "StreamingAssets", "aa", "**", "*.bundle"), recursive=True))
    return files


def scan_clips(game, progress=None):
    import UnityPy

    files = _asset_files(game)
    index = {}
    for i, f in enumerate(files):
        if progress:
            progress(i, len(files), os.path.basename(f))
        try:
            env = UnityPy.load(f)
        except Exception:
            continue
        rel = os.path.relpath(f, _data_dir(game))
        for o in env.objects:
            if o.type.name != "AudioClip":
                continue
            try:
                c = o.read()
                name = c.m_Name
                if name and name not in index:
                    index[name] = {
                        "file": rel,
                        "pid": o.path_id,
                        "len": round(float(getattr(c, "m_Length", 0) or 0), 2),
                        "hz": int(getattr(c, "m_Frequency", 0) or 0),
                        "ch": int(getattr(c, "m_Channels", 0) or 0),
                    }
            except Exception:
                continue
    if progress:
        progress(len(files), len(files), "")
    index = dict(sorted(index.items(), key=lambda kv: kv[0].lower()))
    _json_save(os.path.join(APPDIR, "clips.json"), {"game": game, "stamp": game_stamp(game), "clips": index})
    return index


def load_index(game):
    """Elenco salvato, solo se e' dello stesso gioco e il gioco non e' stato aggiornato da allora
    (dopo un aggiornamento i suoni cambiano posizione nei file: si rilegge tutto)."""
    data = _json_load(os.path.join(APPDIR, "clips.json"), None)
    if data and data.get("game", "").lower() == (game or "").lower() and data.get("stamp") == game_stamp(game):
        return data["clips"]
    return None


def game_stamp(game):
    """Impronta dei file del gioco (nomi, dimensioni, date): cambia a ogni aggiornamento di R.E.P.O."""
    h = hashlib.sha1()
    for f in _asset_files(game):
        try:
            st = os.stat(f)
        except OSError:
            continue
        h.update(f"{os.path.basename(f)}|{st.st_size}|{int(st.st_mtime)};".encode())
    return h.hexdigest()[:16]


_env_cache = {}


def _load_env(path):
    if path not in _env_cache:
        import UnityPy

        env = UnityPy.load(path)
        _env_cache[path] = (env, {o.path_id: o for o in env.objects})
    return _env_cache[path]


def warm_up(game):
    """Precarica il file con più suoni, così la prima anteprima è immediata."""
    _load_env(os.path.join(_data_dir(game), "resources.assets"))


def extract_original(game, name, entry):
    """Estrae il clip originale in un wav (cache in TMPDIR). Ritorna il percorso."""
    out_dir = os.path.join(TMPDIR, "orig")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, safe_name(name) + ".wav")
    if os.path.isfile(out):
        return out
    _, objs = _load_env(os.path.join(_data_dir(game), entry["file"]))
    clip = objs[entry["pid"]].read()
    samples = clip.samples
    if not samples:
        raise RuntimeError("clip senza dati audio")
    with open(out, "wb") as f:
        f.write(next(iter(samples.values())))
    return out


# ---------------------------------------------------------------- varianti e pitch
def variant_base(name):
    m = re.match(r"^(.*?)[\s_\-]*\d+$", name)
    return m.group(1) if m and m.group(1) else None


def find_variants(name, index):
    base = variant_base(name)
    if not base:
        return [name]
    group = [n for n in index if variant_base(n) == base]
    return sorted(group, key=str.lower) or [name]


def spread_pitch(count, semitones):
    """Offset di pitch distribuiti da -semitones a +semitones tra `count` varianti."""
    if count <= 1 or semitones <= 0:
        return [0.0] * count
    return [round(-semitones + 2 * semitones * i / (count - 1), 2) for i in range(count)]


# ---------------------------------------------------------------- rendering audio
def render(entry, out_path, fmt="wav", orig_wav=None, fx=None):
    """Applica taglio / mono / pitch / volume a entry['src'] e scrive out_path (wav o ogg)."""
    if not os.path.isfile(entry["src"]):
        raise RuntimeError("file sorgente non trovato: " + entry["src"])
    start = float(entry.get("start") or 0)
    end = entry.get("end")
    st = float(entry.get("pitch_st") or 0)

    def passes(gain_db, dest, codec):
        args = []
        if start > 0:
            args += ["-ss", f"{start:.3f}"]
        args += ["-i", entry["src"]]
        if end and end > start:
            args += ["-t", f"{end - start:.3f}"]
        filt = ["aresample=44100"]
        if abs(st) > 0.001:
            f = 2 ** (st / 12)
            filt += [f"asetrate={44100 * f:.2f}", "aresample=44100"]
            if entry.get("keep_duration", True):
                filt.append(f"atempo={1 / f:.5f}")
        if abs(gain_db) > 0.01:
            filt.append(f"volume={gain_db:.2f}dB")
        if entry.get("normalize") or abs(gain_db) > 0.01:  # protezione dalla saturazione, senza auto-livello
            filt.append("alimiter=limit=0.95:level=0")
        args += ["-vn", "-af", ",".join(filt)]
        if entry.get("mono"):
            args += ["-ac", "1"]
        args += ["-c:a", "pcm_s16le"] if codec == "wav" else ["-c:a", "libvorbis", "-q:a", "5"]
        run_ffmpeg(args + [dest])

    if fx:
        amount = max(0.0, float(entry.get("reverb", 1.0)))
        fx = {**fx, "wet": fx["wet"] * amount, "tail": fx["tail"] * (0.5 + 0.5 * min(amount, 2.0))}
        passes = _fx_passes(entry, start, end, st, fx)
    gain = float(entry.get("gain_db") or 0)
    if entry.get("normalize") and orig_wav and os.path.isfile(orig_wav):
        tmp = os.path.join(TMPDIR, "norm_probe.wav")
        passes(0, tmp, "wav")
        new_lv, orig_lv, _unit = measure_pair(tmp, orig_wav)
        if new_lv is not None and orig_lv is not None:
            gain += max(-30.0, min(30.0, orig_lv - new_lv)) + MATCH_BOOST_DB
    passes(gain, out_path, fmt)
    return out_path


# Allineando il volume all'originale (stessi LUFS) i suoni sostitutivi in gioco risultano ~5 dB piu' bassi:
# questa compensazione si somma all'allineamento (Impostazioni).
MATCH_BOOST_DB = 5.0


def _fx_passes(entry, start, end, st, fx):
    """Come passes() di render, ma con l'effetto "lontano": riverbero (convoluzione) + equalizzazione."""
    tail = fx["tail"]
    ir = _reverb_ir(tail)

    def passes(gain_db, dest, codec):
        args = []
        if start > 0:
            args += ["-ss", f"{start:.3f}"]
        if end and end > start:
            args += ["-t", f"{end - start:.3f}"]
        args += ["-i", entry["src"], "-i", ir]
        pre = ["aresample=44100"]
        if abs(st) > 0.001:
            f = 2 ** (st / 12)
            pre += [f"asetrate={44100 * f:.2f}", "aresample=44100"]
            if entry.get("keep_duration", True):
                pre.append(f"atempo={1 / f:.5f}")
        pre += ["aformat=sample_fmts=fltp:channel_layouts=stereo", f"apad=pad_dur={tail:.2f}"]
        eq = ";".join(f"entry({f},{g:.1f})" for f, g in fx["eq"])
        post = [f"firequalizer=gain_entry='{eq}'"]
        if abs(gain_db) > 0.01:
            post.append(f"volume={gain_db:.2f}dB")
        post.append("alimiter=limit=0.95:level=0")
        if fx["wet"] > 0.01:
            graph = (f"[0:a]{','.join(pre)},asplit=2[d][w];[w][1:a]afir=irnorm=1[r];"
                     f"[d][r]amix=inputs=2:weights='{fx['dry']} {fx['wet']}':normalize=0,{','.join(post)}[out]")
        else:
            graph = f"[0:a]{','.join(pre[:-1])},{','.join(post)}[out]"
        args += ["-filter_complex", graph, "-map", "[out]", "-vn"]
        if entry.get("mono"):
            args += ["-ac", "1"]
        args += ["-c:a", "pcm_s16le"] if codec == "wav" else ["-c:a", "libvorbis", "-q:a", "5"]
        run_ffmpeg(args + [dest])

    return passes


def _reverb_ir(tail):
    """Risposta all'impulso sintetica (rumore che decade in `tail` secondi, scurito), stereo: riverbero di una stanza."""
    import random
    import wave

    tail = round(tail, 1)
    path = os.path.join(TMPDIR, f"ir_{tail:.1f}.wav")
    if os.path.isfile(path):
        return path
    os.makedirs(TMPDIR, exist_ok=True)
    sr, n = 44100, int(44100 * tail)
    rnd = random.Random(7)
    frames = bytearray()
    lp = [0.0, 0.0]
    for i in range(n):
        env = 10 ** (-3 * i / n)  # -60 dB a fine coda
        pre = min(1.0, i / (0.004 * sr))  # attacco morbido (niente "clic")
        for c in (0, 1):
            k = 0.35 + 0.5 * (1 - i / n)  # piu' scuro verso la fine, come una stanza vera
            lp[c] += k * (rnd.uniform(-1, 1) - lp[c])
            frames += struct.pack("<h", int(max(-1, min(1, lp[c] * env * pre * 0.9)) * 32767))
    tmp = path + ".tmp"
    with wave.open(tmp, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(bytes(frames))
    os.replace(tmp, path)
    return path


# ---------------------------------------------------------------- versioni "global" (il suono sentito da lontano)
FX_BANDS = ((80, "lowpass=f=150:p=2,lowpass=f=150:p=2"), (350, "highpass=f=150,lowpass=f=600"),
            (1100, "highpass=f=600,lowpass=f=2000"), (3500, "highpass=f=2000,lowpass=f=6000"),
            (10000, "highpass=f=6000:p=2,highpass=f=6000:p=2"))
DEFAULT_FX = {"eq": [(80, 0.0), (350, 1.0), (1100, -3.0), (3500, -8.0), (10000, -13.0)], "tail": 1.5,
              "dry": 0.6, "wet": 0.8}


def global_base(name, index):
    """Per un clip "... global ..." il clip normale corrispondente (o None)."""
    if "global" not in name.lower():
        return None
    b = re.sub(r"\s+", " ", re.sub(r"\s*global\s*", " ", name, flags=re.I)).strip()
    for cand in (b, re.sub(r"global", "", name, flags=re.I).strip(), b.replace(" 0", "0")):
        if cand != name and cand in index:
            return cand
    return None


_globals_cache = {}


def global_siblings(name, index):
    """Versioni "global" di un clip normale: [nomi]."""
    key = id(index)
    if key not in _globals_cache:
        m = {}
        for n in index:
            b = global_base(n, index)
            if b:
                m.setdefault(b, []).append(n)
        _globals_cache.clear()
        _globals_cache[key] = m
    return sorted(_globals_cache[key].get(name, []), key=str.lower)


def _band_levels(path):
    out = []
    for _, f in FX_BANDS:
        p = run_ffmpeg(["-i", path, "-af", f + ",volumedetect", "-f", "null", "NUL"], capture_info=True)
        m = re.search(r"mean_volume:\s*(-?[\d.]+)", p.stderr)
        out.append(float(m.group(1)) if m else -91.0)
    p = run_ffmpeg(["-i", path, "-af", "volumedetect", "-f", "null", "NUL"], capture_info=True)
    m = re.search(r"mean_volume:\s*(-?[\d.]+)", p.stderr)
    return out, (float(m.group(1)) if m else -91.0)


def distance_fx(game, name, index):
    """Effetto per un clip "global": copiato dal gioco confrontando il clip normale con la sua versione global
    (quanto toglie per banda di frequenza e quanto e' lunga la coda); altrimenti un effetto medio."""
    cache = _json_load(os.path.join(TMPDIR, "fx_cache.json"), {})
    if name in cache:
        return cache[name]
    fx = dict(DEFAULT_FX)
    base = global_base(name, index)
    if base and game:
        try:
            a, ta = _band_levels(extract_original(game, base, index[base]))
            g, tg = _band_levels(extract_original(game, name, index[name]))
            eq = [(f, max(-18.0, min(6.0, (gb - tg) - (ab - ta)))) for (f, _), ab, gb in zip(FX_BANDS, a, g)]
            tail = max(0.6, min(3.0, index[name]["len"] - index[base]["len"] + 0.4))
            fx = {**fx, "eq": eq, "tail": round(tail, 1)}
        except Exception:  # noqa: BLE001
            pass
    cache[name] = fx
    os.makedirs(TMPDIR, exist_ok=True)
    _json_save(os.path.join(TMPDIR, "fx_cache.json"), cache)
    return fx


def render_clip(entry, out_path, fmt, game, index, name):
    """render() con originale (per il volume) ed effetto "lontano" se richiesto. Ritorna (out, orig)."""
    orig = None
    if game and name in index and (entry.get("normalize") or entry.get("distance")):
        try:
            orig = extract_original(game, name, index[name])
        except Exception:  # noqa: BLE001
            orig = None
    fx = distance_fx(game, name, index) if entry.get("distance") else None
    render(entry, out_path, fmt, orig if entry.get("normalize") else None, fx)
    return out_path, orig


def wav_duration(path):
    try:
        import wave

        with wave.open(path) as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:
        return None


# ---------------------------------------------------------------- icona PNG
def make_icon(path, size=256):
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            t = (x + y) / (2 * size)
            cx, cy = x - size / 2, y - size / 2
            ring = abs((cx * cx + cy * cy) ** 0.5 - size * 0.28) < size * 0.05
            if ring:
                rows += bytes((255, 255, 255))
            else:
                rows += bytes((int(40 + 30 * t), int(90 + 80 * t), int(190 - 40 * t)))

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)


# ---------------------------------------------------------------- esportazione
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _cache_path(entry, name=""):
    """File in cache per questa conversione (stesse impostazioni e stesso file sorgente), o None."""
    try:
        st = os.stat(entry["src"])
    except OSError:
        return None
    key = json.dumps(entry, sort_keys=True, default=str) + f"|{name}|{st.st_size}|{int(st.st_mtime)}|{MATCH_BOOST_DB}|v5"
    return os.path.join(TMPDIR, "cache", hashlib.md5(key.encode()).hexdigest() + ".ogg")


def export_stamp(ts=None):
    """(versione, etichetta per il nome del file) dalla data e ora: 19/10/2026 21:40 -> ("2026.1019.2140", ...).
    La versione e' un numero valido per r2modman e cresce sempre: nessuno deve gestirla a mano."""
    dt = datetime.fromtimestamp(ts or time.time())
    return f"{dt.year}.{dt.month * 100 + dt.day}.{dt.hour * 100 + dt.minute}", dt.strftime("%Y-%m-%d_%H-%M")


def version_label(v):
    """Testo leggibile per la versione di un pacchetto: la data di esportazione, o "v1.0.0" per i pacchetti vecchi."""
    m = re.match(r"^(\d{4})\.(\d{3,4})\.(\d{1,4})$", str(v or ""))
    if m and int(m.group(1)) >= 2000:
        md, hm = int(m.group(2)), int(m.group(3))
        return f"esportato il {md % 100:02d}/{md // 100:02d}/{m.group(1)} alle {hm // 100:02d}:{hm % 100:02d}"
    return f"v{v}" if v else ""


def export_pack(project, game, index, out_dir, progress=None):
    reps = project["replacements"]
    if not reps:
        raise RuntimeError("Nessuna sostituzione da esportare.")
    pack = safe_name(project["name"])
    author = safe_name(project["author"])
    now = time.time()
    version, stamp = export_stamp(now)
    work = tempfile.mkdtemp(prefix="pack_", dir=TMPDIR)
    try:
        os.makedirs(os.path.join(work, "sounds"))
        os.makedirs(os.path.join(work, "replacers"))
        replacements = []
        names = list(reps)
        for i, name in enumerate(names):
            if progress:
                progress(i, len(names), name)
            entry = {**DEFAULT_ENTRY, **reps[name]}
            fname = f"{safe_name(name)}.ogg"
            dst = os.path.join(work, "sounds", fname)
            cached = _cache_path(entry, name)
            if cached and os.path.isfile(cached):
                shutil.copyfile(cached, dst)      # suono gia' convertito con queste stesse impostazioni
            else:
                render_clip(entry, dst, "ogg", game, index, name)
                if cached:
                    os.makedirs(os.path.dirname(cached), exist_ok=True)
                    shutil.copyfile(dst, cached)
            replacements.append({"matches": f"*:{name}", "sounds": [{"sound": fname}]})
        with open(os.path.join(work, "replacers", "replacers.json"), "w", encoding="utf8") as f:
            json.dump({"replacements": replacements}, f, indent="\t", ensure_ascii=False)
        with open(os.path.join(work, "sound_pack.json"), "w", encoding="utf8") as f:
            json.dump({"name": pack, "version": version}, f, indent=4)
        manifest = {
            "name": pack,
            "version_number": version,
            "website_url": "",
            "description": (project.get("notes") or f"Sostituzione di {len(names)} suoni di R.E.P.O.")[:250],
            "dependencies": DEPENDENCIES,
        }
        with open(os.path.join(work, "manifest.json"), "w", encoding="utf8") as f:
            json.dump(manifest, f, indent=4, ensure_ascii=False)
        payload = {"format": 1, "sounds": {}}
        for fname in sorted(os.listdir(os.path.join(work, "sounds"))):
            raw = open(os.path.join(work, "sounds", fname), "rb").read()
            payload["sounds"][fname] = {"sha256": hashlib.sha256(raw).hexdigest(),
                                        "b64": base64.b64encode(raw).decode("ascii")}
        with open(os.path.join(work, "ss_sounds.json"), "w", encoding="utf8") as f:
            json.dump(payload, f)
        with open(os.path.join(work, "ss_pack.json"), "w", encoding="utf8") as f:
            json.dump(
                {"app": APP_NAME, "author": author, "created": datetime.now().isoformat(timespec="seconds"),
                 "exported": now, "clips": names,
                 # quando e' stato modificato ogni suono: nell'unione di due pacchetti vince il piu' recente
                 "mtimes": {n: project.get("mtimes", {}).get(n, now) for n in names}},
                f, indent=2, ensure_ascii=False,
            )
        with open(os.path.join(work, "README.md"), "w", encoding="utf8") as f:
            f.write(f"# {pack} {version}\n\nSostituisce {len(names)} suoni di R.E.P.O. tramite loaforcsSoundAPI.\n\n"
                    f"{project.get('notes', '')}\n")
        make_icon(os.path.join(work, "icon.png"))

        os.makedirs(out_dir, exist_ok=True)
        out = os.path.join(out_dir, f"{pack}_{stamp}.zip")
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for root, _, files in os.walk(work):
                for fn in files:
                    full = os.path.join(root, fn)
                    z.write(full, os.path.relpath(full, work).replace("\\", "/"))
        if progress:
            progress(len(names), len(names), "")
        project["version"] = version
        return out, sha256_file(out)
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------- importazione
def inspect_pack(zip_path):
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        if "manifest.json" not in names or "sound_pack.json" not in names:
            raise RuntimeError("Non è un pacchetto di suoni valido (mancano manifest.json / sound_pack.json).")
        manifest = json.loads(z.read("manifest.json").decode("utf-8-sig"))
        meta = json.loads(z.read("ss_pack.json").decode("utf-8-sig")) if "ss_pack.json" in names else {}
        sounds = [n for n in names if n.startswith("sounds/") and not n.endswith("/")]
    base = os.path.splitext(os.path.basename(zip_path))[0]
    return {
        "name": manifest.get("name", base),
        "version": manifest.get("version_number", "?"),
        "author": meta.get("author") or (base.split("-")[0] if "-" in base else "SoundSwapper"),
        "sounds": len(sounds),
        "clips": meta.get("clips", []),
        "mtimes": meta.get("mtimes", {}),
        "exported": meta.get("exported"),
        "label": version_label(manifest.get("version_number")),
        "sha": sha256_file(zip_path),
    }


def find_profiles():
    roots = [
        os.path.join(os.environ.get("APPDATA", ""), "r2modmanPlus-local"),
        os.path.join(os.environ.get("APPDATA", ""), "Thunderstore Mod Manager", "DataFolder"),
    ]
    found = []
    for root in roots:
        for game in glob.glob(os.path.join(root, "*")):
            if os.path.basename(game).lower() == "repo":
                found += [p for p in glob.glob(os.path.join(game, "profiles", "*")) if os.path.isdir(p)]
    return found


def install_dir(profile, info):
    return os.path.join(profile, "BepInEx", "plugins", f"{safe_name(info['author'])}-{safe_name(info['name'])}")


def check_dependencies(profile):
    plugins = os.path.join(profile, "BepInEx", "plugins")
    dirs = [d.lower() for d in os.listdir(plugins)] if os.path.isdir(plugins) else []
    missing = []
    if not os.path.isdir(os.path.join(profile, "BepInEx")):
        missing.append("BepInExPack")
    if not any("loaforcssoundapi" in d for d in dirs):
        missing.append("loaforcsSoundAPI")
    return missing


def install_pack(zip_path, profile):
    info = inspect_pack(zip_path)
    dest = install_dir(profile, info)
    if os.path.isdir(dest):
        shutil.rmtree(dest)
    os.makedirs(dest)
    ensure_plugin(profile)
    with zipfile.ZipFile(zip_path) as z:
        for n in z.namelist():
            if n in ("manifest.json", "icon.png", "README.md") or n.endswith("/"):
                continue
            target = os.path.normpath(os.path.join(dest, n))
            if not target.startswith(dest):
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as f:
                f.write(z.read(n))
    keep_only(profile, dest)
    return dest


def project_install_dir(project, profile):
    return install_dir(profile, {"author": project["author"], "name": project["name"]})


def install_project(project, game, index, profile):
    """Crea il pacchetto dal progetto e lo installa direttamente nel profilo."""
    tmp = tempfile.mkdtemp(prefix="inst_", dir=TMPDIR)
    try:
        zp, _ = export_pack(project, game, index, tmp)
        return install_pack(zp, profile)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def uninstall_project(project, profile):
    dest = project_install_dir(project, profile)
    if os.path.isdir(dest):
        shutil.rmtree(dest)
        return True
    return False


def uninstall_pack(zip_path, profile):
    dest = install_dir(profile, inspect_pack(zip_path))
    if os.path.isdir(dest):
        shutil.rmtree(dest)
        return True
    return False


# ---------------------------------------------------------------- diagnostica
def _find_files(base, pattern):
    out = []
    for r, _, fs in os.walk(base):
        for f in fs:
            if re.search(pattern, f, re.I):
                out.append(os.path.join(r, f))
    return out


def diagnose(root):
    """Controlla una cartella di gioco o un profilo r2modman. Ritorna righe di testo per il report."""
    lines = []

    def add(ok, text):
        lines.append(("✔ " if ok else "✖ " if ok is False else "• ") + text)

    bep = os.path.join(root, "BepInEx")
    plugins = os.path.join(bep, "plugins")
    add(os.path.isdir(os.path.join(bep, "core")), "BepInEx presente (cartella BepInEx\\core)")
    if os.path.isfile(os.path.join(root, "REPO.exe")):
        add(os.path.isfile(os.path.join(root, "winhttp.dll")), "winhttp.dll nella cartella del gioco (serve ad avviare BepInEx)")
    dlls = [os.path.basename(f).lower() for f in _find_files(plugins, r"\.dll$")] if os.path.isdir(plugins) else []
    add(any("soundapi" in d for d in dlls), "loaforcsSoundAPI installato")
    add(os.path.isfile(os.path.join(plugins, PLUGIN_DIR, PLUGIN_DLL)),
        "SoundSwapper Volume installato (cursori di volume nel menu di REPOConfig)")
    packs = _find_files(plugins, r"^sound_pack\.json$") if os.path.isdir(plugins) else []
    if not packs:
        add(False, "nessun pacchetto di suoni trovato (manca sound_pack.json in BepInEx\\plugins)")
    for sp in packs:
        pdir = os.path.dirname(sp)
        try:
            meta = json.load(open(sp, encoding="utf-8-sig"))
        except Exception as e:  # noqa: BLE001
            add(False, f"sound_pack.json illeggibile in {os.path.relpath(pdir, root)}: {e}")
            continue
        reps = 0
        missing = []
        for rj in _find_files(os.path.join(pdir, "replacers"), r"\.json$"):
            try:
                data = json.load(open(rj, encoding="utf-8-sig"))
            except Exception:  # noqa: BLE001
                continue
            for r in data.get("replacements", []):
                reps += 1
                for s in r.get("sounds", []):
                    if not os.path.isfile(os.path.join(pdir, "sounds", s.get("sound", ""))):
                        missing.append(s.get("sound", "?"))
        add(not missing and reps > 0, f"pacchetto «{meta.get('name', '?')}» {meta.get('version', '')}: "
                                      f"{reps} sostituzioni" + (f", file audio mancanti: {', '.join(missing[:4])}" if missing else ""))
        lines.append(f"    in {os.path.relpath(pdir, root)}")
        if missing:
            lines.append("    -> " + (
                "i suoni sono ricreabili: premi «Ripara i suoni mancanti» nella pagina Installa"
                if os.path.isfile(os.path.join(pdir, "ss_sounds.json")) else
                "mancano i file audio e il pacchetto non ha i dati di riserva: i modpack di r2modman non portano "
                "i file .ogg. Reinstalla lo zip del pacchetto (pagina Importa)"))
    log = os.path.join(bep, "LogOutput.log")
    if not os.path.isfile(log):
        add(None, "LogOutput.log non trovato: il gioco non e' mai stato avviato con BepInEx da qui")
        return lines
    text = open(log, encoding="utf-8", errors="ignore").read().splitlines()
    add(True, f"LogOutput.log trovato ({len(text)} righe)")
    sa = [l for l in text if "soundapi" in l.lower()]
    err = [l for l in text if re.search(r"error|exception", l, re.I) and re.search(r"sound|loaforc", l, re.I)]
    add(bool(sa), "SoundAPI risulta caricato nel log" if sa else "SoundAPI NON compare nel log (non e' stato caricato)")
    ver = [l for l in text if re.search(r"unity version|BepInEx 5\.", l, re.I)]
    steps = [l for l in sa if "(Step" in l or "pipeline" in l.lower() or "backend" in l.lower()]
    for l in (ver + steps)[:12]:
        lines.append("    " + l[:170])
    loaded = any("(Step 6)" in l for l in steps)
    add(loaded, "SoundAPI ha caricato i file audio dei pacchetti" if loaded else
        "SoundAPI NON ha finito di caricare i file audio (manca lo Step 6 nel log)")
    heard = sorted({m.group(1) for l in text for m in [re.search(r"Trovato '([^']+)'", l)] if m})
    if heard:
        add(True, f"suoni sostituiti sentiti in gioco: {len(heard)} ({', '.join(heard[:8])}"
                  + (", …" if len(heard) > 8 else "") + ")")
    else:
        add(False, "nessun suono sostituito e' stato riprodotto in questa partita "
                   "(se ne hai sentiti di originali che dovevano cambiare, la sostituzione non funziona)")
    sv = [l for l in text if "soundswapper volume" in l.lower() or "[diagnostica]" in l]
    if sv:
        add(True, "messaggi di SoundSwapper Volume:")
        for l in sv[:14]:
            lines.append("    " + l[:220])
    if err:
        add(False, "errori che riguardano i suoni:")
        for l in err[:6]:
            lines.append("    " + l[:170])
    return lines


# ---------------------------------------------------------------- riparazione dopo l'import di un modpack
def _iter_packs(profile):
    plugins = os.path.join(profile, "BepInEx", "plugins")
    if os.path.isdir(plugins):
        for sp in _find_files(plugins, r"^sound_pack\.json$"):
            yield os.path.dirname(sp)


def _expected_sounds(pdir):
    names = set()
    for rj in _find_files(os.path.join(pdir, "replacers"), r"\.json$"):
        try:
            data = json.load(open(rj, encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001
            continue
        for r in data.get("replacements", []):
            for s in r.get("sounds", []):
                if s.get("sound"):
                    names.add(s["sound"])
    return names


def audit_packs(profile):
    """Per ogni pacchetto di suoni del profilo: file audio mancanti e se ci sono i dati di riserva."""
    out = []
    for pdir in _iter_packs(profile):
        missing = sorted(n for n in _expected_sounds(pdir) if not os.path.isfile(os.path.join(pdir, "sounds", n)))
        out.append({"dir": pdir, "name": os.path.basename(pdir), "missing": missing,
                    "payload": os.path.isfile(os.path.join(pdir, "ss_sounds.json"))})
    return out


RETIRED_DIR = os.path.join(APPDIR, "pacchetti_rimossi")


def _same_dir(a, b):
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _meta_time(meta, fallback):
    for k in ("exported", "created"):
        try:
            return datetime.fromisoformat(meta[k]).timestamp()
        except (KeyError, TypeError, ValueError):
            pass
    return fallback


def _pack_time(pdir):
    """Quando e' stato fatto il pacchetto: data di esportazione, altrimenti data della cartella."""
    return _meta_time(_json_load(os.path.join(pdir, "ss_pack.json"), {}), os.path.getmtime(pdir))


def zip_time(zip_path):
    with zipfile.ZipFile(zip_path) as z:
        try:
            meta = json.loads(z.read("ss_pack.json").decode("utf-8-sig"))
        except (KeyError, ValueError):
            meta = {}
    return _meta_time(meta, os.path.getmtime(zip_path))


def _ours(pdir):
    return os.path.isfile(os.path.join(pdir, "ss_pack.json"))


def our_packs(profile):
    """Cartelle dei pacchetti fatti con Sound Swapper nel profilo."""
    return [p for p in _iter_packs(profile) if _ours(p)]


def foreign_packs(profile):
    """Pacchetti di suoni di altre mod (installati da r2modman): non li tocchiamo, li segnaliamo."""
    return [os.path.basename(p) for p in _iter_packs(profile) if not _ours(p)]


def installed_time(profile):
    """Data del pacchetto Sound Swapper installato (None se non ce n'e')."""
    times = [_pack_time(p) for p in our_packs(profile)]
    return max(times) if times else None


def keep_only(profile, keep):
    """Un solo pacchetto alla volta: toglie dal profilo tutti gli altri pacchetti Sound Swapper."""
    return retire_packs(p for p in our_packs(profile) if not _same_dir(p, keep))


def tidy_packs(profile):
    """Se ce n'e' piu' di uno (es. arrivati con un modpack) tiene solo il piu' recente."""
    packs = our_packs(profile)
    if len(packs) < 2:
        return []
    return keep_only(profile, max(packs, key=_pack_time))


def retire_packs(dirs):
    """Toglie i pacchetti dal profilo spostandoli in pacchetti_rimossi (cosi' si possono recuperare)."""
    dest = os.path.join(RETIRED_DIR, datetime.now().strftime("%Y-%m-%d_%H-%M-%S"))
    done = []
    for d in dict.fromkeys(os.path.normpath(x) for x in dirs):
        if not os.path.isdir(d):
            continue
        os.makedirs(dest, exist_ok=True)
        shutil.move(d, os.path.join(dest, os.path.basename(d)))
        done.append(os.path.basename(d))
    _prune_retired()
    return done


RETIRED_KEEP = 3


def _prune_retired():
    """Tiene solo le ultime RETIRED_KEEP rimozioni: le piu' vecchie si cancellano, niente accumulo."""
    if not os.path.isdir(RETIRED_DIR):
        return
    batches = sorted(d for d in os.listdir(RETIRED_DIR)
                     if re.fullmatch(r"\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d", d) and os.path.isdir(os.path.join(RETIRED_DIR, d)))
    for d in batches[:-RETIRED_KEEP]:
        shutil.rmtree(os.path.join(RETIRED_DIR, d), ignore_errors=True)


def repair_profile(profile):
    """Ricrea dai dati di riserva (ss_sounds.json) i file audio mancanti. Ritorna [(pacchetto, file)]."""
    fixed = []
    packs = audit_packs(profile)
    if packs and ensure_plugin(profile):
        fixed.append((PLUGIN_DIR, PLUGIN_DLL))
    for a in packs:
        if not (a["missing"] and a["payload"]):
            continue
        try:
            data = json.load(open(os.path.join(a["dir"], "ss_sounds.json"), encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001
            continue
        sounds_dir = os.path.normpath(os.path.join(a["dir"], "sounds"))
        for n in a["missing"]:
            info = data.get("sounds", {}).get(n)
            target = os.path.normpath(os.path.join(sounds_dir, n))
            if not info or not target.startswith(sounds_dir):
                continue
            raw = base64.b64decode(info["b64"])
            if info.get("sha256") and hashlib.sha256(raw).hexdigest() != info["sha256"]:
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as f:
                f.write(raw)
            fixed.append((a["name"], n))
    return fixed


# ---------------------------------------------------------------- carica un pacchetto nel progetto (per modificarlo)
def backup_project(project):
    """Copia del progetto prima di sostituirlo con un pacchetto: si recupera da Impostazioni."""
    _json_save(os.path.join(APPDIR, "project_backup.json"),
               {"saved": datetime.now().strftime("%d/%m/%Y %H:%M"), "project": project})


def load_backup():
    return _json_load(os.path.join(APPDIR, "project_backup.json"), None)


def import_pack_to_project(zip_path, project, mode="merge"):
    """Porta i suoni di un pacchetto nel progetto. mode:
      "replace": il progetto diventa il pacchetto (suoni, nome, autore); il progetto di prima va in copia;
      "merge":   si aggiungono i suoni del pacchetto; se un suono c'e' in entrambi vince la modifica piu' recente.
    Un progetto vuoto prende sempre nome e autore del pacchetto. Ritorna (aggiunti, tenuti_i_tuoi)."""
    info = inspect_pack(zip_path)
    stamp = re.sub(r"[^0-9]+", "", info["version"]) or str(int(time.time()))
    # ogni importazione nella sua cartella: un'importazione nuova non sovrascrive i file usati dal progetto
    base = os.path.normpath(os.path.join(APPDIR, "imported", f"{safe_name(info['author'])}-{safe_name(info['name'])}"))
    dest = os.path.join(base, stamp)
    os.makedirs(dest, exist_ok=True)
    found = []
    with zipfile.ZipFile(zip_path) as z:
        names = set(z.namelist())
        for rj in sorted(n for n in names if n.startswith("replacers/") and n.endswith(".json")):
            data = json.loads(z.read(rj).decode("utf-8-sig"))
            for r in data.get("replacements", []):
                sounds = r.get("sounds") or []
                sound = sounds[0].get("sound") if sounds else None
                if not sound or "sounds/" + sound not in names:
                    continue
                src = os.path.normpath(os.path.join(dest, sound))
                if not src.startswith(dest):
                    continue
                os.makedirs(os.path.dirname(src), exist_ok=True)
                with open(src, "wb") as f:
                    f.write(z.read("sounds/" + sound))
                matches = r["matches"] if isinstance(r.get("matches"), list) else [r.get("matches", "")]
                for m in matches:
                    clip = m.split(":")[-1].strip()
                    if clip and not clip.startswith("#"):
                        found.append((clip, src))
    pack_time = float(info.get("exported") or os.path.getmtime(zip_path))
    if mode == "replace" or not project.get("replacements"):
        if project.get("replacements"):
            backup_project(json.loads(json.dumps(project)))
        project["replacements"], project["mtimes"] = {}, {}
        project.update(name=info["name"], author=info["author"], version=info["version"])
    mtimes = project.setdefault("mtimes", {})
    added = kept = 0
    for clip, src in found:
        t_new = float(info["mtimes"].get(clip, pack_time))
        if clip in project["replacements"] and mtimes.get(clip, 0) > t_new:
            kept += 1                       # la tua modifica di questo suono e' piu' recente
            continue
        project["replacements"][clip] = {**DEFAULT_ENTRY, "src": src}
        mtimes[clip] = t_new
        added += 1
    return added, kept


# ---------------------------------------------------------------- versioni e livelli dei file installati
def parse_version(v):
    nums = [int(x) for x in re.findall(r"\d+", str(v))[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def installed_pack_version(profile, info):
    sp = os.path.join(install_dir(profile, info), "sound_pack.json")
    try:
        return json.load(open(sp, encoding="utf-8-sig")).get("version")
    except Exception:  # noqa: BLE001
        return None


def levels_report(root, game, index):
    """Confronta il livello dei file installati con quello degli originali (utile se in gioco il volume non torna)."""
    import datetime

    lines = []
    for pdir in _iter_packs(root):
        for rj in _find_files(os.path.join(pdir, "replacers"), r"\.json$"):
            try:
                data = json.load(open(rj, encoding="utf-8-sig"))
            except Exception:  # noqa: BLE001
                continue
            for r in data.get("replacements", []):
                clip = str(r.get("matches", "")).split(":")[-1].strip()
                sounds = r.get("sounds") or []
                f = os.path.join(pdir, "sounds", sounds[0].get("sound", "")) if sounds else ""
                if not (clip in index and os.path.isfile(f)):
                    continue
                n, o, unit = measure_pair(f, extract_original(game, clip, index[clip]))
                if n is None or o is None:
                    continue
                when = datetime.datetime.fromtimestamp(os.path.getmtime(f)).strftime("%d/%m %H:%M")
                lines.append(f"  {clip}: originale {o:.1f} · installato {n:.1f} {unit}  ({n - o:+.1f})   file del {when}")
    if lines:
        lines.insert(0, "Livelli dei file installati rispetto agli originali (confronto sul file: "
                        "il gioco puo' comportarsi diversamente):")
    return lines


# ---------------------------------------------------------------- mod "SoundSwapper Volume" (cursori in REPOConfig)
PLUGIN_DIR = "SoundSwapper-Volume"
PLUGIN_DLL = "SoundSwapperVolume.dll"


def plugin_source():
    p = os.path.join(resource_dir(), "assets", "plugin", PLUGIN_DLL)
    return p if os.path.isfile(p) else None


def ensure_plugin(profile):
    """Copia (o aggiorna) la mod del volume nel profilo. True se l'ha scritta, False se c'era gia', None se non puo'."""
    src = plugin_source()
    plugins = os.path.join(profile, "BepInEx", "plugins")
    if not src or not os.path.isdir(plugins):
        return None
    dest = os.path.join(plugins, PLUGIN_DIR, PLUGIN_DLL)
    if os.path.isfile(dest) and sha256_file(dest) == sha256_file(src):
        return False
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(src, dest)
        return True
    except OSError:  # gioco aperto: la DLL e' in uso
        return None


# ---------------------------------------------------------------- proprietari dei suoni (mostri, oggetti, livelli...)
def load_owners(game, index):
    """Mappa suono -> proprietario salvata, se e' ancora valida per questo gioco e questo elenco di suoni."""
    import gamemap

    d = _json_load(os.path.join(APPDIR, "owners.json"), None)
    if (d and d.get("game", "").lower() == (game or "").lower() and d.get("version") == gamemap.VERSION
            and d.get("n") == len(index)):
        return d
    return None


def build_owners(game, index, progress=None):
    import gamemap

    d = gamemap.build(game, index, progress)
    d.update(game=game, n=len(index))
    _json_save(os.path.join(APPDIR, "owners.json"), d)
    return d


# ---------------------------------------------------------------- pacchetti installati in un profilo
def installed_packs(profile):
    """[(nome, versione, cartella)] dei pacchetti di suoni installati nel profilo."""
    out = []
    for pdir in _iter_packs(profile):
        meta = _json_load(os.path.join(pdir, "sound_pack.json"), {})
        out.append((meta.get("name") or os.path.basename(pdir), meta.get("version", ""), pdir))
    return sorted(out, key=lambda p: p[0].lower())


def remove_packs(profile):
    """Toglie dal profilo tutti i pacchetti di suoni (la mod del volume resta). Ritorna quanti ne ha tolti."""
    n = 0
    plugins = os.path.normpath(os.path.join(profile, "BepInEx", "plugins"))
    for _, _, pdir in installed_packs(profile):
        pdir = os.path.normpath(pdir)
        if pdir.startswith(plugins) and pdir != plugins:
            shutil.rmtree(pdir, ignore_errors=True)
            n += 1
    return n
