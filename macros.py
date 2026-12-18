"""
kb2pad macros - reconocer en que pantalla del juego estas (experimental).

Testigos: cada pantalla tiene una zona que la distingue (la ruta "Aventurero/Equipamiento" de arriba a la
izquierda, el boton del menu en la aldea...). Se captura esa zona con el juego en esa pantalla (1 a 4
muestras, mejor con fondos distintos) y despues se compara con correlacion normalizada (NCC), igual que
vision.py pero con rectangulos, sin numpy y con un filtro de bordes opcional ("hp") para que el fondo 3D
detras del texto no estorbe.

Lo usan routes.py (las rutas) y routes_overlay.py (el editor sobre el juego).
"""
import json
import math
import operator
import os
import subprocess

from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QImage

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
MARGIN = 2                  # busqueda: +/- 2 celdas alrededor de la zona
MAX_SAMPLES = 4
STABLE = 18                 # con 2+ muestras: pixel "del testigo" si cambia menos de esto entre ellas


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
            w = scr.get("witness")
            if not w:
                continue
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

    def _thr(self, sid):
        return self.profile["screens"][sid].get("threshold", self.profile.get("threshold", 0.80))

    def ties(self, sc):
        """Pantallas que pasan el umbral y quedan a menos de min_gap de la primera (empatadas)."""
        if not sc:
            return []
        gap = self.profile.get("min_gap", 0.04)
        best = max(sc.values())
        return sorted((s for s, v in sc.items() if v >= self._thr(s) and best - v < gap),
                      key=lambda s: sc[s], reverse=True)

    def identify(self, img, prefer=()):
        """(pantalla o None, puntaje, todos los puntajes). Necesita pasar el umbral y ganarle al segundo.
        prefer: pantallas esperadas (el destino de un tap, la ultima reconocida). Si dos testigos se parecen
        y empatan (los dos 0.99), gana la esperada en vez de quedar "desconocida"."""
        sc = self.scores(img)
        sid, score = self.decide(sc, prefer)
        return sid, score, sc

    def decide(self, sc, prefer=()):
        if not sc:
            return None, 0.0
        ranked = sorted(sc.items(), key=lambda kv: kv[1], reverse=True)
        sid, best = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else -1.0
        if best >= self._thr(sid) and best - second >= self.profile.get("min_gap", 0.04):
            return sid, best
        tied = self.ties(sc)
        for p in prefer or ():
            if p in tied:
                return p, sc[p]
        return None, best


# ================================================================ captura
def _run(cmd, timeout):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NO_WINDOW,
                           stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout or b"", (r.stderr or b"").decode(errors="ignore")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, b"", str(exc)


class MacroError(RuntimeError):
    pass


def screencap(adb, serial):
    """Captura del celular con adb (~0.3-0.8 s). Lanza MacroError si no se puede."""
    code, out, err = _run([adb, *(["-s", serial] if serial else []), "exec-out", "screencap", "-p"], timeout=8)
    img = QImage()
    if code != 0 or not out or not img.loadFromData(out, "PNG"):
        raise MacroError("no pude capturar la pantalla" + (f": {err.strip()[:120]}" if err.strip() else
                                                           " (¿celular conectado?)"))
    return img


def uniform(img):
    """True si la imagen es casi de un solo color (captura negra o vacia)."""
    g = gray(img, 16, 16)
    return max(g) - min(g) < 4


def witness_size(img, rect, long_side=128, area=2600):
    """Tamaño de la muestra para una zona: lado largo <= long_side y a lo mucho ~area pixeles (minimo 8).
    Una franja de texto queda ~128x20; un icono cuadrado ~50x50 (comparar es Python puro)."""
    pw = max(1.0, (rect[2] - rect[0]) * img.width())
    ph = max(1.0, (rect[3] - rect[1]) * img.height())
    s = min(1.0, long_side / max(pw, ph), (area / (pw * ph)) ** 0.5)
    return [max(8, round(pw * s)), max(8, round(ph * s))]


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
