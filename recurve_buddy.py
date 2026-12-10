"""Recurve Buddy - an Olympic recurve archer who lives on your Windows taskbar.

Run:  pythonw recurve_buddy.py
Right-click the archer (or the target icon in the tray) for the menu.
Double-click the archer to take a shot yourself.
"""
import ctypes
import ctypes.wintypes as wt
import json
import math
import os
import random
import struct
import sys
import wave
import winreg
import winsound
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, QPointF, QRectF, QRect, QElapsedTimer, QUrl
from PyQt6.QtGui import (QPainter, QColor, QPen, QPainterPath, QFont, QFontMetricsF, QIcon, QPixmap,
                         QCursor, QAction, QActionGroup, QRegion, QImage, QPolygonF)
from PyQt6.QtWidgets import QApplication, QWidget, QSystemTrayIcon, QMenu

try:
    from PyQt6.QtMultimedia import QSoundEffect
except Exception:  # pragma: no cover
    QSoundEffect = None

APP = "RecurveBuddy"
APPDIR = Path(os.environ.get("APPDATA", str(Path.home()))) / APP
G = 700.0              # gravity, logical px / s^2
ARROW_SPEED = 1950.0   # launch speed at full draw, px / s (flat, 70 m-like trajectory: ~5-7 deg of elevation)
ARROW_LEN = 31.0       # archer units
BRACE = 5.6           # string-to-grip distance at brace, archer units
PULL_FULL = 170.0      # px of mouse pull for a full draw
WIND_K = 0.11          # cross-wind drift per m/s per second of flight, as a fraction of target radius

KITS = {  # jersey, pants, cap, riser, accent, short code
    "Egypt":   ("#C8102E", "#1A1A1A", "#FFFFFF", "#C8102E", "#D4AF37", "EGY"),
    "Korea":   ("#F4F4F4", "#1D2A5B", "#FFFFFF", "#CD2E3A", "#0047A0", "KOR"),
    "USA":     ("#1C2A4A", "#2B2B2B", "#B22234", "#B22234", "#FFFFFF", "USA"),
    "Japan":   ("#F4F4F4", "#1A1A1A", "#BC002D", "#BC002D", "#BC002D", "JPN"),
    "Italy":   ("#0066CC", "#F4F4F4", "#0066CC", "#009246", "#CE2B37", "ITA"),
    "France":  ("#002395", "#F4F4F4", "#ED2939", "#002395", "#ED2939", "FRA"),
    "Mexico":  ("#006847", "#F4F4F4", "#CE1126", "#006847", "#CE1126", "MEX"),
    "Türkiye": ("#E30A17", "#F4F4F4", "#E30A17", "#E30A17", "#FFFFFF", "TUR"),
    "India":   ("#1B4F9C", "#F4F4F4", "#FF9933", "#FF9933", "#138808", "IND"),
    "China":   ("#DE2910", "#F4F4F4", "#FFDE00", "#DE2910", "#FFDE00", "CHN"),
}
RIVAL_NAMES = ["Min-ji", "Arturo", "Sakura", "Lena", "Mateo", "Aiko", "Yusuf", "Priya", "Chen", "Elif", "Noah", "Ines"]
SKINS = ["#D29B6C", "#E8BE94", "#A66E48", "#F1CBA5", "#8A5A3A"]
SIZES = {"Small": 0.85, "Medium": 1.1, "Large": 1.45}
DIFFS = {"Easy": 2.0, "Normal": 1.25, "Pro": 0.8}
OUTLINE = QColor(20, 20, 24)

DEFAULTS = dict(kit="Egypt", size="Medium", sounds=True, shoot_windows=True, hunt_cursor=False, wind=True,
                target_place="taskbar", target_view="face",
                aim_guide=True, difficulty="Normal", hinted=False, best_end=0, total_arrows=0, total_x=0,
                total_tens=0, matches_played=0, matches_won=0, hidden=False)

# --------------------------------------------------------------------------- Win32
user32 = ctypes.windll.user32
dwmapi = ctypes.windll.dwmapi
kernel32 = ctypes.windll.kernel32

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x20
WS_EX_TOOLWINDOW = 0x80
WS_EX_LAYERED = 0x80000
WS_EX_NOACTIVATE = 0x08000000

user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
for _fn in ("IsWindowVisible", "IsIconic", "IsWindow", "GetWindowTextLengthW", "SetForegroundWindow"):
    getattr(user32, _fn).argtypes = [wt.HWND]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetForegroundWindow.restype = wt.HWND
user32.GetAsyncKeyState.restype = ctypes.c_short
dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
IGNORED_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def set_window_style(hwnd, click_through):
    ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    new = ex | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
    new = (new | WS_EX_TRANSPARENT) if click_through else (new & ~WS_EX_TRANSPARENT)
    if new != ex:
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, new)


def make_topmost(hwnd):
    user32.SetWindowPos(hwnd, wt.HWND(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10)


def class_name(h):
    buf = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(h, buf, 64)
    return buf.value


def window_rect(h):
    """Visible bounds of a window in physical px, or None if gone, hidden or minimised."""
    if not h or not user32.IsWindow(h) or not user32.IsWindowVisible(h) or user32.IsIconic(h):
        return None
    r = wt.RECT()
    if dwmapi.DwmGetWindowAttribute(h, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        user32.GetWindowRect(h, ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom)


def list_windows(own):
    out = []

    def cb(h, _):
        if h == own or not user32.IsWindowVisible(h) or user32.IsIconic(h):
            return True
        if user32.GetWindowLongPtrW(h, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
            return True
        if user32.GetWindowTextLengthW(h) == 0 or class_name(h) in IGNORED_CLASSES:
            return True
        cloaked = ctypes.c_int(0)
        dwmapi.DwmGetWindowAttribute(h, 14, ctypes.byref(cloaked), 4)
        if cloaked.value:
            return True
        r = window_rect(h)
        if r and r[2] - r[0] > 150 and r[3] - r[1] > 80:
            out.append((h, r))
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return out  # top of the z-order first


def foreground_is_fullscreen():
    h = user32.GetForegroundWindow()
    if not h or class_name(h) in IGNORED_CLASSES:
        return False
    r = window_rect(h)
    if not r:
        return False
    sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    return r[0] <= 0 and r[1] <= 0 and r[2] >= sw and r[3] >= sh


class FT(ctypes.Structure):
    _fields_ = [("lo", wt.DWORD), ("hi", wt.DWORD)]


class CpuMeter:
    def __init__(self):
        self.prev = None
        self.value = 0.0

    def sample(self):
        i, k, u = FT(), FT(), FT()
        kernel32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u))
        cur = [(f.hi << 32) | f.lo for f in (i, k, u)]
        if self.prev:
            di, dk, du = (c - p for c, p in zip(cur, self.prev))
            tot = dk + du
            if tot > 0:
                self.value = 0.7 * self.value + 0.3 * max(0.0, min(1.0, (tot - di) / tot))
        self.prev = cur


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def get_autostart():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP)
            return True
    except OSError:
        return False


def set_autostart(on):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            pyw = Path(sys.executable).with_name("pythonw.exe")
            winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, f'"{pyw}" "{Path(__file__).resolve()}"')
        else:
            try:
                winreg.DeleteValue(k, APP)
            except OSError:
                pass


# --------------------------------------------------------------------------- sounds
def _write_wav(path, samples, rate=22050):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1.0, min(1.0, s)) * 30000)) for s in samples))


SOUND_VERSION = 2


def make_sounds(folder):
    folder = folder / f"v{SOUND_VERSION}"
    folder.mkdir(parents=True, exist_ok=True)
    rate = 22050
    rnd = random.Random(7)
    noise = lambda: rnd.uniform(-1, 1)
    tau = 2 * math.pi
    out = {}

    def gen(name, dur, fn):
        p = folder / f"{name}.wav"
        if not p.exists():
            _write_wav(p, [fn(i / rate) for i in range(int(dur * rate))], rate)
        out[name] = p

    gen("twang", 0.42, lambda t: 0.5 * math.sin(tau * 98 * t) * math.exp(-t * 10)
        + 0.28 * math.sin(tau * 196 * t + 1) * math.exp(-t * 16) + 0.12 * math.sin(tau * 294 * t) * math.exp(-t * 22)
        + 0.35 * noise() * math.exp(-t * 70))
    gen("thud", 0.2, lambda t: 0.9 * math.sin(tau * (85 - 90 * t) * t) * math.exp(-t * 24) + 0.45 * noise() * math.exp(-t * 90))
    gen("click", 0.03, lambda t: 0.8 * noise() * math.exp(-t * 500) + 0.5 * math.sin(tau * 3200 * t) * math.exp(-t * 300))
    gen("pop", 0.16, lambda t: 0.5 * math.sin(tau * (380 + 900 * t) * t) * math.exp(-t * 18))
    gen("boing", 0.35, lambda t: 0.6 * math.sin(tau * (180 + 160 * math.sin(t * 30) * math.exp(-t * 6)) * t) * math.exp(-t * 7))
    gen("whoosh", 0.3, lambda t: 0.35 * noise() * math.sin(math.pi * t / 0.3) ** 2)
    notes = [(523.25, 0.0), (659.25, 0.12), (783.99, 0.24), (1046.5, 0.36)]
    gen("fanfare", 1.1, lambda t: sum(0.22 * math.sin(tau * f * (t - s)) * math.exp(-(t - s) * 3.5)
                                      for f, s in notes if t >= s))
    # crowd cheer: smoothed noise with a swell
    p = folder / "cheer.wav"
    if not p.exists():
        n, acc, buf = int(1.4 * rate), 0.0, []
        for i in range(n):
            t = i / rate
            acc = acc * 0.82 + noise() * 0.18
            buf.append(2.2 * acc * math.sin(math.pi * t / 1.4) ** 0.6 * (0.8 + 0.2 * math.sin(tau * 7 * t)))
        _write_wav(p, buf, rate)
    out["cheer"] = p
    return out


class Sfx:
    def __init__(self, files, enabled_fn):
        self.enabled = enabled_fn
        self.files = files
        self.effects = {}
        if QSoundEffect is not None:
            for name, path in files.items():
                e = QSoundEffect()
                e.setSource(QUrl.fromLocalFile(str(path)))
                e.setVolume(0.55)
                self.effects[name] = e

    def play(self, name):
        if not self.enabled() or name not in self.files:
            return
        e = self.effects.get(name)
        if e is not None:
            e.play()
        else:
            winsound.PlaySound(str(self.files[name]), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)


# --------------------------------------------------------------------------- helpers
def lerp(a, b, t):
    return a + (b - a) * t


def lerp_p(a, b, t):
    return QPointF(lerp(a.x(), b.x(), t), lerp(a.y(), b.y(), t))


