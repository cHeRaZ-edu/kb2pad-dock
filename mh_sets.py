"""
Sets de MH Outlanders (experimental): arma + 5 armaduras del aventurero que este seleccionado.

Sin OCR: el nombre de la pieza siempre sale en el mismo lugar y con la misma letra (el titulo del panel
derecho, "Cota de rathalos IV"), asi que se compara como imagen, igual que los testigos de las rutas.

Pantalla de pieza (las 6 tienen el mismo diseño), se calibra una vez en el overlay:
  title     el nombre de la pieza seleccionada (panel derecho)
  equipped  la linea "Equipado en <aventurero>." (solo sale si la seleccionada la trae puesta)
  grid      las celdas visibles de "En posesion actualmente" (cols x rows)
  equip     el boton Equipar (punto)

Guardar: por cada pieza, ruta a su pantalla; al entrar el panel ya muestra la equipada. Se guardan su
titulo, su linea "Equipado en" y la miniatura de la primera celda (la equipada sale primero).
Aplicar: por cada pieza, ruta a su pantalla. Si el titulo ya coincide, se deja. Si no, se escanea toda la
cuadricula sin tocar (miniatura en color y bordes, sin las esquinas: retrato de quien la trae, pulgar,
rareza, elemento); solo se toca la celda parecida y se confirma con el titulo, luego Equipar y "Equipado en".
Si en lo visible no hay ninguna parecida, scroll y otra vez.

Limitacion conocida: si mejoraste la pieza (IV -> V) el titulo cambia y ya no coincide.
"""
import datetime
import random
import re
import shutil
import time

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage

import config as C
import macros as M

SETS_PATH = C.CONFIG_DIR / "mh_outlanders_sets.json"
PREVIEW_DIR = C.CONFIG_DIR / "mh_outlanders_sets"      # recortes para ver que se guardo (no se usan para comparar)
SLOTS = [("arma", "Arma"), ("cabeza", "Cabeza"), ("pecho", "Pecho"), ("brazos", "Brazos"),
         ("cintura", "Cintura"), ("piernas", "Piernas")]
GUESS = {"arma": ("arma",), "cabeza": ("yelmo", "cabeza", "casco"), "pecho": ("cota", "pecho"),
         "brazos": ("braz",), "cintura": ("faja", "cintura", "cinto"), "piernas": ("greba", "pierna")}
LAYOUT_KEYS = [("title", "Titulo", "rect"), ("equipped", "'Equipado en…'", "rect"), ("grid", "Cuadricula", "rect"),
               ("equip", "Boton Equipar", "point")]

TITLE_THR = 0.90            # el mismo nombre da ~0.95+; otra pieza < 0.4 (con tus capturas)
EQUIPPED_THR = 0.80
THUMB_THR = 0.60            # miniatura: la correcta da ~0.75-0.85, las demas ~0.4-0.65
SCREEN_WAIT = 0.7           # al entrar a la pantalla de pieza (animacion)
CELL_WAIT = 0.55            # tras tocar una celda, el panel cambia
MAX_SCROLLS = 8


class SetError(RuntimeError):
    pass


# ================================================================ datos
def load(path=SETS_PATH):
    data = M.load_data(path)
    data.setdefault("layout", {})
    data["layout"].setdefault("cols", 3)
    data["layout"].setdefault("rows", 3)
    data.setdefault("slots", {})
    data.setdefault("sets", {})
    return data


def update(fn, path=SETS_PATH):
    """Lee, modifica y guarda (la GUI y el overlay escriben el mismo archivo, cada uno sus claves)."""
    data = load(path)
    fn(data)
    M.save_data(path, data)
    return data


def guess_slots(paths):
    """Adivina que ruta es cada pieza por su nombre (/arma, /yelmo, /cota...)."""
    out = {}
    for slot, words in GUESS.items():
        for p in paths:
            last = p.rstrip("/").rsplit("/", 1)[-1].lower()
            if any(w in last for w in words):
                out[slot] = p
                break
    return out


def preview_dir(name):
    safe = re.sub(r"[^\w\- ]", "_", name).strip() or "set"
    return PREVIEW_DIR / safe


def save_previews(name, frame, layout, cell, key):
    """Recortes en color de la pieza: su miniatura y su nombre, para mostrarlos en la pestaña."""
    d = preview_dir(name)
    d.mkdir(parents=True, exist_ok=True)
    out = {}
    for what, rect, h in (("thumb", cell, 96), ("title", layout["title"], 36)):
        img = M._crop(frame, M._px_rect(frame, rect))
        img = img.scaledToHeight(h, Qt.TransformationMode.SmoothTransformation)
        path = d / f"{key}_{what}.png"
        if img.save(str(path), "PNG"):
            out[what] = str(path)
    return out


