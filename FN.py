"""FN Dmacro - hold a key to hold a mouse button, with adjustable delays.

Requires:  pip install pynput
Settings are saved automatically to ~/.fn_dmacro.json
Errors are logged to ~/.fn_dmacro_error.log
"""
import json
import math
import os
import queue
import re
import struct
import sys
import tempfile
import threading
import time
import tkinter as tk
import traceback
import wave

from pynput import keyboard, mouse

try:
    import winsound
except ImportError:
    winsound = None

HOME = os.path.expanduser("~")
CONFIG_PATH = os.path.join(HOME, ".fn_dmacro.json")
LOG_PATH = os.path.join(HOME, ".fn_dmacro_error.log")
TITLE = "FN Dmacro"
MAX_DELAY = 60000
BUTTONS = {"Left": mouse.Button.left, "Right": mouse.Button.right, "Middle": mouse.Button.middle}

THEMES = {
    "Midnight": dict(bg="#0f1117", bar="#141720", card="#171a23", border="#262b38", field="#0f1117",
                     text="#e5e7eb", muted="#8b93a7", hover="#232838", off="#2f3545"),
    "Graphite": dict(bg="#161616", bar="#1c1c1c", card="#202020", border="#333333", field="#161616",
                     text="#ececec", muted="#9a9a9a", hover="#2c2c2c", off="#3a3a3a"),
    "Ocean": dict(bg="#0b1620", bar="#0f1d2a", card="#122334", border="#1f3a52", field="#0b1620",
                  text="#e6f1fa", muted="#7f9bb3", hover="#1a3047", off="#27425c"),
    "Rose": dict(bg="#171117", bar="#1e151e", card="#241a24", border="#3a2a3a", field="#171117",
                 text="#f3e8f3", muted="#a58aa5", hover="#312231", off="#4a364a"),
    "Light": dict(bg="#f3f4f6", bar="#ffffff", card="#ffffff", border="#d1d5db", field="#f3f4f6",
                  text="#111827", muted="#6b7280", hover="#e5e7eb", off="#cbd0d8"),
}
ACCENTS = ["#6366f1", "#22c55e", "#06b6d4", "#f59e0b", "#ef4444", "#ec4899", "#a855f7", "#f97316"]
GREEN, RED, AMBER = "#22c55e", "#ef4444", "#f59e0b"
TEXT_SIZES = {"Small": 8, "Normal": 9, "Large": 11}
WIDTHS = {"Compact": 290, "Normal": 320, "Wide": 370}
TABS = ("Main", "Style", "Sound")
# style -> (start Hz, length ms, gain, pitch drop 0..1)
SOUNDS = {
    "Click": (1800, 22, 0.9, 0.0),
    "Pop": (700, 60, 1.0, 0.55),
    "Tick": (2600, 10, 0.7, 0.0),
    "Soft": (880, 95, 0.8, 0.0),
}


# ------------------------------------------------------------------ logging
def log_error(text):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except OSError:
        pass


def guarded(fn):
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except Exception:
            log_error(traceback.format_exc())
    return wrapper


# ------------------------------------------------------------------ state
class State:
    enabled = True
    bind = keyboard.KeyCode.from_char("e")
    hide_bind = keyboard.Key.f8
    button_name = "Left"
    start_delay = 1
    release_delay = 1
    toggle_mode = False
    theme = "Midnight"
    accent = ACCENTS[0]
    opacity = 0.96
    topmost = True
    text_size = "Normal"
    width = "Normal"
    tab = "Main"
    sound = True
    volume = 0.5
    sound_style = "Click"
    hold_sound = False
    rebinding = None
    key_down = False
    mouse_held = False
    gen = 0


S = State()
SIMPLE = ["button_name", "start_delay", "release_delay", "toggle_mode", "theme", "accent", "opacity",
          "topmost", "text_size", "width", "tab", "sound", "volume", "sound_style", "hold_sound"]
