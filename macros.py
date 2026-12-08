"""
kb2pad macros - moverse por los menus del juego solo (experimental).

Una macro no repite coordenadas a ciegas: antes de cada paso mira la pantalla, reconoce en que menu esta
y solo entonces toca. Las piezas:

- Testigos: cada pantalla conocida tiene una zona que la distingue (la ruta "Aventurero/Equipamiento" de
  arriba a la izquierda, el boton del menu en el campo...). La primera vez se captura esa zona con el juego
  en esa pantalla (1 a 4 muestras, de preferencia con fondos distintos) y despues se compara con
  correlacion normalizada (NCC), igual que vision.py pero con rectangulos y sin numpy.
- Captura: adb exec-out screencap (no depende de la ventana de scrcpy ni de X11; ~0.3-0.8 s).
- Toques: un scrcpy-server propio (touch.TouchClient), cada tap cae en un punto al azar cerca del punto
  configurado y con pausas variables. Atras: la tecla Atras de Android o un toque en un punto.
- Navegador: con el perfil del juego (pantallas + toques que llevan de una a otra) busca el camino a la
  pantalla destino. Si no reconoce la pantalla, presiona Atras (con limite) y vuelve a mirar.

Lo especifico de cada juego (pantallas, zonas, puntos) vive en games/<juego>.py.
"""
import json
import math
import operator
import os
import random
import subprocess
import time
from collections import deque

from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QImage

import config as C

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
MARGIN = 2                  # busqueda: +/- 2 celdas alrededor de la zona
MAX_SAMPLES = 4
STABLE = 18                 # con 2+ muestras: pixel "del testigo" si cambia menos de esto entre ellas
PID_MACRO = 60              # dedo de las macros (los botones tactiles usan 20+)
KEYCODE_BACK = 4


# ================================================================ imagen
def gray(img, w, h):
    """QImage -> lista de w*h grises (0-255)."""
    small = img.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_Grayscale8)
    bpl = small.bytesPerLine()
    raw = bytes(small.constBits().asarray(bpl * h))
    out = []
    for y in range(h):
        out.extend(raw[y * bpl:y * bpl + w])
    return out


def _px_rect(img, rect, margin_cells=0, size=None):
    """Zona normalizada (x0, y0, x1, y1) -> QRect en pixeles, agrandada margin_cells celdas por lado."""
    W, H = img.width(), img.height()
    x0, y0, x1, y1 = rect
    rw, rh = (x1 - x0) * W, (y1 - y0) * H
    mx = my = 0.0
    if margin_cells and size:
        mx, my = rw / size[0] * margin_cells, rh / size[1] * margin_cells
    return QRect(round(x0 * W - mx), round(y0 * H - my), max(4, round(rw + 2 * mx)), max(4, round(rh + 2 * my)))


def _crop(img, r):
    """Recorte que puede salirse de la imagen (lo de afuera queda negro)."""
    if QRect(0, 0, img.width(), img.height()).contains(r):
        return img.copy(r)
    out = QImage(r.width(), r.height(), QImage.Format.Format_RGB32)
    out.fill(0)
    from PyQt6.QtGui import QPainter
    p = QPainter(out)
    p.drawImage(-r.x(), -r.y(), img)
    p.end()
    return out


def sample(img, witness):
    """Muestra de un testigo: la zona exacta reducida a size (w, h) en gris."""
    w, h = witness["size"]
    return gray(_crop(img, _px_rect(img, witness["rect"])), w, h)


def search_grid(img, witness):
    """La zona + MARGIN celdas por lado, a la misma escala que la muestra."""
    w, h = witness["size"]
    r = _px_rect(img, witness["rect"], MARGIN, (w, h))
    return gray(_crop(img, r), w + 2 * MARGIN, h + 2 * MARGIN)


