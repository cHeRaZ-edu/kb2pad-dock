"""
Reconocer iconos del juego para los botones tactiles (experimental).

Un boton tactil puede pedir "solo tocar si en su posicion se ve este icono" (ej. el boton de guardar el
arma, que con el arma guardada cambia a saltar). La GUI:

1. Guarda una plantilla: el icono recortado de la captura del celular (adb screencap), centrado en la
   posicion del boton, reducido a TPL x TPL pixeles en gris.
2. Mientras el juego esta abierto, cada ~60 ms recorta esa zona de la ventana de scrcpy (un poco mas
   grande, para tolerar que el icono se mueva), la reduce igual y busca la plantilla con correlacion
   normalizada (NCC: 1 = identico; no le afecta el brillo).
3. Le avisa al motor por stdin: "vis <indice> 1|0". El motor solo revisa el estado al presionar.

Sin dependencias nuevas: la reduccion la hace Qt (QImage) y la comparacion es Python con map() sobre
listas chicas (16x16), menos de 1 ms. Captura:
- Linux: XGetImage sobre la ventana de scrcpy (X11/XWayland) con ctypes. Se lee la ventana misma, asi
  que el HUD encima no estorba.
- Windows: BitBlt de la pantalla en el area de la ventana (el HUD no debe tapar el boton).
"""
import ctypes
import ctypes.util
import math
import operator
import os
import time

from PyQt6.QtCore import QObject, QRect, Qt, QTimer
from PyQt6.QtGui import QImage

TPL = 16                    # lado de la plantilla (pixeles en gris)
MARGIN = 3                  # busqueda: +/- 3 celdas alrededor (~20% del icono)
GRID = TPL + 2 * MARGIN
INTERVAL_MS = 60
HYST = 0.05                 # histeresis: se apaga en umbral - 0.05 (sin parpadeo)


# ================================================================ plantillas
def gray(img, size):
    """QImage -> lista de size*size grises (0-255), reduccion suave de Qt."""
    small = img.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_Grayscale8)
    bpl = small.bytesPerLine()
    raw = bytes(small.constBits().asarray(bpl * size))
    out = []
    for y in range(size):
        out.extend(raw[y * bpl:y * bpl + size])
    return out


def template_from_shot(img, pos, side):
    """Captura del celular (QImage) -> plantilla: cuadro de lado side*alto centrado en pos."""
    w, h = img.width(), img.height()
    s = max(4, round(side * h))
    x, y = round(pos[0] * w - s / 2), round(pos[1] * h - s / 2)
    return gray(img.copy(QRect(x, y, s, s)), TPL)


def _prep(tpl):
    """Plantilla centrada y con norma 1 (para la NCC)."""
    n = len(tpl)
    mean = sum(tpl) / n
    t = [v - mean for v in tpl]
    norm = math.sqrt(sum(map(operator.mul, t, t)))
    return [v / norm for v in t] if norm > 1e-6 else None


STABLE = 18                 # varias capturas: un pixel es "del icono" si cambia menos de esto entre ellas
MAX_TPLS = 4


def icon_mask(tpls):
    """Con 2+ capturas del mismo icono en fondos distintos: indices de los pixeles que casi no cambian
    (el icono). El fondo cambia de una captura a otra y se ignora al comparar."""
    if len(tpls) < 2:
        return None
    n = TPL * TPL
    spread = []
    for i in range(n):
        vals = [t[i] for t in tpls]
        m = sum(vals) / len(vals)
        spread.append(math.sqrt(sum((v - m) ** 2 for v in vals) / len(vals)))
    order = sorted(range(n), key=spread.__getitem__)
    keep = [i for i in order if spread[i] <= STABLE]
    lo, hi = int(n * 0.15), int(n * 0.70)          # ni casi nada ni casi todo
    if len(keep) < lo:
        keep = order[:lo]
    elif len(keep) > hi:
        keep = order[:hi]
    return sorted(keep)


