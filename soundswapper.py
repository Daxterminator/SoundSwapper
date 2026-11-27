"""Sound Swapper - sostituisci i suoni di R.E.P.O. con i tuoi."""
import copy
import ctypes
import hashlib
import os
import re
import queue
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import customtkinter as ctk

import gamemap as gm
import soundcore as sc
import wikiimg as wi

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    _DnDBase = TkinterDnD.DnDWrapper
except Exception:  # drag&drop opzionale
    DND_FILES, TkinterDnD, _DnDBase = None, None, object

try:
    import winsound
except ImportError:  # non-Windows: l'ascolto è disabilitato
    winsound = None

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

BG = "#16191d"
PANEL = "#1f2329"
PANEL2 = "#262b32"
ACCENT = "#3b82f6"
GREEN = "#4ade80"
AMBER = "#fbbf24"
RED = "#ef4444"
MUTED = "#8b95a3"
AUDIO_TYPES = [("Audio", "*.mp3 *.wav *.ogg *.flac *.m4a *.aac *.wma *.opus"), ("Tutti i file", "*.*")]

# ---- icone: i simboli nel testo ("✔ Fatto") diventano icone di Windows (Segoe MDL2 Assets), nitide a ogni DPI
_ICON_FONT = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "segmdl2.ttf")
GLYPHS = {"✔": "\ue73e", "✖": "\ue711", "⚠": "\ue7ba", "▶": "\ue768", "■": "\ue71a", "⏳": "\ue916",
          "↺": "\ue7a7", "⬇": "\ue896", "🔍": "\ue721", "🔎": "\ue721", "🛠": "\ue90f", "🏠": "\ue80f",
          "📦": "\ue7b8", "⚙": "\ue713", "←": "\ue72b", "▸": "\ue76c", "▾": "\ue70d", "★": "\ue734"}
_SYM_RE = re.compile(r"^(\s*)(" + "|".join(map(re.escape, GLYPHS)) + r")\s*")
_icon_cache = {}