def highpass(vals, w, h):
    """Gris - promedio 3x3: deja los trazos (texto, bordes) y quita el fondo suave. Con el fondo 3D detras
    de la ruta de arriba, el gris solo fallaba cuando la camara del menu mostraba otra cosa."""
    out = [0.0] * (w * h)
    for y in range(h):
        y0, y1 = max(0, y - 1), min(h - 1, y + 1)
        for x in range(w):
            x0, x1 = max(0, x - 1), min(w - 1, x + 1)
            s, n = 0, 0
            for yy in range(y0, y1 + 1):
                row = yy * w
                for xx in range(x0, x1 + 1):
                    s += vals[row + xx]
                    n += 1
            out[y * w + x] = vals[y * w + x] - s / n
    return out


def prepare(vals, w, h, filt):
    return highpass(vals, w, h) if filt == "hp" else vals


def _prep(vals):
    n = len(vals)
    mean = sum(vals) / n
    t = [v - mean for v in vals]
    norm = math.sqrt(sum(map(operator.mul, t, t)))
    return [v / norm for v in t] if norm > 1e-6 else None


def _mask(samples, n):
    """Con 2+ muestras: pixeles que casi no cambian entre ellas (el testigo; el fondo se ignora)."""
    if len(samples) < 2:
        return None
    spread = []
    for i in range(n):
        vals = [s[i] for s in samples]
        m = sum(vals) / len(vals)
        spread.append(math.sqrt(sum((v - m) ** 2 for v in vals) / len(vals)))
    order = sorted(range(n), key=spread.__getitem__)
    keep = [i for i in order if spread[i] <= STABLE]
    lo, hi = int(n * 0.15), int(n * 0.80)
    if len(keep) < lo:
        keep = order[:lo]
    elif len(keep) > hi:
        keep = order[:hi]
    return sorted(keep)


def matchers(samples, size, filt=None):
    """Comparadores: cada muestra completa y, con 2+ muestras, el promedio solo en los pixeles estables."""
    w, h = size
    n = w * h
    samples = [s for s in samples if s and len(s) == n][:MAX_SAMPLES]
    prepped = [prepare(s, w, h, filt) for s in samples]
    out = [(None, p) for p in (_prep(s) for s in prepped) if p]
    idx = _mask(samples, n)
    if idx:
        p = _prep([sum(s[i] for s in prepped) / len(prepped) for i in idx])
        if p:
            out.insert(0, (idx, p))
    return out


def best_score(ms, grid, size):
    """Mejor NCC (-1..1) de los comparadores moviendo la zona +/- MARGIN celdas."""
    if not ms:
        return -1.0
    w, h = size
    gw = w + 2 * MARGIN
    rows = [grid[y * gw:(y + 1) * gw] for y in range(h + 2 * MARGIN)]
    best = -1.0
    for dy in range(2 * MARGIN + 1):
        block = rows[dy:dy + h]
        for dx in range(2 * MARGIN + 1):
            full = []
            for r in block:
                full.extend(r[dx:dx + w])
            for idx, tp in ms:
                p = full if idx is None else [full[i] for i in idx]
                n = len(p)
                s = sum(p)
                var = sum(map(operator.mul, p, p)) - s * s / n
                if var < 1e-3:
                    continue
                score = sum(map(operator.mul, tp, p)) / math.sqrt(var)
                if score > best:
                    best = score
    return best