def matchers(tpls):
    """Comparadores para un boton: cada captura completa y, con 2+ capturas, el promedio solo en los
    pixeles del icono (mascara). Gana el que mejor coincida."""
    tpls = [t for t in tpls if t and len(t) == TPL * TPL][:MAX_TPLS]
    out = [(None, p) for p in (_prep(t) for t in tpls) if p]
    idx = icon_mask(tpls)
    if idx:
        mean = [sum(t[i] for t in tpls) / len(tpls) for i in idx]
        p = _prep(mean)
        if p:
            out.insert(0, (idx, p))
    return out


def best_score(ms, grid):
    """Mejor NCC (-1..1) de los comparadores dentro de la rejilla GRID x GRID.
    ms: lista de matchers() (o una plantilla ya preparada, por compatibilidad)."""
    if ms and not isinstance(ms[0], tuple):
        ms = [(None, ms)]
    if not ms:
        return 0.0
    best = -1.0
    rows = [grid[y * GRID:(y + 1) * GRID] for y in range(GRID)]
    for dy in range(2 * MARGIN + 1):
        block = rows[dy:dy + TPL]
        for dx in range(2 * MARGIN + 1):
            full = []
            for r in block:
                full.extend(r[dx:dx + TPL])
            for idx, tp in ms:
                p = full if idx is None else [full[i] for i in idx]
                n = len(p)
                s = sum(p)
                var = sum(map(operator.mul, p, p)) - s * s / n
                if var < 1e-3:
                    continue                   # zona lisa: no se parece a nada
                score = sum(map(operator.mul, tp, p)) / math.sqrt(var)
                if score > best:
                    best = score
    return max(best, -1.0)


def vision_tpls(v):
    """Todas las capturas de un boton (la principal + las extra)."""
    return [t for t in [v.get("tpl")] + list(v.get("extra") or []) if t and len(t) == TPL * TPL]


def content_rect(win_w, win_h, aspect):
    """Rectangulo del video dentro de la ventana de scrcpy (barras negras si no coincide la proporcion)."""
    if not aspect or aspect <= 0:
        return 0.0, 0.0, float(win_w), float(win_h)
    if win_w / win_h > aspect:
        cw, ch = win_h * aspect, float(win_h)
    else:
        cw, ch = float(win_w), win_w / aspect
    return (win_w - cw) / 2, (win_h - ch) / 2, cw, ch


def search_box(pos, side, rect):
    """Area a recortar de la ventana (x, y, lado) para un boton: el icono + MARGIN celdas por lado."""
    ox, oy, cw, ch = rect
    s = side * ch * GRID / TPL
    cx, cy = ox + pos[0] * cw, oy + pos[1] * ch
    return round(cx - s / 2), round(cy - s / 2), max(4, round(s))


