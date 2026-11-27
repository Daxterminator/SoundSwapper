"""Ricostruisce la mod del volume e l'exe SENZA cambiare versione e senza creare zip: per le prove.

Uso:   python build.py
Per una versione da dare agli amici usa invece release.py (aumenta il numero e crea lo zip in Release).
"""
import os
import re
import shutil
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))


def _running():
    """True solo se e' aperto l'exe della cartella di build (la copia stabile in un'altra cartella non da' fastidio)."""
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        "(Get-Process SoundSwapper -ErrorAction SilentlyContinue).Path"], capture_output=True, text=True)
    dist = os.path.normcase(os.path.join(BASE, "dist"))
    return any(os.path.normcase(line.strip()).startswith(dist) for line in r.stdout.splitlines() if line.strip())


def build():
    """Compila mod ed exe e prova l'exe. Ritorna None se tutto va bene, altrimenti il messaggio d'errore."""
    if _running():
        return "Chiudi Sound Swapper prima di ricostruire (l'exe in uso non si puo' sovrascrivere)."

    plugin_dir = os.path.join(BASE, "plugin")
    r = subprocess.run(["dotnet", "build", "-c", "Release", "-nologo"], cwd=plugin_dir, capture_output=True, text=True)
    if r.returncode != 0:
        return "Compilazione della mod del volume fallita:\n" + r.stdout[-1500:]
    os.makedirs(os.path.join(BASE, "assets", "plugin"), exist_ok=True)
    shutil.copyfile(os.path.join(plugin_dir, "bin", "Release", "netstandard2.1", "SoundSwapperVolume.dll"),
                    os.path.join(BASE, "assets", "plugin", "SoundSwapperVolume.dll"))

    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--name", "SoundSwapper",
           "--icon", os.path.join("assets", "icon.ico"), "--add-data", "assets;assets",
           "--collect-all", "UnityPy", "--collect-all", "imageio_ffmpeg", "--collect-all", "tkinterdnd2",
           "--collect-all", "customtkinter", "--collect-all", "fmod_toolkit", "--collect-all", "texture2ddecoder",
           "--collect-all", "etcpak", "--collect-all", "astc_encoder", "--collect-all", "archspec", "soundswapper.py"]
    r = subprocess.run(cmd, cwd=BASE, capture_output=True, text=True)
    if r.returncode != 0:
        return "Build dell'exe fallita:\n" + r.stderr[-1500:]

    version = re.search(r'APP_VERSION = "([^"]+)"', open(os.path.join(BASE, "soundcore.py"), encoding="utf8").read()).group(1)
    readme = open(os.path.join(BASE, "LEGGIMI.txt"), encoding="utf8").read().replace("{VERSION}", f"v{version}")
    open(os.path.join(BASE, "dist", "SoundSwapper", "LEGGIMI.txt"), "w", encoding="utf8").write(readme)

    exe = os.path.join(BASE, "dist", "SoundSwapper", "SoundSwapper.exe")
    out = os.path.join(os.environ.get("TEMP", BASE), "core_selftest.txt")
    if os.path.exists(out):
        os.remove(out)
    subprocess.run([exe, "--core-selftest", out], timeout=300)
    res = open(out, encoding="utf8").read() if os.path.exists(out) else "nessun risultato"
    if not res.strip().endswith("OK"):
        return "Il test dell'exe e' fallito:\n" + res
    return None


if __name__ == "__main__":
    err = build()
    if err:
        sys.exit(err)
    print("Build ok: dist\\SoundSwapper\\SoundSwapper.exe (versione invariata, nessuno zip creato)")