DEFAULTS = {k: getattr(S, k) for k in SIMPLE}
DEFAULT_BIND, DEFAULT_HIDE = S.bind, S.hide_bind
lock = threading.Lock()
mctl = mouse.Controller()
ui_q = queue.SimpleQueue()


def ui_call(fn):
    ui_q.put(fn)


# ------------------------------------------------------------------ config
def ser_key(k):
    if isinstance(k, keyboard.KeyCode) and k.char:
        return {"char": k.char.lower()}
    if isinstance(k, keyboard.Key):
        return {"key": k.name}
    return None


def de_key(d, default):
    try:
        if "char" in d:
            return keyboard.KeyCode.from_char(d["char"])
        return keyboard.Key[d["key"]]
    except Exception:
        return default


def same_key(a, b):
    if isinstance(a, keyboard.KeyCode) and isinstance(b, keyboard.KeyCode) and a.char and b.char:
        return a.char.lower() == b.char.lower()
    return a == b


def key_name(k):
    if isinstance(k, keyboard.KeyCode) and k.char:
        return k.char.upper()
    return str(k).replace("Key.", "").replace("_", " ").upper()


def save_config():
    data = {k: getattr(S, k) for k in SIMPLE}
    data["bind"], data["hide_bind"] = ser_key(S.bind), ser_key(S.hide_bind)
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except OSError:
        pass


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return
    if not isinstance(d, dict):
        return
    S.bind = de_key(d.get("bind") or {}, S.bind)
    S.hide_bind = de_key(d.get("hide_bind") or {}, S.hide_bind)
    for k in SIMPLE:
        if k not in d:
            continue
        v, default = d[k], DEFAULTS[k]
        if isinstance(default, float):
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                setattr(S, k, float(v))
        elif type(v) is type(default):
            setattr(S, k, v)
    S.opacity = max(0.6, min(1.0, S.opacity))
    S.volume = max(0.0, min(1.0, S.volume))
    S.start_delay = max(0, min(MAX_DELAY, S.start_delay))
    S.release_delay = max(0, min(MAX_DELAY, S.release_delay))
    if S.theme not in THEMES:
        S.theme = DEFAULTS["theme"]
    if S.button_name not in BUTTONS:
        S.button_name = DEFAULTS["button_name"]
    if S.text_size not in TEXT_SIZES:
        S.text_size = DEFAULTS["text_size"]
    if S.width not in WIDTHS:
        S.width = DEFAULTS["width"]
    if S.sound_style not in SOUNDS:
        S.sound_style = DEFAULTS["sound_style"]
    if S.tab not in TABS:
        S.tab = "Main"
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", S.accent):
        S.accent = DEFAULTS["accent"]


load_config()


def T(name):
    if name == "accent":
        return S.accent
    return THEMES[S.theme][name]


def F(delta=0, bold=False):
    return ("Segoe UI Semibold" if bold else "Segoe UI", TEXT_SIZES[S.text_size] + delta)


# ------------------------------------------------------------------ sound
_SND_DIR = os.path.join(tempfile.gettempdir(), "fn_dmacro_sounds")
root = None