# ================================================================ captura
class X11Capture:
    """XGetImage sobre la ventana de scrcpy (scrcpy corre en X11/XWayland en kb2pad)."""

    class _XImage(ctypes.Structure):
        _fields_ = [("width", ctypes.c_int), ("height", ctypes.c_int), ("xoffset", ctypes.c_int),
                    ("format", ctypes.c_int), ("data", ctypes.c_void_p), ("byte_order", ctypes.c_int),
                    ("bitmap_unit", ctypes.c_int), ("bitmap_bit_order", ctypes.c_int),
                    ("bitmap_pad", ctypes.c_int), ("depth", ctypes.c_int), ("bytes_per_line", ctypes.c_int),
                    ("bits_per_pixel", ctypes.c_int), ("red_mask", ctypes.c_ulong),
                    ("green_mask", ctypes.c_ulong), ("blue_mask", ctypes.c_ulong), ("obdata", ctypes.c_void_p),
                    ("f_create", ctypes.c_void_p), ("f_destroy", ctypes.c_void_p)]

    def __init__(self):
        path = ctypes.util.find_library("X11") or "libX11.so.6"
        x = self.x = ctypes.cdll.LoadLibrary(path)
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XGetImage.restype = ctypes.POINTER(self._XImage)
        x.XGetImage.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
                                ctypes.c_uint, ctypes.c_ulong, ctypes.c_int]
        x.XGetGeometry.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)] + \
            [ctypes.POINTER(ctypes.c_int)] * 2 + [ctypes.POINTER(ctypes.c_uint)] * 4
        x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        # un BadMatch (ventana minimizada o fuera de la pantalla) no debe tumbar la app
        self._errors = 0
        handler_t = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)

        def on_error(_d, _e):
            self._errors += 1
            return 0
        self._handler = handler_t(on_error)
        x.XSetErrorHandler(self._handler)
        self.dpy = x.XOpenDisplay(None)
        if not self.dpy:
            raise OSError("no pude abrir el DISPLAY de X11")
        self._destroy_t = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(self._XImage))

    def size(self, wid):
        root, xi, yi = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_int()
        w, h, b, d = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
        ok = self.x.XGetGeometry(self.dpy, int(wid), ctypes.byref(root), ctypes.byref(xi), ctypes.byref(yi),
                                 ctypes.byref(w), ctypes.byref(h), ctypes.byref(b), ctypes.byref(d))
        return (w.value, h.value) if ok else None

    def grab(self, wid, x, y, w, h):
        """Recorte de la ventana -> QImage (o None)."""
        win = self.size(wid)
        if not win:
            return None
        # recortar al tamaño de la ventana (fuera de ella XGetImage falla)
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(win[0], x + w), min(win[1], y + h)
        if x1 - x0 < 4 or y1 - y0 < 4:
            return None
        before = self._errors
        im = self.x.XGetImage(self.dpy, int(wid), x0, y0, x1 - x0, y1 - y0, 0xFFFFFFFF, 2)  # ZPixmap
        self.x.XSync(self.dpy, 0)
        if not im or self._errors != before:
            return None
        try:
            xi = im.contents
            if xi.bits_per_pixel != 32:
                return None
            data = ctypes.string_at(xi.data, xi.bytes_per_line * xi.height)
            img = QImage(data, xi.width, xi.height, xi.bytes_per_line, QImage.Format.Format_RGB32).copy()
        finally:
            self._destroy_t(im.contents.f_destroy)(im)
        if (x0, y0) != (x, y) or img.width() != w or img.height() != h:   # parte fuera: se rellena de negro
            full = QImage(w, h, QImage.Format.Format_RGB32)
            full.fill(0)
            from PyQt6.QtGui import QPainter
            p = QPainter(full)
            p.drawImage(x0 - x, y0 - y, img)
            p.end()
            img = full
        return img


