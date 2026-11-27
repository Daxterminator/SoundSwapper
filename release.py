"""Versione da dare agli amici: aumenta il numero, ricostruisce tutto (build.py), crea lo zip e aggiorna CHANGELOG.md.
Da usare solo quando si pubblica: per le prove basta  python build.py

Uso:   python release.py "cosa e' cambiato"            (patch: 1.1.2 -> 1.1.3)
       python release.py --minor "nuova funzione"      (1.1.3 -> 1.2.0)
       python release.py --major "cambio grande"       (1.2.0 -> 2.0.0)
Gli zip finiscono in  Mods\\REPO\\Release\\SoundSwapper_vX.Y.Z.zip  e non vengono mai sovrascritti.
"""
import datetime
import os
import re
import subprocess
import sys

from build import BASE, build

core_py = os.path.join(BASE, "soundcore.py")
release_dir = os.path.join(os.path.dirname(BASE), "Release")
args = sys.argv[1:]
kind = "patch"
for k in ("major", "minor", "patch"):
    if f"--{k}" in args:
        kind = k
        args.remove(f"--{k}")
note = " ".join(args).strip() or "Miglioramenti e correzioni."

text = open(core_py, encoding="utf8").read()
cur = re.search(r'APP_VERSION = "(\d+)\.(\d+)\.(\d+)"', text)
major, minor, patch = (int(x) for x in cur.groups())
if kind == "major":
    major, minor, patch = major + 1, 0, 0
elif kind == "minor":
    minor, patch = minor + 1, 0
else:
    patch += 1
new = f"{major}.{minor}.{patch}"
zip_path = os.path.join(release_dir, f"SoundSwapper_v{new}.zip")
if os.path.exists(zip_path):
    sys.exit(f"{zip_path} esiste gia': non lo sovrascrivo.")

open(core_py, "w", encoding="utf8", newline="\n").write(text.replace(cur.group(0), f'APP_VERSION = "{new}"', 1))
print("versione", ".".join(cur.groups()), "->", new)

err = build()
if err:
    open(core_py, "w", encoding="utf8", newline="\n").write(text)   # ripristina la versione
    sys.exit(err + "\nVersione ripristinata.")

os.makedirs(release_dir, exist_ok=True)
subprocess.run([sys.executable, os.path.join(BASE, "make_share_zip.py")], cwd=BASE, check=True)

log = os.path.join(BASE, "CHANGELOG.md")
head = open(log, encoding="utf8").read() if os.path.exists(log) else "# Sound Swapper - novita' per versione\n"
title, _, rest = head.partition("\n")
entry = f"\n## v{new} - {datetime.date.today().isoformat()}\n- {note}\n"
open(log, "w", encoding="utf8", newline="\n").write(title + "\n" + entry + rest)
print("creato", zip_path)