def wav_path(style, vol):
    os.makedirs(_SND_DIR, exist_ok=True)
    path = os.path.join(_SND_DIR, f"{style}_{int(round(vol * 100))}.wav")
    if os.path.exists(path) and os.path.getsize(path) > 44:
        return path
    freq, ms, gain, drop = SOUNDS[style]
    rate = 22050
    n = int(rate * ms / 1000)
    attack = int(rate * 0.003)
    frames = bytearray()
    phase = 0.0
    for i in range(n):
        p = i / n
        phase += 2 * math.pi * freq * (1 - drop * p) / rate
        env = (1 - p) ** 2 * min(1.0, i / max(1, attack))
        val = max(-32767, min(32767, int(math.sin(phase) * env * gain * vol * 0.7 * 32767)))
        frames += struct.pack("<h", val)
    tmp = path + ".tmp"
    with wave.open(tmp, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    os.replace(tmp, path)
    return path


def play(style=None, force=False):
    if not (S.sound or force) or S.volume < 0.02:
        return
    try:
        if winsound:
            winsound.PlaySound(wav_path(style or S.sound_style, S.volume),
                               winsound.SND_FILENAME | winsound.SND_ASYNC)
        elif root is not None and threading.current_thread() is threading.main_thread():
            root.bell()
    except Exception:
        pass


# ------------------------------------------------------------------ macro engine
def press_mouse():
    with lock:
        if not S.mouse_held:
            mctl.press(BUTTONS[S.button_name])
            S.mouse_held = True
            S_hold = S.hold_sound
        else:
            S_hold = False
    if S_hold:
        play("Tick", force=True)


def release_mouse():
    with lock:
        if S.mouse_held:
            mctl.release(BUTTONS[S.button_name])
            S.mouse_held = False


def delayed(action, ms, gen, cond):
    def run():
        try:
            if ms:
                time.sleep(ms / 1000)
            if gen == S.gen and cond():
                action()
        except Exception:
            log_error(traceback.format_exc())
    threading.Thread(target=run, daemon=True).start()


def _on_press(k):
    if S.rebinding:
        which = S.rebinding
        S.rebinding = None
        if not same_key(k, keyboard.Key.esc):
            if which == "hold":
                S.bind = k
            else:
                S.hide_bind = k
        save_config()
        ui_call(refresh_binds)
        return
    if same_key(k, S.hide_bind) and not same_key(k, S.bind):
        ui_call(toggle_visibility)
        return
    if not S.enabled or not same_key(k, S.bind) or S.key_down:
        return
    S.key_down = True
    S.gen += 1
    if S.toggle_mode:
        if S.mouse_held:
            release_mouse()
        else:
            delayed(press_mouse, S.start_delay, S.gen, lambda: True)
    else:
        delayed(press_mouse, S.start_delay, S.gen, lambda: S.key_down)


def _on_release(k):
    if not same_key(k, S.bind):
        return
    S.key_down = False
    if S.toggle_mode:
        return
    S.gen += 1
    delayed(release_mouse, S.release_delay, S.gen, lambda: not S.key_down)


def on_press(k):
    try:
        _on_press(k)
    except Exception:
        log_error(traceback.format_exc())


def on_release(k):
    try:
        _on_release(k)
    except Exception:
        log_error(traceback.format_exc())


# ------------------------------------------------------------------ widgets
class HoverLabel(tk.Label):
    def __init__(self, parent, text, command, bg, hover=None, fg=None, click_sound=True, **kw):
        super().__init__(parent, text=text, bg=bg, fg=fg or T("text"), cursor="hand2", **kw)
        self._bg, self._hover, self._cmd, self._snd = bg, hover, command, click_sound
        self.bind("<Enter>", lambda e: self.config(bg=self._hover or T("accent")))
        self.bind("<Leave>", lambda e: self.config(bg=self._bg))
        self.bind("<Button-1>", self._click)

    @guarded
    def _click(self, _):
        if self._snd:
            play()
        self._cmd()


class Switch(tk.Canvas):
    def __init__(self, parent, value, command, bg):
        super().__init__(parent, width=38, height=20, bg=bg, highlightthickness=0, cursor="hand2")
        self.value, self.command = value, command
        self.bind("<Button-1>", self.toggle)
        self.draw()

    def draw(self):
        self.delete("all")
        c = T("accent") if self.value else T("off")
        self.create_oval(0, 0, 20, 20, fill=c, outline=c)
        self.create_oval(18, 0, 38, 20, fill=c, outline=c)
        self.create_rectangle(10, 0, 28, 20, fill=c, outline=c)
        x = 20 if self.value else 2
        self.create_oval(x, 2, x + 16, 18, fill="white", outline="white")

    @guarded
    def toggle(self, _=None):
        self.value = not self.value
        self.draw()
        self.command(self.value)
        play(force=(self.command is set_sound and self.value))


class Slider(tk.Canvas):
    def __init__(self, parent, lo, hi, value, command, bg, width=130, on_release=None):
        super().__init__(parent, width=width, height=18, bg=bg, highlightthickness=0, cursor="hand2")
        self.lo, self.hi, self.value, self.command = lo, hi, value, command
        self.w, self.on_release = width, on_release
        self.bind("<Button-1>", self._drag)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._up)
        self.draw()

    def draw(self):
        self.delete("all")
        pad = 8
        frac = 0 if self.hi == self.lo else (self.value - self.lo) / (self.hi - self.lo)
        frac = max(0.0, min(1.0, frac))
        x = pad + frac * (self.w - 2 * pad)
        self.create_line(pad, 9, self.w - pad, 9, fill=T("off"), width=4, capstyle="round")
        self.create_line(pad, 9, x, 9, fill=T("accent"), width=4, capstyle="round")
        self.create_oval(x - 7, 2, x + 7, 16, fill="white", outline=T("accent"), width=2)

    def set(self, v):
        self.value = max(self.lo, min(self.hi, v))
        self.draw()

    @guarded
    def _drag(self, e):
        pad = 8
        frac = max(0.0, min(1.0, (e.x - pad) / max(1, self.w - 2 * pad)))
        self.set(self.lo + frac * (self.hi - self.lo))
        self.command(self.value)

    @guarded
    def _up(self, _):
        if self.on_release:
            self.on_release()