class WinCapture:
    """BitBlt de la pantalla en el area cliente de la ventana de scrcpy."""

    def __init__(self):
        from ctypes import wintypes as W
        self.wt = W
        # sin argtypes, ctypes pasa los handles como int de 32 bits y en Windows de 64 bits se cortan
        u, g = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32", use_last_error=True)
        self.u32, self.g32 = u, g
        u.GetDC.argtypes, u.GetDC.restype = [W.HWND], W.HDC
        u.ReleaseDC.argtypes, u.ReleaseDC.restype = [W.HWND, W.HDC], ctypes.c_int
        u.GetClientRect.argtypes, u.GetClientRect.restype = [W.HWND, ctypes.POINTER(W.RECT)], W.BOOL
        u.ClientToScreen.argtypes, u.ClientToScreen.restype = [W.HWND, ctypes.POINTER(W.POINT)], W.BOOL
        g.CreateCompatibleDC.argtypes, g.CreateCompatibleDC.restype = [W.HDC], W.HDC
        g.CreateCompatibleBitmap.argtypes = [W.HDC, ctypes.c_int, ctypes.c_int]
        g.CreateCompatibleBitmap.restype = W.HBITMAP
        g.SelectObject.argtypes, g.SelectObject.restype = [W.HDC, W.HGDIOBJ], W.HGDIOBJ
        g.BitBlt.argtypes = [W.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.HDC,
                             ctypes.c_int, ctypes.c_int, W.DWORD]
        g.BitBlt.restype = W.BOOL
        g.GetDIBits.argtypes = [W.HDC, W.HBITMAP, W.UINT, W.UINT, ctypes.c_void_p, ctypes.c_void_p, W.UINT]
        g.GetDIBits.restype = ctypes.c_int
        g.DeleteObject.argtypes, g.DeleteObject.restype = [W.HGDIOBJ], W.BOOL
        g.DeleteDC.argtypes, g.DeleteDC.restype = [W.HDC], W.BOOL

    def size(self, hwnd):
        r = self.wt.RECT()
        if not self.u32.GetClientRect(int(hwnd), ctypes.byref(r)):
            return None
        return r.right - r.left, r.bottom - r.top

    def grab(self, hwnd, x, y, w, h):
        pt = self.wt.POINT(x, y)
        if not self.u32.ClientToScreen(int(hwnd), ctypes.byref(pt)):
            return None
        u32, g32 = self.u32, self.g32
        sdc = u32.GetDC(None)
        mdc = g32.CreateCompatibleDC(sdc)
        bmp = g32.CreateCompatibleBitmap(sdc, w, h)
        old = g32.SelectObject(mdc, bmp)
        try:
            if not g32.BitBlt(mdc, 0, 0, w, h, sdc, pt.x, pt.y, 0x00CC0020):     # SRCCOPY
                return None

            class BMI(ctypes.Structure):
                _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                            ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                            ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                            ("rest", ctypes.c_uint32 * 6)]
            bmi = BMI(ctypes.sizeof(BMI), w, -h, 1, 32, 0)
            buf = ctypes.create_string_buffer(w * h * 4)
            if not g32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.addressof(bmi), 0):
                return None
            return QImage(buf.raw, w, h, w * 4, QImage.Format.Format_RGB32).copy()
        finally:
            g32.SelectObject(mdc, old)
            g32.DeleteObject(bmp)
            g32.DeleteDC(mdc)
            u32.ReleaseDC(None, sdc)


def make_capture():
    """(captura, error). En Linux necesita DISPLAY (XWayland en Plasma/GNOME Wayland)."""
    try:
        if os.name == "nt":
            return WinCapture(), ""
        if not os.environ.get("DISPLAY"):
            return None, "no hay DISPLAY (X11/XWayland)"
        return X11Capture(), ""
    except Exception as exc:                  # libX11 ausente, etc.
        return None, str(exc)


# ================================================================ vigilante
def vision_buttons(cfg):
    """[(indice, boton)] de los botones tactiles con reconocimiento activo y plantilla."""
    t = cfg.get("touch") or {}
    if not t.get("enabled"):
        return []
    return [(i, b) for i, b in enumerate(t.get("buttons") or [])
            if (b.get("vision") or {}).get("on") and len((b["vision"].get("tpl") or [])) == TPL * TPL]