def ease(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def approach(v, target, step):
    return min(target, v + step) if v < target else max(target, v - step)


def unit(angle):
    """Direction for an angle measured upward from 'forward' (+x). Qt y points down."""
    return QPointF(math.cos(angle), -math.sin(angle))


def up_of(u):
    return QPointF(u.y(), -u.x())


def ik(a, b, l1, l2, bend):
    dx, dy = b.x() - a.x(), b.y() - a.y()
    d = max(1e-3, min(math.hypot(dx, dy), l1 + l2 - 1e-3))
    cos_a = (l1 * l1 + d * d - l2 * l2) / (2 * l1 * d)
    ang = math.atan2(dy, dx) + bend * math.acos(max(-1.0, min(1.0, cos_a)))
    return QPointF(a.x() + math.cos(ang) * l1, a.y() + math.sin(ang) * l1)


def pen(color, width, alpha=255):
    c = QColor(color)
    c.setAlpha(alpha)
    p = QPen(c, width)
    p.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return p


def limb(p, pts, color, width):
    """Polyline with a dark outline so it reads on light and dark taskbars."""
    path = QPainterPath(pts[0])
    for q in pts[1:]:
        path.lineTo(q)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(pen(OUTLINE, width + 2.2))
    p.drawPath(path)
    p.setPen(pen(color, width))
    p.drawPath(path)


def font(px, bold=True):
    f = QFont("Segoe UI")
    f.setPixelSize(max(6, int(px)))
    f.setBold(bold)
    return f


def outlined_text(p, text, center, size, color, alpha=1.0):
    f = font(size)
    w = QFontMetricsF(f).horizontalAdvance(text)
    path = QPainterPath()
    path.addText(center.x() - w / 2, center.y() + size * 0.35, f, text)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(pen(QColor(0, 0, 0), max(2.0, size / 5), int(220 * alpha)))
    p.drawPath(path)
    c = QColor(color)
    c.setAlpha(int(255 * alpha))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(c)
    p.drawPath(path)


def star_path(c, r_out, r_in, n=5, rot=0.0):
    poly = QPolygonF()
    for i in range(n * 2):
        r = r_out if i % 2 == 0 else r_in
        a = rot + math.pi * i / n - math.pi / 2
        poly.append(QPointF(c.x() + math.cos(a) * r, c.y() + math.sin(a) * r))
    return poly


# --------------------------------------------------------------------------- model
class Popup:
    def __init__(self, text, pos, color="#FFFFFF", size=16, life=1.6, rise=32):
        self.text, self.pos, self.color, self.size, self.life, self.rise = text, QPointF(pos), color, size, life, rise
        self.t = 0.0


class Particle:
    __slots__ = ("pos", "vel", "life", "t", "color", "size", "kind", "rot", "spin")

    def __init__(self, pos, vel, life, color, size, kind):
        self.pos, self.vel, self.life, self.color, self.size, self.kind = QPointF(pos), QPointF(vel), life, color, size, kind
        self.t = 0.0
        self.rot = random.uniform(0, 6.28)
        self.spin = random.uniform(-9, 9)


class Target:
    def __init__(self, center, radius, view="face", leg=None):
        self.c = QPointF(center)
        self.R = radius
        self.view = view          # "face" (face-on) or "side" (seen from the side, like the archer)
        self.leg = leg if leg is not None else radius * 1.75   # centre to the feet of the stand
        self.side = -1            # which side the archers stand on (-1 = left)
        self.t = 0.0
        self.hits = []            # (face point relative to centre, label, value)
        self.shots = 0
        self.fading = False
        self.fade = 1.0
        self.shake = 0.0
        self.inset = 0.0          # side view: seconds left on the zoomed face-on inset

    @property
    def thick(self):
        return self.R * 0.34

    @property
    def face_x(self):
        """x of the plane arrows score on."""
        return self.c.x() + (self.side * self.thick / 2 if self.view == "side" else 0.0)

    @property
    def scale(self):
        k = min(1.0, self.t / 0.35)
        return 1 + 0.25 * math.sin(k * math.pi) if k < 1 else 1.0


class Arrow:
    def __init__(self, pos, vel, kind, owner, meta=None):
        self.pos = QPointF(pos)   # tip
        self.vel = QPointF(vel)
        self.kind = kind          # target / play / match / window / hunt
        self.owner = owner
        self.meta = meta or {}
        self.state = "fly"        # fly, target, window, cursor, fall, ground, lying, fade
        self.angle = math.atan2(vel.y(), vel.x())
        self.spin = 0.0
        self.t = 0.0
        self.alpha = 1.0
        self.split = False
        self.wobble = 0.0
        self.trail = []


FREE_STATES = ("idle", "sit", "walk", "look", "stretch", "toss", "inspect", "letdown", "drink", "tie", "wave")
TRICK_BUSY = ("nock", "raise", "draw", "aim", "follow", "recover", "p_draw", "end_look", "pluck", "cheer", "sad",
              "press", "held", "fall", "dazed", "getup", "dustoff", "exit", "gone")
POSE_PARAMS = ("toss", "inspect", "drink", "tie", "sit", "rest", "kneel", "binoc", "wave", "cheer", "stretch", "dust", "sad", "flail")


class Archer:
    def __init__(self, x, kit, name="You", rival=False):
        self.x = x
        self.kit_name = kit
        self.name = name
        self.rival = rival
        self.skin = SKINS[0] if not rival else random.choice(SKINS)
        self.yoff = 0.0
        self.facing = 1
        self.face_disp = 1.0
        self.state = "idle"
        self.t = 0.0
        self.life = random.uniform(0, 10)
        self.dur = 1.5
        self.raised = self.hold = self.draw = self.follow = 0.0
        for k in POSE_PARAMS:
            setattr(self, k, 0.0)
        self.released = False
        self.has_arrow = False
        self.aim = 0.1
        self.sway = 0.0
        self.walk_phase = 0.0
        self.dest = x
        self.vx = self.vy = 0.0
        self.tilt = self.spin = 0.0
        self.swing = self.swing_v = 0.0
        self.squash = 0.0
        self.dizzy = 0.0
        self.medal = 0.0
        self.sweat = 0.0
        self.clicked = False
        self.click_t = 0.0
        self.shot = None
        self.bubble = None
        self.in_match = False
        self.last_label = None
        self.hover_t = 0.0
        self.waved_at = -99.0
        self.next_state = None
        self.reach = 0.0        # draw hand reaching into the quiver
        self.drop_t = 0.0       # seconds since release (bow rolling in the sling)
        self.drop_amt = 0.0     # 1 while the bow hangs in the sling, back to 0 when re-gripped
        self.quiver = 6         # arrows left in the hip quiver
        self.queued = None      # (state, dur) trick asked for while busy
        self.resume = None      # state to go back to after a trick (p_ready / m_wait)

    def set(self, state, dur=1.0):
        self.state, self.t, self.dur = state, 0.0, dur

    @property
    def k(self):
        return min(1.0, self.t / self.dur) if self.dur > 0 else 1.0

    @property
    def kit(self):
        return KITS.get(self.kit_name, KITS["Egypt"])

    def say(self, text, life=2.6):
        self.bubble = [text, 0.0, life]


# --------------------------------------------------------------------------- overlay
class Overlay(QWidget):
    def __init__(self, snapshot=False):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setMouseTracking(True)
        self.snapshot = snapshot

        APPDIR.mkdir(parents=True, exist_ok=True)
        self.settings_path = APPDIR / "settings.json"
        self.cfg = dict(DEFAULTS)
        try:
            self.cfg.update(json.loads(self.settings_path.read_text("utf-8-sig")))
        except Exception:
            pass
        self.sfx = Sfx(make_sounds(APPDIR / "sounds"), lambda: self.cfg["sounds"] and not self.snapshot)

        scr = QApplication.primaryScreen()
        self.dpr = scr.devicePixelRatio()
        geo = scr.geometry()
        self.origin = geo.topLeft()
        # 1px short of the full monitor so Windows never treats this as a full-screen app
        self.setGeometry(geo.x(), geo.y(), geo.width(), geo.height() - 1)
        self.W, self.H = geo.width(), geo.height()
        self.ground = float(scr.availableGeometry().bottom() + 1 - geo.y())

        self.hero = Archer(self.W * 0.3, self.cfg["kit"])
        self.archers = [self.hero]
        self.target = None
        self.arrows = []
        self.popups = []
        self.particles = []
        self.clock = 0.0
        self.next_target_at = 2.5
        self.end_no = 0
        self.play = False
        self.p_arrows = 0
        self.pull = None
        self.press = None
        self.hover = None
        self.drag_hist = []
        self.paused = False
        self.hidden_until = 0.0
        self.windows = []
        self.cpu = CpuMeter()
        self.wind = random.uniform(-1.5, 1.5)
        self.wind_goal = self.wind
        self.wind_change_at = 8.0
        self.match = None
        self.prev_region = QRegion()
        self.full_redraw = True
        self.click_through = None
        self.hwnd = None
        self.menu = None
        self.tray = None
        self.geo = geo
        self.win_top = 0          # screen-local y of the window's top edge (window shrinks to a taskbar strip)
        self.full_need_until = 0.0
        self.interval = 16
        self._tcache = (None, None)
        self._last_full = 0.0

        if not snapshot:
            self.timer_clock = QElapsedTimer()
            self.timer_clock.start()
            self.last_ms = 0
            self.timer = QTimer(self)
            self.timer.setTimerType(Qt.TimerType.PreciseTimer)
            self.timer.timeout.connect(self.tick)
            self.timer.start(16)
            self.slow = QTimer(self)
            self.slow.timeout.connect(self.slow_tick)
            self.slow.start(400)

    # ------------------------------------------------------------------ config
    @property
    def s(self):
        return SIZES.get(self.cfg["size"], 1.1)

    def save(self):
        if self.snapshot:   # test renders must never touch the real settings file
            return
        try:
            self.settings_path.write_text(json.dumps(self.cfg, indent=2), "utf-8")
        except Exception:
            pass

    @property
    def human_active(self):
        return self.play or bool(self.match and self.match["human"])

    @property
    def wind_on(self):
        return self.cfg["wind"]

    # ------------------------------------------------------------------ window plumbing
    def showEvent(self, e):
        super().showEvent(e)
        self.hwnd = int(self.winId())
        self.click_through = None
        self.apply_input_mode()
        make_topmost(self.hwnd)

    def apply_input_mode(self):
        h = self.hero
        want = not (self.human_active or self.hover is not None or h.state in ("held", "press") or self.press)
        if self.hwnd and want != self.click_through:
            set_window_style(self.hwnd, want)
            self.click_through = want

    def is_hidden(self):
        return bool(self.cfg.get("hidden")) and not self.snapshot

    def set_hidden(self, on):
        """Hide until brought back from the tray menu (persists across restarts); False also ends a 10-min break."""
        self.cfg["hidden"] = bool(on)
        if not on:
            self.hidden_until = 0.0
        self.save()
        self.slow_tick()

    def slow_tick(self):
        if not self.hwnd:
            return
        self.cpu.sample()
        fs = foreground_is_fullscreen() or self.clock < self.hidden_until or self.is_hidden()
        if fs != self.paused:
            self.paused = fs
            if fs:
                self.hide()
            else:
                self.full_redraw = True
                self.show()
        if not self.paused and not (self.menu and self.menu.isVisible()):
            make_topmost(self.hwnd)
            self.click_through = None
            self.apply_input_mode()
        for a in self.arrows:
            # arrows stuck in a window fall out when it moves or closes, or after a while
            if a.state == "window" and (a.t > 30 or window_rect(a.meta["hwnd"]) != a.meta["rect"]):
                a.state, a.vel, a.spin = "fall", QPointF(random.uniform(-40, 40), -60), random.uniform(-8, 8)
        h = self.hero
        if self.cpu.value > 0.8 and h.sweat <= 0 and random.random() < 0.05:
            h.sweat = 4.0
            h.say(random.choice(["Your CPU is cooking... my hands are shaking.", "So hot in here. Is that Chrome?"]))

    def phys_to_local(self, x, y):
        return QPointF(x / self.dpr - self.origin.x(), y / self.dpr - self.origin.y())

    def cursor_local(self):
        c = QCursor.pos()
        return QPointF(c.x() - self.origin.x(), c.y() - self.origin.y())

    # ------------------------------------------------------------------ archer geometry
    def pose(self, a, aim=None, raised=None, draw=None):
        """Key points in archer-local units (forward = +x, up = -y, feet at 0)."""
        aim = a.aim + a.sway if aim is None else aim
        raised = a.raised if raised is None else raised
        draw = a.draw if draw is None else draw
        sit = a.sit                    # slumped / dazed sitting (bow across the lap)
        sitb = max(a.sit, a.rest)      # body sitting amount (resting or dazed)
        bob = -abs(math.sin(a.walk_phase)) * 1.4 if a.state == "walk" else math.sin(a.life * 1.6) * 0.35
        hip = QPointF(0, -30 + bob)
        hip = lerp_p(hip, QPointF(-1, -17), a.kneel)
        hip = lerp_p(hip, QPointF(-2, -5 + bob * 0.3), sitb)
        lean = (0.04 + 0.18 * a.sad + 0.1 * sitb - 0.1 * a.cheer + 0.1 * a.stretch * math.sin(a.life * 2.4)
                + 0.12 * a.dust - 0.16 * a.drink + 0.08 * a.inspect)
        lean -= 0.04 * raised * (1 - sitb)   # upright at full draw
        sh = hip + QPointF(math.sin(lean) * 21.5 + 1 - raised * (1 - sitb), -math.cos(lean) * 21.5)
        # at full draw the head stays stacked over the spine (no chin-forward reach)
        head = sh + QPointF(2 - raised * (1.6 * (1 - sitb)) + a.sad * 2.0, -8.5 - raised * 0.4 * (1 - sitb) + a.sad * 2.4)
        anchor = sh + QPointF(6, -3)
        u = unit(aim)
        # sitting on the ground: knees up, forearms resting on them
        knee_n = hip + QPointF(11.0, -9.0)
        knee_f = hip + QPointF(9.8, -8.4)
        rest_hand = sh + QPointF(6, 19)
        rest_hand = lerp_p(rest_hand, knee_f + QPointF(2.0, -1.2), sitb)
        if a.flail > 0:
            ph = a.life * 13
            rest_hand = lerp_p(rest_hand, sh + QPointF(math.cos(ph) * 15, math.sin(ph) * 9 - 6), a.flail)
        bow_hand = lerp_p(rest_hand, anchor + u * 29, raised) + u * (2 * a.follow)
        drop = self.bow_drop(a)
        bow_ang = lerp(0.0, aim, raised) - drop
        bow_ang = lerp(bow_ang, 1.5, sit)
        if a.flail > 0:
            bow_ang += math.sin(a.life * 9) * 0.8 * a.flail
        # after the shot the open hand lets the bow roll forward; it hangs a little below the hand in the sling
        grip = bow_hand + QPointF(0, 3.2 * min(1.0, drop / 1.3))
        # resting: the bow stands upright on its stand beside the archer
        bow_ang = lerp(bow_ang, math.pi / 2, a.rest)
        grip = lerp_p(grip, QPointF(47, -16.0), a.rest)
        ub = unit(bow_ang)
        brace = grip - ub * BRACE
        holding = a.hold > 0.5 and not a.released
        nock = lerp_p(brace, anchor, draw) if holding else brace
        swing = math.sin(a.walk_phase) * 5 if a.state == "walk" else 0.0
        dh = sh + QPointF(-3 + swing, 19)
        dh = lerp_p(dh, knee_n + QPointF(2.5, -1.0), sitb)
        dh = lerp_p(dh, lerp_p(brace, anchor, draw), a.hold)
        if a.released:
            dh = lerp_p(dh, anchor - u * 3.5 + QPointF(0, 2.2), ease(min(1.0, a.follow * 2)))
        quiver_top = hip + QPointF(-7.0, -2.0)
        if a.reach > 0:   # reaching back to pull an arrow out of the hip quiver
            dh = lerp_p(dh, quiver_top + QPointF(-1.5, -6.5), a.reach)
        tk = a.k if a.state == "toss" else 1.0
        toss_hand = lerp_p(QPointF(13, -1.5), sh + QPointF(10, -16), ease(max(0.0, min(1.0, (tk - 0.32) / 0.3))))
        fidget = math.sin(a.life * 17) * 1.4
        overrides = ((a.binoc, head + QPointF(5, 1.5)),
                     (a.toss, toss_hand),
                     (a.inspect, head + QPointF(10, 2.5 + math.sin(a.life * 2.2) * 0.6)),
                     (a.drink, head + QPointF(4.5, 3.5)),
                     (a.tie, QPointF(10.5 + fidget, -2.5)),
                     (a.wave, sh + QPointF(7 + math.sin(a.life * 14) * 3.5, -20)),
                     (a.cheer, sh + QPointF(5, -21 + math.sin(a.life * 16) * 2)),
                     (a.stretch, sh + (QPointF(-1 + math.sin(a.life * 2.4) * 3, -23) if a.t < a.dur * 0.5
                                       else QPointF(12, -1 + math.sin(a.life * 3) * 1.5))),  # overhead, then cross-body
                     (a.dust, hip + QPointF(4 + math.sin(a.life * 22) * 3, 7)),
                     (a.flail, sh + QPointF(math.cos(a.life * 12 + 2) * 14, math.sin(a.life * 12 + 2) * 10 - 8)))
        busy = 0.0
        for w, tgt in overrides:
            if w > 0:
                dh = lerp_p(dh, tgt, w)
                busy = max(busy, w)
        return dict(hip=hip, sh=sh, head=head, anchor=anchor, u=u, bow_hand=bow_hand, ub=ub, grip=grip,
                    brace=brace, nock=nock, dhand=dh, busy=busy, drop=drop, sitb=sitb,
                    knee_n=knee_n, knee_f=knee_f, quiver_top=quiver_top)

    @staticmethod
    def bow_drop(a):
        """How far (radians) the bow has rolled forward in the finger sling since release: a damped swing."""
        if a.drop_amt <= 0:
            return 0.0
        t = a.drop_t
        A = 1.3
        th = A * (1 - math.exp(-4.5 * t) * (math.cos(8 * t) + 0.56 * math.sin(8 * t)))
        return th * a.drop_amt

    def to_world(self, a, q, facing=None):
        f = a.face_disp if facing is None else facing
        return QPointF(a.x + f * self.s * q.x(), self.ground - a.yoff + self.s * q.y())

    def launch_point(self, a, aim):
        pts = self.pose(a, aim=aim, raised=1.0, draw=1.0)
        return self.to_world(a, pts["anchor"] + pts["u"] * ARROW_LEN, a.facing)

    def solve_aim(self, a, point, speed=ARROW_SPEED):
        aim = a.aim
        for _ in range(3):
            L = self.launch_point(a, aim)
            dx = (point.x() - L.x()) * a.facing
            dy = L.y() - point.y()
            if dx < 5:
                return 0.9
            v2 = speed * speed
            disc = v2 * v2 - G * (G * dx * dx + 2 * dy * v2)
            if disc < 0:
                aim = math.radians(42)
                continue
            aim = math.atan((v2 - math.sqrt(disc)) / (G * dx))
        return max(-0.6, min(1.35, aim))

    def archer_rect(self, a):
        s = self.s
        return QRectF(a.x - 30 * s, self.ground - a.yoff - 72 * s, 60 * s, 74 * s)

    def archer_at(self, pos):
        for a in reversed(self.archers):
            if self.archer_rect(a).adjusted(-6, -6, 6, 6).contains(pos):
                return a
        return None

    # ------------------------------------------------------------------ effects
    def dust(self, pos, n=10, spread=1.0):
        for _ in range(n):
            v = QPointF(random.uniform(-70, 70) * spread, random.uniform(-50, -10))
            self.particles.append(Particle(pos + QPointF(random.uniform(-6, 6), 0), v, random.uniform(0.5, 0.9),
                                           QColor(200, 190, 170), random.uniform(3, 6) * self.s, "dust"))

    def confetti(self, pos, n=60):
        cols = ["#FFE552", "#E4202A", "#36A4DC", "#FFFFFF", "#4CD964", "#FF8AD8"]
        for _ in range(n):
            ang = random.uniform(-math.pi * 0.95, -math.pi * 0.05)
            sp = random.uniform(150, 520)
            self.particles.append(Particle(pos, QPointF(math.cos(ang) * sp, math.sin(ang) * sp), random.uniform(1.6, 2.8),
                                           QColor(random.choice(cols)), random.uniform(3, 6), "confetti"))

    def straw(self, pos, n=6):
        for _ in range(n):
            ang = random.uniform(0, 6.28)
            sp = random.uniform(40, 140)
            self.particles.append(Particle(pos, QPointF(math.cos(ang) * sp, math.sin(ang) * sp - 40), random.uniform(0.4, 0.8),
                                           QColor("#E8D29A"), random.uniform(3, 5), "straw"))

    def sparkle(self, pos, n=8):
        for _ in range(n):
            ang = random.uniform(0, 6.28)
            sp = random.uniform(60, 160)
            self.particles.append(Particle(pos, QPointF(math.cos(ang) * sp, math.sin(ang) * sp), random.uniform(0.5, 0.9),
                                           QColor("#FFE552"), random.uniform(4, 7), "star"))

    def update_particles(self, dt):
        for q in self.particles:
            q.t += dt
            if q.kind == "dust":
                q.vel = q.vel * (1 - 3 * dt)
            elif q.kind == "confetti":
                q.vel = QPointF(q.vel.x() * (1 - 1.5 * dt) + math.sin(q.t * 6 + q.rot) * 30 * dt, q.vel.y() * (1 - 1.5 * dt) + G * 0.35 * dt)
            elif q.kind in ("straw", "sweat"):
                q.vel = QPointF(q.vel.x(), q.vel.y() + G * dt)
            elif q.kind == "grass":     # light blades: drift with the wind, flutter down slowly
                w = (self.wind if self.wind_on else 0.0) * 45
                vy = min(q.vel.y() + G * 0.25 * dt, 28 + math.sin(q.t * 7 + q.rot) * 10)
                q.vel = QPointF(approach(q.vel.x(), w, dt * 60), vy)
            elif q.kind == "star":
                q.vel = q.vel * (1 - 4 * dt)
            q.pos = q.pos + q.vel * dt
            q.rot += q.spin * dt
        self.particles = [q for q in self.particles if q.t < q.life]

    # ------------------------------------------------------------------ behaviour
    @property
    def on_taskbar(self):
        return self.cfg["target_place"] == "taskbar"

    def spawn_target(self, away_from=None):
        view = self.cfg["target_view"]
        if self.on_taskbar:
            R = 24 * self.s
            leg = R * 1.12 + 16 * self.s
            ymin = ymax = self.ground - leg
        else:
            R = 46 * self.s
            leg = R * 1.75
            ymin, ymax = self.H * 0.2, self.ground - R - 200 * self.s
        min_gap = 340 if self.on_taskbar else 420
        c = None
        for _ in range(40):
            c = QPointF(random.uniform(R + 110, self.W - R - 110), random.uniform(ymin, ymax))
            if away_from is None or abs(c.x() - away_from) > min_gap:
                break
        self.target = Target(c, R, view, leg)
        if away_from is not None:
            self.target.side = -1 if away_from < c.x() else 1
        self.sfx.play("pop")
        self.sparkle(c, 10)

    def shooting_spot(self, tx):
        lo, hi = (320, 800) if self.on_taskbar else (450, 950)
        for _ in range(30):
            x = tx + random.choice((-1, 1)) * random.uniform(lo, hi)
            if 70 < x < self.W - 70:
                return x
        return 70 if tx > self.W / 2 else self.W - 70

    def popup_anchor(self, t, gap=40):
        """Where text about a target goes: below a floating target, above one standing on the taskbar."""
        if self.on_taskbar or t.c.y() + t.leg + gap > self.ground - 10:
            extra = self.INSET_R * 2 + 24 if t.view == "side" else 0
            return t.c + QPointF(0, -t.R * 1.12 - gap - 14 - extra)
        return t.c + QPointF(0, t.R + gap)

    def begin_shot(self, a, kind, point_fn, meta=None):
        a.shot = dict(kind=kind, point=point_fn, meta=meta or {})
        a.released = False
        a.facing = 1 if point_fn().x() > a.x else -1
        a.set("nock", 0.95)

    def decide(self, a):
        """What the hero does next when idle in free-roam mode."""
        cfg = self.cfg
        if self.play or self.match or a is not self.hero:
            return
        if self.target and not self.target.fading and self.target.shots < 6:
            tx = self.target.c.x()
            if not (300 < abs(tx - a.x) < 1100):
                a.dest = self.shooting_spot(tx)
                a.set("walk", 99)
            else:
                t = self.target
                self.begin_shot(a, "target", lambda: t.c)
            return
        if self.target is None and self.clock >= self.next_target_at:
            self.spawn_target(away_from=a.x)
            a.dest = self.shooting_spot(self.target.c.x())
            a.say(random.choice(["New end!", "70 metres. Let's go.", "Target's up.", "Six arrows. Focus."]))
            a.set("walk", 99)
            return
        r = random.random()
        if cfg["hunt_cursor"] and r < 0.4:
            c = self.cursor_local()
            if abs(c.x() - a.x) > 200 and c.y() < self.ground - 150:
                a.say(random.choice(["I see you...", "Hold still!", "Cursor spotted."]))
                self.begin_shot(a, "hunt", self.cursor_local)
                return
        if cfg["shoot_windows"] and r < 0.25:
            pick = self.pick_window_point(a)
            if pick:
                hwnd, rect, pt = pick
                a.say(random.choice(["That title bar looks like a target.", "Window shot!", "Don't move that window..."]))
                self.begin_shot(a, "window", lambda: pt, dict(hwnd=hwnd))
                return
        if r < 0.30:
            a.set("sit", random.uniform(6, 16))
            if random.random() < 0.4:
                a.say(random.choice(["Rest between ends.", "Waxing the string...", "Checking my tab.", "Good wind today."]))
        elif r < 0.44:
            a.dest = random.uniform(70, self.W - 70)
            a.set("walk", 99)
        elif r < 0.52:
            a.set("stretch", 2.6)
        elif r < 0.58:
            a.set("pluck", 0.9)
        elif r < 0.64:
            a.set("look", 2.0)
        elif r < 0.72:
            self.run_trick(a, "toss", 3.0)
        elif r < 0.79:
            self.run_trick(a, "inspect", 2.4)
        elif r < 0.86:
            self.run_trick(a, "letdown", 3.4)
        elif r < 0.93:
            self.run_trick(a, "drink", 2.2)
        else:
            self.run_trick(a, "tie", 2.6)

    TRICK_LINES = {"toss": "Let me check the wind.", "inspect": None, "drink": None, "tie": "Hold on, shoelace.",
                   "letdown": "Shot routine...", "sit": None}

    def run_trick(self, a, st, dur):
        a.queued = None
        if a.state in ("p_ready", "m_wait"):
            a.resume = a.state
        a.set(st, dur)
        line = self.TRICK_LINES.get(st)
        if line:
            a.say(line, 1.6)

    def ask_trick(self, st, dur):
        """Tricks from the menu: do it now, or right after the current shot."""
        a = self.hero
        if a.state in TRICK_BUSY or (a.state == "walk" and a.in_match):
            a.queued = (st, dur)
            a.say("After this arrow!" if a.state in ("nock", "raise", "draw", "aim", "follow", "recover", "p_draw")
                  else "In a sec!", 1.4)
        elif a.state in ("p_ready", "m_wait") and self.pull:
            a.queued = (st, dur)
        else:
            self.run_trick(a, st, dur)

    def grass(self, pos):
        w = self.wind if self.wind_on else 0.0
        for _ in range(14):
            v = QPointF(random.uniform(-25, 25) + w * 18, random.uniform(-160, -90))
            self.particles.append(Particle(pos, v, random.uniform(1.6, 2.4), QColor(random.choice(["#7DBE4A", "#9BD35A", "#C9C27A"])),
                                           random.uniform(4, 7) * self.s, "grass"))

    def pick_window_point(self, a):
        if self.hwnd:
            self.windows = list_windows(self.hwnd)   # only enumerate windows when we actually want one
        cands = []
        for i, (h, r) in enumerate(self.windows):
            tl, br = self.phys_to_local(r[0], r[1]), self.phys_to_local(r[2], r[3])
            if br.x() - tl.x() < 260 or tl.y() < 20 or tl.y() > self.ground - 220:
                continue
            x = random.uniform(tl.x() + 30, br.x() - 160)
            pt = QPointF(x, tl.y() + 12)
            if not (0 < x < self.W) or abs(x - a.x) < 220:
                continue
            covered = any(self.phys_to_local(r2[0], r2[1]).x() <= pt.x() <= self.phys_to_local(r2[2], r2[3]).x()
                          and self.phys_to_local(r2[0], r2[1]).y() <= pt.y() <= self.phys_to_local(r2[2], r2[3]).y()
                          for _, r2 in self.windows[:i])
            if not covered:
                cands.append((h, r, pt))
        return random.choice(cands) if cands else None

    def ai_sigma(self, a, point):
        D = max(200.0, abs(point.x() - a.x))
        R = self.target.R if self.target else 46 * self.s
        sigma = 0.17 * R / D
        if a is self.hero and not a.in_match:
            sigma *= 1 + 1.6 * self.cpu.value
        if a.rival:
            sigma *= DIFFS.get(self.cfg["difficulty"], 1.25)
        if random.random() < 0.05:
            sigma *= 3.5
        return sigma

    def release_arrow(self, a, speed=ARROW_SPEED, sigma=0.0, human=False):
        aim = a.aim + a.sway + random.gauss(0, sigma)
        tip = self.launch_point(a, aim)
        vel = QPointF(a.facing * math.cos(aim), -math.sin(aim)) * speed
        kind = a.shot["kind"] if a.shot else ("match" if a.in_match else "play")
        meta = dict(a.shot["meta"]) if a.shot else {}
        if kind in ("target", "play", "match") and self.target:
            t = self.target
            meta["target"] = t
            meta["jitter"] = sigma
            if not human and self.wind_on:
                flight = abs(t.c.x() - tip.x()) / max(1.0, abs(vel.x()))
                meta["aimoff"] = random.uniform(0.6, 0.95) * self.wind * flight * WIND_K * t.R
        if kind == "window":
            meta["point"] = a.shot["point"]()
        self.arrows.append(Arrow(tip, vel, kind, a, meta))
        a.released, a.has_arrow = True, False
        a.quiver = max(0, a.quiver - 1)
        a.drop_t, a.drop_amt = 0.0, 1.0
        self.sfx.play("twang")
        if a is self.hero:
            self.cfg["total_arrows"] += 1

    # ------------------------------------------------------------------ archer state machine
    def update_archer(self, a, dt):
        s = self.s
        a.t += dt
        a.life += dt
        st, k = a.state, a.k
        tg = dict.fromkeys(POSE_PARAMS, 0.0)
        relax = st not in ("nock", "raise", "draw", "aim", "follow", "recover", "pluck", "p_draw", "letdown")
        if relax:
            r = dt * 3
            a.raised = approach(a.raised, 0, r)
            a.hold = approach(a.hold, 0, r)
            a.draw = approach(a.draw, 0, r)
            a.follow = approach(a.follow, 0, r)
            if a.raised == 0:
                a.released = False
            if a.hold < 0.5:
                a.has_arrow = False
            a.drop_amt = approach(a.drop_amt, 0, dt * 2)
        if a.drop_amt > 0:
            a.drop_t += dt
        if st != "nock":
            a.reach = approach(a.reach, 0, dt * 4)
        if st not in ("aim", "p_draw"):
            a.sway = approach(a.sway, 0, dt)

        if st == "idle":
            if a.resume and not ((a.resume == "p_ready" and self.play) or (a.resume == "m_wait" and a.in_match)):
                a.resume = None
            if a.queued:
                self.run_trick(a, *a.queued)
            elif a.resume and ((a.resume == "p_ready" and self.play) or (a.resume == "m_wait" and a.in_match)):
                a.set(a.resume, 999)
                a.resume = None
            elif a.in_match:
                a.set("m_wait", 999)
            elif self.play and a is self.hero:
                a.set("p_ready", 999)
            elif a.t >= a.dur:
                a.set("idle", random.uniform(1.5, 4))
                self.decide(a)
        elif st == "m_wait":
            if a.queued and a.t > 0.3:
                self.run_trick(a, *a.queued)
            elif self.target:
                a.facing = 1 if self.target.c.x() > a.x else -1
        elif st in ("walk", "exit"):
            d = a.dest - a.x
            step = 46 * s * dt * (1.25 if st == "exit" else 1.0)
            a.facing = 1 if d > 0 else -1
            if abs(d) <= step:
                a.x = a.dest
                a.walk_phase = 0
                if st == "exit":
                    a.state = "gone"
                else:
                    a.set("idle", 0.4)
            else:
                a.x += step * a.facing
                a.walk_phase += dt * 6.5
        elif st == "sit":
            tg["rest"] = 1
            if a.dur >= 9 and 3.5 < a.t < a.dur - 1.2:      # dozing off
                tg["sad"] = 0.45 + 0.15 * math.sin(a.life * 1.3)
                if int(a.t / 1.3) != int((a.t - dt) / 1.3):
                    self.popups.append(Popup(random.choice(["z", "z", "Z"]), self.to_world(a, QPointF(6, -40)),
                                             "#CFE3FF", 13, 1.5, 26))
        elif st == "toss":       # wind check: pick a pinch of grass, throw it up, watch it drift
            tg["kneel"] = 1 if k < 0.3 else 0
            tg["toss"] = 1 if k < 0.8 else 0
            if k >= 0.62 and (a.t - dt) / a.dur < 0.62:
                self.grass(self.to_world(a, QPointF(10, -48)))
            if k > 0.65:
                a.facing = 1 if (self.wind if self.wind_on else 0) >= 0 else -1
            if a.t >= a.dur:
                w = abs(self.wind) if self.wind_on else 0.0
                a.say("Dead calm." if w < 0.3 else f"About {w:.1f} m/s. Aim off a bit.", 2.0)
                a.set("idle", 0.8)
        elif st == "inspect":    # sight down an arrow shaft, spinning it
            tg["inspect"] = 1 if k < 0.85 else 0
            if a.t >= a.dur:
                if random.random() < 0.3:
                    a.say(random.choice(["This one's a bit bent.", "Straight as a laser.", "Nock looks fine."]), 1.8)
                a.set("idle", 0.6)
        elif st == "letdown":    # shot-routine rehearsal: raise, draw half way, hold, let down (no arrow)
            a.has_arrow, a.released = False, False
            a.aim = 0.04
            if k < 0.25:
                a.raised = a.hold = ease(k / 0.25)
            elif k < 0.5:
                a.draw = 0.65 * ease((k - 0.25) / 0.25)
            elif k < 0.75:
                a.sway = math.sin(a.life * 7) * 0.004
            else:
                e = ease((k - 0.75) / 0.25)
                a.draw = 0.65 * (1 - e)
                a.raised = a.hold = 1 - e
            if a.t >= a.dur:
                a.raised = a.hold = a.draw = 0.0
                a.set("idle", 0.6)
        elif st == "drink":
            tg["drink"] = 1 if k < 0.85 else 0
            if a.t >= a.dur:
                a.set("idle", 0.6)
        elif st == "tie":
            tg["kneel"] = 1 if k < 0.85 else 0
            tg["tie"] = 1 if k < 0.8 else 0
            if a.t >= a.dur:
                a.set("idle", 0.6)
            if a.t >= a.dur:
                a.set("idle", 0.8)
        elif st == "look":
            if 0.9 < a.t < 1.0:
                a.facing = -a.facing
            if a.t >= a.dur:
                a.facing = -a.facing
                a.set("idle", 1.0)
        elif st == "stretch":
            tg["stretch"] = 1 if a.k < 0.85 else 0
            if a.t >= a.dur:
                a.set("idle", 0.8)
        elif st == "wave":
            tg["wave"] = 1 if a.k < 0.8 else 0
            if a.t >= a.dur:
                a.set(a.next_state or "idle", 999 if a.next_state else 0.6)
                a.next_state = None
        elif st == "cheer":
            tg["cheer"] = 1 if a.k < 0.85 else 0
            hop = abs(math.sin(a.t * 9)) * 6 if a.k < 0.7 else 0
            a.yoff = hop * s
            if a.t >= a.dur:
                a.yoff = 0
                self.after_reaction(a)
        elif st == "sad":
            tg["sad"] = 1 if a.k < 0.85 else 0
            if a.t >= a.dur:
                self.after_reaction(a)
        elif st == "pluck":
            a.hold = ease(min(1, k * 3))
            a.raised = 0.35 * a.hold
            a.draw = 0.18 * ease(min(1, max(0, k * 3 - 1)))
            if k > 0.62 and not a.released:
                a.released = True
                self.sfx.play("twang")
            if a.t >= a.dur:
                a.set("idle", 1.0)
        elif st == "nock":
            if a.quiver <= 0:
                a.quiver = 6
            a.drop_amt = 0.0
            a.reach = ease(min(1.0, k / 0.35)) if k < 0.35 else 1 - ease(min(1.0, (k - 0.35) / 0.3))
            a.hold = ease(max(0.0, (k - 0.45) / 0.55))
            a.has_arrow = k > 0.5
            a.raised = 0.25 * ease(k)
            a.draw = a.follow = 0.0
            if a.t >= a.dur:
                a.aim = self.solve_aim(a, a.shot["point"]())
                a.set("raise", 0.7)
        elif st == "raise":
            a.raised = 0.25 + 0.75 * ease(k)
            a.aim = lerp(a.aim, self.solve_aim(a, a.shot["point"]()), min(1, dt * 8))
            if a.t >= a.dur:
                a.set("draw", 0.9)
        elif st == "draw":
            a.draw = 0.93 * ease(k)
            a.aim = self.solve_aim(a, a.shot["point"]())
            if a.t >= a.dur:
                a.set("aim", random.uniform(0.5, 1.2))
        elif st == "aim":
            a.draw = 0.93 + 0.07 * k
            a.aim = self.solve_aim(a, a.shot["point"]())
            shake = 1 + 3 * self.cpu.value if a is self.hero else 1
            a.sway = math.sin(a.life * 9) * 0.004 * shake
            if a.t >= a.dur:
                self.sfx.play("click")
                kind = a.shot["kind"]
                pt = a.shot["point"]()
                sigma = {"hunt": 0.008, "window": 0.002}.get(kind) or self.ai_sigma(a, pt)
                self.release_arrow(a, sigma=sigma)
                a.set("follow", 0.95)
        elif st == "follow":
            a.follow = ease(min(1, k * 2.5))
            if a.t >= a.dur:
                a.set("recover", 0.7)
        elif st == "recover":
            a.raised = 1 - ease(k)
            a.hold = 1 - ease(k)
            a.draw = 0
            a.drop_amt = 1 - ease(min(1.0, k * 1.4))    # fingers close on the grip and bring the bow back up
            if a.t >= a.dur:
                a.released = False
                self.after_shot(a)
        elif st == "end_look":
            tg["binoc"] = 1 if a.t < 2.4 else 0
            if a.t >= a.dur:
                a.quiver = 6
                self.finish_end()
                a.set("p_ready" if self.play else "idle", 999 if self.play else random.uniform(2, 4))
        elif st == "press":
            c = self.cursor_local()
            if self.press and math.hypot(c.x() - self.press.x(), c.y() - self.press.y()) > 6:
                self.pick_up(a)
        elif st == "held":
            c = self.cursor_local()
            self.drag_hist.append((self.clock, c))
            self.drag_hist = [h for h in self.drag_hist if self.clock - h[0] < 0.12]
            a.x = c.x() - a.face_disp * s * 1
            a.yoff = self.ground - (c.y() + 51 * s)
            old_vx = a.vx
            if len(self.drag_hist) > 1:
                (t0, p0), (t1, p1) = self.drag_hist[0], self.drag_hist[-1]
                if t1 > t0:
                    a.vx, a.vy = (p1.x() - p0.x()) / (t1 - t0), (p1.y() - p0.y()) / (t1 - t0)
            ax = (a.vx - old_vx) / max(dt, 1e-3)
            a.swing_v += (-24 * math.sin(a.swing) - 2.6 * a.swing_v - ax * 0.010) * dt
            a.swing_v = max(-14, min(14, a.swing_v))
            a.swing = max(-1.3, min(1.3, a.swing + a.swing_v * dt))
            a.walk_phase += dt * 16
            tg["flail"] = 0.45 + min(0.55, abs(a.swing_v) * 0.08)
        elif st == "fall":
            a.vy += G * 1.4 * dt
            a.x += a.vx * dt
            a.yoff -= a.vy * dt
            a.yoff = min(a.yoff, self.ground - 40)
            tg["flail"] = 1
            if a.yoff < 70 * s and a.vy > 0:
                nearest = round(a.tilt / (2 * math.pi)) * 2 * math.pi
                a.tilt = lerp(a.tilt, nearest, min(1, dt * 10))
            else:
                a.tilt += a.spin * dt
            if a.x < 20 or a.x > self.W - 20:
                a.vx = -a.vx * 0.5
                a.spin = -a.spin * 0.6
                a.x = max(20, min(self.W - 20, a.x))
                self.sfx.play("thud")
            if a.yoff <= 0:
                a.yoff = 0
                feet = QPointF(a.x, self.ground)
                a.squash = 1.0
                if a.vy > 650:
                    a.vy = -a.vy * 0.35
                    a.vx *= 0.6
                    a.spin *= 0.5
                    self.dust(feet, 8)
                    self.sfx.play("boing")
                else:
                    a.tilt = 0
                    self.dust(feet, 14, 1.4)
                    self.sfx.play("thud")
                    a.dizzy = 1.9
                    a.set("dazed", 1.9)
        elif st == "dazed":
            tg["sit"] = 1
            if a.t >= a.dur:
                a.set("getup", 0.7)
        elif st == "getup":
            tg["kneel"] = 1 if a.k < 0.75 else 0
            if a.t >= a.dur:
                a.set("dustoff", 0.9)
        elif st == "dustoff":
            tg["dust"] = 1 if a.k < 0.8 else 0
            if int(a.t * 6) != int((a.t - dt) * 6):
                self.dust(self.to_world(a, QPointF(4, -22)), 2, 0.5)
            if a.t >= a.dur:
                a.say(random.choice(["Oof. Still got the bow.", "My stabiliser!", "That's not in the rulebook.",
                                     "Again! Again!", "I'm okay!", "World Archery would like a word."]))
                a.set("m_wait" if a.in_match else "idle", 999 if a.in_match else 1.0)
        elif st == "p_ready":
            if a.quiver <= 0:
                a.quiver = 6
            if a.queued and a.t > 0.3:
                self.run_trick(a, *a.queued)
            if self.target:
                a.facing = 1 if self.target.c.x() > a.x else -1
        elif st == "p_draw":
            self.update_pull(a, dt)

        for name, v in tg.items():
            setattr(a, name, approach(getattr(a, name), v, dt * (6 if name == "flail" else 3.5)))
        a.face_disp = approach(a.face_disp, a.facing, dt * 9)
        a.squash = approach(a.squash, 0, dt * 3.5)
        a.dizzy = max(0.0, a.dizzy - dt)
        a.medal = max(0.0, a.medal - dt)
        if a.sweat > 0:
            a.sweat -= dt
            if random.random() < dt * 3:
                head = self.to_world(a, self.pose(a)["head"])
                self.particles.append(Particle(head + QPointF(random.uniform(-6, 6), -4), QPointF(random.uniform(-40, 40), -60),
                                               0.7, QColor("#7FD0FF"), 3.5, "sweat"))
        if a.bubble:
            a.bubble[1] += dt
            if a.bubble[1] > a.bubble[2]:
                a.bubble = None
        # hover reactions
        if a is self.hero and self.hover is a and a.state in ("idle", "sit", "m_wait", "p_ready") and not self.human_active:
            a.hover_t += dt
            if a.hover_t > 0.7 and self.clock - a.waved_at > 12:
                a.waved_at = self.clock
                a.next_state = a.state if a.state in ("m_wait",) else None
                a.set("wave", 1.4)
                a.say(random.choice(["Hi!", "Hey there!", "Right-click me for the menu!", "Double-click me to shoot!"]), 2.2)
        else:
            a.hover_t = 0.0

    def after_shot(self, a):
        if a in (self.match or {}).get("players", []):
            a.set("m_wait", 999)
            return
        if self.play and a is self.hero:
            a.set("end_look", 2.6) if self.p_arrows >= 6 else a.set("p_ready", 999)
            return
        label = a.last_label
        a.last_label = None
        if label in ("X", "10") and random.random() < 0.55:
            a.set("cheer", 1.1)
        elif label in ("M", "1", "2", "3", "4", "5") and random.random() < 0.7:
            a.set("sad", 1.4)
            a.say(random.choice(["Hmm.", "Wind?!", "That one slipped.", "Bad release."]))
        else:
            self.after_reaction(a)

    def after_reaction(self, a):
        if a.in_match:
            a.set("m_wait", 999)
            return
        if self.play and a is self.hero:
            a.set("p_ready", 999)
            return
        kind = a.shot["kind"] if a.shot else None
        if kind == "target" and self.target and self.target.shots >= 6:
            a.set("end_look", 3.2)
        elif kind == "target":
            a.set("idle", random.uniform(0.5, 1.2))
        else:
            a.set("idle", random.uniform(2, 4))

    def pick_up(self, a):
        a.has_arrow = False
        a.hold = a.raised = a.draw = 0
        a.released = False
        a.drop_amt = a.reach = 0.0
        a.swing, a.swing_v = 0.0, 0.0
        self.drag_hist = []
        a.set("held", 999)
        a.say(random.choice(["Hey! Put me down!", "Wheee!", "Careful with the bow!", "I'm not a cursor toy!"]), 1.6)

    def finish_end(self):
        t = self.target
        if not t:
            return
        vals = [v for _, _, v in t.hits]
        total = sum(vals)
        labels = " ".join(l for _, l, _ in sorted(t.hits, key=lambda h: -h[2] - (0.5 if h[1] == "X" else 0)))
        labels += " M" * max(0, t.shots - len(t.hits))
        self.end_no += 1
        self.popups.append(Popup(f"End {self.end_no}:  {labels.strip()}  =  {total}", self.popup_anchor(t, 42), "#FFFFFF", 17, 4.5, 6))
        h = self.hero
        if total > self.cfg["best_end"]:
            self.cfg["best_end"] = total
            h.say(f"New best end: {total}!")
            self.sfx.play("fanfare")
            self.confetti(t.c, 50)
        elif total >= 55:
            h.say(random.choice([f"{total}! Podium form.", f"{total}. Coach would be proud."]))
            self.sfx.play("cheer")
        elif total < 45:
            h.say(random.choice(["Hmm. The clicker hates me.", "Blame the wind.", "Next end will be better."]))
        else:
            h.say(f"{total}/60. Solid.")
        t.fading = True
        self.next_target_at = self.clock + (2.5 if self.play else random.uniform(10, 30))
        self.save()

    # ------------------------------------------------------------------ pull-back shooting (human)
    def update_pull(self, a, dt):
        pl = self.pull
        if not pl:
            return
        c = self.cursor_local()
        vx, vy = pl["start"].x() - c.x(), pl["start"].y() - c.y()
        dist = math.hypot(vx, vy)
        a.hold = 1.0
        a.has_arrow = True
        a.raised = approach(a.raised, 1.0 if dist > 10 else 0.55, dt * 5)
        if dist > 10:
            if abs(vx) > 3:
                a.facing = 1 if vx > 0 else -1
            a.aim = max(-0.5, min(1.3, math.atan2(-vy, abs(vx) if abs(vx) > 1 else 1)))
        goal = min(1.0, dist / PULL_FULL) if a.raised > 0.9 else 0.0
        a.draw = approach(a.draw, goal, dt * 3.5)
        if a.draw >= 0.995 and not a.clicked:
            a.clicked = True
            a.click_t = self.clock
            self.sfx.play("click")
            self.popups.append(Popup("click!", self.to_world(a, QPointF(30, -64)), "#FFE552", 13, 0.7, 14))
        elif a.clicked and a.draw < 0.93:
            a.clicked = False
        over = (self.clock - a.click_t - 1.2) if a.clicked else 0.0
        a.sway = math.sin(a.life * 23) * min(0.06, max(0.0, over) * 0.03)

    def fire_pull(self):
        a = self.hero
        self.pull = None
        if a.state != "p_draw":
            return
        if a.draw < 0.2:
            a.set("p_ready", 999)
            return
        if a.clicked:
            late = max(0.0, self.clock - a.click_t - 1.2)
            power, sigma = 1.0, 0.0025 + late * 0.012
        else:
            power, sigma = 0.5 + 0.5 * a.draw, 0.004 + (1 - a.draw) * 0.03
        a.shot = None
        self.release_arrow(a, speed=ARROW_SPEED * power, sigma=sigma, human=True)
        if self.play:
            self.p_arrows += 1
        a.set("follow", 0.85)

    # ------------------------------------------------------------------ arrows
    def score_point(self, arrow, t, cross_y):
        """Point on the face (relative to its centre) where an arrow crossing the target plane lands; None = miss."""
        dy = cross_y - t.c.y()
        if abs(dy) > t.R:
            return None
        spread = max(0.12, min(0.5, arrow.meta.get("jitter", 0.0) * 4 + 0.12)) * t.R * 0.9
        hx = random.gauss(0, spread)
        if self.wind_on:
            hx += self.wind * arrow.t * WIND_K * t.R - arrow.meta.get("aimoff", 0.0)
        if math.hypot(hx, dy) > t.R:
            return None
        return QPointF(hx, dy)

    def stick_position(self, t, rel, ar):
        if t.view == "side":
            # tip buried in the boss, shaft sticking out toward the archers
            return QPointF(t.face_x - t.side * t.thick * 0.55, t.c.y() + rel.y())
        return t.c + rel

    def resolve_target(self, ar, t, cross_y):
        rel = self.score_point(ar, t, cross_y)
        owner = ar.owner
        if rel is None:
            pos = QPointF(t.c.x(), max(t.c.y() - t.R * 1.6, min(t.c.y() + t.R * 1.6, cross_y)))
            if self.on_taskbar:
                pos = self.popup_anchor(t, 10)
            self.popups.append(Popup("Miss", pos, "#DDDDDD", 15))
            owner.last_label = "M"
            if ar.kind == "match":
                self.match_record(owner, "M", 0, 1e9)
            return False
        dist = math.hypot(rel.x(), rel.y())
        ring = t.R / 10
        value = max(1, 10 - int(dist / ring))
        label = "X" if dist <= ring / 2 else str(value)
        robin = None
        stuck = [x for x in self.arrows if x.state == "target" and x.meta.get("target") is t]
        for other in stuck:
            o = other.meta["rel"]
            if math.hypot(o.x() - rel.x(), o.y() - rel.y()) < 1.6 * self.s * t.R / 46:
                robin = other
        if label == "X" and robin is None and random.random() < 0.1:
            xs = [x for x in stuck if x.meta.get("label") == "X"]
            if xs:
                robin = xs[-1]
                rel = QPointF(robin.meta["rel"])
        hit = self.stick_position(t, rel, ar)
        ar.state = "target"
        ar.pos = hit
        ar.wobble = 1.0
        ar.meta["label"] = label
        ar.meta["rel"] = rel
        t.hits.append((rel, label, value))
        if t.view == "side":
            t.inset = 2.6
        t.shake = 1.0
        self.straw(hit, 5)
        self.sfx.play("thud")
        owner.last_label = label
        colors = {"X": "#FFE552", "10": "#FFE552", "9": "#FFE552", "8": "#FF5A5F", "7": "#FF5A5F", "6": "#5BC0FF", "5": "#5BC0FF"}
        self.popups.append(Popup(label, hit + QPointF(0, -18), colors.get(label, "#FFFFFF"), 22 if label in ("X", "10") else 16))
        if owner is self.hero:
            if label == "X":
                self.cfg["total_x"] += 1
            if label in ("X", "10"):
                self.cfg["total_tens"] += 1
        if robin is not None:
            robin.split = True
            self.popups.append(Popup("ROBIN HOOD!", t.c + QPointF(0, -t.R - 34), "#FFE552", 28, 2.8, 20))
            owner.say("Did you SEE that?!")
            self.sfx.play("fanfare")
            self.confetti(t.c, 70)
        elif label == "X":
            self.sparkle(hit, 10)
            if random.random() < 0.35:
                self.sfx.play("cheer")
        if ar.kind == "match":
            self.match_record(owner, label, value, dist)
        return True

    def arrow_missed(self, ar):
        """An arrow meant for the target landed short or flew off: it still counts as a shot (a miss)."""
        if ar.kind not in ("target", "play", "match"):
            return
        ar.meta["passed"] = True
        ar.owner.last_label = "M"
        t = ar.meta.get("target")
        if ar.kind in ("target", "play") and t is not None:
            t.shots += 1
        x = max(40.0, min(self.W - 40.0, ar.pos.x()))
        self.popups.append(Popup("Miss", QPointF(x, self.ground - 70 * self.s), "#DDDDDD", 15))
        if ar.kind == "match":
            self.match_record(ar.owner, "M", 0, 1e9)

    def update_arrows(self, dt):
        s = self.s
        cursor = self.cursor_local()
        for ar in self.arrows:
            ar.t += dt
            ar.wobble = max(0.0, ar.wobble - dt * 2.2)
            if ar.state == "fly":
                prev = QPointF(ar.pos)
                ar.trail.append(QPointF(ar.pos))
                ar.trail = ar.trail[-7:]
                ar.vel = QPointF(ar.vel.x(), ar.vel.y() + G * dt)
                ar.pos = ar.pos + ar.vel * dt
                ar.angle = math.atan2(ar.vel.y(), ar.vel.x())
                t = ar.meta.get("target")
                done = False
                if t is not None and t is self.target and not t.fading and not ar.meta.get("passed"):
                    tx = t.face_x
                    if (prev.x() - tx) * (ar.pos.x() - tx) <= 0 and ar.pos.x() != prev.x():
                        f = (tx - prev.x()) / (ar.pos.x() - prev.x())
                        cy = prev.y() + f * (ar.pos.y() - prev.y())
                        ar.meta["passed"] = True
                        if ar.kind != "match":
                            t.shots += 1
                        done = self.resolve_target(ar, t, cy)
                if not done and ar.kind == "window" and "point" in ar.meta and not ar.meta.get("passed"):
                    px = ar.meta["point"].x()
                    if (prev.x() - px) * (ar.pos.x() - px) <= 0:
                        ar.meta["passed"] = True
                        r = window_rect(ar.meta["hwnd"])
                        if r:
                            tl, br = self.phys_to_local(r[0], r[1]), self.phys_to_local(r[2], r[3])
                            if tl.x() - 2 <= ar.pos.x() <= br.x() + 2 and tl.y() - 6 <= ar.pos.y() <= br.y():
                                ar.state, ar.t = "window", 0.0
                                ar.wobble = 1.0
                                ar.meta["rect"] = r
                                self.sfx.play("thud")
                                done = True
                if not done and ar.kind == "hunt":
                    if math.hypot(ar.pos.x() - cursor.x(), ar.pos.y() - cursor.y()) < 22:
                        ar.state, ar.t = "cursor", 0.0
                        ar.wobble = 1.0
                        self.popups.append(Popup("Got you!", cursor + QPointF(0, -26), "#FFE552", 18))
                        self.sfx.play("thud")
                        done = True
                if not done and ar.vel.y() > 0 and ar.pos.y() >= self.ground + 3 * s:
                    ar.state, ar.t = "ground", 0.0
                    ar.wobble = 1.0
                    ar.pos = QPointF(ar.pos.x(), self.ground + 3 * s)
                    self.dust(QPointF(ar.pos.x(), self.ground), 5, 0.6)
                    self.sfx.play("thud")
                if ar.pos.x() < -200 or ar.pos.x() > self.W + 200 or ar.pos.y() > self.H + 100:
                    ar.state = "gone"
                if ar.state in ("ground", "gone") and not ar.meta.get("passed"):
                    self.arrow_missed(ar)
            elif ar.state == "cursor":
                if ar.t > 1.0:
                    ar.state, ar.vel, ar.spin = "fall", QPointF(0, 0), random.uniform(-6, 6)
            elif ar.state == "fall":
                ar.vel = QPointF(ar.vel.x(), ar.vel.y() + G * dt)
                ar.pos = ar.pos + ar.vel * dt
                ar.angle += ar.spin * dt
                if ar.pos.y() >= self.ground - 1:
                    ar.state, ar.t = "lying", 0.0
                    ar.pos = QPointF(ar.pos.x(), self.ground - 1.5)
                    ar.angle = 0.0 if math.cos(ar.angle) >= 0 else math.pi
                    self.dust(ar.pos, 4, 0.5)
            elif ar.state in ("ground", "lying"):
                if ar.t > 4.0:
                    ar.alpha -= dt
            elif ar.state == "target":
                t = ar.meta.get("target")
                if t is None or t is not self.target:
                    ar.state = "fade"
                elif t.fading:
                    ar.alpha = t.fade
            elif ar.state == "fade":
                ar.alpha -= dt * 1.5
            if ar.alpha <= 0:
                ar.state = "gone"
        self.arrows = [a for a in self.arrows if a.state != "gone"]
        stuck = [a for a in self.arrows if a.state == "window"]
        for a in stuck[:-10]:
            a.state, a.vel, a.spin = "fall", QPointF(0, 0), random.uniform(-6, 6)

    # ------------------------------------------------------------------ Olympic match
    def start_match(self, human):
        self.leave_match(quiet=True)
        self.set_play(False)
        h = self.hero
        if h.state in ("held", "fall", "press"):
            h.yoff = 0
            h.tilt = 0
        kits = [k for k in KITS if k != self.cfg["kit"]]
        rival = Archer(0, random.choice(kits), random.choice(RIVAL_NAMES), rival=True)
        for ar in self.arrows:
            if ar.state in ("fly", "target"):
                ar.state = "fade"
        self.spawn_target(away_from=h.x)
        tx = self.target.c.x()
        spot = self.shooting_spot(tx)
        d = 1 if tx > spot else -1
        rspot = spot - d * 85 * self.s
        if not 40 < rspot < self.W - 40:
            rspot = spot + d * 85 * self.s
        rival.x = -50 if rspot < self.W / 2 else self.W + 50
        rival.dest = rspot
        rival.set("walk", 99)
        h.dest = spot
        h.in_match = rival.in_match = True
        h.set("walk", 99)
        self.archers.append(rival)
        self.match = dict(human=human, players=[h, rival], pts=[0, 0], set_no=1, sets=[[], []], first=random.randint(0, 1),
                          phase="walkin", delay=0.0, shootoff=False, so=[None, None], history=[], shooter=None, banner=None)
        rival.say(f"{rival.name} ({rival.kit[5]}). Good luck!", 3.0)
        h.say("Olympic rules: sets of 3, first to 6 set points." if human else "Exhibition duel!", 3.0)
        self.cfg["matches_played"] += 1 if human else 0
        self.full_redraw = True
        self.apply_input_mode()

    def leave_match(self, quiet=False):
        m = self.match
        if not m:
            return
        rival = m["players"][1]
        rival.in_match = False
        rival.dest = -60 if rival.x < self.W / 2 else self.W + 60
        rival.set("exit", 99)
        h = self.hero
        h.in_match = False
        if h.state in ("m_wait", "p_ready", "p_draw"):
            h.set("idle", 1.5)
        self.pull = None
        self.match = None
        if self.target:
            self.target.fading = True
        self.next_target_at = self.clock + 8
        if not quiet:
            h.say("Good match!")
        self.full_redraw = True
        self.apply_input_mode()

    def match_record(self, owner, label, value, dist):
        m = self.match
        if not m or owner not in m["players"]:
            return
        i = m["players"].index(owner)
        if m["shootoff"]:
            m["so"][i] = (dist, label)
        else:
            m["sets"][i].append((label, value))
        m["phase"], m["delay"] = "scored", 1.0

    def update_match(self, dt):
        m = self.match
        if not m:
            return
        P = m["players"]
        m["delay"] -= dt
        if m["phase"] == "walkin":
            if all(p.state == "m_wait" for p in P):
                m["phase"], m["delay"] = "next", 1.0
                m["banner"] = ("SET 1", 1.6)
        elif m["phase"] == "next" and m["delay"] <= 0:
            if m["shootoff"]:
                n = sum(1 for x in m["so"] if x is not None)
            else:
                n = len(m["sets"][0]) + len(m["sets"][1])
            i = (m["first"] + n) % 2
            a = P[i]
            m["shooter"] = i
            m["phase"] = "shooting"
            if m["human"] and a is self.hero:
                a.set("p_ready", 999)
                self.popups.append(Popup("Your shot!", self.to_world(a, QPointF(0, -90)), "#FFE552", 18, 1.4, 16))
            else:
                t = self.target
                self.begin_shot(a, "match", lambda: t.c)
        elif m["phase"] == "shooting":
            # safety net: the shooter is back to waiting and no arrow of theirs is still in the air
            a = P[m["shooter"]]
            flying = any(ar.owner is a and ar.state == "fly" for ar in self.arrows)
            if a.state == "m_wait" and not flying:
                m["stall"] = m.get("stall", 0.0) + dt
                if m["stall"] > 1.5:
                    m["stall"] = 0.0
                    self.match_record(a, "M", 0, 1e9)
            else:
                m["stall"] = 0.0
        elif m["phase"] == "scored" and m["delay"] <= 0:
            shooter = P[m["shooter"]]
            if shooter.state not in ("m_wait", "p_ready"):
                return
            if shooter.state == "p_ready":
                shooter.set("m_wait", 999)
            self.match_advance()
        elif m["phase"] == "done" and m["delay"] <= 0:
            self.leave_match(quiet=True)

    def match_advance(self):
        m = self.match
        P = m["players"]
        if m["shootoff"]:
            if None in m["so"]:
                m["phase"], m["delay"] = "next", 0.6
                return
            d0, d1 = m["so"][0][0], m["so"][1][0]
            if abs(d0 - d1) < 0.5:
                m["so"] = [None, None]
                m["banner"] = ("Tie! Shoot again", 1.6)
                for ar in self.arrows:
                    if ar.state == "target":
                        ar.state = "fade"
                m["phase"], m["delay"] = "next", 1.6
                return
            self.match_done(0 if d0 < d1 else 1, "shoot-off")
            return
        if len(m["sets"][0]) < 3 or len(m["sets"][1]) < 3:
            m["phase"], m["delay"] = "next", 0.4
            return
        tot = [sum(v for _, v in m["sets"][i]) for i in (0, 1)]
        if tot[0] > tot[1]:
            m["pts"][0] += 2
            win = 0
        elif tot[1] > tot[0]:
            m["pts"][1] += 2
            win = 1
        else:
            m["pts"][0] += 1
            m["pts"][1] += 1
            win = None
        m["history"].append((tot[0], tot[1]))
        who = "Tied set" if win is None else f"{P[win].name} +2"
        t = self.target
        self.popups.append(Popup(f"Set {m['set_no']}:  {tot[0]} – {tot[1]}   ({who})", self.popup_anchor(t, 44), "#FFFFFF", 18, 3.2, 6))
        self.sfx.play("cheer" if win is not None else "pop")
        if win is not None:
            P[win].set("cheer", 1.0)
            P[1 - win].set("sad", 1.2)
        if max(m["pts"]) >= 6:
            self.match_done(0 if m["pts"][0] >= 6 else 1, f"{m['pts'][0]}–{m['pts'][1]}")
            return
        for ar in self.arrows:
            if ar.state == "target":
                ar.state = "fade"
        t.hits = []
        if m["set_no"] >= 5:
            m["shootoff"] = True
            m["banner"] = ("SHOOT-OFF! Closest to the centre wins", 2.4)
            m["phase"], m["delay"] = "next", 2.6
            P[0].say("Shoot-off. Breathe...")
            return
        m["set_no"] += 1
        m["sets"] = [[], []]
        m["first"] = 1 - m["first"] if win is None else 1 - win   # set loser shoots first
        m["banner"] = (f"SET {m['set_no']}", 1.4)
        m["phase"], m["delay"] = "next", 2.0

    def match_done(self, winner, how):
        m = self.match
        P = m["players"]
        w, l = P[winner], P[1 - winner]
        m["phase"], m["delay"] = "done", 7.0
        m["winner"] = winner
        m["banner"] = (("YOU WIN" if w is self.hero else f"{w.name.upper()} WINS") + f"  {how}", 6.0)
        w.medal = 12.0
        w.set("cheer", 2.0)
        l.set("sad", 2.0)
        w.say(random.choice(["GOLD!", "Yes! Yes! YES!", "For my country!"]), 3)
        l.say(random.choice(["Silver. Next time.", "Well shot.", "Congrats."]), 3)
        self.confetti(QPointF(w.x, self.ground - 80 * self.s), 90)
        self.confetti(self.target.c, 50)
        self.sfx.play("fanfare")
        if m["human"] and w is self.hero:
            self.cfg["matches_won"] += 1
        self.save()

    # ------------------------------------------------------------------ main loop
    def tick(self):
        now = self.timer_clock.elapsed()
        dt = min(0.05, (now - self.last_ms) / 1000.0)
        self.last_ms = now
        if self.paused:
            self.clock += dt
            return
        self.step(dt)
        if user32.GetAsyncKeyState(0x1B) & 0x8000:
            if self.pull:
                self.pull = None
                self.hero.set("p_ready", 999)
            elif self.play:
                self.set_play(False)
            elif self.match and self.match["human"]:
                self.leave_match()
        hov = None if (self.menu and self.menu.isVisible()) else self.archer_at(self.cursor_local())
        self.hover = hov
        self.update_stage()
        self.apply_input_mode()
        self.schedule_paint()
        self.update_frame_rate()

    # ------------------------------------------------------------------ keeping it light
    @property
    def strip_top(self):
        return max(0, int(self.ground - (150 * self.s + 175)))

    def need_full(self):
        """True when something has to be drawn above the thin strip over the taskbar."""
        if self.human_active:
            return True
        if not self.on_taskbar and (self.target is not None or self.match):
            return True
        top = self.strip_top + 12
        s = self.s
        for ar in self.arrows:
            if ar.state in ("window", "cursor"):
                return True
            if ar.state in ("fly", "fall"):
                y = ar.pos.y() - ARROW_LEN * s
                if ar.vel.y() < 0:
                    y = min(y, ar.pos.y() - ar.vel.y() ** 2 / (2 * G) - ARROW_LEN * s)
                if y < top:
                    return True
        for a in self.archers:
            if a.state in ("press", "held") or self.ground - a.yoff - 115 * s < top:
                return True
        for p in self.popups:
            if p.pos.y() - p.rise - 30 < top:
                return True
        return any(q.pos.y() < top for q in self.particles)

    def update_stage(self):
        if self.snapshot:
            return
        if self.need_full():
            self.full_need_until = self.clock + 1.2
        top = 0 if self.clock < self.full_need_until else self.strip_top
        if top != self.win_top:
            self.win_top = top
            g = self.geo
            self.setGeometry(g.x(), g.y() + top, g.width(), g.height() - 1 - top)
            self.full_redraw = True
            self.click_through = None

    def update_frame_rate(self):
        busy_states = ("held", "fall", "cheer", "p_draw", "press", "pluck", "follow")
        calm_states = ("sit", "m_wait", "p_ready", "dazed", "idle")
        if (any(ar.state in ("fly", "fall") or ar.wobble > 0 for ar in self.arrows) or self.particles or self.pull
                or any(a.state in busy_states for a in self.archers)
                or any(p.t < 0.4 for p in self.popups) or (self.target and (self.target.t < 0.4 or self.target.shake > 0))):
            ms = 16
        elif all(a.state in calm_states and not a.bubble and a.hover_t == 0 for a in self.archers) and not self.popups \
                and not (self.target and self.target.fading):
            ms = 66
        else:
            ms = 33
        if ms != self.interval:
            self.interval = ms
            self.timer.setInterval(ms)

    def step(self, dt):
        self.clock += dt
        if self.clock > self.wind_change_at:
            self.wind_goal = random.uniform(-3.2, 3.2) if random.random() < 0.8 else random.uniform(-0.6, 0.6)
            self.wind_change_at = self.clock + random.uniform(6, 16)
        self.wind = approach(self.wind, self.wind_goal + math.sin(self.clock * 1.7) * 0.25, dt * 0.6)
        for a in list(self.archers):
            self.update_archer(a, dt)
        self.archers = [a for a in self.archers if a.state != "gone"]
        self.update_match(dt)
        self.update_arrows(dt)
        self.update_particles(dt)
        t = self.target
        if t:
            t.t += dt
            t.shake = max(0.0, t.shake - dt * 3)
            t.inset = max(0.0, t.inset - dt)
            if not any(ar.state == "fly" for ar in self.arrows) and not any(ar.state == "target" for ar in self.arrows):
                side = -1 if self.hero.x < t.c.x() else 1
                if side != t.side:
                    t.side = side
                    self._tcache = (None, None)
            if t.fading:
                t.fade -= dt * 0.6
                if t.fade <= 0:
                    self.target = None
                    if self.play:
                        self.spawn_target(away_from=self.hero.x)
                        self.p_arrows = 0
        for p in self.popups:
            p.t += dt
        self.popups = [p for p in self.popups if p.t < p.life]
        if self.match and self.match.get("banner"):
            txt, life = self.match["banner"]
            life -= dt
            self.match["banner"] = (txt, life) if life > 0 else None

    def bounds(self):
        s = self.s
        rects = []
        for a in self.archers:
            r = QRectF(a.x - 95 * s, self.ground - a.yoff - 105 * s, 190 * s, 118 * s)
            rects.append(r)
            if a.bubble:
                rects.append(QRectF(a.x - 300, r.top() - 70, 600, r.height() + 70))
        if self.target:
            R = self.target.R * 1.3 + 50
            rects.append(QRectF(self.target.c.x() - R, self.target.c.y() - R - 60, 2 * R + 70 * s, 2 * R + 70))
        for ar in self.arrows:
            rects.append(QRectF(ar.pos.x() - 120 * s, ar.pos.y() - 70 * s, 240 * s, 140 * s))
        for p in self.popups:
            rects.append(QRectF(p.pos.x() - 280, p.pos.y() - p.rise - 50, 560, p.rise + 80))
        if self.particles:
            xs = [q.pos.x() for q in self.particles]
            ys = [q.pos.y() for q in self.particles]
            rects.append(QRectF(min(xs) - 14, min(ys) - 14, max(xs) - min(xs) + 28, max(ys) - min(ys) + 28))
        if self.match:
            rects.append(self.match_hud_rect().adjusted(-10, -10, 10, 120))
        if self.target and self.target.inset > 0:
            rects.append(self.inset_rect(self.target).adjusted(-30, -30, 30, 30))
        reg = QRegion()
        for r in rects:
            reg = reg.united(QRegion(r.toAlignedRect()))
        return reg

    def schedule_paint(self):
        if self.clock - self._last_full > 10.0:
            self._last_full = self.clock
            self.full_redraw = True   # occasional full repaint clears any stray pixels
        if self.full_redraw or self.human_active:
            self.full_redraw = False
            self.prev_region = self.bounds()
            self.update()
            return
        cur = self.bounds()
        self.update(cur.united(self.prev_region).translated(0, -self.win_top))
        self.prev_region = cur

    # ------------------------------------------------------------------ input
    def human_turn(self):
        if self.play:
            return True
        m = self.match
        return bool(m and m["human"] and m["phase"] == "shooting" and m["players"][m["shooter"]] is self.hero)

    def event_pos(self, e):
        return e.position() + QPointF(0, self.win_top)

    def mousePressEvent(self, e):
        pos = self.event_pos(e)
        btn = e.button()
        if btn == Qt.MouseButton.RightButton:
            if self.pull:
                self.pull = None
                self.hero.set("p_ready", 999)
                self.hero.say("Let down. Good habit.", 1.4)
                return
            self.open_menu()
            return
        if btn != Qt.MouseButton.LeftButton:
            return
        if self.human_active:
            h = self.hero
            if self.human_turn() and h.state == "p_ready" and self.target and not self.target.fading:
                self.pull = dict(start=QPointF(pos))
                h.clicked = False
                h.released = False
                h.draw = 0.0
                h.set("p_draw", 999)
            return
        a = self.archer_at(pos)
        if a is self.hero and a.state not in ("held", "fall") and not a.in_match:
            self.press = QPointF(pos)
            self.press_prev = (a.state, a.t, a.dur)
            a.set("press", 999)

    def mouseReleaseEvent(self, e):
        a = self.hero
        if self.pull is not None:
            self.fire_pull()
            return
        if a.state == "press":
            self.press = None
            st, t, dur = self.press_prev
            a.state, a.t, a.dur = st, t, dur
            if st in FREE_STATES:
                a.set("cheer" if random.random() < 0.4 else "wave", 0.9)
                a.say(random.choice(["Hey!", "That tickles!", "*boop*", "Need something? Right-click me.", "Double-click to take a shot!"]), 1.8)
            return
        if a.state == "held":
            self.press = None
            a.spin = max(-11, min(11, a.vx * 0.006 + a.swing_v * 0.5))
            a.tilt = a.swing
            a.set("fall", 999)
            if abs(a.vx) > 900 or a.vy < -700:
                self.sfx.play("whoosh")

    def mouseDoubleClickEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self.match:
            return
        a = self.archer_at(self.event_pos(e))
        if a is self.hero or self.play:
            self.press = None
            if a and a.state == "press":
                st, t, dur = self.press_prev
                a.state, a.t, a.dur = st, t, dur
            self.set_play(not self.play)

    def open_menu(self):
        if self.menu:
            self.menu.popup(QCursor.pos())
            try:
                user32.SetForegroundWindow(int(self.menu.winId()))
            except Exception:
                pass

    # ------------------------------------------------------------------ play mode
    def set_play(self, on):
        if on == self.play:
            return
        if on and self.match:
            self.leave_match(quiet=True)
        self.play = on
        a = self.hero
        self.full_redraw = True
        self.pull = None
        if on:
            for ar in self.arrows:
                if ar.state in ("fly", "target"):
                    ar.state = "fade"
            a.yoff, a.tilt, a.sit = 0, 0, 0
            if self.target is None or self.target.fading or abs(self.target.c.x() - a.x) < 300:
                self.spawn_target(away_from=a.x)
            self.target.shots = 0
            self.target.hits = []
            a.released = False
            a.set("p_ready", 999)
            self.p_arrows = 0
            a.say("Your turn! Press anywhere and PULL BACK to draw.", 4)
        else:
            a.set("idle", 1.0)
            a.say("Back to me!")
        self.apply_input_mode()

    # ------------------------------------------------------------------ painting
    def paintEvent(self, e):
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        p.fillRect(e.rect(), Qt.GlobalColor.transparent)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        if self.human_active:
            p.fillRect(e.rect(), QColor(0, 0, 0, 30))
        p.translate(0, -self.win_top)
        self.paint_scene(p)
        p.end()

    def paint_scene(self, p):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        stuck = [ar for ar in self.arrows if ar.state in ("target", "fade") and "rel" in ar.meta]
        side_view = self.target is not None and self.target.view == "side"
        if side_view:
            for ar in stuck:   # drawn first so the boss hides the buried tips
                self.draw_world_arrow(p, ar)
        if self.target:
            self.draw_target(p, self.target)
            if self.wind_on:
                self.draw_wind_flag(p, self.target)
        if not side_view:
            for ar in stuck:
                if ar.meta["target"].view == "side":
                    self.draw_world_arrow(p, ar)
                else:
                    self.draw_stuck_arrow(p, ar)
        for ar in self.arrows:
            if not (ar.state in ("target", "fade") and "rel" in ar.meta):
                self.draw_world_arrow(p, ar)
        if self.target and self.target.inset > 0:
            self.draw_inset(p, self.target)
        if self.pull and self.hero.state == "p_draw":
            self.draw_pull(p)
        for a in self.archers:
            if self.hover is a and not self.human_active:
                p.fillRect(self.archer_rect(a), QColor(255, 255, 255, 2))
            self.draw_archer(p, a)
        self.draw_particles(p)
        for pop in self.popups:
            k = pop.t / pop.life
            alpha = 1.0 if k < 0.7 else max(0.0, 1 - (k - 0.7) / 0.3)
            pop_scale = 1 + 0.45 * (1 - ease(pop.t / 0.18)) if pop.t < 0.18 else 1.0
            outlined_text(p, pop.text, pop.pos + QPointF(0, -pop.rise * ease(min(1, k * 2))), pop.size * pop_scale, pop.color, alpha)
        for a in self.archers:
            if a.bubble:
                self.draw_bubble(p, a)
        if self.play:
            self.draw_practice_hud(p)
        if self.match:
            self.draw_match_hud(p)

    RING_COLORS = ["#FFFFFF", "#FFFFFF", "#222222", "#222222", "#36A4DC", "#36A4DC", "#E4202A", "#E4202A", "#FFE552", "#FFE552"]

    def paint_face(self, p, R, line=0.7):
        """Face-on 10-ring face centred on the painter origin."""
        for i in range(10):
            col = self.RING_COLORS[i]
            p.setBrush(QColor(col))
            p.setPen(QPen(QColor("#FFFFFF" if col == "#222222" else "#333333"), line))
            p.drawEllipse(QPointF(0, 0), R * (10 - i) / 10, R * (10 - i) / 10)
        p.setPen(QPen(QColor("#333333"), line * 0.85))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(0, 0), R / 20, R / 20)
        p.drawLine(QPointF(-1.5, 0), QPointF(1.5, 0))
        p.drawLine(QPointF(0, -1.5), QPointF(0, 1.5))

    def target_pixmap(self, t):
        """The static target art is drawn once into a pixmap and reused every frame."""
        key = (t.view, round(t.R, 2), round(t.leg, 2), t.side, self.s)
        if self._tcache[0] == key:
            return self._tcache[1]
        R, s = t.R, self.s
        half_w = R * 1.4 + 6
        top, bottom = R * 1.25 + 6, t.leg + 6
        dpr = 2.0
        pm = QPixmap(int((2 * half_w) * dpr), int((top + bottom) * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(half_w, top)
        leg_pen = pen("#6B4F2A", max(1.6, 3 * s * R / 46))
        if t.view == "side":
            T = t.thick
            # tripod seen from the side: one leg forward, one back, one under
            p.setPen(leg_pen)
            p.drawLine(QPointF(0, R * 0.9), QPointF(-R * 0.75, t.leg))
            p.drawLine(QPointF(0, R * 0.9), QPointF(R * 0.75, t.leg))
            p.drawLine(QPointF(0, R * 1.0), QPointF(0, t.leg - 2))
            boss = QRectF(-T / 2, -R * 1.12, T, R * 2.24)
            p.setPen(pen(OUTLINE, 1.4))
            p.setBrush(QColor("#D9C089"))
            p.drawRoundedRect(boss, 2.5, 2.5)
            p.setPen(QPen(QColor(150, 125, 75, 140), 0.7))
            for i in range(-6, 7):
                y = i * R * 0.17
                p.drawLine(QPointF(-T / 2 + 1, y), QPointF(T / 2 - 1, y + 1.5))
            # the face is a thin paper strip on the archers' side: rings show as coloured bands
            fx = t.side * T / 2
            w = max(2.2, R * 0.07)
            for i in range(10):
                r = R * (10 - i) / 10
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(self.RING_COLORS[i]))
                p.drawRect(QRectF(fx - w / 2, -r, w, 2 * r))
            p.setPen(pen(OUTLINE, 0.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(fx - w / 2, -R, w, 2 * R))
        else:
            p.setPen(leg_pen)
            p.drawLine(QPointF(-R * 0.6, R * 0.8), QPointF(-R * 0.95, t.leg))
            p.drawLine(QPointF(R * 0.6, R * 0.8), QPointF(R * 0.95, t.leg))
            p.drawLine(QPointF(0, R * 0.9), QPointF(0, t.leg - R * 0.2))
            p.setPen(pen(OUTLINE, 1.5))
            p.setBrush(QColor("#D9C089"))
            p.drawRoundedRect(QRectF(-R * 1.12, -R * 1.12, R * 2.24, R * 2.24), 5, 5)
            p.setPen(QPen(QColor(150, 125, 75, 120), 0.8))
            for i in range(-4, 5):
                p.drawLine(QPointF(-R * 1.1, i * R * 0.24), QPointF(R * 1.1, i * R * 0.24 + 3))
            self.paint_face(p, R)
        p.end()
        self._tcache = (key, (pm, QPointF(half_w, top)))
        return self._tcache[1]

    def draw_target(self, p, t):
        pm, origin = self.target_pixmap(t)
        p.save()
        p.setOpacity(max(0.0, t.fade))
        off = QPointF(math.sin(t.t * 70) * t.shake * 2.2, 0)
        p.translate(t.c + off)
        sc = t.scale
        p.scale(sc, sc)
        p.drawPixmap(-origin, pm)
        p.restore()
        if not self.on_taskbar or t.R > 30:
            outlined_text(p, "70m", t.c + QPointF(0, -t.R * 1.12 - 10), 11, "#FFFFFF", max(0.0, t.fade) * 0.85)

    INSET_R = 30.0

    def inset_rect(self, t):
        r = self.INSET_R
        cx, cy = t.c.x(), t.c.y() - t.R * 1.12 - r - 22
        if cy - r < 6:   # no room above a high floating target: put it beside, away from the archers
            cx, cy = t.c.x() - t.side * (t.R + r + 30), t.c.y()
        cx = max(r + 8, min(self.W - r - 8, cx))
        return QRectF(cx - r, cy - r, 2 * r, 2 * r)

    def draw_inset(self, p, t):
        """Side view: a zoomed face-on bubble shows where the arrows actually landed."""
        rect = self.inset_rect(t)
        alpha = min(1.0, t.inset * 3, (2.6 - t.inset) * 6 + 0.2) * max(0.0, t.fade)
        r = rect.width() / 2
        c = rect.center()
        p.save()
        p.setOpacity(max(0.0, alpha))
        p.setPen(pen(QColor(255, 255, 255, 160), 1.2, 160))
        last = t.hits[-1][0] if t.hits else QPointF(0, 0)
        p.drawLine(c + QPointF(0, r + 4) if c.y() < t.c.y() - t.R else c + QPointF(t.side * (r + 4), 0),
                   QPointF(t.face_x, t.c.y() + last.y()))
        p.setPen(pen(OUTLINE, 2.0))
        p.setBrush(QColor(20, 22, 28, 230))
        p.drawEllipse(c, r + 4, r + 4)
        p.translate(c)
        self.paint_face(p, r, 0.5)
        for i, (rel, label, _) in enumerate(t.hits):
            q = QPointF(rel.x() / t.R * r, rel.y() / t.R * r)
            last = i == len(t.hits) - 1
            p.setPen(pen(OUTLINE, 1.0))
            p.setBrush(QColor("#FFFFFF") if last else QColor(40, 40, 40))
            p.drawEllipse(q, 2.6 if last else 1.8, 2.6 if last else 1.8)
            if last:
                p.setPen(pen("#FFE552", 1.4))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(q, 5.5, 5.5)
        p.restore()

    def draw_wind_flag(self, p, t):
        s = self.s
        base = QPointF(t.c.x() + max(t.R * 1.55, 32 * s) * (-t.side), t.c.y() + t.leg)
        top = base + QPointF(0, -max(t.R * 2.6, t.leg + t.R * 1.4))
        alpha = int(255 * max(0.0, t.fade))
        p.setPen(pen("#BBBBBB", 2.0 * s, alpha))
        p.drawLine(base, top)
        w = self.wind
        strength = min(1.0, abs(w) / 3.2)
        d = 1 if w >= 0 else -1
        L = 26 * s
        droop = (1 - strength) * 1.25
        poly_top, poly_bot = [], []
        for i in range(9):
            f = i / 8
            ang = droop * f
            x = d * L * f * math.cos(ang)
            y = L * f * math.sin(ang) + math.sin(self.clock * (6 + 6 * strength) - f * 5) * 2.5 * f * (0.4 + strength)
            hh = (1 - f) * 7 * s
            poly_top.append(top + QPointF(x, y))
            poly_bot.append(top + QPointF(x, y + hh))
        poly = QPolygonF(poly_top + list(reversed(poly_bot)))
        p.setPen(pen(OUTLINE, 1.0, alpha))
        c = QColor("#FF7A1A")
        c.setAlpha(alpha)
        p.setBrush(c)
        p.drawPolygon(poly)
        arrow = "→" if w >= 0 else "←"
        outlined_text(p, f"{arrow} {abs(w):.1f} m/s", top + QPointF(d * 18 * s, -12), 10, "#FFFFFF", max(0.0, t.fade) * 0.9)

    def draw_arrow_shape(self, p, tip, angle, length, alpha=1.0, fletch=True, split=False, k=1.0, accent="#D4AF37"):
        u = QPointF(math.cos(angle), math.sin(angle))
        n = QPointF(-u.y(), u.x())
        tail = tip - u * length
        a = int(255 * max(0.0, min(1.0, alpha)))
        p.setPen(pen(OUTLINE, 2.6 * k, a))
        p.drawLine(tail, tip)
        p.setPen(pen("#7A5A3A" if split else "#3A3A3A", 1.3 * k, a))
        if split:
            p.drawLine(tail, tail + u * (length * 0.5) + n * 1.5 * k)
            p.drawLine(tail, tail + u * (length * 0.5) - n * 1.5 * k)
        else:
            p.drawLine(tail, tip)
        p.setPen(pen("#CFCFCF", 1.6 * k, a))
        p.drawLine(tip - u * 2.2 * k, tip)
        if fletch:
            p.setPen(Qt.PenStyle.NoPen)
            c = QColor(accent)
            c.setAlpha(a)
            p.setBrush(c)
            for sgn in (1, -1):
                path = QPainterPath(tail + u * 1.5 * k)
                path.lineTo(tail + u * 7 * k)
                path.lineTo(tail + u * 2.2 * k + n * sgn * 2.6 * k)
                path.closeSubpath()
                p.drawPath(path)
            p.setPen(pen("#FFE552", 1.4 * k, a))
            p.drawPoint(tail)

    def draw_world_arrow(self, p, ar):
        s = self.s
        if ar.state == "fly" and len(ar.trail) > 1:
            for i in range(1, len(ar.trail)):
                c = QColor(255, 255, 255, int(60 * i / len(ar.trail)))
                p.setPen(QPen(c, 1.6 * s))
                p.drawLine(ar.trail[i - 1] - QPointF(math.cos(ar.angle), math.sin(ar.angle)) * ARROW_LEN * s * 0.8,
                           ar.trail[i] - QPointF(math.cos(ar.angle), math.sin(ar.angle)) * ARROW_LEN * s * 0.8)
        ang = ar.angle + math.sin(ar.t * 45) * ar.wobble * 0.12
        self.draw_arrow_shape(p, ar.pos, ang, ARROW_LEN * s, ar.alpha, k=s, accent=ar.owner.kit[4])

    def draw_stuck_arrow(self, p, ar):
        ang = math.atan2(math.sin(ar.angle) * 0.6 + 0.35, math.cos(ar.angle)) + math.sin(ar.t * 45) * ar.wobble * 0.25
        self.draw_arrow_shape(p, ar.pos, ang, 12 * self.s, ar.alpha, True, ar.split, k=self.s, accent=ar.owner.kit[4])
        p.setPen(pen(OUTLINE, 2.4 * self.s, int(255 * max(0.0, ar.alpha))))
        p.drawPoint(ar.pos)

    def draw_particles(self, p):
        p.save()
        for q in self.particles:
            k = q.t / q.life
            c = QColor(q.color)
            if q.kind == "dust":
                c.setAlpha(int(150 * (1 - k)))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(c)
                p.drawEllipse(q.pos, q.size * (1 + k * 1.5), q.size * (1 + k * 1.5))
            elif q.kind == "confetti":
                c.setAlpha(int(255 * min(1.0, (1 - k) * 3)))
                p.save()
                p.translate(q.pos)
                p.rotate(math.degrees(q.rot))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(c)
                p.drawRect(QRectF(-q.size / 2, -q.size / 4, q.size, q.size / 2 * abs(math.cos(q.rot * 2)) + 0.6))
                p.restore()
            elif q.kind in ("straw", "grass"):
                c.setAlpha(int(255 * (1 - k)))
                p.setPen(pen(c, 1.2))
                d = QPointF(math.cos(q.rot), math.sin(q.rot)) * q.size
                p.drawLine(q.pos - d * 0.5, q.pos + d * 0.5)
            elif q.kind == "star":
                c.setAlpha(int(255 * (1 - k)))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(c)
                p.drawPolygon(star_path(q.pos, q.size * (1 - k * 0.5), q.size * 0.4, 4, q.rot))
            elif q.kind == "sweat":
                c.setAlpha(int(230 * (1 - k)))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(c)
                p.drawEllipse(q.pos, q.size * 0.7, q.size)
        p.restore()

    def draw_pull(self, p):
        a = self.hero
        start = self.pull["start"]
        c = self.cursor_local()
        p.setPen(QPen(QColor(255, 255, 255, 170), 2, Qt.PenStyle.DashLine))
        p.drawLine(start, c)
        p.setPen(pen("#FFFFFF", 2))
        p.setBrush(QColor(255, 255, 255, 60))
        p.drawEllipse(start, 7, 7)
        # draw-weight ring above the archer
        head = self.to_world(a, QPointF(0, -84))
        r = 15
        p.setPen(pen(QColor(0, 0, 0, 150), 6))
        p.drawEllipse(head, r, r)
        col = QColor("#FFE552") if a.clicked else QColor("#FFFFFF")
        p.setPen(pen(col, 4))
        p.drawArc(QRectF(head.x() - r, head.y() - r, 2 * r, 2 * r), 90 * 16, int(-360 * 16 * a.draw))
        outlined_text(p, "CLICK" if a.clicked else f"{int(a.draw * 100)}%", head + QPointF(0, 1), 9, col)
        if self.cfg["aim_guide"] and a.draw > 0.25:
            power = 1.0 if a.clicked else 0.5 + 0.5 * a.draw
            pos = self.launch_point(a, a.aim)
            vel = QPointF(a.facing * math.cos(a.aim), -math.sin(a.aim)) * (ARROW_SPEED * power)
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(16):
                for _ in range(2):
                    vel = QPointF(vel.x(), vel.y() + G * 0.012)
                    pos = pos + vel * 0.012
                p.setBrush(QColor(255, 255, 255, int(180 * (1 - i / 16))))
                p.drawEllipse(pos, 2.3, 2.3)

    def draw_bubble(self, p, a):
        text, t, life = a.bubble
        alpha = min(1.0, t * 5, (life - t) * 4)
        if alpha <= 0:
            return
        f = font(13)
        w = QFontMetricsF(f).horizontalAdvance(text) + 20
        h = 26
        head = self.to_world(a, QPointF(2, -72))
        x = max(6, min(self.W - w - 6, head.x() - w / 2))
        y = head.y() - h - 10
        p.save()
        p.setOpacity(alpha)
        p.setPen(pen(OUTLINE, 1.5))
        p.setBrush(QColor(255, 255, 255, 242))
        path = QPainterPath()
        path.addRoundedRect(QRectF(x, y, w, h), 10, 10)
        tail = QPainterPath(QPointF(head.x() - 5, y + h - 1))
        tail.lineTo(QPointF(head.x() + 5, y + h - 1))
        tail.lineTo(QPointF(head.x(), y + h + 8))
        tail.closeSubpath()
        p.drawPath(path.united(tail))
        p.setFont(f)
        p.setPen(QColor(25, 25, 30))
        p.drawText(QRectF(x, y, w, h), Qt.AlignmentFlag.AlignCenter, text)
        p.restore()

    def hud_panel(self, p, rect):
        p.setPen(pen(QColor(255, 255, 255, 40), 1))
        p.setBrush(QColor(14, 16, 22, 225))
        p.drawRoundedRect(rect, 14, 14)

    def retarget(self):
        """Settings that change the target's look or place take effect with a fresh target."""
        self._tcache = (None, None)
        self.full_redraw = True
        if self.match:
            return
        for ar in self.arrows:
            if ar.state == "target":
                ar.state = "fade"
        self.target = None
        if self.play:
            self.spawn_target(away_from=self.hero.x)
            self.p_arrows = 0
        else:
            self.next_target_at = self.clock + 1.0

    def draw_practice_hud(self, p):
        t = self.target
        score = sum(v for _, _, v in t.hits) if t else 0
        rect = QRectF(self.W / 2 - 340, 22, 680, 62)
        self.hud_panel(p, rect)
        p.setFont(font(15))
        p.setPen(QColor("#FFE552"))
        p.drawText(QRectF(rect.x(), rect.y() + 6, rect.width(), 24), Qt.AlignmentFlag.AlignCenter,
                   f"PRACTICE   •   Arrow {min(6, self.p_arrows + 1)}/6   •   End {score}   •   Best {self.cfg['best_end']}")
        p.setFont(font(12, False))
        p.setPen(QColor("#E8E8E8"))
        p.drawText(QRectF(rect.x(), rect.y() + 32, rect.width(), 22), Qt.AlignmentFlag.AlignCenter,
                   "Press anywhere and PULL BACK (like a slingshot), release after the click.  Right-click = let down / menu.  Esc = quit")

    def match_hud_rect(self):
        w, h = 660.0, 104.0
        if not self.on_taskbar or self.human_active:
            return QRectF(self.W / 2 - w / 2, 18, w, h)
        # taskbar mode: sit inside the strip, in the emptier half of the screen
        xs = [a.x for a in self.archers] + ([self.target.c.x()] if self.target else [])
        lo, hi = min(xs), max(xs)
        cx = lo / 2 if lo > self.W - hi else hi + (self.W - hi) / 2
        cx = max(w / 2 + 10, min(self.W - w / 2 - 10, cx))
        return QRectF(cx - w / 2, self.strip_top + 8, w, h)

    def draw_match_hud(self, p):
        m = self.match
        P = m["players"]
        rect = self.match_hud_rect()
        self.hud_panel(p, rect)
        # names + set points
        for i, a in enumerate(P):
            x = rect.x() + (24 if i == 0 else rect.width() - 24 - 230)
            al = Qt.AlignmentFlag.AlignLeft if i == 0 else Qt.AlignmentFlag.AlignRight
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(a.kit[0]))
            p.drawRoundedRect(QRectF(x if i == 0 else x + 230 - 10, rect.y() + 14, 10, 22), 3, 3)
            p.setFont(font(15))
            p.setPen(QColor("#FFFFFF"))
            nm = ("YOU" if (m["human"] and a is self.hero) else a.name) + f"  {a.kit[5]}"
            p.drawText(QRectF(x + (16 if i == 0 else 0), rect.y() + 12, 214, 26), al | Qt.AlignmentFlag.AlignVCenter, nm)
            # arrows this set
            vals = [l for l, _ in m["sets"][i]] if not m["shootoff"] else ([m["so"][i][1]] if m["so"][i] else [])
            slots = 3 if not m["shootoff"] else 1
            p.setFont(font(13))
            for j in range(slots):
                txt = vals[j] if j < len(vals) else "·"
                bx = (x + 16 + j * 30) if i == 0 else (x + 230 - slots * 30 + j * 30)
                p.setPen(pen(QColor(255, 255, 255, 60), 1))
                p.setBrush(QColor(255, 255, 255, 18))
                p.drawRoundedRect(QRectF(bx, rect.y() + 44, 26, 22), 5, 5)
                p.setPen(QColor("#FFE552") if txt in ("X", "10", "9") else QColor("#FFFFFF"))
                p.drawText(QRectF(bx, rect.y() + 44, 26, 22), Qt.AlignmentFlag.AlignCenter, txt)
        p.setFont(font(30))
        p.setPen(QColor("#FFFFFF"))
        p.drawText(QRectF(rect.center().x() - 80, rect.y() + 6, 160, 44), Qt.AlignmentFlag.AlignCenter, f"{m['pts'][0]}  –  {m['pts'][1]}")
        p.setFont(font(11, False))
        p.setPen(QColor("#BBBBBB"))
        stage = "SHOOT-OFF" if m["shootoff"] else f"SET {m['set_no']} of 5"
        p.drawText(QRectF(rect.center().x() - 80, rect.y() + 48, 160, 18), Qt.AlignmentFlag.AlignCenter, stage)
        status = ""
        if m["phase"] == "walkin":
            status = "Archers walking to the line..."
        elif m["phase"] == "done":
            status = "Match over"
        elif m["shooter"] is not None:
            a = P[m["shooter"]]
            if m["human"] and a is self.hero:
                status = "YOUR SHOT: press anywhere, pull back to draw, release after the click"
            else:
                status = "You are shooting..." if a is self.hero else f"{a.name} is shooting..."
        if self.wind_on:
            status += f"     wind {'→' if self.wind >= 0 else '←'} {abs(self.wind):.1f} m/s"
        p.setFont(font(12, False))
        p.setPen(QColor("#FFE552") if "YOUR" in status else QColor("#E8E8E8"))
        p.drawText(QRectF(rect.x(), rect.y() + 74, rect.width(), 22), Qt.AlignmentFlag.AlignCenter, status)
        if m.get("banner"):
            txt, life = m["banner"]
            alpha = min(1.0, life * 2)
            outlined_text(p, txt, QPointF(rect.center().x(), rect.bottom() + 40), 30, "#FFE552", alpha)

    # ------------------------------------------------------------------ bow + archer
    def draw_quiver(self, p, a, pts, behind):
        """Olympic-style hip quiver: tube on the belt behind the hip, fletchings showing above it."""
        top = pts["quiver_top"]
        d = lerp_p(QPointF(0.22, 1.0), QPointF(-1.0, 0.3), pts["sitb"])
        dl = math.hypot(d.x(), d.y())
        d = QPointF(d.x() / dl, d.y() / dl)
        bot = top + d * 14.0
        n = QPointF(-d.y(), d.x())
        if behind:
            shown = a.quiver - (1 if (a.has_arrow or (a.state == "nock" and a.k >= 0.35)) else 0)
            shown = max(0, min(6, shown))
            cols = ("#E8E8E8", a.kit[4], "#E8E8E8", a.kit[4], "#E8E8E8", a.kit[4])
            for i in range(shown):
                off = (i - (shown - 1) / 2) * 0.9
                base = top + n * off
                tail = base - d * (6.5 + (i % 2) * 1.2) + n * (off * 0.35)
                limb(p, [base, tail], "#3A3A3A", 0.7)
                limb(p, [lerp_p(base, tail, 0.55), tail], cols[i], 1.5)
            return
        # tube (drawn over the shafts) and belt strap
        poly = QPolygonF([top + n * 2.6, top - n * 2.6, bot - n * 2.0, bot + n * 2.0])
        p.setPen(pen(OUTLINE, 1.0))
        p.setBrush(QColor("#2B2B2F"))
        p.drawPolygon(poly)
        limb(p, [top + n * 2.6 + d * 2.2, top - n * 2.6 + d * 2.2], a.kit[3], 1.4)
        limb(p, [pts["hip"] + QPointF(-1.5, -1.5), top + d * 3.0], "#1A1A1A", 1.0)

    def draw_bow_stand(self, p, grip, k):
        """Horizontal ground stand: a post with a padded fork cradling the riser, on a small foot."""
        c = QColor("#6E6E6E")
        c.setAlphaF(min(1.0, k * 1.5))
        p.setPen(pen(c, 1.1))
        x = grip.x()
        cradle = grip.y() + 2.5
        p.drawLine(QPointF(x, cradle), QPointF(x, 0))
        p.drawLine(QPointF(x - 2.8, cradle - 2.4), QPointF(x, cradle))
        p.drawLine(QPointF(x + 2.8, cradle - 2.4), QPointF(x, cradle))
        p.drawLine(QPointF(x - 5.0, 0), QPointF(x + 5.0, 0))

    def draw_bow(self, p, grip, ub, bend, kit, rod=1.0):
        """Olympic recurve in archer units. ub points at the target; grip is the pivot point."""
        n = up_of(ub)
        P = lambda f, h: grip + ub * f + n * h
        b = bend
        # stabilisers: long rod straight out from the riser's lower bushing (parallel to the arrow),
        # V-bar block at the bushing with two side rods sweeping back and down, all with end weights
        H = -3.4                                   # bushing height, just below the grip
        mount, ext = P(1.9, H), P(5.0 * rod, H)
        rod_end = P(31 * rod, H)
        def thin(pts, color, w):          # slim outline (limb()'s outline is too heavy for carbon rods)
            p.setPen(pen(OUTLINE, w + 1.2))
            p.drawLine(pts[0], pts[1])
            p.setPen(pen(color, w))
            p.drawLine(pts[0], pts[1])
        for f, h in ((-7.8, -9.4), (-6.0, -11.2)):
            sr = P(f, h)
            thin([mount, sr], "#1E1E1E", 0.7)
            thin([lerp_p(mount, sr, 0.86), sr], "#8A8A8A", 1.6)          # side-rod weights
        thin([mount, ext], "#3A3A3A", 1.4)                                # extender + quick-disconnect
        thin([ext, P(18 * rod, H)], "#1E1E1E", 0.95)                      # carbon long rod, tapering
        thin([P(18 * rod, H), rod_end], "#1E1E1E", 0.8)
        p.setPen(pen(kit[4], 0.8))                                        # decal band
        p.drawLine(P(11 * rod, H), P(12.6 * rod, H))
        thin([P(31 * rod - 2.6, H), rod_end], "#8A8A8A", 2.2)             # front weights
        thin([rod_end, P(31 * rod + 0.9, H)], "#222222", 1.7)             # rubber damper
        p.setPen(pen("#2A2A2A", 2.0))
        p.drawPoint(mount)                                                # V-bar block
        # limbs: sweep back toward the string, then the tips curl forward (the "recurve")
        tips = []
        for sgn, root_h, mid_h, lift_h in ((1, 13.5, 23.6, 30.6), (-1, -7.5, -16.8, -24.2)):
            root = P(-0.9, root_h)
            # proportions scaled with the longer limbs (x1.4) so the braced "D" + recurve keep their shape
            lift = P(-BRACE - 6.6 * b, lift_h - sgn * 3.3 * b)
            ctrl = P(-1.6 - 3.5 * b, mid_h - sgn * 1.1 * b)
            curl = (1.8 - 0.8 * b, sgn * (2.7 - 0.6 * b))
            tip = lift + ub * curl[0] + n * curl[1]
            path = QPainterPath(root)
            path.quadTo(ctrl, lift)
            path.quadTo(lift + ub * 0.05 + n * sgn * 1.2, tip)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(pen(OUTLINE, 4.0))
            p.drawPath(path)
            p.setPen(pen("#2B2B2B", 2.3))
            p.drawPath(path)
            p.setPen(pen(kit[4], 0.9))
            p.drawLine(P(-1.0 - 0.5 * b, root_h + sgn * 2.2), P(-1.25 - 1.0 * b, root_h + sgn * 4.6))
            tips.append((lift, tip))
        # riser: bulges toward the target, grip section behind
        riser = QPainterPath(P(-1.0, 14.0))
        riser.cubicTo(P(2.4, 9.5), P(2.9, -2.5), P(-0.9, -8.0))
        p.setPen(pen(OUTLINE, 5.2))
        p.drawPath(riser)
        p.setPen(pen(kit[3], 3.2))
        p.drawPath(riser)
        p.setPen(pen(OUTLINE, 3.6))
        p.drawLine(P(-0.6, -1.4), P(-0.8, 2.2))
        p.setPen(pen("#3A2A20", 2.0))
        p.drawLine(P(-0.6, -1.4), P(-0.8, 2.2))
        # riser highlight + limb bolts in the limb pockets
        hl = QPainterPath(P(0.2, 11.5))
        hl.cubicTo(P(2.0, 8.5), P(2.3, 4.5), P(1.9, 3.2))
        p.setPen(pen("#FFFFFF", 0.6, 90))
        p.drawPath(hl)
        p.setPen(pen("#C8C8C8", 1.3))
        p.drawPoint(P(-0.6, 12.6))
        p.drawPoint(P(-0.5, -6.6))
        # sight: straight extension bar (parallel to the arrow), vertical block, scope with a pin
        sh_ = 8.0
        limb(p, [P(1.0, sh_ - 0.6), P(1.0, sh_ + 0.6)], "#5A5A5A", 1.4)   # mounting block on riser
        limb(p, [P(1.0, sh_), P(9.2, sh_)], "#B8B8B8", 0.9)               # extension bar
        limb(p, [P(9.2, sh_ - 1.6), P(9.2, sh_ + 2.0)], "#7A7A7A", 1.0)   # vertical elevation block
        p.setPen(pen(OUTLINE, 2.8))
        p.drawPoint(P(10.2, sh_))
        p.setPen(pen(kit[4], 1.9))                                         # scope ring
        p.drawPoint(P(10.2, sh_))
        p.setPen(pen("#FFFFFF", 0.7))                                      # pin
        p.drawPoint(P(10.2, sh_))
        # clicker blade, arrow rest and pressure button
        p.setPen(pen("#C0C0C0", 0.55))
        p.drawLine(P(2.2, 4.2), P(3.9, 0.9))
        p.setPen(pen("#DADADA", 0.7))
        p.drawLine(P(1.2, 1.5), P(4.0, 1.5))
        p.setPen(pen("#C8A040", 1.4))
        p.drawPoint(P(1.5, 1.9))
        # limb tips: light tip overlays where the string loops sit
        p.setPen(pen("#E6E6E6", 1.3))
        for _, tip in tips:
            p.drawPoint(tip)
        return tips

    def draw_archer(self, p, a):
        s, kit = self.s, a.kit
        pts = self.pose(a)
        sh, hip, head = pts["sh"], pts["hip"], pts["head"]
        feet = QPointF(a.x, self.ground - a.yoff)
        p.save()
        p.translate(feet)
        if a.state == "held":
            pivot = QPointF(a.face_disp * s * 1, -51 * s)
            p.translate(pivot)
            p.rotate(math.degrees(a.swing))
            p.translate(-pivot)
        elif abs(a.tilt) > 0.001:
            pivot = QPointF(0, -35 * s)
            p.translate(pivot)
            p.rotate(math.degrees(a.tilt))
            p.translate(-pivot)
        fd = a.face_disp if abs(a.face_disp) > 0.12 else math.copysign(0.12, a.face_disp or 1)
        sq = a.squash
        p.scale(fd * s * (1 + 0.22 * sq), s * (1 - 0.25 * sq))

        if a.yoff < 50 and a.state not in ("held",):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, int(70 * (1 - a.yoff / 50))))
            p.drawEllipse(QPointF(0, a.yoff / s), 13, 2.2)

        sq = ease(min(1.0, a.raised * 1.25)) * (1 - pts["sitb"])
        # square stance: straddling the shooting line, legs straight, parallel, shoulder-width, facing the viewer
        ls = ease(min(1.0, max(a.raised * 1.25, a.hold))) * (1 - pts["sitb"]) * (1 - a.kneel)
        if a.state in ("walk", "exit", "held", "fall"):
            ls = 0.0
        lsh = sh + QPointF(1 + 2.6 * sq, 0)          # bow (left) shoulder, toward the target
        rsh = sh + QPointF(-1 - 2.8 * sq, 1 + 0.3 * sq)  # draw (right) shoulder
        # legs
        ph = a.walk_phase
        if a.state == "walk" or a.state == "exit":
            f1 = QPointF(math.sin(ph) * 8, -max(0, math.cos(ph)) * 3)
            f2 = QPointF(-math.sin(ph) * 8, -max(0, -math.cos(ph)) * 3)
        elif a.state == "held":
            f1 = QPointF(3 + math.sin(ph) * 4, -1)
            f2 = QPointF(-3 - math.sin(ph) * 4, 0)
        elif a.state == "fall":
            f1 = QPointF(9 + math.sin(a.life * 15) * 3, -5)
            f2 = QPointF(-8, -2 + math.cos(a.life * 15) * 3)
        else:
            f1, f2 = QPointF(8, 0), QPointF(-7, 0)
        f1 = lerp_p(lerp_p(f1, QPointF(10, 0), a.kneel), QPointF(14, 0), a.sit)
        f2 = lerp_p(lerp_p(f2, QPointF(-13, -0.5), a.kneel), QPointF(17, -1), a.sit)
        f1 = lerp_p(f1, pts["hip"] + QPointF(17.5, 5.0), a.rest)
        f2 = lerp_p(f2, pts["hip"] + QPointF(15.0, 5.0), a.rest)
        f1 = lerp_p(f1, QPointF(hip.x() + 5.5, 0), ls)
        f2 = lerp_p(f2, QPointF(hip.x() - 5.5, 0), ls)
        self.draw_quiver(p, a, pts, behind=True)
        # right-handed archer seen from his right side: the LEFT leg (far, darker) is the front leg
        # toward the target, the right leg (near, drawn over it) is the back leg.
        for f, shade, back in ((f1, 0.8, False), (f2, 1.0, True)):
            hj = hip + QPointF((-3.0 if back else 3.0) * ls, 0)     # hip joints spread when square
            knee = ik(hj, f, 15, 16, -1)
            knee = lerp_p(knee, lerp_p(hj, f, 0.48), ls)          # straight legs
            if back and a.kneel > 0:
                knee = lerp_p(knee, QPointF(-2.5, -1.5), a.kneel)
            if a.rest > 0:
                knee = lerp_p(knee, pts["knee_n"] if back else pts["knee_f"], a.rest)
            c = QColor(kit[1])
            if shade < 1:
                c = c.darker(125)
            limb(p, [hj, knee, f], c, 5.2)
            limb(p, [f + QPointF(-0.6 * sq, 0), f + QPointF(4.5 - 3.4 * sq, 0)], "#EDEDED", 3.4 + 0.6 * sq)

        # bow arm (far side) + bow + string
        bh = pts["bow_hand"]
        belbow = lerp_p(sh, bh, 0.5) if a.raised > 0.6 else ik(sh, bh, 11, 12, 1)
        limb(p, [lsh, belbow, bh], QColor(kit[0]).darker(115), 3.8)
        limb(p, [lerp_p(belbow, bh, 0.25), bh], kit[4], 3.0)
        holding = a.hold > 0.5 and not a.released
        bend = a.draw if holding else 0.0
        if a.released and a.follow < 0.35:
            bend = -0.14 * math.sin(a.t * 55) * (1 - a.follow / 0.35)
        if a.rest > 0.02:
            self.draw_bow_stand(p, pts["grip"], a.rest)
        (lift_u, tip_u), (lift_l, tip_l) = self.draw_bow(p, pts["grip"], pts["ub"], bend, kit)
        nock = pts["nock"]
        if a.released and a.follow < 0.35:
            nock = nock + up_of(pts["ub"]) * 0 + pts["ub"] * (math.sin(a.t * 80) * 1.2 * (1 - a.follow / 0.35))
        p.setPen(pen("#F2F2F2", 0.8))
        p.drawPolyline(QPolygonF([tip_u, lift_u, nock, lift_l, tip_l]))
        # centre serving around the nocking point, plus the brass nock locator
        for end in (lift_u, lift_l):
            d = end - nock
            ln = max(1e-3, math.hypot(d.x(), d.y()))
            p.setPen(pen("#3A3A3A", 1.15))
            p.drawLine(nock, nock + d * (3.2 / ln))
        p.setPen(pen("#C8A040", 1.5))
        p.drawPoint(nock + (lift_u - nock) * (0.9 / max(1e-3, math.hypot((lift_u - nock).x(), (lift_u - nock).y()))))

        # torso + chest guard + medal
        tw = 9.5 + 4.0 * sq
        limb(p, [hip, lerp_p(hip, sh, 0.55) + QPointF(0.8 * (1 - sq), 0), sh], kit[0], tw)
        if sq > 0.05:   # shoulder line across the chest
            limb(p, [rsh + QPointF(0.5, 0.8), lsh + QPointF(-0.5, 0.8)], kit[0], 4.6 * sq + 0.1)
        limb(p, [lerp_p(hip, sh, 0.15), lerp_p(hip, sh, 0.32)], kit[4], tw * 0.35)
        self.draw_quiver(p, a, pts, behind=False)
        p.setPen(pen(OUTLINE, 1.0))
        p.setBrush(QColor(30, 30, 34))
        p.drawRoundedRect(QRectF(sh.x() - 1 + 1.6 * sq, sh.y() + 2, 5 - 0.6 * sq, 8), 1.5, 1.5)
        if a.medal > 0:
            p.setPen(pen("#2050C0", 1.2))
            p.drawLine(sh + QPointF(-1, 0), sh + QPointF(3, 9))
            p.drawLine(sh + QPointF(5, 0), sh + QPointF(3, 9))
            p.setPen(pen(OUTLINE, 0.8))
            p.setBrush(QColor("#FFD700"))
            p.drawEllipse(sh + QPointF(3, 11), 2.8, 2.8)
        # head
        p.setPen(pen(OUTLINE, 1.6))
        p.setBrush(QColor(a.skin))
        p.drawEllipse(head, 6.6, 7.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#2A1C14"))
        p.drawEllipse(head + QPointF(-3.5, 1), 3.2, 3.6)
        eye = head + QPointF(3.2, -0.5)
        if a.state in ("dazed", "fall") or a.dizzy > 0:
            p.setPen(pen(OUTLINE, 1.0))
            p.drawLine(eye + QPointF(-1, -1), eye + QPointF(1, 1))
            p.drawLine(eye + QPointF(1, -1), eye + QPointF(-1, 1))
        elif a.state == "aim" or (a.state == "p_draw" and a.draw > 0.6):
            p.setPen(pen(OUTLINE, 0.9))
            p.drawLine(eye + QPointF(-1, 0), eye + QPointF(1, 0))   # squinting
        else:
            blink = (a.life % 4.0) < 0.12
            p.setBrush(QColor(OUTLINE))
            p.drawEllipse(eye, 1.0, 0.2 if blink else 1.1)
        if a.cheer > 0.3 or a.state in ("wave",):
            p.setPen(pen(OUTLINE, 0.9))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(QRectF(head.x() + 1.5, head.y() + 1.5, 4, 3), 200 * 16, 140 * 16)
        cap = QPainterPath(head + QPointF(-6.8, -1.5))
        cap.cubicTo(head + QPointF(-6, -9.5), head + QPointF(5, -9.5), head + QPointF(6.4, -2.4))
        cap.lineTo(head + QPointF(11.5, -1.8))
        cap.lineTo(head + QPointF(6.2, -0.8))
        cap.closeSubpath()
        p.setPen(pen(OUTLINE, 1.2))
        p.setBrush(QColor(kit[2]))
        p.drawPath(cap)

        # arrow on the string
        if a.has_arrow and a.hold > 0.6 and not a.released:
            ub = pts["ub"]
            self.draw_arrow_shape(p, nock + ub * ARROW_LEN, math.atan2(ub.y(), ub.x()), ARROW_LEN, accent=kit[4])

        # draw arm (near side)
        dh = pts["dhand"]
        rest_elbow = ik(rsh, dh, 11, 12, 1)
        u = pts["u"]
        full_elbow = (pts["anchor"] - u * (10 + 2.5 * sq) + QPointF(0, 2.6)) if a.released else (pts["anchor"] - u * (8.5 + 2.5 * sq) + QPointF(0, 1.2))
        mix = ease(min(1.0, a.hold * a.raised * 1.2)) * (1 - pts["busy"])
        elbow = lerp_p(rest_elbow, full_elbow, mix)
        limb(p, [rsh, elbow, dh], kit[0], 3.9)
        if a.inspect > 0.4:   # sighting down the shaft, rolling it in the fingers
            ang = math.sin(a.life * 5) * 0.05
            self.draw_arrow_shape(p, dh + QPointF(ARROW_LEN * 0.75, 0), ang, ARROW_LEN, accent=kit[4])
        if a.drink > 0.3:     # water bottle, tipped up as it reaches the mouth
            tilt = -0.4 - 1.1 * ease(min(1.0, (a.drink - 0.3) / 0.7))
            p.save()
            p.translate(dh)
            p.rotate(math.degrees(tilt))
            p.setPen(pen(OUTLINE, 0.9))
            p.setBrush(QColor("#4FA3E0"))
            p.drawRoundedRect(QRectF(-2.0, -1.8, 7.5, 3.6), 1.2, 1.2)
            p.setBrush(QColor("#FFFFFF"))
            p.drawRect(QRectF(5.5, -1.0, 1.6, 2.0))
            p.restore()
        if a.state == "nock" and 0.3 < a.k < 0.55:   # arrow just pulled from the quiver, carried to the bow
            ang = lerp(-1.0, -0.15, ease(min(1.0, (a.k - 0.3) / 0.25)))
            self.draw_arrow_shape(p, dh + unit(ang) * ARROW_LEN * 0.45, ang, ARROW_LEN, accent=kit[4])
        p.setPen(pen(OUTLINE, 1.2))
        p.setBrush(QColor(a.skin))
        p.drawEllipse(dh, 2.1, 2.1)
        if a.binoc > 0.3:
            p.setPen(pen(OUTLINE, 1.0))
            p.setBrush(QColor("#222"))
            p.drawRoundedRect(QRectF(head.x() + 4.5, head.y() - 2.6, 5.5, 3.6), 1, 1)
        p.restore()

        if a.dizzy > 0:
            hw = self.to_world(a, head + QPointF(0, -9))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#FFE552"))
            for i in range(3):
                ang = a.life * 5 + i * 2.09
                c = hw + QPointF(math.cos(ang) * 10 * s, math.sin(ang) * 3 * s)
                p.drawPolygon(star_path(c, 3.2 * s, 1.3 * s, 5, ang))


# --------------------------------------------------------------------------- menu + tray
def target_icon():
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    for r, c in ((30, "#FFFFFF"), (24, "#222222"), (18, "#36A4DC"), (12, "#E4202A"), (6, "#FFE552")):
        p.setPen(QPen(QColor("#111"), 1.2))
        p.setBrush(QColor(c))
        p.drawEllipse(QPointF(32, 32), r, r)
    p.setPen(pen("#3A3A3A", 4))
    p.drawLine(QPointF(33, 31), QPointF(60, 6))
    p.setPen(pen("#D4AF37", 5))
    p.drawLine(QPointF(54, 11), QPointF(60, 5))
    p.end()
    return QIcon(pm)


def build_menu(app, ov):
    menu = QMenu()
    menu.setStyleSheet("""
        QMenu { background: #1B1E26; color: #EEE; border: 1px solid #3A3F4B; padding: 6px; border-radius: 8px; }
        QMenu::item { padding: 6px 22px 6px 14px; border-radius: 5px; }
        QMenu::item:selected { background: #2F6FED; }
        QMenu::item:disabled { color: #9AA0AA; }
        QMenu::separator { height: 1px; background: #3A3F4B; margin: 5px 8px; }
        QMenu::indicator { width: 14px; height: 14px; }
    """)

    def toggle(parent, label, key):
        act = QAction(label, parent, checkable=True)
        act.setChecked(bool(ov.cfg[key]))
        act.toggled.connect(lambda c: (ov.cfg.__setitem__(key, c), ov.save(), setattr(ov, "full_redraw", True)))
        return act

    title = QAction("🏹  Recurve Buddy", menu)
    title.setEnabled(False)
    menu.addAction(title)
    stats = QAction("", menu)
    stats.setEnabled(False)
    menu.addAction(stats)
    menu.addSeparator()

    play = QAction("🎯  Practice: I'll shoot   (double-click archer)", menu, checkable=True)
    play.toggled.connect(ov.set_play)
    menu.addAction(play)
    match = QAction("", menu)
    match.triggered.connect(lambda: ov.leave_match() if ov.match else ov.start_match(True))
    menu.addAction(match)
    duel = QAction("👀  Watch an AI duel", menu)
    duel.triggered.connect(lambda: ov.start_match(False))
    menu.addAction(duel)
    new_t = QAction("➕  New target now", menu)

    def do_new_target():
        if ov.play or ov.match:
            return
        if ov.target:
            ov.target.fading = True
        ov.next_target_at = ov.clock + 0.8
        if ov.hero.state in FREE_STATES:
            ov.hero.set("idle", 1.0)
    new_t.triggered.connect(do_new_target)
    menu.addAction(new_t)

    tricks = menu.addMenu("✨  Tricks")
    for label, st, dur in (("Wave", "wave", 1.4), ("Celebrate", "cheer", 1.4), ("Stretch", "stretch", 2.6),
                           ("Sit down", "sit", 12.0), ("Pluck the string", "pluck", 0.9),
                           ("Check the wind", "toss", 3.0), ("Inspect an arrow", "inspect", 2.4),
                           ("Rehearse the shot", "letdown", 3.4), ("Drink water", "drink", 2.2),
                           ("Tie shoelace", "tie", 2.6)):
        act = QAction(label, tricks)
        act.triggered.connect(lambda _=False, st=st, dur=dur: ov.ask_trick(st, dur))
        tricks.addAction(act)
    menu.addSeparator()

    def radio_menu(parent, title, key, options):
        sub = parent.addMenu(title)
        group = QActionGroup(sub)
        for value, label in options:
            act = QAction(label, sub, checkable=True)
            act.setChecked(ov.cfg[key] == value)

            def pick(_=False, v=value):
                if ov.cfg[key] != v:
                    ov.cfg[key] = v
                    ov.save()
                    ov.retarget()
            act.triggered.connect(pick)
            group.addAction(act)
            sub.addAction(act)
        return sub

    radio_menu(menu, "🎯  Target", "target_place",
               (("taskbar", "On the taskbar (small, out of the way)"), ("sky", "Floating on the screen (big)")))
    radio_menu(menu, "👁  Target view", "target_view",
               (("face", "Face-on"), ("side", "Side view (2D, with a zoom of the score)")))
    settings = menu.addMenu("⚙  Settings")
    settings.addAction(toggle(settings, "Shoot at my windows", "shoot_windows"))
    settings.addAction(toggle(settings, "Hunt my cursor", "hunt_cursor"))
    settings.addAction(toggle(settings, "Wind", "wind"))
    settings.addAction(toggle(settings, "Aim guide when I shoot", "aim_guide"))
    settings.addAction(toggle(settings, "Sounds", "sounds"))
    kit_menu = settings.addMenu("Team kit")
    grp = QActionGroup(kit_menu)
    for name in KITS:
        act = QAction(name, kit_menu, checkable=True)
        act.setChecked(name == ov.cfg["kit"])

        def set_kit(_=False, n=name):
            ov.cfg["kit"] = n
            ov.hero.kit_name = n
            ov.save()
            ov.hero.set("cheer", 1.0) if ov.hero.state in ("idle", "sit", "walk") else None
        act.triggered.connect(set_kit)
        grp.addAction(act)
        kit_menu.addAction(act)
    diff_menu = settings.addMenu("Rival difficulty")
    grp3 = QActionGroup(diff_menu)
    for name in DIFFS:
        act = QAction(name, diff_menu, checkable=True)
        act.setChecked(name == ov.cfg["difficulty"])
        act.triggered.connect(lambda _=False, n=name: (ov.cfg.__setitem__("difficulty", n), ov.save()))
        grp3.addAction(act)
        diff_menu.addAction(act)
    size_menu = settings.addMenu("Size")
    grp2 = QActionGroup(size_menu)
    for name in SIZES:
        act = QAction(name, size_menu, checkable=True)
        act.setChecked(name == ov.cfg["size"])

        def set_size(_=False, n=name):
            ov.cfg["size"] = n
            ov.save()
            ov.retarget()
        act.triggered.connect(set_size)
        grp2.addAction(act)
        size_menu.addAction(act)
    auto = QAction("Start with Windows", settings, checkable=True)
    auto.setChecked(get_autostart())
    auto.toggled.connect(set_autostart)
    settings.addAction(auto)

    menu.addSeparator()
    hide = QAction("😴  Take a break (hide 10 min)", menu)
    hide.triggered.connect(lambda: setattr(ov, "hidden_until", ov.clock + 600))
    menu.addAction(hide)
    hide_off = QAction("🙈  Hide until I bring him back", menu)

    def hide_forever():
        ov.set_hidden(True)
        if ov.tray:
            ov.tray.showMessage("Recurve Buddy is hidden",
                                "Click this target icon in the tray and choose 'Bring him back' (or double-click it).",
                                QSystemTrayIcon.MessageIcon.Information, 5000)
    hide_off.triggered.connect(hide_forever)
    menu.addAction(hide_off)
    back = QAction("👋  Bring him back", menu)
    back.triggered.connect(lambda: ov.set_hidden(False))
    menu.addAction(back)
    quit_act = QAction("✖  Quit", menu)
    quit_act.triggered.connect(lambda: (ov.save(), app.quit()))
    menu.addAction(quit_act)

    def sync():
        c = ov.cfg
        stats.setText(f"Best end {c['best_end']}/60  ·  Xs {c['total_x']}  ·  Matches won {c['matches_won']}/{c['matches_played']}")
        play.blockSignals(True)
        play.setChecked(ov.play)
        play.blockSignals(False)
        match.setText("🏳  Leave the match" if ov.match else "⚔  Olympic match vs a rival")
        duel.setEnabled(not ov.match)
        new_t.setEnabled(not (ov.play or ov.match))
        away = ov.is_hidden() or ov.clock < ov.hidden_until
        back.setVisible(away)
        hide.setVisible(not away)
        hide_off.setVisible(not ov.is_hidden())
    menu.aboutToShow.connect(sync)
    return menu


def build_tray(app, ov, menu):
    tray = QSystemTrayIcon(target_icon(), app)
    tray.setToolTip("Recurve Buddy - right-click for menu")
    tray.setContextMenu(menu)

    def activated(reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            menu.popup(QCursor.pos())
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            if ov.is_hidden() or ov.clock < ov.hidden_until:
                ov.set_hidden(False)
            else:
                ov.set_play(not ov.play)
    tray.activated.connect(activated)
    tray.show()
    return tray


# --------------------------------------------------------------------------- snapshot (for testing)
def render(ov, path, rect, zoom=1.0):
    img = QImage(int(rect.width() * zoom), int(rect.height() * zoom), QImage.Format.Format_ARGB32)
    img.fill(QColor("#2B3A55"))
    p = QPainter(img)
    p.scale(zoom, zoom)
    p.translate(-rect.x(), -rect.y())
    p.fillRect(QRectF(rect.x(), ov.ground, rect.width(), 60), QColor("#1C1C1C"))
    ov.paint_scene(p)
    p.end()
    img.save(str(path))


def snapshot(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ov = Overlay(snapshot=True)
    ov.cfg["size"] = "Large"
    ov.cursor_local = lambda: QPointF(1200, 300)
    random.seed(4)
    a = ov.hero
    a.x = 300
    ov.target = Target(QPointF(1000, ov.ground - 380), 46 * ov.s)
    step = 1 / 120

    def crop(name, arch=None):
        arch = arch or a
        render(ov, out / f"{name}.png", QRect(int(arch.x - 120), int(ov.ground - arch.yoff - 170), 260, 200), zoom=3)

    def run(sec):
        for _ in range(int(sec / step)):
            ov.step(step)

    # brace (bow raised, not drawn) and full draw
    a.set("m_wait", 999)
    a.raised, a.hold, a.draw, a.aim, a.has_arrow = 1.0, 1.0, 0.0, 0.05, True
    crop("bow_brace")
    a.draw = 1.0
    crop("bow_fulldraw")
    a.raised = a.hold = a.draw = 0
    a.has_arrow = False
    crop("stand")
    t = ov.target
    ov.begin_shot(a, "target", lambda: t.c)
    run(2.9)
    crop("follow")
    a.set("wave", 3)
    run(0.5)
    crop("wave")
    a.set("stretch", 3)
    run(0.8)
    crop("stretch")
    a.set("cheer", 3)
    run(0.5)
    crop("cheer")
    a.set("dazed", 3)
    a.dizzy = 3
    run(0.8)
    crop("dazed")
    a.set("getup", 3)
    run(0.5)
    crop("getup")
    a.set("held", 999)
    a.swing = 0.5
    run(0.3)
    crop("held")
    a.yoff = 120
    a.vx, a.vy = 300, -100
    a.spin = 4
    a.set("fall", 999)
    run(0.15)
    crop("fall")
    run(3)
    # match sim (AI duel)
    ov.start_match(False)
    for _ in range(int(240 / step)):
        ov.step(step)
        if ov.match and ov.match["phase"] == "shooting" and ov.match.get("_shot_png") is None and ov.match["set_no"] == 2:
            ov.match["_shot_png"] = True
            render(ov, out / "match_scene.png", QRect(0, 0, ov.W, ov.H), zoom=0.6)
        if ov.match and ov.match["phase"] == "done" and not (out / "match_done.png").exists():
            render(ov, out / "match_done.png", QRect(0, 0, ov.W, ov.H), zoom=0.6)
        if not ov.match and (out / "match_done.png").exists():
            break
    print("match finished:", ov.match is None, "archers:", len(ov.archers))


# --------------------------------------------------------------------------- main
def main():
    if "--snapshot" in sys.argv:
        app = QApplication(sys.argv)
        snapshot(sys.argv[sys.argv.index("--snapshot") + 1])
        return
    kernel32.CreateMutexW(None, False, "RecurveBuddySingleInstance")
    if kernel32.GetLastError() == 183:
        return
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    ov = Overlay()
    ov.show()
    menu = build_menu(app, ov)
    ov.menu = menu
    tray = build_tray(app, ov, menu)
    ov.tray = tray
    if ov.is_hidden():
        tray.showMessage("Recurve Buddy (hidden)", "Click this target icon and choose 'Bring him back' to show the archer.",
                         QSystemTrayIcon.MessageIcon.Information, 4000)
        sys.exit(app.exec())
    if not ov.cfg["hinted"]:
        ov.hero.say("Right-click me for the menu. Double-click me to shoot!", 7)
        ov.cfg["hinted"] = True
        ov.save()
    else:
        ov.hero.say(random.choice(["Back on the line!", "Hi again!", "Ready to shoot."]), 3)
    tray.showMessage("Recurve Buddy", "Right-click the archer (or this icon) for the menu. Double-click the archer to shoot.",
                     QSystemTrayIcon.MessageIcon.Information, 4000)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