class Segmented(tk.Frame):
    def __init__(self, parent, options, current, command, bg):
        super().__init__(parent, bg=T("border"), padx=1, pady=1)
        self.btns = {}
        self.command = command
        for name in options:
            b = tk.Label(self, text=name, font=F(-1, True), padx=7, pady=2, cursor="hand2", bg=bg)
            b.pack(side="left", padx=(0, 1) if name != list(options)[-1] else 0)
            b.bind("<Button-1>", lambda e, n=name: self.pick(n))
            self.btns[name] = b
        self.current = current
        self.restyle()

    def restyle(self):
        for n, b in self.btns.items():
            on = n == self.current
            b.config(bg=T("accent") if on else T("field"), fg="white" if on else T("muted"))

    @guarded
    def pick(self, name):
        if name == self.current:
            return
        self.current = name
        self.restyle()
        play()
        self.command(name)


# ------------------------------------------------------------------ app
ui = {}
_save_job = {"id": None}
visible = True


def make_root():
    global root
    root = tk.Tk()
    root.title(TITLE)
    root.overrideredirect(True)
    root.attributes("-topmost", S.topmost)
    try:
        root.attributes("-alpha", S.opacity)
    except tk.TclError:
        pass
    root.geometry("+80+80")
    root.report_callback_exception = lambda e, v, tb: log_error("".join(traceback.format_exception(e, v, tb)))


def save_soon():
    if _save_job["id"]:
        try:
            root.after_cancel(_save_job["id"])
        except tk.TclError:
            pass
    _save_job["id"] = root.after(400, save_config)


def rebuild_soon():
    root.after(40, rebuild)


def refresh_binds():
    try:
        ui["bind_btn"].config(text=key_name(S.bind))
        ui["hide_btn"].config(text=key_name(S.hide_bind))
    except (KeyError, tk.TclError):
        pass


def start_rebind(which):
    S.rebinding = which
    try:
        ui["bind_btn" if which == "hold" else "hide_btn"].config(text="press a key…")
    except (KeyError, tk.TclError):
        pass


def toggle_visibility():
    global visible
    if visible:
        root.withdraw()
    else:
        root.deiconify()
        root.attributes("-topmost", S.topmost)
        root.lift()
    visible = not visible


def quit_app():
    S.gen += 1
    try:
        release_mouse()
    except Exception:
        pass
    save_config()
    root.destroy()


def drag_start(e):
    root._dx, root._dy = e.x, e.y


def drag_move(e):
    root.geometry(f"+{e.x_root - root._dx}+{e.y_root - root._dy}")


# --- setting callbacks
def set_enabled(v):
    S.enabled = v
    if not v:
        S.gen += 1
        release_mouse()
    save_soon()