class VisionWatcher(QObject):
    """Corre en la GUI: revisa los iconos y manda el estado al motor ("vis i 1|0")."""

    def __init__(self, window_id, send, log, parent=None):
        super().__init__(parent)
        self.window_id = window_id            # callable -> id de la ventana de scrcpy o None
        self.send = send                      # callable(str) -> escribe al motor
        self.log = log
        self.cap, self.cap_err = None, ""
        self.items = []                       # [(indice, boton, plantilla preparada)]
        self.state, self.scores = {}, {}
        self.timer = QTimer(self)
        self.timer.setInterval(INTERVAL_MS)
        self.timer.timeout.connect(self.tick)
        self._resend_t = 0.0
        self._stats = [0, 0.0, 0.0]           # vueltas, ms captura, ms comparar
        self._black = 0
        self._warned = set()

    def configure(self, cfg):
        self.items = [(i, b, matchers(vision_tpls(b["vision"]))) for i, b in vision_buttons(cfg)]
        self.state, self.scores = {}, {}
        valid = {i for i, _b, _t in self.items}
        for i in range(len((cfg.get("touch") or {}).get("buttons") or [])):
            if i not in valid:
                self.send(f"vis {i} -")       # sin reconocimiento: siempre se puede presionar

    def start(self):
        if not self.items:
            return
        if self.cap is None and not self.cap_err:
            self.cap, self.cap_err = make_capture()
            if self.cap is None:
                self.log(f"[vision] no puedo capturar la ventana: {self.cap_err}. Los botones con icono "
                         "funcionan como siempre (sin revisar).")
        if self.cap is not None and not self.timer.isActive():
            self._stats, self._black = [0, 0.0, 0.0], 0
            self.timer.start()
            self.log(f"[vision] revisando {len(self.items)} icono(s) cada {INTERVAL_MS} ms")

    def stop(self):
        self.timer.stop()
        for i in list(self.state):
            self.send(f"vis {i} -")
        self.state, self.scores = {}, {}

    def score_at(self, pos, side, tpls, aspect):
        """Puntaje en vivo de las capturas (para el dialogo del boton). None si no hay ventana/captura."""
        if self.cap is None:
            if self.cap_err:
                return None
            self.cap, self.cap_err = make_capture()
            if self.cap is None:
                return None
        wid = self.window_id()
        if not wid:
            return None
        grid = self._grid(wid, pos, side, aspect)
        try:
            return None if grid is None else best_score(matchers(tpls), grid)
        except Exception:                       # plantilla vieja o rara
            return None

    def _grid(self, wid, pos, side, aspect):
        try:
            return self._grid_raw(wid, pos, side, aspect)
        except Exception as exc:               # una captura rota no debe cerrar kb2pad
            if "grab" not in self._warned:
                self._warned.add("grab")
                self.log(f"[vision] error al capturar la ventana: {exc!r}")
            return None

    def _grid_raw(self, wid, pos, side, aspect):
        win = self.cap.size(wid)
        if not win or win[0] < 50 or win[1] < 50:
            return None
        x, y, s = search_box(pos, side, content_rect(win[0], win[1], aspect))
        img = self.cap.grab(wid, x, y, s, s)
        return None if img is None else gray(img, GRID)

    def tick(self):
        wid = self.window_id()
        if not wid or not self.items:
            return
        now = time.monotonic()
        resend = now - self._resend_t > 2.0           # el motor pudo recargar: se repite el estado
        if resend:
            self._resend_t = now
        for i, b, tplp in self.items:
            v = b["vision"]
            t0 = time.perf_counter()
            grid = self._grid(wid, b["pos"], v.get("side", 0.07), v.get("aspect"))
            t1 = time.perf_counter()
            if grid is None:
                if i not in self._warned:
                    self._warned.add(i)
                    self.log(f"[vision] {b.get('name') or i}: no pude recortar la ventana de scrcpy")
                continue
            if max(grid) - min(grid) < 3:
                self._black += 1
                if self._black == 30:
                    self.log("[vision] la captura de la ventana sale de un solo color (¿negra?). En Wayland "
                             "puede que XWayland no entregue la imagen de scrcpy; prueba la sesion X11.")
            score = best_score(tplp, grid)
            t2 = time.perf_counter()
            st = self._stats
            st[0] += 1
            st[1] += (t1 - t0) * 1000
            st[2] += (t2 - t1) * 1000
            if st[0] == 200:
                self.log(f"[vision] promedio: captura {st[1] / 200:.2f} ms, comparar {st[2] / 200:.2f} ms")
            thr = float(v.get("threshold", 0.75))
            prev = self.state.get(i)
            ok = score >= (thr - HYST if prev else thr)
            self.scores[i] = score
            if ok != prev or resend:
                self.state[i] = ok
                self.send(f"vis {i} {1 if ok else 0}")
                if ok != prev:
                    self.log(f"[vision] {b.get('name') or i}: {'si' if ok else 'no'} se ve el icono "
                             f"({score:.2f})")