def delete_previews(name):
    shutil.rmtree(preview_dir(name), ignore_errors=True)


def layout_missing(data):
    return [label for key, label, _kind in LAYOUT_KEYS if not data["layout"].get(key)]


def cell_rects(layout, pad=0.06):
    """Rectangulos de las celdas visibles (pad: un poco hacia adentro, sin el marco)."""
    x0, y0, x1, y1 = layout["grid"]
    cols, rows = int(layout.get("cols", 3)), int(layout.get("rows", 3))
    w, h = (x1 - x0) / cols, (y1 - y0) / rows
    return [[x0 + c * w + w * pad, y0 + r * h + h * pad, x0 + (c + 1) * w - w * pad, y0 + (r + 1) * h - h * pad]
            for r in range(rows) for c in range(cols)]


def center(rect):
    return [(rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2]


# ================================================================ comparar
def grab(frame, rect, filt="hp"):
    """Muestra de una zona (como un testigo de una muestra)."""
    w = {"rect": list(rect), "size": M.witness_size(frame, rect), "filter": filt}
    w["samples"] = [M.sample(frame, w)]
    return w


def score(frame, w):
    """NCC de la zona guardada contra la misma zona del frame (con su margen de busqueda)."""
    ms = M.matchers(w["samples"], w["size"], w.get("filter"))
    gw, gh = w["size"][0] + 2 * M.MARGIN, w["size"][1] + 2 * M.MARGIN
    return M.best_score(ms, M.prepare(M.search_grid(frame, w), gw, gh, w.get("filter")), w["size"])


# ---------- miniaturas: solo el dibujo de la pieza, en color, sin las esquinas
TW, TH = 28, 32
SHIFT = 2                   # tolera que la celda este corrida +/- 2 pixeles de la miniatura


def _keep(x, y):
    fx, fy = (x + 0.5) / TW, (y + 0.5) / TH
    if fx < 0.30 and fy < 0.30:
        return False        # elemento (armas)
    if fx > 0.66 and fy < 0.34:
        return False        # retrato de quien la trae puesta
    if fx < 0.34 and fy > 0.70:
        return False        # pulgar
    if fx > 0.42 and fy > 0.74:
        return False        # rareza
    return True


MASK = [(x, y) for y in range(TH) for x in range(TW) if _keep(x, y)]


def _channels(frame, rect, w, h):
    img = M._crop(frame, M._px_rect(frame, rect)).scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                                                          Qt.TransformationMode.SmoothTransformation)
    img = img.convertToFormat(QImage.Format.Format_RGB888)
    bpl = img.bytesPerLine()
    raw = bytes(img.constBits().asarray(bpl * h))
    ch = ([], [], [])
    for y in range(h):
        row = raw[y * bpl:y * bpl + 3 * w]
        ch[0].extend(row[0::3])
        ch[1].extend(row[1::3])
        ch[2].extend(row[2::3])
    return ch


def _feats(ch, w, h, dx=0, dy=0):
    """(color, bordes) de la zona sin esquinas, desplazada dx, dy dentro de una zona mas grande."""
    col, edge = [], []
    hps = [M.highpass(c, w, h) for c in ch]
    for c, hp in zip(ch, hps):
        for x, y in MASK:
            i = (y + dy) * w + (x + dx)
            col.append(c[i])
            edge.append(hp[i])
    return col, edge


def thumb(frame, rect):
    """Miniatura guardada de una pieza (exacta, sin margen)."""
    col, edge = _feats(_channels(frame, rect, TW, TH), TW, TH)
    return {"col": col, "edge": edge}


def cell_score(frame, rect, saved):
    """Parecido (-1..1) de una celda con la miniatura guardada: color + bordes, buscando +/- SHIFT."""
    x0, y0, x1, y1 = rect
    cw, ch_ = (x1 - x0) / TW, (y1 - y0) / TH
    big = [x0 - SHIFT * cw, y0 - SHIFT * ch_, x1 + SHIFT * cw, y1 + SHIFT * ch_]
    w, h = TW + 2 * SHIFT, TH + 2 * SHIFT
    chans = _channels(frame, big, w, h)
    hps = [M.highpass(c, w, h) for c in chans]
    pc, pe = M._prep(saved["col"]), M._prep(saved["edge"])
    if not pc or not pe:
        return -1.0
    best = -1.0
    for dy in range(2 * SHIFT + 1):
        for dx in range(2 * SHIFT + 1):
            col, edge = [], []
            for c, hp in zip(chans, hps):
                for x, y in MASK:
                    i = (y + dy) * w + (x + dx)
                    col.append(c[i])
                    edge.append(hp[i])
            qc, qe = M._prep(col), M._prep(edge)
            if not qc or not qe:
                continue
            sc = (sum(a * b for a, b in zip(pc, qc)) + sum(a * b for a, b in zip(pe, qe))) / 2
            best = max(best, sc)
    return best