def set_toggle(v):
    release_mouse()
    S.toggle_mode = v
    save_soon()


def set_button(name):
    release_mouse()
    S.button_name = name
    save_soon()


def pick_theme(name):
    S.theme = name
    save_soon()
    rebuild_soon()


def set_accent(c):
    S.accent = c
    save_soon()
    rebuild_soon()


def pick_text_size(name):
    S.text_size = name
    save_soon()
    rebuild_soon()


def pick_width(name):
    S.width = name
    save_soon()
    rebuild_soon()


def set_opacity(v):
    S.opacity = round(float(v), 2)
    root.attributes("-alpha", S.opacity)
    save_soon()


def set_topmost(v):
    S.topmost = v
    root.attributes("-topmost", v)
    save_soon()


def set_sound(v):
    S.sound = v
    save_soon()


def set_hold_sound(v):
    S.hold_sound = v
    save_soon()


def pick_sound(name):
    S.sound_style = name
    save_soon()
    play(force=True)


def set_volume(v):
    S.volume = round(float(v), 2)
    save_soon()


def reset_all():
    S.gen += 1
    release_mouse()
    for k, v in DEFAULTS.items():
        setattr(S, k, v)
    S.bind, S.hide_bind = DEFAULT_BIND, DEFAULT_HIDE
    root.attributes("-alpha", S.opacity)
    root.attributes("-topmost", S.topmost)
    save_config()
    rebuild_soon()


# --- layout helpers
def card(parent, title):
    wrap = tk.Frame(parent, bg=T("bg"))
    wrap.pack(fill="x", pady=(0, 8))
    tk.Label(wrap, text=title.upper(), fg=T("muted"), bg=T("bg"), font=F(-2, True)).pack(anchor="w", pady=(0, 3))
    c = tk.Frame(wrap, bg=T("card"), highlightbackground=T("border"), highlightthickness=1, padx=10, pady=6)
    c.pack(fill="x")
    return c


def row(c, text):
    f = tk.Frame(c, bg=T("card"))
    f.pack(fill="x", pady=3)
    tk.Label(f, text=text, fg=T("text"), bg=T("card"), font=F()).pack(side="left")
    right = tk.Frame(f, bg=T("card"))
    right.pack(side="right")
    return right


def entry(parent, var, width):
    return tk.Entry(parent, textvariable=var, width=width, justify="center", bg=T("field"), fg=T("text"),
                    insertbackground=T("text"), bd=0, font=F(0, True), highlightthickness=1,
                    highlightbackground=T("border"), highlightcolor=T("accent"))


def delay_row(c, text, attr, slider_max, body):
    top = row(c, text)
    var = tk.StringVar(value=str(getattr(S, attr)))
    e = entry(top, var, 7)
    e.pack(side="left", ipady=3)
    tk.Label(top, text="ms", fg=T("muted"), bg=T("card"), font=F(-1)).pack(side="left", padx=(4, 0))
    state = {"lock": False}

    def apply(n):
        setattr(S, attr, max(0, min(MAX_DELAY, n)))
        save_soon()

    def from_slider(v):
        n = int(v)
        apply(n)
        state["lock"] = True
        var.set(str(getattr(S, attr)))
        state["lock"] = False

    sl = Slider(c, 0, slider_max, min(getattr(S, attr), slider_max), from_slider, T("card"), width=250)
    sl.pack(fill="x", pady=(0, 4))

    def from_entry(*_):
        if state["lock"]:
            return
        txt = var.get().strip()
        if txt.isascii() and txt.isdigit() and len(txt) <= 6:
            apply(int(txt))
            sl.set(min(getattr(S, attr), slider_max))

    var.trace_add("write", from_entry)

    def done(ev=None):
        state["lock"] = True
        var.set(str(getattr(S, attr)))
        state["lock"] = False
        if ev is not None and getattr(ev, "keysym", "") == "Return":
            body.focus_set()

    e.bind("<FocusOut>", done)
    e.bind("<Return>", done)