class Recognizer:
    """Reconoce la pantalla actual con los testigos del perfil y las muestras guardadas."""

    def __init__(self, profile, samples):
        self.profile = profile
        self.ms = {}
        for sid, scr in profile["screens"].items():
            w = scr["witness"]
            ms = matchers(samples.get(sid) or [], w["size"], w.get("filter"))
            if ms:
                self.ms[sid] = ms

    def scores(self, img):
        out, grids = {}, {}
        for sid, ms in self.ms.items():
            w = self.profile["screens"][sid]["witness"]
            key = (tuple(w["rect"]), tuple(w["size"]), w.get("filter"))
            if key not in grids:                    # varias pantallas comparten la zona de la ruta
                gw, gh = w["size"][0] + 2 * MARGIN, w["size"][1] + 2 * MARGIN
                grids[key] = prepare(search_grid(img, w), gw, gh, w.get("filter"))
            out[sid] = best_score(ms, grids[key], w["size"])
        return out

    def identify(self, img):
        """(pantalla o None, puntaje, todos los puntajes). Necesita pasar el umbral y ganarle al segundo."""
        sc = self.scores(img)
        if not sc:
            return None, 0.0, sc
        ranked = sorted(sc.items(), key=lambda kv: kv[1], reverse=True)
        sid, best = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else -1.0
        thr = self.profile["screens"][sid].get("threshold", self.profile.get("threshold", 0.80))
        if best >= thr and best - second >= self.profile.get("min_gap", 0.04):
            return sid, best, sc
        return None, best, sc


# ================================================================ celular
def _run(cmd, timeout):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NO_WINDOW,
                           stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout or b"", (r.stderr or b"").decode(errors="ignore")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, b"", str(exc)


class MacroError(RuntimeError):
    pass


class Phone:
    """Captura, taps y Atras sobre el celular configurado en la pestaña Juego."""

    def __init__(self, sc, log=print):
        self.sc = dict(sc or {})
        self.adb = C.tool_path(self.sc, "adb")
        self.serial = C.effective_serial(self.sc)
        self.log = log
        self.client = None

    def _adb(self, *args):
        return [self.adb, *(["-s", self.serial] if self.serial else []), *args]

    def shot(self):
        code, out, err = _run(self._adb("exec-out", "screencap", "-p"), timeout=8)
        img = QImage()
        if code != 0 or not out or not img.loadFromData(out, "PNG"):
            raise MacroError("no pude capturar la pantalla" + (f": {err.strip()[:120]}" if err.strip() else
                                                               " (¿celular conectado?)"))
        if img.width() < img.height():
            raise MacroError("la captura salio en vertical: abre el juego (en horizontal) y reintenta")
        return img

    def _touch(self):
        if self.client is None or not self.client.alive:
            from touch import TouchClient, TouchError
            try:
                self.client = TouchClient(self.adb, C.tool_path(self.sc, "scrcpy"), self.serial)
            except (TouchError, OSError) as exc:
                raise MacroError(f"no pude conectar los toques: {exc}") from exc
            self.log(f"Toques de macro conectados ({self.client.w}x{self.client.h})")
        return self.client

    def tap(self, pos, jitter=0.006):
        """Tap en pos (0-1) con ruido: un punto al azar dentro de jitter (fraccion del alto)."""
        c = self._touch()
        ang, rad = random.uniform(0, 2 * math.pi), jitter * c.h * math.sqrt(random.random())
        x, y = pos[0] * c.w + rad * math.cos(ang), pos[1] * c.h + rad * math.sin(ang)
        c.down(PID_MACRO, x, y)
        time.sleep(random.uniform(0.05, 0.10))
        c.up(PID_MACRO, x, y)

    def back(self):
        c = self._touch()
        c.key(KEYCODE_BACK)

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None


# ================================================================ navegacion
def route(profile, start, goal):
    """Camino de toques (lista de aristas) de start a goal con BFS, o None."""
    if start == goal:
        return []
    nxt = {}
    for e in profile["edges"]:
        nxt.setdefault(e["from"], []).append(e)
    seen, q = {start: None}, deque([start])
    while q:
        cur = q.popleft()
        for e in nxt.get(cur, []):
            if e["to"] not in seen:
                seen[e["to"]] = e
                if e["to"] == goal:
                    path, s = [], goal
                    while seen[s] is not None:
                        path.append(seen[s])
                        s = seen[s]["from"]
                    return path[::-1]
                q.append(e["to"])
    return None


