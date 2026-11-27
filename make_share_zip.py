"""Crea lo zip da condividere: la cartella del programma con le istruzioni. Uso: python make_share_zip.py"""
import os
import re
import zipfile

base = os.path.dirname(os.path.abspath(__file__))
version = re.search(r'APP_VERSION = "([^"]+)"', open(os.path.join(base, "soundcore.py"), encoding="utf8").read()).group(1)
folder = f"SoundSwapper_v{version}"
dist = os.path.join(base, "dist", "SoundSwapper")
out = os.path.join(os.path.dirname(base), "Release", f"{folder}.zip")
os.makedirs(os.path.dirname(out), exist_ok=True)

readme = open(os.path.join(base, "LEGGIMI.txt"), encoding="utf8").read().replace("{VERSION}", f"v{version}")
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
    z.writestr(f"{folder}/LEGGIMI.txt", readme)
    for root, _, files in os.walk(dist):
        for f in files:
            full = os.path.join(root, f)
            rel = os.path.relpath(full, dist).replace("\\", "/")
            if rel != "LEGGIMI.txt":
                z.write(full, f"{folder}/{rel}")
print(round(os.path.getsize(out) / 1024 / 1024, 1), "MB ->", out)