# --- pages
def build_main(page, body):
    c = card(page, "General")
    Switch(row(c, "Enabled"), S.enabled, set_enabled, T("card")).pack()
    Switch(row(c, "Toggle mode"), S.toggle_mode, set_toggle, T("card")).pack()
    Segmented(row(c, "Mouse button"), BUTTONS, S.button_name, set_button, T("field")).pack()

    c = card(page, "Keybinds")
    ui["bind_btn"] = HoverLabel(row(c, "Macro key"), "", lambda: start_rebind("hold"), T("hover"),
                                width=11, font=F(0, True), pady=3)
    ui["bind_btn"].pack()
    ui["hide_btn"] = HoverLabel(row(c, "Hide / show UI"), "", lambda: start_rebind("hide"), T("hover"),
                                width=11, font=F(0, True), pady=3)
    ui["hide_btn"].pack()
    refresh_binds()

    c = card(page, "Timing")
    delay_row(c, "Start delay", "start_delay", 2000, body)
    delay_row(c, "Release delay", "release_delay", 2000, body)

    tk.Label(page, text="Hold the macro key to hold the click  •  Esc cancels a rebind",
             fg=T("muted"), bg=T("bg"), font=F(-1)).pack(pady=(0, 2))


def build_style(page, body):
    c = card(page, "Theme")
    Segmented(c, THEMES, S.theme, pick_theme, T("field")).pack(anchor="w", pady=(2, 6))
    r = row(c, "Accent")
    for col in ACCENTS:
        cv = tk.Canvas(r, width=18, height=18, bg=T("card"), highlightthickness=0, cursor="hand2")
        cv.create_oval(2, 2, 16, 16, fill=col, width=2,
                       outline="white" if col.lower() == S.accent.lower() else T("card"))
        cv.pack(side="left", padx=1)
        cv.bind("<Button-1>", lambda e, c_=col: (play(), set_accent(c_)))
    hvar = tk.StringVar(value=S.accent)
    he = entry(row(c, "Custom hex"), hvar, 9)
    he.pack(ipady=3)

    def apply_hex(ev=None):
        v = hvar.get().strip()
        if not v.startswith("#"):
            v = "#" + v
        if re.fullmatch(r"#[0-9a-fA-F]{6}", v):
            if v.lower() != S.accent.lower():
                set_accent(v.lower())
        else:
            hvar.set(S.accent)
        if ev is not None and getattr(ev, "keysym", "") == "Return":
            body.focus_set()
    he.bind("<Return>", apply_hex)
    he.bind("<FocusOut>", apply_hex)

    c = card(page, "Window")
    Segmented(row(c, "Text size"), TEXT_SIZES, S.text_size, pick_text_size, T("field")).pack()
    Segmented(row(c, "Width"), WIDTHS, S.width, pick_width, T("field")).pack()
    Slider(row(c, "Opacity"), 0.6, 1.0, S.opacity, set_opacity, T("card")).pack()
    Switch(row(c, "Always on top"), S.topmost, set_topmost, T("card")).pack()
    HoverLabel(c, "Reset all settings", reset_all, T("hover"), RED, fg=T("muted"),
               font=F(-1), pady=4).pack(fill="x", pady=(6, 2))


def build_sound(page, body):
    c = card(page, "Click sounds")
    Switch(row(c, "Enabled"), S.sound, set_sound, T("card")).pack()
    Segmented(c, SOUNDS, S.sound_style, pick_sound, T("field")).pack(anchor="w", pady=(2, 4))
    Slider(row(c, "Volume"), 0.0, 1.0, S.volume, set_volume, T("card"),
           on_release=lambda: play(force=True)).pack()

    c = card(page, "Macro")
    Switch(row(c, "Tick when click holds"), S.hold_sound, set_hold_sound, T("card")).pack()
    tk.Label(page, text="Sounds are generated locally, no files needed", fg=T("muted"),
             bg=T("bg"), font=F(-1)).pack(pady=(0, 2))


