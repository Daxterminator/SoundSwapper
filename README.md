# Sound Swapper

Programma per Windows che sostituisce i suoni di R.E.P.O. creando pacchetti per
[loaforcsSoundAPI](https://thunderstore.io/c/repo/p/loaforc/loaforcsSoundAPI/) nei profili di r2modman.
Il gioco non viene mai modificato.

## Scaricare

Lo zip pronto è nella pagina **Releases**: estrailo e apri `SoundSwapper.exe`.
Le istruzioni sono nel `LEGGIMI.txt` dentro lo zip.

## Compilare

- Python 3.12 con `pip install customtkinter tkinterdnd2 UnityPy imageio-ffmpeg pyinstaller pillow`
- .NET SDK per la mod del volume (`plugin/`). Le DLL di riferimento non sono nel repository:
  copia in `plugin/lib/` `BepInEx.dll` (dal profilo r2modman, `BepInEx/core`) e
  `UnityEngine.dll`, `UnityEngine.CoreModule.dll`, `UnityEngine.AudioModule.dll`
  (dalla cartella del gioco, `REPO_Data/Managed`).
- `python build.py` crea `dist/SoundSwapper`.