class Navigator:
    """Lleva el juego a una pantalla. Cada paso: capturar, reconocer, decidir, tocar y esperar el cambio."""
    MAX_STEPS = 12
    MAX_BACKS = 4
    WAIT_S = 3.5

    def __init__(self, profile, phone, recognizer, points, back_mode="android", log=print, on_shot=None,
                 stop=None, dry_run=False):
        self.p, self.phone, self.rec = profile, phone, recognizer
        self.points = points
        self.back_mode = back_mode
        self.log = log
        self.on_shot = on_shot or (lambda *_: None)
        self.stop = stop
        self.dry = dry_run

    def _stopped(self):
        return self.stop is not None and self.stop.is_set()

    def look(self):
        img = self.phone.shot()
        sid, score, scores = self.rec.identify(img)
        self.on_shot(img, sid, scores)
        return img, sid, score, scores

    def _label(self, sid):
        return self.p["screens"][sid]["label"] if sid else "desconocida"

    def _do(self, action, point=None):
        if action == "tap":
            pos = self.points[point]
            self.log(f"  toco '{point}' ({pos[0]:.3f}, {pos[1]:.3f})")
            if not self.dry:
                self.phone.tap(pos)
        elif self.back_mode == "tap":
            self.log("  Atras (toque en 'atras')")
            if not self.dry:
                self.phone.tap(self.points["atras"])
        else:
            self.log("  Atras (tecla de Android)")
            if not self.dry:
                self.phone.back()

    def _wait_change(self, before):
        """Espera a que la pantalla deje de ser 'before'. Regresa la nueva (o None si no cambio)."""
        time.sleep(random.uniform(0.25, 0.5))
        end = time.monotonic() + self.WAIT_S
        while time.monotonic() < end and not self._stopped():
            _img, sid, score, _sc = self.look()
            if sid != before:
                return sid, score
            time.sleep(random.uniform(0.15, 0.3))
        return before, None

    def go(self, goal):
        """True si llego. En modo simulacion solo dice que haria desde la pantalla actual."""
        self.log(f"Ir a: {self._label(goal)}" + ("  [simulacion: no toca el celular]" if self.dry else ""))
        backs = 0
        _img, cur, score, _sc = self.look()
        for _step in range(self.MAX_STEPS):
            if self._stopped():
                self.log("Detenido.")
                return False
            self.log(f"Pantalla: {self._label(cur)} ({score:.2f})")
            if cur == goal:
                self.log("Listo: ya estoy en la pantalla destino.")
                return True
            path = route(self.p, cur, goal) if cur else None
            if self.dry:
                if path:
                    self.log("Haria: " + " → ".join(f"toque '{e['point']}'" for e in path))
                elif cur and self.p["screens"][cur].get("no_back"):
                    self.log("No hay camino desde aqui y en esta pantalla no se usa Atras.")
                else:
                    self.log("Haria: Atras y volver a mirar.")
                return False
            if path:
                e = path[0]
                self._do("tap", e["point"])
                new, sc = self._wait_change(cur)
                if new == cur:
                    self.log("  la pantalla no cambio; reintento una vez")
                    self._do("tap", e["point"])
                    new, sc = self._wait_change(cur)
                    if new == cur:
                        self.log("Me atore: el toque no cambia la pantalla. Revisa el punto en la pestaña.")
                        return False
                cur, score = new, (sc if sc is not None else 0.0)
                continue
            if cur and self.p["screens"][cur].get("no_back"):
                self.log("No hay camino desde esta pantalla y aqui no se usa Atras (podria salir del juego).")
                return False
            if backs >= self.MAX_BACKS:
                self.log(f"Ya presione Atras {backs} veces sin reconocer nada; me detengo.")
                return False
            backs += 1
            self._do("back")
            cur, sc = self._wait_change(cur)
            score = sc if sc is not None else 0.0
        self.log("Demasiados pasos sin llegar; me detengo.")
        return False


# ================================================================ datos guardados
def load_data(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_data(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, separators=(",", ":"))
    os.replace(tmp, path)