def rebuild():
    ui.clear()
    for w in list(root.winfo_children()):
        w.destroy()
    root.configure(bg=T("border"))

    outer = tk.Frame(root, bg=T("bg"))
    outer.pack(padx=1, pady=1)
    tk.Frame(outer, bg=T("bg"), width=WIDTHS[S.width], height=1).pack()

    head = tk.Frame(outer, bg=T("bar"))
    head.pack(fill="x")
    bar = tk.Frame(head, bg=T("bar"))
    bar.pack(fill="x")
    tk.Frame(bar, bg=T("accent"), width=3).pack(side="left", fill="y")
    title = tk.Label(bar, text=TITLE, fg=T("text"), bg=T("bar"), font=F(1, True))
    title.pack(side="left", padx=(10, 8), pady=8)
    pill = tk.Label(bar, text="● READY", fg=GREEN, bg=T("bar"), font=F(-2, True))
    pill.pack(side="left")
    ui["pill"] = pill
    for w in (bar, title, pill):
        w.bind("<Button-1>", drag_start)
        w.bind("<B1-Motion>", drag_move)
    HoverLabel(bar, "✕", quit_app, T("bar"), RED, fg=T("muted"), width=4, font=F(),
               click_sound=False).pack(side="right", fill="y")

    body = tk.Frame(outer, bg=T("bg"), padx=10, pady=10)
    tabs = tk.Frame(head, bg=T("bar"))
    pages = {n: tk.Frame(body, bg=T("bg")) for n in TABS}
    for n, builder in zip(TABS, (build_main, build_style, build_sound)):
        builder(pages[n], body)

    marks, labels = {}, {}

    def show(name, silent=False):
        if not silent:
            play()
        S.tab = name
        save_soon()
        for n, pg in pages.items():
            pg.pack_forget()
            marks[n].config(bg=T("accent") if n == name else T("bar"))
            labels[n].config(fg=T("text") if n == name else T("muted"))
        pages[name].pack(fill="both")

    for name in TABS:
        t = tk.Frame(tabs, bg=T("bar"), cursor="hand2")
        t.pack(side="left", padx=(6, 0))
        lbl = tk.Label(t, text=name, bg=T("bar"), fg=T("muted"), font=F(0, True), cursor="hand2")
        lbl.pack(padx=6, pady=(2, 2))
        mk = tk.Frame(t, bg=T("bar"), height=2)
        mk.pack(fill="x")
        marks[name], labels[name] = mk, lbl
        for w in (t, lbl, mk):
            w.bind("<Button-1>", lambda e, n=name: show(n))

    def toggle_menu():
        if body.winfo_manager():
            body.pack_forget()
            tabs.pack_forget()
            menu_btn.config(text="☰")
        else:
            tabs.pack(fill="x")
            body.pack(fill="both")
            menu_btn.config(text="▾")

    menu_btn = HoverLabel(bar, "▾", toggle_menu, T("bar"), T("hover"), fg=T("muted"), width=4, font=F())
    menu_btn.pack(side="right", fill="y")
    tabs.pack(fill="x")
    body.pack(fill="both")
    show(S.tab, silent=True)


def tick():
    try:
        while True:
            ui_q.get_nowait()()
    except queue.Empty:
        pass
    except Exception:
        log_error(traceback.format_exc())
    try:
        pill = ui.get("pill")
        if pill is not None:
            if not S.enabled:
                pill.config(text="● DISABLED", fg=RED)
            elif S.mouse_held:
                pill.config(text="● HOLDING", fg=AMBER)
            else:
                pill.config(text="● READY", fg=GREEN)
    except tk.TclError:
        pass
    root.after(40, tick)


def main():
    make_root()
    rebuild()
    root.protocol("WM_DELETE_WINDOW", quit_app)
    listener = keyboard.Listener(on_press=on_press, on_release=on_release, daemon=True)
    listener.start()
    tick()
    try:
        root.mainloop()
    finally:
        S.gen += 1
        try:
            release_mouse()
        except Exception:
            pass
        listener.stop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log_error(traceback.format_exc())
        raise