def selected_cell(frame, layout):
    """La celda con el borde amarillo (la seleccionada al entrar = la equipada). Si no se distingue,
    la primera (el juego pone la equipada primero)."""
    vals = []
    for rect in cell_rects(layout, pad=0.0):
        img = M._crop(frame, M._px_rect(frame, rect)).scaled(40, 46).convertToFormat(QImage.Format.Format_RGB888)
        bpl = img.bytesPerLine()
        raw = bytes(img.constBits().asarray(bpl * 46))
        tot = n = 0
        for y in range(46):
            for x in range(40):
                if 3 <= x < 37 and 3 <= y < 43:
                    continue
                r, g, b = raw[y * bpl + 3 * x:y * bpl + 3 * x + 3]
                tot += (r + g) / 2 - b + 0.3 * (r + g + b) / 3
                n += 1
        vals.append(tot / n)
    best = max(range(len(vals)), key=vals.__getitem__)
    rest = sorted(vals, reverse=True)[1] if len(vals) > 1 else 0
    return best if vals[best] - rest >= 12 else 0


def same_area(a, b):
    """¿La cuadricula no cambio? (fin del scroll)"""
    return sum(abs(x - y) for x, y in zip(a, b)) / max(1, len(a)) < 3.0


# ================================================================ trabajo
class SetJob:
    """Guarda o aplica un set. Corre en un hilo del overlay.

    frames()          -> QImage del juego
    touch             -> tap(pos, jitter), down(pos), move(pos), up(pos)
    navigate(ruta)    -> True si llego (usa el Runner de rutas)
    log(str), status(str), stop (threading.Event)
    """

    def __init__(self, frames, touch, navigate, log, status, stop, path=SETS_PATH):
        self.frames, self.touch, self.navigate = frames, touch, navigate
        self.log, self.status, self.stop = log, status, stop
        self.path = path

    def _check(self):
        if self.stop.is_set():
            raise SetError("detenido")

    def _sleep(self, s):
        time.sleep(s + random.uniform(0, 0.15))
        self._check()

    def _prepare(self, data):
        miss = layout_missing(data)
        if miss:
            raise SetError("falta calibrar la pantalla de pieza en el overlay (modo edicion): " + ", ".join(miss))
        slots = [(k, lbl, data["slots"].get(k)) for k, lbl in SLOTS]
        if not any(r for _k, _l, r in slots):
            raise SetError("ninguna pieza tiene ruta: elige las rutas en la pestaña MH Outlanders > Sets")
        return slots

    def _goto(self, slot_label, route):
        self.status(f"{slot_label}: yendo a {route}")
        if not self.navigate(route):
            raise SetError(f"no llegue a {route}")
        self._sleep(SCREEN_WAIT)

    # ---------- guardar
    def save(self, name):
        data = load(self.path)
        slots = self._prepare(data)
        L = data["layout"]
        cells = cell_rects(L)
        pieces = {}
        overview = self._capture_overview(name, slots)
        for key, label, route in slots:
            self._check()
            if not route:
                self.log(f"  {label}: sin ruta, no se guarda")
                continue
            self._goto(label, route)
            f = self.frames()
            sel = selected_cell(f, L)
            pieces[key] = {"title": grab(f, L["title"]), "equipped": grab(f, L["equipped"]),
                           "thumb2": thumb(f, cells[sel]),
                           "preview": save_previews(name, f, L, cell_rects(L, pad=0.0)[sel], key)}
            self.log(f"  {label}: guardada (miniatura de la celda {sel + 1})")
        if not pieces:
            raise SetError("no se guardo ninguna pieza")

        def put(d):
            d["sets"][name] = {"pieces": pieces, "saved": datetime.datetime.now().isoformat(timespec="minutes"),
                               "overview": overview}
        update(put, self.path)
        self.log(f"Set '{name}' guardado ({len(pieces)} piezas).")

    def _capture_overview(self, name, slots):
        """Captura completa de la pantalla de equipamiento (las 6 piezas con nombre, rareza y efectos del set):
        la vista previa del set y, mas adelante, lo que se puede leer con OCR."""
        route = next((r for _k, _l, r in slots if r), None)
        parent = route.rstrip("/").rsplit("/", 1)[0] if route else ""
        if not parent:
            return ""
        try:
            self._goto("Equipamiento", parent)
        except SetError as exc:
            self.log(f"  (sin captura de equipamiento: {exc})")
            return ""
        d = preview_dir(name)
        d.mkdir(parents=True, exist_ok=True)
        path = d / "equipamiento.png"
        img = self.frames()
        if img.width() > 1600:
            img = img.scaledToWidth(1600, Qt.TransformationMode.SmoothTransformation)
        if img.save(str(path), "PNG"):
            self.log("  Equipamiento: captura guardada")
            return str(path)
        return ""

    # ---------- aplicar
    def apply(self, name):
        data = load(self.path)
        slots = self._prepare(data)
        st = data["sets"].get(name)
        if not st:
            raise SetError(f"no existe el set '{name}'")
        L = data["layout"]
        result = []
        for key, label, route in slots:
            self._check()
            piece = st["pieces"].get(key)
            if not piece:
                continue
            if not route:
                result.append(f"{label}: sin ruta")
                continue
            self._goto(label, route)
            f = self.frames()
            t = score(f, piece["title"])
            if t >= TITLE_THR and score(f, piece["equipped"]) >= EQUIPPED_THR:
                self.log(f"  {label}: ya la traes puesta ({t:.2f})")
                result.append(f"{label}: ✓ ya estaba")
                continue
            ok, why = self._find_and_equip(label, piece, L)
            result.append(f"{label}: " + ("✓ equipada" if ok else f"✗ {why}"))
        self.log(f"Set '{name}': " + " · ".join(result))
        return result

    def _find_and_equip(self, label, piece, L):
        """Escanea la cuadricula sin tocar: solo se toca la celda que se parece a la miniatura y se confirma
        con el titulo. Si en lo visible no hay ninguna parecida, scroll."""
        if "thumb2" not in piece:
            return False, "set guardado con una version vieja: vuelve a guardarlo"
        cells = cell_rects(L)
        tapped = 0
        for page in range(MAX_SCROLLS + 1):
            self._check()
            f = self.frames()
            area = M.gray(M._crop(f, M._px_rect(f, L["grid"])), 32, 32)
            self.status(f"{label}: revisando la cuadricula (pagina {page + 1})")
            scores = [cell_score(f, c, piece["thumb2"]) for c in cells]
            order = sorted(range(len(cells)), key=scores.__getitem__, reverse=True)
            self.log(f"  {label}: pagina {page + 1}, mejor celda {order[0] + 1} ({scores[order[0]]:.2f})")
            for i in [i for i in order if scores[i] >= THUMB_THR][:3]:
                self._check()
                tapped += 1
                self.status(f"{label}: celda {i + 1} se parece ({scores[i]:.2f}), la reviso")
                self.touch.tap(center(cells[i]), jitter=0.004)
                self._sleep(CELL_WAIT)
                t = score(self.frames(), piece["title"])
                if t < TITLE_THR:
                    self.log(f"    celda {i + 1}: el titulo no coincide ({t:.2f})")
                    continue
                self.log(f"  {label}: es la celda {i + 1} (titulo {t:.2f}); Equipar")
                self.touch.tap(L["equip"], jitter=0.004)
                self._sleep(0.9)
                e = score(self.frames(), piece["equipped"])
                if e >= EQUIPPED_THR:
                    return True, ""
                return False, f"toque Equipar pero no veo 'Equipado en' ({e:.2f})"
            # nada parecido en lo visible: scroll hacia abajo (arrastre lento, sin inercia)
            self.status(f"{label}: scroll ({page + 1})")
            self._swipe(L["grid"])
            self._sleep(0.5)
            f2 = self.frames()
            if same_area(area, M.gray(M._crop(f2, M._px_rect(f2, L["grid"])), 32, 32)):
                break                                   # ya no se mueve: fin del inventario
        return False, f"no la encontre ({page + 1} paginas, {tapped} revisadas)"

    def _swipe(self, grid):
        x0, y0, x1, y1 = grid
        cx = (x0 + x1) / 2
        a, b = [cx, y0 + (y1 - y0) * 0.85], [cx, y0 + (y1 - y0) * 0.20]
        self.touch.down(a)
        for k in range(1, 16):
            t = k / 15
            self.touch.move([a[0], a[1] + (b[1] - a[1]) * t])
            time.sleep(0.03)
        time.sleep(0.25)                                # sostener: que no quede inercia
        self.touch.up(b)