def glyph_image(sym, color, px, gap):
    """CTkImage dell'icona, disegnata 4 volte piu' grande e ridotta da CTk secondo il DPI dello schermo."""
    key = (sym, color, px, gap)
    if key not in _icon_cache:
        from PIL import Image, ImageDraw, ImageFont
        k = 4
        big, g = px * k, gap * k
        img = Image.new("RGBA", (big + g, big), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        f = ImageFont.truetype(_ICON_FONT, int(big * 0.9))
        x0, y0, x1, y1 = d.textbbox((0, 0), GLYPHS[sym], font=f)
        d.text(((big - (x1 - x0)) / 2 - x0, (big - (y1 - y0)) / 2 - y0), GLYPHS[sym], font=f, fill=color)
        _icon_cache[key] = ctk.CTkImage(light_image=img, dark_image=img, size=(px + gap, px))
    return _icon_cache[key]


class _Iconic:
    """Mixin per CTkLabel/CTkButton: un simbolo a inizio testo diventa un'icona a sinistra."""
    _GAP = 0

    def _iconic_init(self, kw):
        self._own_image = kw.get("image") is not None
        self._auto_icon = None
        if kw.get("text") and not self._own_image and _SYM_RE.match(kw["text"]):
            self.configure(text=kw["text"])

    def _resolve(self, value, default):
        if isinstance(value, (tuple, list)):
            value = value[1] if ctk.get_appearance_mode() == "Dark" else value[0]
        return value if isinstance(value, str) and value.startswith("#") else default

    def _icon_kw(self, kw):
        if getattr(self, "_own_image", True) or ("text" not in kw and not ("text_color" in kw and self._auto_icon)):
            return kw
        text = kw.get("text")
        if text is None:
            sym = self._auto_icon
        else:
            m = _SYM_RE.match(text)
            if not m:
                if self._auto_icon:
                    self._auto_icon = None
                    kw["image"] = None
                return kw
            sym = m.group(2)
            kw["text"] = "\n".join(_SYM_RE.sub(r"\1", line, count=1) for line in text.split("\n"))
        color = self._resolve(kw.get("text_color") or self.cget("text_color"), "#dce4ee")
        font = self.cget("font")
        size = font.cget("size") if isinstance(font, ctk.CTkFont) else (font[1] if isinstance(font, tuple) else 13)
        px = max(10, round(abs(size) * 1.05))
        kw["image"] = glyph_image(sym, color, px, round(px * self._GAP))
        kw["compound"] = "left"
        self._auto_icon = sym
        return kw


class IconLabel(_Iconic, ctk.CTkLabel):
    _GAP = 0.55

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._iconic_init(kw)

    def configure(self, require_redraw=False, **kw):
        kw = self._icon_kw(kw)
        drop = "image" in kw and kw["image"] is None
        super().configure(require_redraw, **kw)
        if drop:
            self._label.configure(image="")


class IconButton(_Iconic, ctk.CTkButton):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._iconic_init(kw)

    def configure(self, require_redraw=False, **kw):
        kw = self._icon_kw(kw)
        super().configure(require_redraw or "image" in kw, **kw)


ctk.CTkLabel, ctk.CTkButton = IconLabel, IconButton  # tutto il modulo usa le versioni con icone


class _Tooltip:
    """Riquadro con un testo che compare passando col mouse sopra un elemento (text_fn: testo attuale, "" = niente)."""

    def __init__(self, widget, text_fn):
        self.widget, self.text_fn, self.win = widget, text_fn, None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")

    def show(self, e):
        text = self.text_fn()
        if not text or self.win is not None:
            return
        try:
            f = ctk.ScalingTracker.get_widget_scaling(self.widget)
        except Exception:  # noqa: BLE001
            f = 1.0
        self.win = tk.Toplevel(self.widget)
        self.win.wm_overrideredirect(True)
        self.win.attributes("-topmost", True)
        tk.Label(self.win, text=text, bg="#2b3038", fg="#e6e9ee", justify="left", wraplength=int(300 * f),
                 padx=int(10 * f), pady=int(8 * f), font=("Segoe UI", -int(13 * f)), bd=1, relief="solid").pack()
        self.win.update_idletasks()
        x = e.x_root - self.win.winfo_width() - int(8 * f)       # a sinistra del puntatore: il pannello e' a destra
        self.win.geometry(f"+{max(0, x)}+{e.y_root + int(14 * f)}")

    def hide(self, e=None):
        if self.win is not None:
            self.win.destroy()
            self.win = None


def _fit_square(path, size=256):
    """Immagine della wiki centrata in un quadrato trasparente (le proporzioni restano quelle originali)."""
    from PIL import Image

    im = Image.open(path).convert("RGBA")
    im.thumbnail((size, size))
    sq = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sq.paste(im, ((size - im.width) // 2, (size - im.height) // 2), im)
    return sq


def _placeholder(cat, size=256):
    """Icona di categoria quando manca l'immagine: mostro, scatola, mappa, puntini."""
    from PIL import Image, ImageDraw

    colors = {"mostri": (122, 34, 40), "valori": (150, 100, 26), "livelli": (34, 104, 72), "varie": (54, 66, 86)}
    bg = colors.get(cat, (54, 66, 86)) + (255,)
    s = size
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, s - 1, s - 1), radius=s // 6, fill=bg)
    white = (240, 240, 240, 255)
    lw = max(2, s // 40)
    if cat == "mostri":                 # testa a cupola con gli occhi, come l'icona del gioco
        d.pieslice((s * .2, s * .2, s * .8, s * .8), 180, 360, fill=white)
        d.rectangle((s * .2, s * .5, s * .8, s * .6), fill=white)
        for cx in (.38, .62):
            d.ellipse((s * (cx - .09), s * .3, s * (cx + .09), s * .48), fill=bg)
            d.ellipse((s * (cx - .035), s * .37, s * (cx + .035), s * .44), fill=white)
        d.rectangle((s * .2, s * .66, s * .8, s * .73), fill=white)
    elif cat == "valori":               # scatola di cartone
        d.polygon([(s * .2, s * .38), (s * .5, s * .25), (s * .8, s * .38), (s * .5, s * .51)], fill=(250, 230, 190, 255))
        d.polygon([(s * .2, s * .38), (s * .5, s * .51), (s * .5, s * .8), (s * .2, s * .67)], fill=(232, 200, 150, 255))
        d.polygon([(s * .8, s * .38), (s * .5, s * .51), (s * .5, s * .8), (s * .8, s * .67)], fill=(205, 168, 118, 255))
        d.line([(s * .35, s * .315), (s * .65, s * .445)], fill=(150, 108, 58, 255), width=lw * 2)
    elif cat == "livelli":              # mappa piegata con puntina
        d.polygon([(s * .16, s * .3), (s * .38, s * .22), (s * .62, s * .3), (s * .84, s * .22),
                   (s * .84, s * .72), (s * .62, s * .8), (s * .38, s * .72), (s * .16, s * .8)], fill=white)
        d.line([(s * .38, s * .22), (s * .38, s * .72)], fill=bg, width=lw)
        d.line([(s * .62, s * .3), (s * .62, s * .8)], fill=bg, width=lw)
        d.ellipse((s * .43, s * .38, s * .57, s * .52), fill=(214, 64, 64, 255))
    else:                               # varie: tre puntini
        for cx in (.3, .5, .7):
            d.ellipse((s * (cx - .075), s * .425, s * (cx + .075), s * .575), fill=white)
    return img


class App(ctk.CTk, _DnDBase):
    def __init__(self):
        super().__init__()
        self.dnd = False
        if TkinterDnD:
            try:
                self.TkdndVersion = TkinterDnD._require(self)
                self.dnd = True
            except Exception:
                self.dnd = False
        self.title(f"Sound Swapper v{sc.APP_VERSION}  -  R.E.P.O.")
        self._set_icon()
        self.after(300, self._set_icon)  # customtkinter imposta la sua icona dopo l'avvio: la sostituiamo
        self.geometry("1240x760")
        self.minsize(1040, 640)
        self.configure(fg_color=BG)

        self.settings = sc.load_settings()
        sc.MATCH_BOOST_DB = float(self.settings.get("match_boost", sc.MATCH_BOOST_DB))
        self.project = sc.load_project()
        self.game = self.settings.get("game") or sc.find_game()
        self.index = (sc.load_index(self.game) or {}) if self.game else {}
        self.cur = None  # nome clip selezionato
        self.cur_src = ""
        self.cur_src_dur = None
        self.import_zip = ""
        self.last_export = ""
        self.q = queue.Queue()
        self.busy = False
        self._tok = 0              # invalida le anteprime in corso quando si preme Ferma
        self._preparing = False
        self._play_end = 0.0
        self._ab_after = None
        self._installing = False   # installazione nel gioco in corso (Aggiorna installa da solo)
        self._install_again = False
        self.v_autoinst = tk.BooleanVar(value=bool(self.settings.get("auto_install", True)))
        self.play_btns = []        # (pulsante, testo normale): diventano "Ferma" mentre suona

        self._trees = []           # (elenco, larghezze base delle colonne): si ingrandiscono con lo schermo
        self.v_prof = tk.StringVar()
        self.m_profs, self.deps_lbls, self.res_lbls, self.profiles = [], [], [], {}
        self.import_zip, self.import_info = "", None
        self.owners = None         # mappa suono -> proprietario (mostro, oggetto, livello...)
        self.owner_clips = {}
        self.lib_view = "gallery"  # "gallery" (riquadri) o "list" (elenco completo)
        self.lib_cat = "mostri"
        self.lib_owner = None      # proprietario aperto nella galleria
        self._icons = {}
        self.owner_images = {}     # chiave proprietario -> immagine scaricata dalla wiki
        self._img_cache = {}
        self._cards_key = None
        self._card_subs = {}
        self._card_badges = {}
        self._style_tree()
        self._build_layout()
        self._apply_list_scale(force=True)
        self._sliders_ignore_wheel(self)
        # ridimensionamento: durante il trascinamento l'area centrale resta un'immagine ferma (vedi _start_resize)
        self._resizing, self._resize_job, self._resize_overlay, self._resize_ready = False, None, None, False
        self._last_size = None
        self.bind("<Configure>", self._on_root_configure, add="+")
        self.after(1500, self._arm_resize)
        self.show("home")
        self.after(100, self._poll)
        self.protocol("WM_DELETE_WINDOW", self._close)
        if self.game and not self.index:
            self.rescan()
        else:
            self.refresh_lib()
        self.refresh_reps()
        self.after(300, self.load_owners)

    def _arm_resize(self):
        self._last_size = (self.winfo_width(), self.winfo_height())
        self._resize_ready = True

    def _on_root_configure(self, e):
        """CustomTkinter ridisegna tutti i suoi elementi a ogni pixel di ridimensionamento (lento): mentre si
        trascina il bordo l'area centrale viene sostituita da una sua immagine e ridisegnata una volta sola alla fine."""
        if e.widget is not self or not self._resize_ready:
            return
        size = (e.width, e.height)
        if size == self._last_size:
            return
        self._last_size = size
        if not self._resizing:
            self._start_resize()
        if self._resize_job:
            self.after_cancel(self._resize_job)
        self._resize_job = self.after(250, self._end_resize)

    def _start_resize(self):
        self._resizing = True
        try:
            from PIL import ImageGrab, ImageTk

            c = self.content
            x, y, w, h = c.winfo_rootx(), c.winfo_rooty(), c.winfo_width(), c.winfo_height()
            self._resize_photo = ImageTk.PhotoImage(ImageGrab.grab(bbox=(x, y, x + w, y + h)))
            self._resize_overlay = tk.Label(self, image=self._resize_photo, bd=0, bg=BG)
            self._resize_overlay.place(x=c.winfo_x(), y=c.winfo_y())
        except Exception:  # noqa: BLE001  senza immagine resta solo lo sfondo per un attimo
            self._resize_overlay = None
        self.content.grid_remove()

    def _end_resize(self):
        self._resize_job = None
        self._resizing = False
        self.content.grid()
        if self._resize_overlay is not None:
            self._resize_overlay.destroy()
            self._resize_overlay = None

    def _set_icon(self):
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        try:
            self.iconbitmap(os.path.join(base, "assets", "icon.ico"))
        except tk.TclError:
            pass
        self.after(300, lambda: self._hd_icon(os.path.join(base, "assets", "icon.ico")))

    def _hd_icon(self, ico):
        """Tk mette nella barra delle applicazioni l'icona da 32 px anche su schermi 4K (e Windows la ingrandisce,
        sfocata): qui si carica dal file .ico la misura giusta per i DPI dello schermo."""
        try:
            u = ctypes.windll.user32
            u.LoadImageW.restype = ctypes.c_void_p
            u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
            hwnd = u.GetParent(self.winfo_id()) or self.winfo_id()
            dpi = u.GetDpiForWindow(hwnd) or 96
            for which, base_px in ((1, 32), (0, 16)):  # ICON_BIG, ICON_SMALL
                px = round(base_px * dpi / 96)
                h = u.LoadImageW(None, ico, 1, px, px, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
                if h:
                    u.SendMessageW(hwnd, 0x80, which, h)  # WM_SETICON
        except (AttributeError, OSError):
            pass

    # ---------------------------------------------------------- infrastruttura
    def _poll(self):
        try:
            while True:
                fn = self.q.get_nowait()
                try:
                    fn()
                except Exception as e:  # noqa: BLE001  un errore non deve fermare l'interfaccia
                    self.status(f"Errore: {e}", RED)
        except queue.Empty:
            pass
        prep, playing = self._preparing, self.is_playing()
        active = getattr(self, "_active_btn", None) if (prep or playing) else None
        state = (prep, playing, active)
        if state != getattr(self, "_btn_state", None):
            self._btn_state = state
            for b, text in self.play_btns:
                b.configure(text=("⏳  Preparo…" if prep else "■  Ferma") if b is active else text)
        self._apply_list_scale()
        self.after(80, self._poll)

    def bg(self, work, done=None, fail=None):
        def run():
            try:
                res = work()
                if done:
                    self.q.put(lambda: done(res))
            except Exception as e:  # noqa: BLE001
                err = e
                self.q.put(lambda: (fail or self._err)(err))

        threading.Thread(target=run, daemon=True).start()

    def _err(self, e):
        self.status(f"Errore: {e}", RED)
        messagebox.showerror("Errore", str(e))

    def status(self, text, color=MUTED):
        self.lbl_status.configure(text=text, text_color=color)

    def autosave(self):
        sc.save_project(self.project)
        self.btn_reps.configure(text=f"★  Sostituzioni  ({len(self.project['replacements'])})")

    def _close(self):
        self.stop_sound()
        try:
            sc.save_project(self.project)
            sc.save_settings(self.settings)
        finally:
            self.destroy()

    def _enable_drop(self, widget, handler):
        if not self.dnd:
            return
        try:
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", lambda e: handler(self.tk.splitlist(e.data)[0]))
        except Exception:
            pass

    # ---------------------------------------------------------- audio
    def play_wav(self, path):
        if winsound and path and os.path.isfile(path):
            self._play_end = time.time() + (sc.wav_duration(path) or 0) + 0.1
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)

    def stop_sound(self):
        if winsound:
            winsound.PlaySound(None, winsound.SND_PURGE)

    def is_playing(self):
        return time.time() < self._play_end

    def cancel_play(self):
        self._tok += 1
        self._preparing = False
        self._play_end = 0.0
        if self._ab_after:
            self.after_cancel(self._ab_after)
            self._ab_after = None
        self.stop_sound()
        self.status("")

    def _begin(self):
        """True se l'anteprima puo' partire. Se sta suonando o caricando, la ferma e ritorna False."""
        if self.is_playing() or self._preparing:
            self.cancel_play()
            return False
        self._tok += 1
        return True

    def _prepare(self, work, then, text):
        tok = self._tok
        self._preparing = True
        self.status(text)

        def finish(res):
            if tok != self._tok:
                return
            self._preparing = False
            self.status("")
            then(res)

        def fail(e):
            if tok == self._tok:
                self._preparing = False
                self._err(e)

        self.bg(work, finish, fail)

    def get_original(self, name, then):
        if not self.game or name not in self.index:
            self.status("Gioco non trovato: imposta il percorso in Impostazioni.", AMBER)
            return
        self._prepare(lambda: sc.extract_original(self.game, name, self.index[name]), then,
                      "Carico l'originale… (la prima volta ci vogliono circa 10 secondi)")

    def _begin_for(self, btn):
        """Come _begin, ma legato a un pulsante: ripremuto annulla, un altro pulsante interrompe e riparte."""
        if self.is_playing() or self._preparing:
            same = getattr(self, "_active_btn", None) is btn
            self.cancel_play()
            if same:
                return False
        self._tok += 1
        self._active_btn = btn
        return True

    def play_original(self, name=None):
        name = name or self.cur
        if name and self._begin_for(self.btn_orig):
            self.get_original(name, self.play_wav)

    def render_preview(self, entry, name, then):
        key = hashlib.md5((repr(sorted(entry.items())) + name + f"{sc.MATCH_BOOST_DB}v4").encode()).hexdigest()[:12]
        out = os.path.join(sc.TMPDIR, f"prev_{key}.wav")
        cached = os.path.join(sc.TMPDIR, "orig", sc.safe_name(name) + ".wav")

        def work():
            orig = cached if os.path.isfile(cached) else None
            if not os.path.isfile(out):
                _, o = sc.render_clip(entry, out, "wav", self.game, self.index, name)
                orig = o or orig
            return out, (sc.measure_pair(out, orig) if orig else None)

        def done(res):
            path, levels = res
            self._show_levels(levels)
            then(path)

        self._prepare(work, done, "Preparo l'anteprima…")

    def _show_levels(self, levels):
        if not levels or levels[0] is None or levels[1] is None:
            return
        new, orig, unit = levels
        diff = new - orig
        hint = "uguale" if abs(diff) < 1.0 else (f"{abs(diff):.1f} dB più forte" if diff > 0 else f"{abs(diff):.1f} dB più piano")
        self.lbl_levels.configure(text=f"Livelli ({unit}): originale {orig:.1f} · nuovo {new:.1f}  →  {hint}")

    # ---------------------------------------------------------- stile
    def _style_tree(self):
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground="#e6e9ee", borderwidth=0)
        st.configure("Treeview.Heading", background=PANEL2, foreground=MUTED, relief="flat")
        st.map("Treeview", background=[("selected", "#2d4a7c")], foreground=[("selected", "#ffffff")])
        st.map("Treeview.Heading", background=[("active", PANEL2)])
        st.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])

    LIST_SCALES = {"Automatica": 1.0, "Più piccola": 0.85, "Più grande": 1.25, "Molto grande": 1.5}

    def _list_factor(self):
        """Ingrandimento di Windows (come il resto della finestra) per la scelta fatta in Impostazioni."""
        try:
            win = ctk.ScalingTracker.get_window_scaling(self)
        except Exception:  # noqa: BLE001
            win = 1.0
        return win * self.LIST_SCALES.get(self.settings.get("list_scale", "Automatica"), 1.0)

    def _apply_list_scale(self, force=False):
        """Testo, righe, intestazioni e colonne degli elenchi in proporzione allo schermo (i monitor 4K li
        ingrandiscono al 150-200%: senza questo gli elenchi restavano minuscoli)."""
        f = self._list_factor()
        if not force and abs(f - getattr(self, "_list_f", 0.0)) < 0.01:
            return
        self._list_f = f

        def px(n):
            return max(1, round(n * f))

        st = ttk.Style(self)
        st.configure("Treeview", rowheight=px(28), font=("Segoe UI", -px(13)), indent=px(20))
        st.configure("Treeview.Heading", font=("Segoe UI", -px(12), "bold"), padding=px(6))
        st.configure("Treeview.Item", indicatorsize=px(10))     # freccette per aprire i gruppi
        for tree, widths in self._trees:
            tree.tag_configure("grp", font=("Segoe UI", -px(13), "bold"))
            for cid, w in widths.items():
                tree.column(cid, width=px(w))

    def _sliders_ignore_wheel(self, widget):
        """CustomTkinter 6 fa muovere i cursori con la rotella: la rotella deve solo scorrere il pannello."""
        for child in widget.winfo_children():
            if isinstance(child, ctk.CTkSlider):
                for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                    try:
                        child._canvas.unbind(seq)
                    except (AttributeError, tk.TclError):
                        pass
            self._sliders_ignore_wheel(child)

    def restore_backup(self):
        b = sc.load_backup()
        if not b:
            self.lbl_set.configure(text="Non c'è un progetto precedente da recuperare.", text_color=AMBER)
            return
        p = b["project"]
        if not messagebox.askyesno("Recupera progetto", f"Recuperare il progetto «{p.get('name')}» "
                                                        f"({len(p.get('replacements', {}))} suoni) salvato il {b['saved']}?\n"
                                                        "Il progetto attuale verrà sostituito (e messo a sua volta in copia)."):
            return
        if self.project.get("replacements"):
            sc.backup_project(self.project)
        self.project = {**sc.new_project(), **p}
        self.autosave()
        self._cards_key = None
        self.refresh_lib()
        self.refresh_reps()
        self.lbl_set.configure(text=f"✔ Progetto «{p.get('name')}» recuperato.", text_color=GREEN)

    def _toggle_wiki(self):
        self.settings["wiki_images"] = self.v_wiki.get()
        sc.save_settings(self.settings)
        if self.v_wiki.get():
            self.load_wiki()
        else:
            self.owner_images = {}
            self._img_cache.clear()
            self._cards_key = None
            self.refresh_lib()

    def _set_list_scale(self, value):
        self.settings["list_scale"] = value
        sc.save_settings(self.settings)
        self._apply_list_scale(force=True)

    def _make_tree(self, parent, columns, widths, height=18, tree_mode=False):
        """tree_mode: la prima colonna e' la colonna #0 gerarchica (con le frecce di apertura)."""
        frame = ctk.CTkFrame(parent, fg_color=PANEL, corner_radius=10)
        cols = columns[1:] if tree_mode else columns
        tree = ttk.Treeview(frame, columns=[c[0] for c in cols], show="tree headings" if tree_mode else "headings",
                            selectmode="browse", height=height)
        base = {("#0" if tree_mode and i == 0 else c[0]): w for i, (c, w) in enumerate(zip(columns, widths))}
        self._trees.append((tree, base))
        if tree_mode:
            tree.heading("#0", text=columns[0][1], anchor="w")
            tree.column("#0", width=widths[0], anchor="w", stretch=True)
            widths = widths[1:]
        for (cid, title), w in zip(cols, widths):
            tree.heading(cid, text=title, anchor="w")
            tree.column(cid, width=w, anchor="w", stretch=(cid == columns[0][0] and not tree_mode))
        sb = ctk.CTkScrollbar(frame, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y", padx=(0, 2), pady=4)
        tree.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=6)
        tree.tag_configure("rep", foreground=GREEN)
        tree.tag_configure("grp", font=("Segoe UI", 10, "bold"), foreground="#cfd6e1")
        return frame, tree

    # ---------------------------------------------------------- layout generale
    def _build_layout(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        side = ctk.CTkFrame(self, width=210, corner_radius=0, fg_color=PANEL)
        side.grid(row=0, column=0, sticky="nsw", rowspan=2)
        side.grid_propagate(False)
        ctk.CTkLabel(side, text="Sound Swapper", font=ctk.CTkFont(size=20, weight="bold")).pack(
            anchor="w", padx=20, pady=(24, 0))
        ctk.CTkLabel(side, text=f"suoni di R.E.P.O.  ·  v{sc.APP_VERSION}", text_color=MUTED).pack(anchor="w", padx=20, pady=(0, 22))
        self.nav = {}

        def nav(key, text):
            b = ctk.CTkButton(side, text=text, anchor="w", height=40, corner_radius=8,
                              fg_color="transparent", hover_color=PANEL2, text_color="#d6dbe3",
                              font=ctk.CTkFont(size=14), command=lambda: self.show(key))
            b.pack(fill="x", padx=12, pady=2)
            self.nav[key] = b
            return b

        nav("home", "🏠  Home")
        ctk.CTkLabel(side, text="CREA I TUOI SUONI", text_color=MUTED, font=ctk.CTkFont(size=11, weight="bold"),
                     anchor="w").pack(fill="x", padx=24, pady=(18, 4))
        nav("lib", "🔎  Libreria")
        self.btn_reps = nav("reps", "★  Sostituzioni")
        nav("exp", "📦  Esporta")
        ctk.CTkFrame(side, fg_color="transparent", height=14).pack()
        nav("set", "⚙  Impostazioni")
        self.lbl_proj = ctk.CTkLabel(side, text="", text_color=MUTED, justify="left", anchor="w")
        self.lbl_proj.pack(side="bottom", anchor="w", padx=20, pady=18)

        self.content = ctk.CTkFrame(self, fg_color="transparent")
        self.content.grid(row=0, column=1, sticky="nsew", padx=18, pady=(16, 6))
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(0, weight=1)

        bar = ctk.CTkFrame(self, fg_color="transparent", height=26)
        bar.grid(row=1, column=1, sticky="ew", padx=18, pady=(0, 8))
        self.lbl_status = ctk.CTkLabel(bar, text="", text_color=MUTED, anchor="w")
        self.lbl_status.pack(side="left")
        self.progress = ctk.CTkProgressBar(bar, width=220, height=8)
        self.progress.set(0)

        self.pages = {}
        for key, builder in (("home", self._page_home), ("lib", self._page_lib), ("reps", self._page_reps),
                             ("exp", self._page_exp),
                             ("set", self._page_set)):
            f = ctk.CTkFrame(self.content, fg_color="transparent")
            f.grid(row=0, column=0, sticky="nsew")
            self.pages[key] = f
            builder(f)
        self.autosave()
        self.after(1500, self.auto_repair)
        self._enable_drop(self, lambda p: self.offer_import(p) if p.lower().endswith(".zip") else None)

    def show(self, key):
        for k, b in self.nav.items():
            b.configure(fg_color=ACCENT if k == key else "transparent",
                        text_color="#ffffff" if k == key else "#d6dbe3")
        for k, f in self.pages.items():
            if k == key:
                f.grid()
            else:
                f.grid_remove()             # le pagine nascoste non partecipano al ridimensionamento
        if key == "exp":
            self.refresh_export()
        elif key == "reps":
            self.refresh_reps()
        elif key == "home":
            self.refresh_profiles()
            self.refresh_home()

    def set_progress(self, i, n, text=""):
        if n:
            self.progress.set(i / n)
        if i >= n:
            self.progress.pack_forget()
        elif not self.progress.winfo_ismapped():
            self.progress.pack(side="right")
        if text:
            self.status(text)

    # ====================================================== LIBRERIA
    def _page_lib(self, p):
        p.grid_columnconfigure(0, weight=1)
        p.grid_rowconfigure(1, weight=1)
        top = ctk.CTkFrame(p, fg_color="transparent")
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        self.v_search = tk.StringVar()
        self.v_search.trace_add("write", lambda *_: self._debounce())
        self.e_search = ctk.CTkEntry(top, textvariable=self.v_search, height=40, corner_radius=10,
                                     placeholder_text="Cerca un suono…  (es. musicbox, footstep, door)",
                                     font=ctk.CTkFont(size=14))
        self.e_search.pack(side="left", fill="x", expand=True)
        self.seg_view = ctk.CTkSegmentedButton(top, values=["Galleria", "Elenco"], height=40,
                                               command=self.set_view)
        self.seg_view.set("Galleria")
        self.seg_view.pack(side="left", padx=8)
        self.v_only = tk.BooleanVar(value=False)
        ctk.CTkSwitch(top, text="Solo sostituiti", variable=self.v_only,
                      command=self.refresh_lib).pack(side="left", padx=(4, 0))

        left = ctk.CTkFrame(p, fg_color="transparent")
        left.grid(row=1, column=0, sticky="nsew")
        left.grid_rowconfigure(0, weight=1)
        left.grid_columnconfigure(0, weight=1)

        # galleria: schede per categoria + riquadri
        self.gal = ctk.CTkFrame(left, fg_color="transparent")
        self.gal.grid(row=0, column=0, sticky="nsew")
        self.seg_cat = ctk.CTkSegmentedButton(self.gal, values=[gm.CAT_LABEL[c] for c in gm.CATEGORIES],
                                              height=36, command=self.set_cat)
        self.seg_cat.set(gm.CAT_LABEL["mostri"])
        self.seg_cat.pack(fill="x", pady=(0, 8))
        self.cards = ctk.CTkScrollableFrame(self.gal, fg_color=PANEL, corner_radius=10)
        self.cards.pack(fill="both", expand=True)
        # add="+": l'area scorrevole usa lo stesso evento per aggiornare l'altezza da scorrere
        self.cards.bind("<Configure>", lambda e: self._relayout_soon(), add="+")

        # elenco: intestazione (indietro / titolo) + albero dei suoni
        self.lw = ctk.CTkFrame(left, fg_color="transparent")
        self.lw.grid(row=0, column=0, sticky="nsew")
        head = ctk.CTkFrame(self.lw, fg_color="transparent")
        head.pack(fill="x", pady=(0, 8))
        self.btn_back = ctk.CTkButton(head, text="←", width=140, height=34, fg_color=PANEL2, hover_color="#313843",
                                      command=self.owner_back)
        self.lbl_owner_img = ctk.CTkLabel(head, text="")
        self.lbl_owner = ctk.CTkLabel(head, text="", font=ctk.CTkFont(size=16, weight="bold"), anchor="w")
        self.lbl_owner.pack(side="left", padx=4)
        ctk.CTkButton(head, text="Chiudi tutto", width=100, height=34, fg_color=PANEL2, hover_color="#313843",
                      command=self.collapse_all).pack(side="right")
        tframe, self.tree = self._make_tree(
            self.lw, [("name", "Suono"), ("own", "Di"), ("len", "Durata"), ("ch", "Canali"), ("st", "")],
            [330, 160, 70, 70, 90], tree_mode=True)
        tframe.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.on_select())
        self.tree.bind("<space>", lambda e: (self.play_original(), "break")[1])
        self.tree.bind("<Double-1>", lambda e: None if self._is_group() else self.play_original())
        self.lbl_count = ctk.CTkLabel(p, text="", text_color=MUTED, anchor="w")
        self.lbl_count.grid(row=2, column=0, sticky="w", pady=(4, 0))

        wrap = ctk.CTkFrame(p, width=350, fg_color=PANEL, corner_radius=10)
        wrap.grid(row=1, column=1, rowspan=2, sticky="ns", padx=(12, 0))
        wrap.grid_propagate(False)
        wrap.grid_rowconfigure(0, weight=1)
        self.detail = ctk.CTkScrollableFrame(wrap, width=310, fg_color="transparent")
        self.detail.grid(row=0, column=0, sticky="nsew", padx=(4, 0), pady=(4, 0))
        footer = ctk.CTkFrame(wrap, fg_color=PANEL2, corner_radius=10)
        footer.grid(row=1, column=0, sticky="ew", padx=8, pady=8)
        self._build_detail(self.detail)
        self._build_footer(footer)
        self._enable_drop(wrap, self.set_source)
        self._enable_drop(self.detail, self.set_source)
        self._enable_drop(self.tree, self.set_source)

    def _build_detail(self, d):
        self.lbl_name = ctk.CTkLabel(d, text="Seleziona un suono", font=ctk.CTkFont(size=16, weight="bold"),
                                     wraplength=290, justify="left", anchor="w")
        self.lbl_name.pack(fill="x", padx=8, pady=(6, 0))
        self.lbl_info = ctk.CTkLabel(d, text="", text_color=MUTED, anchor="w")
        self.lbl_info.pack(fill="x", padx=8)
        row = ctk.CTkFrame(d, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=8)
        # ascolto: ogni pulsante mostra "Preparo…" / "Ferma" e ripremuto annulla
        self.btn_orig = ctk.CTkButton(row, text="▶  Originale", height=34, command=self.play_original)
        self.btn_orig.pack(side="left", fill="x", expand=True)
        self.btn_new = ctk.CTkButton(row, text="▶  Nuovo", height=34, fg_color=PANEL2, hover_color="#313843",
                                     command=self.play_new)
        self.btn_new.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.play_btns += [(self.btn_orig, "▶  Originale"), (self.btn_new, "▶  Nuovo")]

        self._caption(d, "SUONO SOSTITUTIVO")
        self.lbl_src = ctk.CTkLabel(d, text="Nessun file.\nTrascina qui un audio oppure scegline uno.",
                                    text_color=MUTED, wraplength=290, justify="left", anchor="w")
        self.lbl_src.pack(fill="x", padx=8)
        ctk.CTkButton(d, text="Scegli file…", height=32, fg_color=PANEL2, hover_color="#313843",
                      command=self.choose_source).pack(fill="x", padx=8, pady=(6, 2))
        # effetti automatici: spenti = i file si usano cosi' come sono
        self.v_fx = tk.BooleanVar(value=True)
        sw_fx = ctk.CTkSwitch(d, text="Effetti", variable=self.v_fx, command=self._fx_toggled)
        sw_fx.pack(anchor="w", padx=8, pady=(8, 0))
        _Tooltip(sw_fx, lambda: "Acceso: volume allineato all'originale e versioni lontane con riverbero e acuti "
                                "attenuati.\nSpento: i file vengono usati così come sono.")

        # versione "global" (il suono sentito da lontano): il gioco la suona insieme o al posto di quella normale
        self.dist_box = ctk.CTkFrame(d, fg_color=PANEL2, corner_radius=8)
        self.v_glob, self.v_dist = tk.BooleanVar(value=True), tk.BooleanVar(value=True)
        self.sw_dist = ctk.CTkSwitch(self.dist_box, text="", variable=self.v_glob)
        self.sw_dist.pack(anchor="w", padx=10, pady=(8, 4))
        self._dist_tip = ""
        _Tooltip(self.sw_dist, lambda: self._dist_tip)
        # file dedicato per la versione lontana (vuoto = lo stesso del suono)
        self.glob_src = ""
        self.gsrc_row = ctk.CTkFrame(self.dist_box, fg_color="transparent")
        self.lbl_gsrc = ctk.CTkLabel(self.gsrc_row, text="", anchor="w", font=ctk.CTkFont(size=12))
        self.lbl_gsrc.pack(side="left", fill="x", expand=True)
        self.btn_gsrc_clear = ctk.CTkButton(self.gsrc_row, text="✖", width=26, height=24, fg_color=PANEL,
                                            hover_color="#313843", command=lambda: self._set_glob_src(""))
        ctk.CTkButton(self.gsrc_row, text="File dedicato…", width=10, height=24, font=ctk.CTkFont(size=11),
                      fg_color=PANEL, hover_color="#313843", command=self.choose_glob_src).pack(side="right")
        # quantita' di riverbero: 100% = come l'originale del gioco
        self.v_rev = tk.DoubleVar(value=1.0)
        self.lbl_rev = ctk.CTkLabel(self.dist_box, text=self._rev_text(1.0), anchor="w", font=ctk.CTkFont(size=12))
        self.lbl_rev.pack(fill="x", padx=10, pady=(4, 0))
        self.sl_rev = ctk.CTkSlider(self.dist_box, from_=0, to=2, number_of_steps=20, variable=self.v_rev,
                                    command=lambda v: self.lbl_rev.configure(text=self._rev_text(v)))
        self.sl_rev.pack(fill="x", padx=6, pady=(0, 4))
        _Tooltip(self.lbl_rev, lambda: "100% = come l'originale del gioco. 0% = solo acuti attenuati.")
        self.btn_far = ctk.CTkButton(self.dist_box, text="▶  Ascolta da lontano", height=28, fg_color=PANEL,
                                     hover_color="#313843", command=self.play_far)
        self.btn_far.pack(fill="x", padx=10, pady=(0, 10))
        self.play_btns.append((self.btn_far, "▶  Ascolta da lontano"))

        # volume: il suono viene sempre portato al livello dell'originale, 0 dB = come l'originale
        self._vol_caption = self._caption(d, "VOLUME")
        self.v_mono, self.v_norm = tk.BooleanVar(), tk.BooleanVar(value=True)
        self.v_gain = tk.DoubleVar(value=0)
        self.lbl_gain = ctk.CTkLabel(d, text=self._gain_text(0), anchor="w")
        self.lbl_gain.pack(fill="x", padx=8)
        ctk.CTkSlider(d, from_=-24, to=12, number_of_steps=72, variable=self.v_gain,
                      command=lambda v: self.lbl_gain.configure(text=self._gain_text(v))).pack(fill="x", padx=8)
        self.lbl_levels = ctk.CTkLabel(d, text="", text_color=MUTED, anchor="w", justify="left", wraplength=290)
        self.lbl_levels.pack(fill="x", padx=8, pady=(4, 0))

        self._caption(d, "TAGLIO")
        self.v_start, self.v_end = tk.StringVar(), tk.StringVar()
        ctk.CTkLabel(d, text="Inizio", anchor="w").pack(fill="x", padx=8)
        srow = ctk.CTkFrame(d, fg_color="transparent")
        srow.pack(fill="x", padx=8)
        # campi senza textvariable: cosi' il segnaposto ("0:00", "fine") resta visibile quando sono vuoti
        self.ent_start = ctk.CTkEntry(srow, width=72, height=26, placeholder_text="0:00", justify="center")
        self.ent_start.pack(side="right", padx=(8, 0))
        self.sl_start = ctk.CTkSlider(srow, from_=0, to=1, command=self._cut_start_moved, state="disabled")
        self.sl_start.set(0)
        self.sl_start.pack(side="left", fill="x", expand=True)
        erow = ctk.CTkFrame(d, fg_color="transparent")
        erow.pack(fill="x", padx=8, pady=(6, 0))
        ctk.CTkLabel(erow, text="Fine", anchor="w").pack(side="left")
        self.lbl_warn = ctk.CTkLabel(erow, text="", text_color=AMBER, font=ctk.CTkFont(size=18, weight="bold"), width=24)
        self.lbl_warn.pack(side="left", padx=(6, 0))
        self._warn_tip = ""
        _Tooltip(self.lbl_warn, lambda: self._warn_tip)
        self.btn_fit = ctk.CTkButton(erow, text="Taglia alla durata originale", height=24, width=10,
                                     font=ctk.CTkFont(size=11), fg_color=PANEL2, hover_color="#313843",
                                     command=self.fit_to_original)
        frow = ctk.CTkFrame(d, fg_color="transparent")
        frow.pack(fill="x", padx=8)
        self.ent_end = ctk.CTkEntry(frow, width=72, height=26, placeholder_text="fine", justify="center")
        self.ent_end.pack(side="right", padx=(8, 0))
        self.sl_end = ctk.CTkSlider(frow, from_=0, to=1, command=self._cut_end_moved, state="disabled")
        self.sl_end.set(1)
        self.sl_end.pack(side="left", fill="x", expand=True)
        for ent, var in ((self.ent_start, self.v_start), (self.ent_end, self.v_end)):
            var.trace_add("write", lambda *_, e=ent, v=var: self._show_cut(e, v))
            ent.bind("<Return>", lambda ev: self._commit_cut(sync=True))
            ent.bind("<FocusOut>", lambda ev: self._commit_cut(sync=True))

        # avanzate: chiuse di base
        self.btn_adv = ctk.CTkButton(d, text="▸  Avanzate", anchor="w", height=30, fg_color="transparent",
                                     hover_color=PANEL2, text_color=MUTED, font=ctk.CTkFont(size=12, weight="bold"),
                                     command=self._toggle_adv)
        self.btn_adv.pack(fill="x", padx=2, pady=(16, 0))
        self.adv = ctk.CTkFrame(d, fg_color="transparent")
        a = self.adv
        self._caption(a, "CANALI")
        self.v_channels = tk.StringVar(value="Automatico")
        ctk.CTkSegmentedButton(a, values=["Automatico", "Mono", "Stereo"], variable=self.v_channels).pack(
            fill="x", padx=8)
        self._caption(a, "PITCH")
        self.v_pitch = tk.DoubleVar(value=0)
        self.lbl_pitch = ctk.CTkLabel(a, text="Pitch: 0 semitoni", anchor="w")
        self.lbl_pitch.pack(fill="x", padx=8)
        ctk.CTkSlider(a, from_=-12, to=12, number_of_steps=48, variable=self.v_pitch,
                      command=lambda v: self.lbl_pitch.configure(text=f"Pitch: {v:+.1f} semitoni")).pack(
            fill="x", padx=8)
        self.v_keep = tk.BooleanVar(value=True)
        ctk.CTkSwitch(a, text="Mantieni la durata", variable=self.v_keep).pack(anchor="w", padx=8, pady=6)

        self.var_box = ctk.CTkFrame(a, fg_color=PANEL2, corner_radius=8)
        self.lbl_var = ctk.CTkLabel(self.var_box, text="", anchor="w", wraplength=280, justify="left")
        self.lbl_var.pack(fill="x", padx=10, pady=(8, 2))
        self.v_allvar = tk.BooleanVar(value=True)
        ctk.CTkSwitch(self.var_box, text="Applica a tutte le varianti", variable=self.v_allvar).pack(
            anchor="w", padx=10, pady=3)
        self.v_spread_on = tk.BooleanVar(value=False)
        ctk.CTkSwitch(self.var_box, text="Pitch diverso per ogni variante", variable=self.v_spread_on).pack(
            anchor="w", padx=10, pady=3)
        self.v_spread = tk.DoubleVar(value=1.5)
        self.lbl_spread = ctk.CTkLabel(self.var_box, text="Scostamento: ±1.5 semitoni", anchor="w")
        self.lbl_spread.pack(fill="x", padx=10)
        ctk.CTkSlider(self.var_box, from_=0, to=6, number_of_steps=24, variable=self.v_spread,
                      command=lambda v: self.lbl_spread.configure(text=f"Scostamento: ±{v:.1f} semitoni")).pack(
            fill="x", padx=10, pady=(0, 10))

    @staticmethod
    def _gain_text(v):
        return f"Volume: {v:+.1f} dB" + ("   (come l'originale)" if abs(v) < 0.05 else "")

    def _toggle_adv(self):
        if self.adv.winfo_ismapped():
            self.adv.pack_forget()
            self.btn_adv.configure(text="▸  Avanzate")
        else:
            self.adv.pack(fill="x", after=self.btn_adv)
            self.btn_adv.configure(text="▾  Avanzate")

    def _build_footer(self, d):
        self.btn_apply = ctk.CTkButton(d, text="✔  Applica", height=40, font=ctk.CTkFont(size=14, weight="bold"),
                                       command=self.apply)
        self.btn_apply.pack(fill="x", padx=8, pady=(10, 4))
        self.btn_restore = ctk.CTkButton(d, text="↺  Ripristina originale", height=34, fg_color="#7f1d1d",
                                         hover_color="#991b1b", command=self.restore_current)
        self.btn_restore.pack(fill="x", padx=8, pady=(2, 10))

    def _caption(self, parent, text):
        lbl = ctk.CTkLabel(parent, text=text, text_color=MUTED, font=ctk.CTkFont(size=11, weight="bold"),
                           anchor="w")
        lbl.pack(fill="x", padx=8, pady=(14, 2))
        return lbl

    # ---- filtro / lista
    def _debounce(self):
        if getattr(self, "_deb", None):
            self.after_cancel(self._deb)
        self._deb = self.after(160, self.refresh_lib)

    GROUP_MIN = 6   # categorie con meno suoni finiscono in "Altri"
    MAX_LEVEL = 4   # profondita' massima dei gruppi

    @staticmethod
    def _tokens(name):
        return [t for t in re.split(r"\s+|_+", name) if t and t != "-"] or [name]

    def _is_group(self):
        sel = self.tree.selection()
        return bool(sel) and sel[0].startswith("g:")

    @staticmethod
    def _label(tok):
        return tok.upper() if len(tok) <= 2 else tok.capitalize()

    def _make_node(self, items, start, level, label, key):
        """Raggruppa per parole in comune. Una catena a ramo unico diventa un solo nome (es. 'Alchemy Table')."""
        buckets, leaves = {}, []
        for n, t in items:
            if start < len(t) - 1:
                buckets.setdefault(t[start].lower(), []).append((n, t))
            else:
                leaves.append((n, " ".join(t[start:]) or n))
        groups = []
        for tok, its in buckets.items():
            if len(its) < 2 or level >= self.MAX_LEVEL:
                leaves += [(n, " ".join(t[start:])) for n, t in its]
            else:
                groups.append(self._make_node(its, start + 1, level + 1, self._label(its[0][1][start]),
                                              f"{key}/{tok}"))
        node = {"label": label, "key": key, "groups": groups, "leaves": leaves}
        while len(node["groups"]) == 1 and not node["leaves"]:
            g = node["groups"][0]
            node.update(label=f"{node['label']} {g['label']}", key=g["key"], groups=g["groups"], leaves=g["leaves"])
        return node

    def _compute_groups(self):
        top = {}
        for n in self.index:
            t = self._tokens(n)
            top.setdefault(t[0].lower(), []).append((n, t))
        roots, altri = [], []
        for tok, its in sorted(top.items()):
            if len(its) < self.GROUP_MIN:
                altri += [(n, n) for n, _ in its]
            else:
                roots.append(self._make_node(its, 1, 1, self._label(its[0][1][0]), tok))
        if altri:
            roots.append({"label": "Altri", "key": "altri", "groups": [], "leaves": altri})
        return roots

    def _show_left(self, frame):
        other = self.gal if frame is self.lw else self.lw
        other.grid_remove()
        frame.grid()

    def _owner_name(self, clip):
        if not self.owners:
            return ""
        k = self.owners["clip_owner"].get(clip)
        return self.owners["owners"][k]["name"] if k else ""

    def refresh_lib(self):
        words = self.v_search.get().lower().split()
        only = self.v_only.get()
        reps = self.project["replacements"]
        self.lbl_proj.configure(text=f"Progetto:\n{self.project['name']}")
        if not self.index:
            self._show_left(self.lw)
            self.btn_back.pack_forget()
            self.lbl_owner.configure(text="")
            self.tree.delete(*self.tree.get_children())
            self.lbl_count.configure(text="Nessun suono in elenco: imposta il percorso del gioco in Impostazioni."
                                     if not self.game else "Scansione dei suoni in corso…")
            return
        if not words and self.lib_view == "gallery" and not self.lib_owner:
            self._show_left(self.gal)
            self.refresh_cards()
            return

        self._show_left(self.lw)
        if words or self.lib_view == "list" or not self.owners:
            self.btn_back.pack_forget()
            self.lbl_owner_img.pack_forget()
            self.lbl_owner.configure(text=f"Risultati per «{' '.join(words)}»" if words else "Tutti i suoni")
            self._render_all(words, only, reps)
            return

        o = self.owners["owners"][self.lib_owner]
        self.btn_back.configure(text=f"←  {gm.CAT_LABEL[o['cat']]}")
        self.btn_back.pack(side="left", before=self.lbl_owner)
        self.lbl_owner.configure(text=o["name"] + (f"   ({o['internal']})" if o["internal"] != o["name"] else ""))
        img = self._owner_image(self.lib_owner, o["cat"], 44)
        if img is not None:
            self.lbl_owner_img.configure(image=img)
            self.lbl_owner_img.pack(side="left", padx=(6, 0), before=self.lbl_owner)
        else:
            self.lbl_owner_img.pack_forget()
        clips = [c for c in self.owner_clips.get(self.lib_owner, []) if not only or c in reps]
        items = [(n, self._tokens(n)) for n in clips]
        cp = 0
        if items:
            low = [[t.lower() for t in tk_] for _, tk_ in items]
            limit = min(len(t) for t in low) - 1
            while cp < limit and all(t[cp] == low[0][cp] for t in low):
                cp += 1
        node = self._make_node(items, cp, 1, o["name"], "o:" + self.lib_owner)
        self.tree.delete(*self.tree.get_children())
        for g in sorted(node["groups"], key=lambda x: x["label"].lower()):
            self._render_node(g, "", lambda n: True, reps, True)
        for n, text in sorted(node["leaves"], key=lambda x: x[1].lower()):
            self._insert_leaf("", n, text, reps)
        self.lbl_count.configure(text=f"{len(clips)} suoni di {o['name']}")
        self._reselect()

    def _insert_leaf(self, parent, n, text, reps):
        e = self.index[n]
        self.tree.insert(parent, "end", iid=n, text=text, tags=("rep",) if n in reps else (), values=(
            self._owner_name(n), f"{e['len']:.1f} s", "mono" if e["ch"] == 1 else "stereo",
            "✔ cambiato" if n in reps else ""))

    def _render_node(self, node, parent, ok, reps, expand):
        def count(nd, pred):
            return sum(1 for n, _ in nd["leaves"] if pred(n)) + sum(count(g, pred) for g in nd["groups"])

        total = count(node, ok)
        if not total:
            return 0
        nrep = count(node, lambda n: n in reps)
        gid = "g:" + node["key"]
        self.tree.insert(parent, "end", iid=gid, text=f"{node['label']}   ({total})", open=expand,
                         tags=("grp",), values=("", "", "", f"✔ {nrep}" if nrep else ""))
        for g in sorted(node["groups"], key=lambda x: x["label"].lower()):
            self._render_node(g, gid, ok, reps, expand)
        for n, text in sorted(node["leaves"], key=lambda x: x[1].lower()):
            if ok(n):
                self._insert_leaf(gid, n, text, reps)
        return total

    def _render_all(self, words, only, reps):
        """Elenco completo (o risultati della ricerca), raggruppato per parole in comune."""
        if getattr(self, "_grp_src", None) is not self.index:
            self._groups, self._grp_src = self._compute_groups(), self.index

        def ok(n):
            return (not only or n in reps) and all(w in n.lower() or w in self._owner_name(n).lower() for w in words)

        self.tree.delete(*self.tree.get_children())
        shown = sum(self._render_node(r, "", ok, reps, bool(words) or only) for r in self._groups)
        self.lbl_count.configure(text=f"{shown} suoni mostrati su {len(self.index)}")
        self._reselect()

    def _reselect(self):
        if self.cur and self.tree.exists(self.cur):
            self.tree.selection_set(self.cur)
            self.tree.see(self.cur)

    # ---- galleria
    GROUP_ORDER = {"valori": ["Manor", "Arctic", "Museum", "Wizard", "Desert", "Senza mappa", "Surplus", "Mostri", "Generici"],
                   "varie": ["Giocatore", "Interfaccia", "Oggetti del negozio", "Altro"]}

    def load_owners(self, force=False):
        if not (self.game and self.index):
            return
        if not force:
            d = sc.load_owners(self.game, self.index)
            if d:
                self._owners_ready(d)
                return
        self.status("Preparo le categorie dei suoni… (circa 15 secondi, solo la prima volta)")
        self.bg(lambda: sc.build_owners(self.game, self.index,
                                        lambda i, n, f: self.q.put(lambda: self.set_progress(i, n))),
                lambda d: (self.status("Categorie pronte.", GREEN), self._owners_ready(d)),
                lambda e: self.status(f"Categorie non disponibili: {e}", AMBER))

    def _owners_ready(self, d):
        self.owners = d
        self.owner_clips = {}
        for clip, key in d["clip_owner"].items():
            if clip in self.index:
                self.owner_clips.setdefault(key, []).append(clip)
        self._cards_key = None
        self.refresh_lib()
        self.load_wiki()

    def load_wiki(self):
        """Immagini (e mappe degli oggetti di valore) dalla wiki dei giocatori: in background, poi dalla cache."""
        if not self.owners or not self.settings.get("wiki_images", True):
            return
        owners = {k: o for k, o in self.owners["owners"].items() if k in self.owner_clips}
        cache = os.path.join(sc.APPDIR, "wiki")

        def work():
            paths = wi.ensure_images(owners, cache,
                                     lambda i, n, t: self.q.put(lambda: self.set_progress(i, n, f"Immagini: {t}")))
            data = wi.catalog(cache)
            regroup = {k: wi.valuable_map(o, data) for k, o in owners.items()
                       if o["cat"] == "valori" and o.get("group") == "Senza mappa"}
            return paths, {k: g for k, g in regroup.items() if g}

        def done(res):
            self.owner_images, regroup = res
            for k, g in regroup.items():
                self.owners["owners"][k]["group"] = g
            self._img_cache.clear()
            self._cards_key = None
            self.status(f"Immagini dalla wiki: {len(self.owner_images)}.", GREEN)
            self.refresh_lib()

        self.bg(work, done, lambda e: self.status("Immagini dalla wiki non disponibili (serve internet la prima volta).",
                                                 AMBER))

    def _owner_image(self, key, cat, size=84):
        """Immagine della wiki se c'e', altrimenti l'icona della categoria."""
        path = self.owner_images.get(key)
        if not path:
            return self._cat_icon(cat) if size == 84 else None
        ck = (key, size)
        if ck not in self._img_cache:
            try:
                img = _fit_square(path)
                self._img_cache[ck] = ctk.CTkImage(light_image=img, dark_image=img, size=(size, size))
            except Exception:  # noqa: BLE001
                self._img_cache[ck] = self._cat_icon(cat) if size == 84 else None
        return self._img_cache[ck]

    def _cat_icon(self, cat):
        if cat not in self._icons:
            self._icons[cat] = ctk.CTkImage(light_image=_placeholder(cat), dark_image=_placeholder(cat), size=(84, 84))
        return self._icons[cat]

    def set_view(self, value):
        self.lib_view = "gallery" if value == "Galleria" else "list"
        if self.lib_view == "list":
            self.lib_owner = None
        self.refresh_lib()

    def set_cat(self, label):
        self.lib_cat = next(c for c in gm.CATEGORIES if gm.CAT_LABEL[c] == label)
        self.seg_cat.set(label)
        self.lib_owner = None
        self.refresh_lib()

    def open_owner(self, key):
        self.lib_owner = key
        self.refresh_lib()

    def owner_back(self):
        self.lib_owner = None
        self.refresh_lib()

    def refresh_cards(self):
        if not self.owners:
            self._clear_cards()
            ctk.CTkLabel(self.cards, text="Preparo le categorie dei suoni…\nNel frattempo puoi usare la vista «Elenco».",
                         text_color=MUTED, justify="left").grid(row=0, column=0, padx=16, pady=16, sticky="w")
            self._cards_key = None
            return
        reps = self.project["replacements"]
        only = self.v_only.get()
        cat = self.lib_cat
        keys = [k for k, clips in self.owner_clips.items() if self.owners["owners"][k]["cat"] == cat]
        if only:
            keys = [k for k in keys if any(c in reps for c in self.owner_clips[k])]
        state = (cat, only, tuple(sorted(keys)), id(self.owners))
        if state != self._cards_key:
            self._cards_key = state
            self._build_cards(cat, keys)
        own = self.owners["owners"]
        for k, btn in self._card_subs.items():
            n = len(self.owner_clips.get(k, []))
            r = sum(1 for c in self.owner_clips.get(k, []) if c in reps)
            name = own[k]["name"] if len(own[k]["name"]) <= 20 else own[k]["name"][:19] + "…"
            btn.configure(text=f"{name}\n{n} {'suono' if n == 1 else 'suoni'}")
            badge = self._card_badges.get(k)
            if badge is not None:
                if r:
                    badge.configure(text=f" ✔ {r} ")
                    badge.place(relx=1.0, x=-8, y=8, anchor="ne")
                else:
                    badge.place_forget()
        total = sum(len(self.owner_clips[k]) for k in keys)
        self.lbl_count.configure(text=f"{len(keys)} in «{gm.CAT_LABEL[cat]}»  ·  {total} suoni")

    def _clear_cards(self):
        for w in self.cards.winfo_children():
            w.destroy()
        self._card_subs = {}
        self._card_badges = {}

    def _build_cards(self, cat, keys):
        self._clear_cards()
        own = self.owners["owners"]
        order = self.GROUP_ORDER.get(cat)
        groups = {}
        for k in keys:
            groups.setdefault(own[k]["group"] if order else None, []).append(k)
        names = sorted(groups, key=lambda g: (order.index(g) if order and g in order else 99, g or ""))
        self._sections = []
        for g in names:
            ks = sorted(groups[g], key=lambda k: (k in ("enemy:generic", "break", "altro"), own[k]["name"].lower()))
            header = ctk.CTkLabel(self.cards, text=g, font=ctk.CTkFont(size=14, weight="bold"), anchor="w") if g else None
            cards = [self._make_card(k, cat) for k in ks]
            self._sections.append((header, cards))
        self._cols = 0
        self._relayout_cards(force=True)

    def _make_card(self, key, cat):
        """Un solo pulsante (immagine + testo) per riquadro: con molti riquadri e' molto piu' leggero da ridisegnare."""
        b = ctk.CTkButton(self.cards, text="", image=self._owner_image(key, cat), compound="top", width=158, height=176,
                          corner_radius=12, fg_color=PANEL2, hover_color="#313843", text_color="#e6e9ee",
                          font=ctk.CTkFont(size=13, weight="bold"), command=lambda k=key: self.open_owner(k))
        self._card_subs[key] = b
        # bollino verde con i suoni gia' sostituiti (il testo del pulsante ha un solo colore)
        badge = ctk.CTkLabel(b, text="", text_color=GREEN, fg_color="#1f3a2a", corner_radius=8,
                             font=ctk.CTkFont(size=12, weight="bold"), width=10, height=22)
        badge.bind("<Button-1>", lambda e, k=key: self.open_owner(k))
        self._card_badges[key] = badge
        return b

    def _relayout_soon(self):
        if getattr(self, "_relayout_job", None):
            self.after_cancel(self._relayout_job)
        self._relayout_job = self.after(120, self._relayout_cards)

    def _relayout_cards(self, force=False):
        if not getattr(self, "_sections", None):
            return
        try:
            scale = ctk.ScalingTracker.get_widget_scaling(self)
        except Exception:  # noqa: BLE001
            scale = 1.0
        cols = max(1, int((self.cards.winfo_width() - 24) // (170 * scale)))
        if cols == self._cols and not force:
            return
        self._cols = cols
        row = 0
        for header, cards in self._sections:
            if header is not None:
                header.grid(row=row, column=0, columnspan=cols, sticky="w", padx=10, pady=(12, 4))
                row += 1
            for i, card in enumerate(cards):
                card.grid(row=row + i // cols, column=i % cols, padx=6, pady=6, sticky="n")
            row += (len(cards) + cols - 1) // cols

    def collapse_all(self):
        def close(iid):
            self.tree.item(iid, open=False)
            for child in self.tree.get_children(iid):
                close(child)

        for iid in self.tree.get_children():
            close(iid)

    def jump_to(self, name):
        self.show("lib")
        self.v_search.set("")
        self.v_only.set(False)
        if self.owners and name in self.owners["clip_owner"]:
            self.lib_view = "gallery"
            self.seg_view.set("Galleria")
            self.lib_owner = self.owners["clip_owner"][name]
            self.lib_cat = self.owners["owners"][self.lib_owner]["cat"]
            self.seg_cat.set(gm.CAT_LABEL[self.lib_cat])
        self.refresh_lib()
        if self.tree.exists(name):
            self.tree.selection_set(name)
            self.tree.see(name)

    # ---- selezione
    def on_select(self):
        sel = self.tree.selection()
        if not sel or sel[0].startswith("g:"):
            return
        if self.game and not getattr(self, "_warmed", False):
            # il file da 200 MB del gioco si carica al primo suono scelto, non all'avvio:
            # mentre si carica l'interfaccia rallenta, e all'avvio si notava ridimensionando la finestra
            self._warmed = True
            self.bg(lambda: sc.warm_up(self.game), None, lambda e: None)
        self.cur = sel[0]
        e = self.index[self.cur]
        self.lbl_name.configure(text=self.cur)
        self.lbl_info.configure(text=f"{e['len']:.1f} s  ·  {'mono' if e['ch'] == 1 else 'stereo'}  ·  {e['hz']} Hz")
        variants = sc.find_variants(self.cur, self.index)
        if len(variants) > 1:
            self.lbl_var.configure(text=f"Questo suono ha {len(variants)} varianti "
                                        f"({variants[0]} … {variants[-1]}).")
            self.var_box.pack(fill="x", padx=8, pady=(10, 4))
        else:
            self.var_box.pack_forget()
        rep = self.project["replacements"].get(self.cur)
        self._show_dist_box(rep)
        if rep:
            rep = {**sc.DEFAULT_ENTRY, **rep}
            self.v_start.set(sc.fmt_time(rep["start"]) if rep["start"] else "")
            self.v_end.set(sc.fmt_time(rep["end"]) if rep["end"] else "")
            self.v_mono.set(rep["mono"])
            self.v_channels.set("Automatico" if rep["mono"] == (e["ch"] == 1) else ("Mono" if rep["mono"] else "Stereo"))
            self.v_norm.set(rep["normalize"])
            self.v_fx.set(bool(rep["normalize"]))
            self.v_gain.set(rep["gain_db"])
            self.v_pitch.set(rep["pitch_st"])
            self.v_keep.set(rep["keep_duration"])
            self.v_spread_on.set(False)
            self.v_allvar.set(False)
            self._set_src(rep["src"])
        else:
            self.v_start.set("")
            self.v_end.set("")
            self.v_mono.set(e["ch"] == 1)
            self.v_channels.set("Automatico")
            self.v_norm.set(False)
            self.v_fx.set(True)
            self.v_gain.set(0)
            self.v_pitch.set(0)
            self.v_keep.set(True)
            self.v_allvar.set(True)
            self.v_spread_on.set(False)
            self._set_src("")
        self.lbl_gain.configure(text=self._gain_text(self.v_gain.get()))
        self.lbl_pitch.configure(text=f"Pitch: {self.v_pitch.get():+.1f} semitoni")
        self.btn_restore.configure(state="normal" if rep else "disabled")
        self.btn_apply.configure(text="✔  Aggiorna" if rep else "✔  Applica")
        self._fx_toggled()

    def _is_global(self, name):
        return "global" in name.lower()

    def _show_dist_box(self, rep):
        """Clip normale con versione global: "crea anche la versione lontana". Clip global: "effetto lontananza"."""
        sibs = sc.global_siblings(self.cur, self.index)
        reps = self.project["replacements"]
        if sibs:
            self.sw_dist.configure(text="Versione lontana", variable=self.v_glob)
            self.v_glob.set(True)
            self._dist_tip = (f"Da lontano il gioco suona «{sibs[0]}»"
                              + (f" (e altre {len(sibs) - 1})" if len(sibs) > 1 else "")
                              + ": la creo insieme a questo suono.")
            g = reps.get(sibs[0])
            dedicated = g and rep and g.get("src") and g["src"] != rep.get("src")
            self._set_glob_src(g["src"] if dedicated else "")
            self.v_rev.set(float(g.get("reverb", 1.0)) if g else 1.0)
            self.gsrc_row.pack(fill="x", padx=10, pady=(0, 2), before=self.lbl_rev)
        elif self._is_global(self.cur):
            self.sw_dist.configure(text="Effetto lontananza", variable=self.v_dist)
            self.v_dist.set(bool(rep.get("distance")) if rep else True)
            self.v_rev.set(float(rep.get("reverb", 1.0)) if rep else 1.0)
            self._dist_tip = "Suono sentito da lontano: riverbero e acuti attenuati, copiati dall'originale."
            self.gsrc_row.pack_forget()
        else:
            self.dist_box.pack_forget()
            return
        self.lbl_rev.configure(text=self._rev_text(self.v_rev.get()))
        self.dist_box.pack(fill="x", padx=8, pady=(10, 0), before=self._vol_caption)
        self._fx_toggled()

    def _fx_toggled(self):
        """Effetti spenti: niente riverbero da regolare (la versione lontana usa il file cosi' com'e')."""
        on = self.v_fx.get()
        self.sl_rev.configure(state="normal" if on else "disabled")
        self.lbl_rev.configure(text_color="#e6e9ee" if on else MUTED)
        self.sw_dist.configure(state="normal" if on or not self._is_global(self.cur or "") else "disabled")

    @staticmethod
    def _rev_text(v):
        v = float(v)
        return f"Riverbero: {v * 100:.0f}%" + ("  (come l'originale)" if abs(v - 1) < 0.01 else
                                               "  (nessuno)" if v < 0.01 else "")

    def _set_glob_src(self, path):
        self.glob_src = path
        if path:
            self.lbl_gsrc.configure(text="File: " + os.path.basename(path), text_color="#e6e9ee")
            self.btn_gsrc_clear.pack(side="right", padx=(4, 0))
        else:
            self.lbl_gsrc.configure(text="File: lo stesso del suono", text_color=MUTED)
            self.btn_gsrc_clear.pack_forget()

    def play_far(self):
        """Anteprima della versione lontana (del clip global corrispondente, o del clip global stesso)."""
        if not self._begin_for(self.btn_far):
            return
        try:
            entries = self.form_entries()
        except ValueError as e:
            self.status(str(e), AMBER)
            return
        if self._is_global(self.cur):
            name = self.cur
        else:
            sibs = sc.global_siblings(self.cur, self.index)
            name = sibs[0] if sibs else None
            if name not in entries:  # interruttore spento: anteprima comunque, con le impostazioni attuali
                entries[name] = {**entries[self.cur], "distance": self.v_fx.get(),
                                 "reverb": round(self.v_rev.get(), 2)}
                if self.glob_src:
                    entries[name].update(src=self.glob_src, start=0.0, end=None)
        self.render_preview(entries[name], name, self.play_wav)

    def choose_glob_src(self):
        p = filedialog.askopenfilename(title="File per la versione lontana", filetypes=AUDIO_TYPES)
        if p:
            self._set_glob_src(os.path.normpath(p))
            self.v_glob.set(True)

    # ---- sorgente
    def choose_source(self):
        path = filedialog.askopenfilename(title="Scegli il suono sostitutivo", filetypes=AUDIO_TYPES,
                                          initialdir=self.settings.get("last_dir") or os.path.expanduser("~/Downloads"))
        if path:
            self.set_source(path)

    def set_source(self, path):
        if path.lower().endswith(".zip"):
            self.offer_import(path)
            return
        if not self.cur:
            self.status("Seleziona prima un suono dalla lista.", AMBER)
            return
        if os.path.isdir(path) or not os.path.isfile(path):
            return
        if path.lower().endswith(".zip"):
            self.offer_import(path)
            return
        self.settings["last_dir"] = os.path.dirname(path)
        self._set_src(path)

    def _set_src(self, path):
        self.cur_src = path
        self.cur_src_dur = None
        self._set_warn("")
        self.sync_sliders()
        if not path:
            self.lbl_src.configure(text="Nessun file.\nTrascina qui un audio oppure scegline uno.", text_color=MUTED)
            return
        self.lbl_src.configure(text=os.path.basename(path), text_color="#e6e9ee")
        self.bg(lambda: sc.probe_duration(path), lambda d: self._src_probed(path, d), lambda e: None)

    def _src_probed(self, path, dur):
        if path != self.cur_src:
            return
        self.cur_src_dur = dur
        self.lbl_src.configure(text=f"{os.path.basename(path)}\ndurata {sc.fmt_time(dur)}")
        self.sync_sliders()
        self.update_warning()

    def update_warning(self):
        if not (self.cur and self.cur_src_dur):
            return
        try:
            start = sc.parse_time(self.v_start.get()) or 0
            end = sc.parse_time(self.v_end.get())
        except ValueError:
            return
        mine = (end or self.cur_src_dur) - start
        orig = self.index[self.cur]["len"]
        # provato in gioco: i suoni in loop (musiche, carillon...) suonano interi,
        # quelli singoli (clic, colpi, versi) vengono fermati alla durata originale
        if orig and mine > orig + 0.1 and not self._is_loop(self.cur):
            self._set_warn(f"Il gioco lo ferma dopo {orig:.1f} s: il resto non si sente.")
        else:
            self._set_warn("")

    @staticmethod
    def _is_loop(clip):
        return bool(re.search(r"loop|^msc |music|ambience|^amb ", clip, re.I))

    def _set_warn(self, text):
        """Avviso compatto: solo l'icona ⚠, la spiegazione compare passando col mouse."""
        self._warn_tip = text
        self.lbl_warn.configure(text="⚠" if text else "")
        if text:
            self.btn_fit.pack(side="right")
        else:
            self.btn_fit.pack_forget()

    def fit_to_original(self):
        """Fine del taglio = inizio + durata dell'originale (senza superare la fine del file)."""
        if not (self.cur and self.cur_src_dur):
            return
        start = self._safe_time(self.v_start.get()) or 0.0
        end = min(start + self.index[self.cur]["len"], self.cur_src_dur)
        self.v_end.set("" if end >= self.cur_src_dur - 0.25 else sc.fmt_time(end))
        self.sync_sliders()

    # ---- taglio con cursori
    @staticmethod
    def _safe_time(text):
        try:
            return sc.parse_time(text)
        except ValueError:
            return None

    def _cut_start_moved(self, v):
        self.v_start.set(sc.fmt_time(v) if v >= 0.05 else "")
        en = self._safe_time(self.v_end.get())
        dur = self.cur_src_dur or 0
        if en is not None and v >= en - 0.4:  # l'inizio non supera la fine: spinge la fine in avanti
            nv = min(v + 1, dur)
            self.v_end.set("" if nv >= dur - 0.25 else sc.fmt_time(nv))
            self.sl_end.set(nv)
        self._cut_labels()

    def _cut_end_moved(self, v):
        dur = self.cur_src_dur or 0
        self.v_end.set("" if v >= dur - 0.25 else sc.fmt_time(v))
        self._cut_labels()

    def _cut_labels(self):
        self.update_warning()

    @staticmethod
    def _show_cut(ent, var):
        """Il campo accanto al cursore mostra sempre il valore del taglio."""
        if ent.get() != var.get():
            ent.delete(0, "end")
            if var.get():
                ent.insert(0, var.get())

    def _commit_cut(self, sync=False):
        """Porta nel taglio quello che e' scritto nei campi (anche senza premere Invio)."""
        for ent, var in ((self.ent_start, self.v_start), (self.ent_end, self.v_end)):
            text = ent.get().strip()
            if text != var.get():
                var.set(text)
        if sync:
            self.sync_sliders()

    def sync_sliders(self):
        dur = self.cur_src_dur
        if not dur:
            for s in (self.sl_start, self.sl_end):
                s.configure(state="disabled")
            self._cut_labels()
            return
        for s in (self.sl_start, self.sl_end):
            s.configure(from_=0, to=dur, number_of_steps=max(2, int(dur * 2)), state="normal")
        st = self._safe_time(self.v_start.get()) or 0.0
        en = self._safe_time(self.v_end.get())
        self.sl_start.set(min(st, dur))
        self.sl_end.set(min(en if en is not None else dur, dur))
        self._cut_labels()

    def try_cut(self, which):
        """Ascolta solo i punti del taglio: 8 s dopo l'inizio, oppure gli ultimi 6 s prima della fine."""
        if not self._begin():
            return
        try:
            e = dict(self.form_entries()[self.cur])
        except ValueError as ex:
            self.status(str(ex), AMBER)
            return
        end = e["end"] or self.cur_src_dur or None
        if which == "start":
            e["end"] = min(e["start"] + 8, end) if end else e["start"] + 8
        else:
            if not end:
                self.status("Durata del file sconosciuta: attendi un attimo e riprova.", AMBER)
                return
            e["start"], e["end"] = max(e["start"], end - 6), end
        self.render_preview(e, self.cur, self.play_wav)

    # ---- entry dal form
    def form_entries(self):
        """Ritorna {clip: entry} per il clip corrente (o tutte le varianti)."""
        if not self.cur_src:
            raise ValueError("Scegli prima un file audio.")
        self._commit_cut()
        try:
            start = sc.parse_time(self.v_start.get()) or 0.0
            end = sc.parse_time(self.v_end.get())
        except ValueError:
            raise ValueError("Tempo di taglio non valido (usa mm:ss, es. 2:00).")
        if end is not None and end <= start:
            raise ValueError("La fine del taglio deve essere dopo l'inizio.")
        names = sc.find_variants(self.cur, self.index) if self.v_allvar.get() else [self.cur]
        spread = sc.spread_pitch(len(names), self.v_spread.get()) if self.v_spread_on.get() else [0.0] * len(names)
        out = {}
        for n, off in zip(names, spread):
            out[n] = {**sc.DEFAULT_ENTRY, "src": self.cur_src, "start": start, "end": end,
                      "mono": self._want_mono(), "normalize": self.v_fx.get(),
                      "gain_db": round(self.v_gain.get(), 1),
                      "pitch_st": round(max(-12, min(12, self.v_pitch.get() + off)), 2),
                      "keep_duration": self.v_keep.get(),
                      "distance": self._is_global(n) and self.v_dist.get() and self.v_fx.get(),
                      "reverb": round(self.v_rev.get(), 2) if self._is_global(n) else 1.0}
        if self.v_glob.get():
            for n in list(out):
                for g in sc.global_siblings(n, self.index):
                    out[g] = {**out[n], "distance": self.v_fx.get(), "reverb": round(self.v_rev.get(), 2)}
                    if self.glob_src:  # file dedicato: intero, senza il taglio del suono normale
                        out[g].update(src=self.glob_src, start=0.0, end=None)
        return out

    def _want_mono(self):
        ch = self.v_channels.get()
        if ch == "Mono":
            return True
        if ch == "Stereo":
            return False
        return self.index.get(self.cur, {}).get("ch") == 1      # automatico: come l'originale

    def play_new(self):
        if self._begin_for(self.btn_new):
            self._start_new()

    def _start_new(self):
        try:
            entries = self.form_entries()
        except ValueError as e:
            self.status(str(e), AMBER)
            return
        self.render_preview(entries[self.cur], self.cur, self.play_wav)

    def play_ab(self):
        if not self.cur or not self._begin():
            return

        def after_orig(p):
            self.play_wav(p)
            self._ab_after = self.after(int((sc.wav_duration(p) or 2) * 1000) + 350, self._start_new)

        self.get_original(self.cur, after_orig)

    def apply(self):
        if not self.cur:
            return
        try:
            entries = self.form_entries()
        except ValueError as e:
            self.status(str(e), AMBER)
            return
        self.project["replacements"].update(entries)
        self.project.setdefault("mtimes", {}).update({n: time.time() for n in entries})
        if not self.v_glob.get():  # versione lontana spenta: torna quella originale del gioco
            for n in list(entries):
                for g in sc.global_siblings(n, self.index):
                    self.project["replacements"].pop(g, None)
        self.autosave()
        self.refresh_lib()
        self.btn_restore.configure(state="normal")
        self.btn_apply.configure(text="✔  Aggiorna")
        n = len(entries)
        self.status(f"Applicato a {n} suono" if n == 1 else f"Applicato a {n} suoni (varianti e versioni lontane)",
                    GREEN)
        self.sync_install()

    def restore_current(self):
        if not self.cur:
            return
        names = [self.cur]
        if self.v_allvar.get():
            names = [n for n in sc.find_variants(self.cur, self.index) if n in self.project["replacements"]] or names
        names += [g for n in names for g in sc.global_siblings(n, self.index) if g in self.project["replacements"]]
        if len(names) > 1 and not messagebox.askyesno("Ripristina", f"Ripristinare l'originale di {len(names)} suoni "
                                                                   "(varianti e versioni lontane)?"):
            return
        for n in names:
            self.project["replacements"].pop(n, None)
        self.autosave()
        self.refresh_lib()
        self.on_select()
        self.status("Suono originale ripristinato.", GREEN)
        self.sync_install()

    # ====================================================== SOSTITUZIONI
    def _page_reps(self, p):
        p.grid_columnconfigure(0, weight=1)
        p.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(p, text="Le tue sostituzioni", font=ctk.CTkFont(size=22, weight="bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 10))
        frame, self.rtree = self._make_tree(
            p, [("name", "Suono"), ("file", "Sostituito con"), ("pitch", "Pitch"), ("opt", "Opzioni")],
            [320, 280, 80, 160])
        frame.grid(row=1, column=0, sticky="nsew")
        self.rtree.bind("<Double-1>", lambda e: self.reps_jump())
        bar = ctk.CTkFrame(p, fg_color="transparent")
        bar.grid(row=2, column=0, sticky="ew", pady=10)
        for text, cmd, kw in (
            ("▶ Nuovo", self.reps_play_new, {}),
            ("▶ Originale", self.reps_play_orig, {}),
            ("Modifica…", self.reps_jump, {}),
            ("⬇ Installa nel gioco", self.imp_install_project, {"fg_color": ACCENT, "hover_color": "#2f6fd6"}),
            ("↺ Ripristina selezionato", self.reps_restore, {"fg_color": "#7f1d1d", "hover_color": "#991b1b"}),
            ("↺ Ripristina TUTTO", self.reps_restore_all, {"fg_color": "#7f1d1d", "hover_color": "#991b1b"}),
        ):
            ctk.CTkButton(bar, text=text, command=cmd, height=36, **({"fg_color": PANEL2, "hover_color": "#313843"} | kw)
                          ).pack(side="left", padx=(0, 8))

    def refresh_reps(self):
        self.rtree.delete(*self.rtree.get_children())
        for n, e in self.project["replacements"].items():
            e = {**sc.DEFAULT_ENTRY, **e}
            opts = []
            if e["start"]:
                opts.append(f"da {sc.fmt_time(e['start'])}")
            if e["mono"]:
                opts.append("mono")
            if e["normalize"]:
                opts.append("vol=orig")
            self.rtree.insert("", "end", iid=n, values=(
                n, os.path.basename(e["src"]), f"{e['pitch_st']:+.1f}" if e["pitch_st"] else "-", ", ".join(opts)))
        self.btn_reps.configure(text=f"★  Sostituzioni  ({len(self.project['replacements'])})")

    def _rsel(self):
        s = self.rtree.selection()
        return s[0] if s else None

    def reps_play_new(self):
        n = self._rsel()
        if n and self._begin():
            self.render_preview({**sc.DEFAULT_ENTRY, **self.project["replacements"][n]}, n, self.play_wav)

    def reps_play_orig(self):
        n = self._rsel()
        if n:
            self.play_original(n)

    def reps_jump(self):
        n = self._rsel()
        if n:
            self.jump_to(n)

    def reps_restore(self):
        n = self._rsel()
        if n:
            self.project["replacements"].pop(n, None)
            self.autosave()
            self.refresh_reps()
            self.refresh_lib()
            self.status("Suono originale ripristinato.", GREEN)
            self.sync_install()

    def reps_restore_all(self):
        k = len(self.project["replacements"])
        if k and messagebox.askyesno("Ripristina tutto", f"Ripristinare tutti i {k} suoni originali?\n"
                                                         "Le sostituzioni verranno rimosse dal progetto."):
            self.project["replacements"].clear()
            self.autosave()
            self.refresh_reps()
            self.refresh_lib()
            self.status("Tutti i suoni originali sono stati ripristinati.", GREEN)
            self.sync_install()

    # ====================================================== ESPORTA
    def _page_exp(self, p):
        p.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(p, text="Esporta il pacchetto", font=ctk.CTkFont(size=22, weight="bold")).pack(anchor="w")
        ctk.CTkLabel(p, text="Crea un unico file .zip da condividere: gli amici lo importano e hanno gli stessi suoni.",
                     text_color=MUTED).pack(anchor="w", pady=(0, 14))
        card = ctk.CTkFrame(p, fg_color=PANEL, corner_radius=12)
        card.pack(fill="x")
        self.v_pname, self.v_pauthor = tk.StringVar(), tk.StringVar()
        for label, var in (("Nome del pacchetto", self.v_pname), ("Autore", self.v_pauthor)):
            r = ctk.CTkFrame(card, fg_color="transparent")
            r.pack(fill="x", padx=18, pady=(12, 0))
            ctk.CTkLabel(r, text=label, width=160, anchor="w").pack(side="left")
            ctk.CTkEntry(r, textvariable=var, width=320).pack(side="left")
        r = ctk.CTkFrame(card, fg_color="transparent")
        r.pack(fill="x", padx=18, pady=(12, 0))
        ctk.CTkLabel(r, text="Note", width=160, anchor="nw").pack(side="left", anchor="n")
        self.t_notes = ctk.CTkTextbox(r, height=70, width=480)
        self.t_notes.pack(side="left")
        ctk.CTkLabel(card, text="Come versione il pacchetto prende la data e l'ora di esportazione.",
                     text_color=MUTED, anchor="w").pack(anchor="w", padx=18, pady=14)
        self.lbl_sum = ctk.CTkLabel(p, text="", text_color=MUTED, anchor="w", justify="left")
        self.lbl_sum.pack(anchor="w", pady=10)
        self.btn_export = ctk.CTkButton(p, text="📦  Crea pacchetto", height=44, width=240,
                                        font=ctk.CTkFont(size=15, weight="bold"), command=self.do_export)
        self.btn_export.pack(anchor="w")
        self.lbl_result = ctk.CTkLabel(p, text="", justify="left", anchor="w", wraplength=760)
        self.lbl_result.pack(anchor="w", pady=14)
        self.btn_open_exp = ctk.CTkButton(p, text="Apri cartella", width=140, fg_color=PANEL2, hover_color="#313843",
                                          command=lambda: self.last_export and os.startfile(os.path.dirname(self.last_export)))

    def refresh_export(self):
        self.v_pname.set(self.project["name"])
        self.v_pauthor.set(self.project["author"])
        self.t_notes.delete("1.0", "end")
        self.t_notes.insert("1.0", self.project.get("notes", ""))
        n = len(self.project["replacements"])
        self.lbl_sum.configure(text=(f"{n} {'suono sostituito' if n == 1 else 'suoni sostituiti'}." if n
                                     else "Nessuna sostituzione: aggiungine in Libreria."))

    def do_export(self):
        self.project.update(name=self.v_pname.get().strip() or "MioPackSuoni",
                            author=self.v_pauthor.get().strip() or "Utente",
                            notes=self.t_notes.get("1.0", "end").strip())
        self.autosave()
        out_dir = filedialog.askdirectory(title="Dove salvo il pacchetto?",
                                          initialdir=self.settings.get("export_dir") or os.path.expanduser("~/Desktop"))
        if not out_dir:
            return
        self.settings["export_dir"] = out_dir
        self.btn_export.configure(state="disabled")
        self.bg(lambda: sc.export_pack(self.project, self.game, self.index, out_dir,
                                       lambda i, n, t: self.q.put(lambda: self.set_progress(i, n, f"Converto: {t}"))),
                self._exported, lambda e: (self.btn_export.configure(state="normal"), self._err(e)))

    def _exported(self, res):
        path, sha = res
        self.btn_export.configure(state="normal")
        self.last_export = path
        size = os.path.getsize(path) / 1024 / 1024
        warn = ("\n⚠ Il codice profilo di r2modman accetta al massimo 20 MB in totale: con questo pacchetto "
                "ci si avvicina al limite." if size > 12 else "")
        self.lbl_result.configure(text=f"✔ Creato: {path}\n{size:.1f} MB   ·   codice di controllo {sha[:12]}{warn}",
                                  text_color=GREEN if not warn else AMBER)
        self.btn_open_exp.pack(anchor="w")
        self.status("Pacchetto creato.", GREEN)
        self.autosave()
        self.refresh_lib()

    # ====================================================== IMPORTA
    # ====================================================== HOME
    def _page_home(self, p):
        ctk.CTkLabel(p, text="Suoni in gioco", font=ctk.CTkFont(size=24, weight="bold")).pack(anchor="w")
        ctk.CTkLabel(p, text="Trascina qui il pacchetto di suoni che hai ricevuto: lo installo nel tuo profilo di r2modman.",
                     text_color=MUTED).pack(anchor="w", pady=(0, 16))
        card = ctk.CTkFrame(p, fg_color=PANEL, corner_radius=12)
        card.pack(fill="x")
        self.home_rows = {}
        for key in ("prof", "deps", "pack"):
            r = ctk.CTkFrame(card, fg_color="transparent")
            r.pack(fill="x", padx=18, pady=(14 if key == "prof" else 2, 2))
            lbl = ctk.CTkLabel(r, text="", anchor="w", justify="left", font=ctk.CTkFont(size=14))
            lbl.pack(side="left")
            self.home_rows[key] = lbl
            if key == "prof":
                m = ctk.CTkOptionMenu(r, variable=self.v_prof, values=["-"], width=200,
                                      command=lambda _: (self.imp_check(), self.refresh_home()))
                m.pack(side="left", padx=10)
                self.m_profs.append(m)
        self.home_hint = ctk.CTkLabel(card, text="", text_color=AMBER, anchor="w", justify="left", wraplength=720)
        self.home_hint.pack(anchor="w", padx=18, pady=(2, 14))

        drop = ctk.CTkFrame(p, fg_color=PANEL, corner_radius=14, height=190, border_width=2, border_color="#3a4250")
        drop.pack(fill="x", pady=16)
        drop.pack_propagate(False)
        lab = ctk.CTkLabel(drop, text="⬇   Trascina qui il pacchetto .zip", font=ctk.CTkFont(size=20, weight="bold"))
        lab.pack(pady=(46, 10))
        ctk.CTkButton(drop, text="oppure scegli il file…", width=190, height=36, fg_color=PANEL2, hover_color="#313843",
                      command=self.imp_choose).pack()
        self._enable_drop(drop, self.imp_load)
        self._enable_drop(lab, self.imp_load)
        res = ctk.CTkLabel(p, text="", anchor="w", justify="left", wraplength=760)
        res.pack(anchor="w", pady=(0, 8))
        self.res_lbls.append(res)
        row = ctk.CTkFrame(p, fg_color="transparent")
        row.pack(anchor="w")
        ctk.CTkButton(row, text="Rimuovi i suoni (torna agli originali)", height=36, fg_color=PANEL2,
                      hover_color="#313843", command=self.home_remove).pack(side="left")
        ctk.CTkButton(row, text="🔍  Controlla l'installazione", height=36, fg_color=PANEL2,
                      hover_color="#313843", command=self.imp_diagnose).pack(side="left", padx=8)

    def refresh_home(self):
        if not hasattr(self, "home_rows"):
            return
        rows, hints = self.home_rows, []
        prof = self.profile_dir()
        if not prof or not os.path.isdir(prof):
            rows["prof"].configure(text="✖  Nessun profilo di r2modman trovato", text_color=RED)
            rows["deps"].configure(text="", text_color=MUTED)
            rows["pack"].configure(text="", text_color=MUTED)
            hints.append("Apri r2modman, crea un profilo per R.E.P.O. e installa BepInExPack e loaforcsSoundAPI.")
        else:
            rows["prof"].configure(text="✔  Profilo di r2modman:", text_color=GREEN)
            missing = sc.check_dependencies(prof)
            if missing:
                rows["deps"].configure(text="✖  Mancano: " + ", ".join(missing), text_color=RED)
                hints.append("Installali da r2modman (sezione «Online»), poi torna qui.")
            else:
                rows["deps"].configure(text="✔  BepInEx e SoundAPI installati", text_color=GREEN)
            try:
                fixed = sc.repair_profile(prof)
            except Exception:  # noqa: BLE001
                fixed = []
            fixed = [f for f in fixed if f[0] != sc.PLUGIN_DIR]  # la mod del volume non e' un file audio
            if fixed:
                self._repair_note = (f"✔ Ricreati {len(fixed)} file audio mancanti: il pacchetto era arrivato con un "
                                     "modpack di r2modman, che non porta con sé i file audio.")
            try:
                sc.tidy_packs(prof)  # un solo pacchetto alla volta
            except OSError:
                pass
            ours = sc.our_packs(prof)
            broken = [x for x in sc.audit_packs(prof) if x["missing"]]
            if ours and not broken:
                rows["pack"].configure(text="✔  Suoni installati", text_color=GREEN)
            elif ours:
                rows["pack"].configure(text="✖  Suoni installati male: mancano dei file audio", text_color=RED)
                hints.append("Trascina qui di nuovo lo zip del pacchetto per reinstallarlo.")
            else:
                rows["pack"].configure(text="•  Nessun suono installato", text_color=MUTED)
            for name in sc.foreign_packs(prof):
                hints.append(f"⚠ Anche la mod «{name}» cambia dei suoni: disattivala in r2modman per evitare conflitti.")
        note = getattr(self, "_repair_note", "")
        self.home_hint.configure(text="\n".join(hints + ([note] if note else [])),
                                 text_color=AMBER if hints else GREEN)

    def home_remove(self):
        prof = self.profile_dir()
        if not prof or not os.path.isdir(prof):
            return
        packs = sc.installed_packs(prof)
        if not packs:
            self._res(text="Non ci sono pacchetti di suoni da togliere.", text_color=MUTED)
            return
        if not messagebox.askyesno("Rimuovi i suoni", f"Togliere {len(packs)} pacchetto/i di suoni dal profilo "
                                                      f"«{self.v_prof.get()}» e tornare ai suoni originali?"):
            return
        n = sc.remove_packs(prof)
        self._res(text=f"✔ Tolti {n} pacchetti: in gioco tornano i suoni originali.", text_color=GREEN)
        self.refresh_home()

    # ====================================================== INSTALLA / IMPORTA
    def _step_card(self, p, num, title):
        card = ctk.CTkFrame(p, fg_color=PANEL, corner_radius=12)
        card.pack(fill="x", pady=(0, 12))
        head = ctk.CTkFrame(card, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(14, 6))
        ctk.CTkLabel(head, text=str(num), width=26, height=26, corner_radius=13, fg_color=ACCENT,
                     font=ctk.CTkFont(size=13, weight="bold")).pack(side="left")
        ctk.CTkLabel(head, text=title, font=ctk.CTkFont(size=15, weight="bold")).pack(side="left", padx=10)
        return card

    def _profile_row(self, parent):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=16)
        m = ctk.CTkOptionMenu(row, variable=self.v_prof, values=["-"], width=380, command=lambda _: self.imp_check())
        m.pack(side="left")
        self.m_profs.append(m)
        ctk.CTkButton(row, text="Altra cartella…", width=120, fg_color=PANEL2, hover_color="#313843",
                      command=self.imp_other_profile).pack(side="left", padx=8)
        lbl = ctk.CTkLabel(parent, text="", anchor="w", justify="left", wraplength=760)
        lbl.pack(anchor="w", padx=16, pady=(6, 14))
        self.deps_lbls.append(lbl)

    def _result_row(self, p):
        lbl = ctk.CTkLabel(p, text="", anchor="w", justify="left", wraplength=780)
        lbl.pack(anchor="w", pady=(0, 6))
        self.res_lbls.append(lbl)
        ctk.CTkButton(p, text="🔍  Non cambia nulla? Controlla l'installazione", width=300, fg_color=PANEL2,
                      hover_color="#313843", command=self.imp_diagnose).pack(anchor="w")

    def _deps(self, **kw):
        for lbl in self.deps_lbls:
            lbl.configure(**kw)

    def _res(self, **kw):
        for lbl in self.res_lbls:
            lbl.configure(**kw)
        if kw.get("text"):
            self.status(kw["text"].split("\n")[0], kw.get("text_color", MUTED))

    def _profmenus(self, **kw):
        for m in self.m_profs:
            m.configure(**kw)

    def _page_inst(self, p):
        p = ctk.CTkScrollableFrame(p, fg_color="transparent")
        p.pack(fill="both", expand=True)
        ctk.CTkLabel(p, text="Installa nel gioco", font=ctk.CTkFont(size=22, weight="bold")).pack(anchor="w")
        ctk.CTkLabel(p, text="Mette i suoni nel gioco: i tuoi, oppure quelli di un pacchetto ricevuto da un amico.",
                     text_color=MUTED).pack(anchor="w", pady=(0, 14))
        c1 = self._step_card(p, 1, "Scegli il profilo di r2modman con cui giochi")
        self._profile_row(c1)
        c2 = self._step_card(p, 2, "Installa i tuoi suoni")
        self.lbl_proj_n = ctk.CTkLabel(c2, text="", anchor="w", justify="left", wraplength=760)
        self.lbl_proj_n.pack(anchor="w", padx=16, pady=(0, 8))
        r = ctk.CTkFrame(c2, fg_color="transparent")
        r.pack(fill="x", padx=16, pady=(0, 16))
        self.btn_inst_proj = ctk.CTkButton(r, text="⬇  Installa le mie sostituzioni", height=42,
                                           font=ctk.CTkFont(size=14, weight="bold"), command=self.imp_install_project)
        self.btn_inst_proj.pack(side="left")
        ctk.CTkButton(r, text="Rimuovi dal profilo (suoni originali)", height=42, fg_color="#7f1d1d",
                      hover_color="#991b1b", command=self.imp_uninstall_project).pack(side="left", padx=10)

        c3 = self._step_card(p, 3, "Oppure: un pacchetto ricevuto da un amico")
        self.drop = ctk.CTkFrame(c3, fg_color=PANEL2, corner_radius=10, height=84)
        self.drop.pack(fill="x", padx=16)
        self.drop.pack_propagate(False)
        self.lbl_drop = ctk.CTkLabel(self.drop, text="Trascina il file .zip su questa finestra  oppure", text_color=MUTED)
        self.lbl_drop.pack(pady=(14, 4))
        ctk.CTkButton(self.drop, text="Scegli il file…", command=self.imp_choose).pack()
        self._enable_drop(self.drop, self.imp_load)
        self._enable_drop(self.lbl_drop, self.imp_load)
        self.lbl_pack = ctk.CTkLabel(c3, text="", anchor="w", justify="left", wraplength=760)
        self.lbl_pack.pack(anchor="w", padx=16, pady=(8, 4))
        ctk.CTkButton(c3, text="Rimuovi questo pacchetto dal profilo", height=32, fg_color=PANEL2, hover_color="#313843",
                      command=self.imp_uninstall).pack(anchor="w", padx=16, pady=(0, 14))

        c4 = self._step_card(p, 4, "Dopo aver importato un modpack di r2modman")
        ctk.CTkLabel(c4, text="I modpack di r2modman non portano con sé i file audio (esporta solo cfg, txt, json…). "
                              "Questo comando li ricrea dai dati contenuti nel pacchetto.", wraplength=760,
                     justify="left", text_color=MUTED, anchor="w").pack(anchor="w", padx=16, pady=(0, 8))
        ctk.CTkButton(c4, text="🛠  Ripara i suoni mancanti", height=38, command=self.imp_repair).pack(
            anchor="w", padx=16, pady=(0, 16))
        self._result_row(p)

    def refresh_profiles(self):
        self.profiles = {os.path.basename(p): p for p in sc.find_profiles()}
        saved = self.settings.get("profile")
        if saved and os.path.isdir(saved):
            self.profiles.setdefault(os.path.basename(saved), saved)
        names = list(self.profiles) or ["- nessun profilo trovato -"]
        self._profmenus(values=names)
        cur = self.v_prof.get()
        self.v_prof.set(cur if cur in names else (os.path.basename(saved) if saved and os.path.basename(saved) in names
                                                  else names[0]))
        self.imp_check()

    def profile_dir(self):
        return self.profiles.get(self.v_prof.get())

    def imp_other_profile(self):
        d = filedialog.askdirectory(title="Cartella del profilo (quella che contiene BepInEx)")
        if d:
            self.profiles[os.path.basename(d)] = d
            self.settings["profile"] = d
            self._profmenus(values=list(self.profiles))
            self.v_prof.set(os.path.basename(d))
            self.imp_check()

    def imp_choose(self):
        path = filedialog.askopenfilename(title="Pacchetto di suoni", filetypes=[("Pacchetto", "*.zip")],
                                          initialdir=os.path.expanduser("~/Downloads"))
        if path:
            self.imp_load(path)

    def imp_load(self, path):
        self.offer_import(path)

    def offer_import(self, path):
        """Apre la finestra di conferma: installa nel profilo e/o aggiungi i suoni al progetto."""
        try:
            info = sc.inspect_pack(path)
        except Exception as e:  # noqa: BLE001
            self._res(text=f"✖ {e}", text_color=RED)
            return
        self.import_zip, self.import_info = path, info
        if hasattr(self, "lbl_pack"):
            self.lbl_pack.configure(
                text=f"{info['name']}  ·  {info['sounds']} suoni", text_color="#e6e9ee")
        win = ctk.CTkToplevel(self)
        win.title("Importa pacchetto")
        win.geometry("640x520")
        win.transient(self)
        win.after(150, lambda: (win.grab_set(), win.focus()))
        ctk.CTkLabel(win, text=info["name"], font=ctk.CTkFont(size=18, weight="bold")).pack(
            anchor="w", padx=22, pady=(20, 0))
        ctk.CTkLabel(win, text=f"{info['label']}  ·  {info['sounds']} suoni sostituiti",
                     text_color=MUTED).pack(anchor="w", padx=22)
        ctk.CTkLabel(win, text="Profilo di r2modman:", anchor="w").pack(anchor="w", padx=22, pady=(18, 2))
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(fill="x", padx=22)
        menu = ctk.CTkOptionMenu(row, variable=self.v_prof, values=list(self.profiles) or ["-"], width=330)
        menu.pack(side="left")
        ctk.CTkButton(row, text="Altra cartella…", width=120, fg_color=PANEL2, hover_color="#313843",
                      command=lambda: (self.imp_other_profile(), menu.configure(values=list(self.profiles)))
                      ).pack(side="left", padx=8)
        prof0 = self.profile_dir()
        try:
            cur = sc.installed_time(prof0) if prof0 and os.path.isdir(prof0) else None
            if cur and cur > sc.zip_time(path) + 60:
                ctk.CTkLabel(win, text="⚠ I suoni installati ora sono più recenti di questo pacchetto.",
                             text_color=AMBER, anchor="w").pack(anchor="w", padx=22, pady=(10, 0))
        except Exception:  # noqa: BLE001
            pass
        v_inst, v_proj = tk.BooleanVar(value=True), tk.BooleanVar(value=True)
        ctk.CTkCheckBox(win, text="Installa nel gioco (sostituisce i suoni installati ora)", variable=v_inst).pack(
            anchor="w", padx=22, pady=(20, 6))
        has = len(self.project["replacements"])
        v_mode = tk.StringVar(value="replace")
        ctk.CTkCheckBox(win, text="Porta questi suoni nel mio progetto (per vederli e modificarli)",
                        variable=v_proj).pack(anchor="w", padx=22, pady=6)
        if has:
            modes = ctk.CTkFrame(win, fg_color="transparent")
            modes.pack(anchor="w", padx=50)
            ctk.CTkRadioButton(modes, text="Sostituisci il mio progetto con questo pacchetto\n"
                                           "(quello attuale resta in copia: Impostazioni → Recupera)",
                               variable=v_mode, value="replace").pack(anchor="w", pady=3)
            ctk.CTkRadioButton(modes, text="Unisci al mio progetto\n(per ogni suono vince la modifica più recente)",
                               variable=v_mode, value="merge").pack(anchor="w", pady=3)
        lbl = ctk.CTkLabel(win, text="", text_color=AMBER, anchor="w", justify="left", wraplength=520)
        lbl.pack(anchor="w", padx=22, pady=(10, 0))

        def go():
            msgs = []
            try:
                prof = self.profile_dir()
                if v_inst.get():
                    if not prof or not os.path.isdir(prof):
                        lbl.configure(text="Scegli un profilo r2modman valido (o «Altra cartella…»).")
                        return
                    dest = sc.install_pack(path, prof)
                    self.settings["profile"] = prof
                    msgs.append(f"✔ Installato nel profilo «{self.v_prof.get()}»:\n{dest}")
                if v_proj.get():
                    mode = v_mode.get() if has else "replace"
                    added, kept = sc.import_pack_to_project(path, self.project, mode)
                    self.autosave()
                    self._cards_key = None
                    self.refresh_lib()
                    self.refresh_reps()
                    msgs.append((f"✔ Progetto sostituito con il pacchetto: {added} suoni." if mode == "replace" else
                                 f"✔ Uniti al progetto: {added} suoni presi dal pacchetto"
                                 + (f", {kept} tenuti tuoi perché modificati dopo." if kept else ".")))
            except Exception as e:  # noqa: BLE001
                lbl.configure(text=f"Errore: {e}")
                return
            win.destroy()
            if not msgs:
                return
            self.imp_check()
            self.refresh_home()
            tail = "\nAvvia il gioco da r2modman con questo profilo." if v_inst.get() else ""
            self._res(text="\n".join(msgs) + tail, text_color=GREEN)

        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(side="bottom", fill="x", padx=22, pady=18)
        ctk.CTkButton(bar, text="Conferma", height=40, width=160, font=ctk.CTkFont(size=14, weight="bold"),
                      command=go).pack(side="left")
        ctk.CTkButton(bar, text="Annulla", height=40, width=110, fg_color=PANEL2, hover_color="#313843",
                      command=win.destroy).pack(side="left", padx=10)

    def imp_check(self):
        prof = self.profile_dir()
        if prof:
            self.settings["profile"] = prof
        self.refresh_home()

    def _valid_profile(self):
        prof = self.profile_dir()
        if not prof or not os.path.isdir(prof):
            self._res(text="Scegli un profilo r2modman valido.", text_color=AMBER)
            return None
        return prof

    def imp_to_project(self):
        """Mette i suoni del pacchetto scelto nell'elenco «Sostituzioni», così si possono vedere e modificare."""
        if not self.import_zip:
            self._res(text="Scegli prima un pacchetto (.zip).", text_color=AMBER)
            return
        have = len(self.project["replacements"])
        mode = "replace"
        if have:
            ans = messagebox.askyesnocancel(
                "Carica nel progetto",
                f"Nel progetto hai già {have} sostituzioni.\n\nSì = unisci (vince la modifica più recente)\n"
                "No = sostituisci il progetto con il pacchetto\nAnnulla = non fare nulla")
            if ans is None:
                return
            mode = "merge" if ans else "replace"
        try:
            n, _ = sc.import_pack_to_project(self.import_zip, self.project, mode)
        except Exception as e:  # noqa: BLE001
            self._err(e)
            return
        self.autosave()
        self.refresh_lib()
        self.refresh_reps()
        self.imp_check()
        self._res(text=f"✔ Caricate {n} sostituzioni nel progetto: le trovi in «Sostituzioni».", text_color=GREEN)

    def imp_diagnose(self):
        """Report su cosa c'e' (e cosa manca) nel profilo scelto e nella cartella del gioco."""
        sections = []
        prof = self.profile_dir()
        if prof and os.path.isdir(prof):
            sections.append(("Profilo r2modman: " + prof, sc.diagnose(prof)))
        if not sections and self.game and os.path.isdir(self.game):  # con r2modman la cartella del gioco non serve
            sections.append(("Cartella del gioco: " + self.game, sc.diagnose(self.game)))
        if not sections:
            self._res(text="Nessun profilo o gioco da controllare.", text_color=AMBER)
            return
        text = "\n\n".join(title + "\n" + "\n".join(lines) for title, lines in sections)
        if prof and os.path.isdir(prof) and self.game and self.index:
            self.status("Misuro i livelli dei file installati… (la prima volta ci vogliono circa 10 secondi)")
            self.bg(lambda: sc.levels_report(prof, self.game, self.index),
                    lambda lv: (self.status(""), self._diag_window(text + ("\n\n" + "\n".join(lv) if lv else ""))),
                    lambda e: (self.status(""), self._diag_window(text)))
        else:
            self._diag_window(text)

    def _diag_window(self, text):
        win = ctk.CTkToplevel(self)
        win.title("Controllo installazione")
        win.geometry("820x520")
        win.after(200, lambda: win.focus())
        box = ctk.CTkTextbox(win, wrap="word")
        box.pack(fill="both", expand=True, padx=12, pady=(12, 6))
        box.insert("1.0", text)
        box.configure(state="disabled")
        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(fill="x", padx=12, pady=(0, 12))
        ctk.CTkButton(bar, text="Copia il report", command=lambda: (self.clipboard_clear(), self.clipboard_append(text))
                      ).pack(side="left")
        ctk.CTkButton(bar, text="Chiudi", fg_color=PANEL2, hover_color="#313843", command=win.destroy).pack(
            side="left", padx=8)

    def imp_repair(self):
        prof = self._valid_profile()
        if not prof:
            return
        fixed = sc.repair_profile(prof)
        left = [x for x in sc.audit_packs(prof) if x["missing"]]
        if left:
            names = ", ".join(x["name"] for x in left)
            self._res(text=(f"✔ Ricreati {len(fixed)} file audio.\n" if fixed else "") +
                           f"⚠ Restano file mancanti in: {names}. Quel pacchetto non ha i dati di riserva: "
                           "reinstallalo dal suo zip (pagina Importa) o rifallo con questa versione di Sound Swapper.",
                      text_color=AMBER)
        else:
            self._res(text=f"✔ Ricreati {len(fixed)} file audio." if fixed else "Niente da riparare: tutti i file audio ci sono.",
                      text_color=GREEN)
        self.imp_check()

    def auto_repair(self):
        """All'avvio: ricrea i suoni mancanti nei profili di r2modman (dopo l'import di un modpack)."""
        total = 0
        for prof in sc.find_profiles():
            try:
                total += len([f for f in sc.repair_profile(prof) if f[0] != sc.PLUGIN_DIR])
            except Exception:  # noqa: BLE001
                pass
        if total:
            self._repair_note = (f"✔ Ricreati {total} file audio mancanti: un pacchetto era arrivato con un modpack "
                                 "di r2modman, che non porta con sé i file audio.")
            self.status(f"🛠 Ricreati {total} file audio mancanti nei profili di r2modman.", GREEN)
            self.refresh_home()

    def _target_profile(self):
        p = self.settings.get("profile")
        if p and os.path.isdir(p):
            return p
        profs = sc.find_profiles()
        return profs[0] if len(profs) == 1 else None

    def sync_install(self):
        """Dopo Aggiorna / ripristino: rimette nel profilo i suoni del progetto, senza passare dalla pagina Installa."""
        if not self.v_autoinst.get():
            return
        prof = self._target_profile()
        if not prof:
            self.status("Salvato nel progetto. Per installare da solo, scegli il profilo nella pagina Installa.", AMBER)
            return
        if self._installing:
            self._install_again = True
            return
        self._installing, self._install_again = True, False
        snap = copy.deepcopy(self.project)
        self.status("Installo nel gioco…")

        def work():
            if not snap["replacements"]:
                sc.uninstall_project(snap, prof)
                return "rimosso"
            sc.install_project(snap, self.game, self.index, prof)
            return "ok"

        def done(res):
            self._installing = False
            if self._install_again:
                self.sync_install()
                return
            self.status(f"✔ Installato nel gioco (profilo «{os.path.basename(prof)}»): riavvia il gioco per sentirlo."
                        if res == "ok" else "✔ Rimosso dal gioco: suoni originali.", GREEN)
            self.refresh_home()

        def fail(e):
            self._installing = False
            why = "chiudi il gioco e riprova" if isinstance(e, PermissionError) else str(e)
            self.status(f"Installazione nel gioco non riuscita: {why}", RED)

        self.bg(work, done, fail)

    def imp_install_project(self):
        prof = self._valid_profile()
        if not prof:
            return
        if not self.project["replacements"]:
            self._res(text="Nessuna sostituzione da installare.", text_color=AMBER)
            return
        self._res(text="Preparo i suoni…", text_color=MUTED)
        self.bg(lambda: sc.install_project(self.project, self.game, self.index, prof),
                lambda dest: (self.settings.update(profile=prof), self._res(
                    text=f"✔ Installato in:\n{dest}\nAvvia il gioco da r2modman con questo profilo.",
                    text_color=GREEN)),
                lambda e: self._res(text=f"Errore: {e}", text_color=RED))

    def imp_uninstall_project(self):
        prof = self._valid_profile()
        if not prof:
            return
        if not messagebox.askyesno("Rimuovi", "Rimuovere le tue sostituzioni dal profilo e tornare ai suoni originali?"):
            return
        done = sc.uninstall_project(self.project, prof)
        self._res(
            text="✔ Rimosso: suoni originali ripristinati." if done else "Non risultava installato in questo profilo.",
            text_color=GREEN if done else AMBER)

    def imp_install(self):
        prof = self.profile_dir()
        if not self.import_zip:
            self._res(text="Scegli prima un pacchetto.", text_color=AMBER)
            return
        if not prof or not os.path.isdir(prof):
            self._res(text="Scegli un profilo r2modman valido.", text_color=AMBER)
            return
        try:
            dest = sc.install_pack(self.import_zip, prof)
        except Exception as e:  # noqa: BLE001
            self._err(e)
            return
        self.settings["profile"] = prof
        self._res(
            text=f"✔ Installato in:\n{dest}\nAvvia il gioco da r2modman con questo profilo.", text_color=GREEN)

    def imp_uninstall(self):
        prof = self.profile_dir()
        if not (self.import_zip and prof):
            self._res(text="Scegli pacchetto e profilo.", text_color=AMBER)
            return
        if not messagebox.askyesno("Disinstalla", "Rimuovere il pacchetto dal profilo e tornare ai suoni originali?"):
            return
        done = sc.uninstall_pack(self.import_zip, prof)
        self._res(text="✔ Pacchetto rimosso: suoni originali ripristinati." if done
                                   else "Il pacchetto non risultava installato in questo profilo.",
                                   text_color=GREEN if done else AMBER)

    # ====================================================== IMPOSTAZIONI
    @staticmethod
    def _boost_text(v):
        return f"Volume rispetto all'originale: +{float(v):.1f} dB"

    def _set_boost(self, v):
        sc.MATCH_BOOST_DB = round(float(v), 1)
        self.settings["match_boost"] = sc.MATCH_BOOST_DB

    def _page_set(self, p):
        ctk.CTkLabel(p, text="Impostazioni", font=ctk.CTkFont(size=22, weight="bold")).pack(anchor="w", pady=(0, 12))
        card = ctk.CTkFrame(p, fg_color=PANEL, corner_radius=12)
        card.pack(fill="x")
        ctk.CTkLabel(card, text="Cartella di R.E.P.O.  (quella con REPO.exe)", anchor="w").pack(
            anchor="w", padx=18, pady=(14, 4))
        r = ctk.CTkFrame(card, fg_color="transparent")
        r.pack(fill="x", padx=18)
        self.v_game = tk.StringVar(value=self.game)
        ctk.CTkEntry(r, textvariable=self.v_game, width=520).pack(side="left")
        ctk.CTkButton(r, text="Sfoglia…", width=90, command=self.set_browse).pack(side="left", padx=6)
        ctk.CTkButton(r, text="Cerca da solo", width=120, fg_color=PANEL2, hover_color="#313843",
                      command=self.set_auto).pack(side="left")
        r2 = ctk.CTkFrame(card, fg_color="transparent")
        r2.pack(fill="x", padx=18, pady=14)
        ctk.CTkButton(r2, text="Riscansiona i suoni del gioco", command=self.rescan).pack(side="left")
        self.lbl_set = ctk.CTkLabel(r2, text="", text_color=MUTED)
        self.lbl_set.pack(side="left", padx=12)
        card2 = ctk.CTkFrame(p, fg_color=PANEL, corner_radius=12)
        card2.pack(fill="x", pady=(12, 0))
        r3 = ctk.CTkFrame(card2, fg_color="transparent")
        r3.pack(fill="x", padx=18, pady=14)
        ctk.CTkLabel(r3, text="Dimensione testo degli elenchi").pack(side="left")
        self.v_list_scale = tk.StringVar(value=self.settings.get("list_scale", "Automatica"))
        ctk.CTkOptionMenu(r3, variable=self.v_list_scale, values=list(self.LIST_SCALES), width=170,
                          command=self._set_list_scale).pack(side="left", padx=12)
        ctk.CTkLabel(r3, text="«Automatica» segue l'ingrandimento di Windows (utile sui monitor 4K).",
                     text_color=MUTED).pack(side="left")
        r4 = ctk.CTkFrame(card2, fg_color="transparent")
        r4.pack(fill="x", padx=18, pady=(0, 14))
        self.v_wiki = tk.BooleanVar(value=bool(self.settings.get("wiki_images", True)))
        ctk.CTkSwitch(r4, text="Immagini dalla wiki dei giocatori (serve internet la prima volta, poi restano salvate)",
                      variable=self.v_wiki, command=self._toggle_wiki).pack(side="left")
        r5 = ctk.CTkFrame(card2, fg_color="transparent")
        r5.pack(fill="x", padx=18, pady=(0, 14))
        ctk.CTkSwitch(r5, text="Installa subito nel gioco quando premi Applica / Aggiorna", variable=self.v_autoinst,
                      command=lambda: self.settings.update(auto_install=self.v_autoinst.get())).pack(side="left")
        r6 = ctk.CTkFrame(card2, fg_color="transparent")
        r6.pack(fill="x", padx=18, pady=(0, 14))
        self.v_boost = tk.DoubleVar(value=sc.MATCH_BOOST_DB)
        lbl_boost = ctk.CTkLabel(r6, text=self._boost_text(sc.MATCH_BOOST_DB), width=300, anchor="w")
        lbl_boost.pack(side="left")
        ctk.CTkSlider(r6, from_=0, to=10, number_of_steps=20, variable=self.v_boost, width=200,
                      command=lambda v: (lbl_boost.configure(text=self._boost_text(v)), self._set_boost(v))).pack(
            side="left", padx=12)
        _Tooltip(lbl_boost, lambda: "Quanto più forte dell'originale escono i suoni con gli effetti accesi.")
        ctk.CTkLabel(p, anchor="w", justify="left", text_color=MUTED, text=(
            "Il gioco viene solo letto: Sound Swapper non modifica mai i file di R.E.P.O.\n"
            "Chi riceve solo un pacchetto .zip può usare la pagina Installa senza configurare nulla qui.")).pack(
            anchor="w", pady=14)
        row = ctk.CTkFrame(p, fg_color="transparent")
        row.pack(anchor="w")
        ctk.CTkButton(row, text="Recupera il progetto precedente", width=230, fg_color=PANEL2, hover_color="#313843",
                      command=self.restore_backup).pack(side="left")
        ctk.CTkButton(row, text="Apri cartella dati dell'app", width=210, fg_color=PANEL2, hover_color="#313843",
                      command=lambda: os.startfile(sc.APPDIR)).pack(side="left", padx=8)

    def set_browse(self):
        d = filedialog.askdirectory(title="Cartella di R.E.P.O.")
        if d:
            self.v_game.set(os.path.normpath(d))
            self.apply_game()

    def set_auto(self):
        g = sc.find_game()
        if g:
            self.v_game.set(g)
            self.apply_game()
        else:
            self.lbl_set.configure(text="Gioco non trovato: usa Sfoglia.", text_color=AMBER)

    def apply_game(self):
        g = self.v_game.get().strip()
        if not os.path.isdir(os.path.join(g, "REPO_Data")):
            self.lbl_set.configure(text="Questa cartella non contiene REPO_Data.", text_color=RED)
            return
        self.game = g
        self.settings["game"] = g
        sc.save_settings(self.settings)
        self.index = sc.load_index(g) or {}
        if self.index:
            self.refresh_lib()
            self.lbl_set.configure(text=f"{len(self.index)} suoni in memoria.", text_color=GREEN)
            self.load_owners()
        else:
            self.rescan()

    def rescan(self):
        if self.busy:
            return
        g = self.v_game.get().strip() if hasattr(self, "v_game") else self.game
        g = g or self.game
        if not g or not os.path.isdir(os.path.join(g, "REPO_Data")):
            self.status("Imposta prima la cartella del gioco.", AMBER)
            return
        self.game = g
        self.settings["game"] = g
        self.busy = True
        self.status("Scansione dei suoni del gioco…")
        self.bg(lambda: sc.scan_clips(g, lambda i, n, f: self.q.put(lambda: self.set_progress(i, n))),
                self._scanned, lambda e: (setattr(self, "busy", False), self._err(e)))

    def _scanned(self, index):
        self.busy = False
        self.index = index
        self.lbl_set.configure(text=f"{len(index)} suoni trovati.", text_color=GREEN)
        self.status(f"Trovati {len(index)} suoni.", GREEN)
        self.refresh_lib()
        self.load_owners(force=True)


def core_selftest(out_path):
    """Verifica (anche dall'exe) lettura del gioco, estrazione e ffmpeg."""
    lines = []
    try:
        game = sc.find_game()
        lines.append(f"game={game}")
        idx = sc.scan_clips(game)
        lines.append(f"clips={len(idx)}")
        picks, seen = [], set()
        for n, e in idx.items():
            if e["file"] not in seen:
                seen.add(e["file"])
                picks.append(n)
        picks += ["trap musicbox music", "enemy duck bite01"]
        for name in picks[:8]:
            wav = sc.extract_original(game, name, idx[name])
            ogg = os.path.join(sc.TMPDIR, "selftest.ogg")
            sc.render({**sc.DEFAULT_ENTRY, "src": wav, "pitch_st": 2}, ogg, "ogg")
            lines.append(f"{name}: wav={os.path.getsize(wav)} ogg={os.path.getsize(ogg)}")
        lines.append("OK")
    except Exception as e:  # noqa: BLE001
        lines.append(f"ERRORE: {e!r}")
    with open(out_path, "w", encoding="utf8") as f:
        f.write(chr(10).join(lines))


def main():
    if "--core-selftest" in sys.argv:
        core_selftest(sys.argv[sys.argv.index("--core-selftest") + 1])
        return
    try:  # identita' propria per la barra delle applicazioni (niente raggruppamento con Python)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SoundSwapper.REPO.Tool")
    except (AttributeError, OSError):
        pass
    app = App()
    zips = [a for a in sys.argv[1:] if a.lower().endswith(".zip") and os.path.isfile(a)]
    if zips:
        app.after(1200, lambda: app.offer_import(zips[0]))
    if "--selftest" in sys.argv:
        app.after(1500, app._close)
    app.mainloop()


if __name__ == "__main__":
    main()
