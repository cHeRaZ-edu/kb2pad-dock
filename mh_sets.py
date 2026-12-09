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
cuadricula sin tocar: la miniatura (color y bordes, sin las esquinas: retrato de quien la trae, pulgar,
rareza, elemento) se desliza por cada columna, porque tras un scroll las filas quedan a medias y arriba estan
"Recomendado" y el letrero "En posesion actualmente". Solo se toca donde se parece y se confirma con el
titulo, luego Equipar y "Equipado en". Si en lo visible no hay ninguna parecida, scroll y otra vez.

Limitacion conocida: si mejoraste la pieza (IV -> V) el titulo cambia y ya no coincide.
"""
import datetime
import operator
import random
import re
import shutil
import time

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage

import config as C
import macros as M

SETS_PATH = C.CONFIG_DIR / "mh_outlanders_sets.json"
PREVIEW_DIR = C.CONFIG_DIR / "mh_outlanders_sets"      # recortes para ver que se guardo
DEBUG_DIR = PREVIEW_DIR / "_depuracion"                 # capturas del ultimo Aplicar
SLOTS = [("arma", "Arma"), ("cabeza", "Cabeza"), ("pecho", "Pecho"), ("brazos", "Brazos"),
         ("cintura", "Cintura"), ("piernas", "Piernas")]
GUESS = {"arma": ("arma",), "cabeza": ("yelmo", "cabeza", "casco"), "pecho": ("cota", "pecho"),
         "brazos": ("braz",), "cintura": ("faja", "cintura", "cinto"), "piernas": ("greba", "pierna")}
LAYOUT_KEYS = [("title", "Titulo", "rect"), ("equipped", "'Equipado en…'", "rect"), ("grid", "Cuadricula", "rect"),
               ("equip", "Boton Equipar", "point")]

TITLE_THR = 0.90            # el mismo nombre da ~0.95+; otra pieza < 0.4 (con tus capturas)
EQUIPPED_THR = 0.80
THUMB_THR = 0.60            # miniatura: la correcta da ~0.77-0.91 (entre capturas), las demas < 0.65
SCREEN_WAIT = 0.7           # al entrar a la pantalla de pieza (animacion)
CELL_WAIT = 0.55            # tras tocar una celda, el panel cambia
MAX_SCROLLS = 14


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
# La cuadricula NO queda alineada despues de un scroll (y arriba estan "Recomendado" y el letrero
# "En posesion actualmente"), asi que no se comparan celdas fijas: la miniatura se desliza por cada
# columna, de arriba a abajo, y se toca donde aparezca.
TW, TH = 28, 32
INNER = 0.12                # parte interior de la celda: sin el marco ni el brillo de la seleccionada
SHIFT = 3                   # holgura horizontal (px de miniatura) por si la calibracion no es exacta
STEP = 2                    # paso vertical de la primera pasada


def _keep(x, y):
    fx, fy = (x + 0.5) / TW, (y + 0.5) / TH
    if fx < 0.27 and fy < 0.27:
        return False        # elemento (armas)
    if fx > 0.68 and fy < 0.32:
        return False        # retrato de quien la trae puesta
    if fx < 0.30 and fy > 0.72:
        return False        # pulgar
    if fx > 0.40 and fy > 0.77:
        return False        # rareza
    return True


MASK = [(x, y) for y in range(TH) for x in range(TW) if _keep(x, y)]


def _rgb(img, w, h):
    img = img.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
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


def template_from(cell_img):
    """Miniatura de una celda completa (QImage del paso de la cuadricula): solo su parte interior."""
    w, h = cell_img.width(), cell_img.height()
    inner = cell_img.copy(round(w * INNER), round(h * INNER), round(w * (1 - 2 * INNER)), round(h * (1 - 2 * INNER)))
    return {"rgb": [list(c) for c in _rgb(inner, TW, TH)], "inner": INNER}


def template(frame, cell):
    return template_from(M._crop(frame, M._px_rect(frame, cell)))


def piece_template(piece):
    """La guardada; si el set es de antes, se saca del recorte de vista previa (no hace falta re-guardar)."""
    if piece.get("tmpl"):
        return piece["tmpl"]
    path = (piece.get("preview") or {}).get("thumb")
    if path:
        img = QImage(path)
        if not img.isNull():
            return template_from(img)
    return None


def _tfeats(tm):
    ch = tm["rgb"]
    col, edge = [], []
    for c in ch:
        hp = M.highpass(c, TW, TH)
        for x, y in MASK:
            col.append(c[y * TW + x])
            edge.append(hp[y * TW + x])
    return M._prep(col), M._prep(edge)


def _dot(a, b):
    return sum(map(operator.mul, a, b))


def find_in_grid(frame, layout, tm, thr=None):
    """Busca la miniatura en la cuadricula visible, este como este el scroll.
    -> (encontradas [(score, [x, y] centro para tocar)], mejor score visto)"""
    thr = THUMB_THR if thr is None else thr
    tc, te = _tfeats(tm)
    if not tc or not te:
        return [], -1.0
    x0, y0, x1, y1 = layout["grid"]
    cols, rows = int(layout.get("cols", 3)), int(layout.get("rows", 3))
    pw, ph = (x1 - x0) / cols, (y1 - y0) / rows
    sx, sy = TW / (pw * (1 - 2 * INNER)), TH / (ph * (1 - 2 * INNER))
    mx = SHIFT / sx
    W, H = round((x1 - x0 + 2 * mx) * sx), round((y1 - y0) * sy)
    if H < TH:
        return [], -1.0
    sxa, sya = W / (x1 - x0 + 2 * mx), H / (y1 - y0)
    chans = _rgb(M._crop(frame, M._px_rect(frame, [x0 - mx, y0, x1 + mx, y1])), W, H)
    hps = [M.highpass(c, W, H) for c in chans]
    offs = [y * W + x for x, y in MASK]

    def at(xb, yb, edges=True):
        base = yb * W + xb
        qc = M._prep([c[base + o] for c in chans for o in offs])
        if not qc:
            return -1.0
        if not edges:
            return _dot(tc, qc)
        qe = M._prep([hp[base + o] for hp in hps for o in offs])
        return (_dot(tc, qc) + _dot(te, qe)) / 2 if qe else -1.0

    found, best = [], -1.0
    gap = 0.5 * ph * sya                                  # dos piezas no pueden estar mas cerca que esto
    for c in range(cols):
        xc = round((mx + c * pw + INNER * pw) * sxa)
        # 1a pasada: solo color (tolera estar corrido); 2a: color + bordes alrededor de los 3 mejores
        coarse = sorted(((at(xc, yb, False), yb) for yb in range(0, H - TH + 1, STEP)), reverse=True)
        peaks = []
        for _sc, yb in coarse:
            if len(peaks) >= 3:
                break
            if all(abs(yb - p) > gap for p in peaks):
                peaks.append(yb)
        for yp in peaks:
            sc, bx, by = max((at(xb, yb), xb, yb)
                             for yb in range(max(0, yp - STEP), min(H - TH, yp + STEP) + 1)
                             for xb in range(max(0, xc - SHIFT), min(W - TW, xc + SHIFT) + 1))
            best = max(best, sc)
            if sc >= thr:
                found.append((sc, [x0 - mx + (bx + TW / 2) / sxa, y0 + (by + TH / 2) / sya]))
    found.sort(key=lambda t: -t[0])
    return found, best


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
        cells = cell_rects(L, pad=0.0)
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
                           "tmpl": template(f, cells[sel]),
                           "preview": save_previews(name, f, L, cells[sel], key)}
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
        shutil.rmtree(DEBUG_DIR, ignore_errors=True)
        self.log(f"Aplicar '{name}' (busqueda deslizante; capturas de depuracion en {DEBUG_DIR})")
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
            t, e = score(f, piece["title"]), score(f, piece["equipped"])
            self._dbg(f, f"{key}_0_entrar")
            if t >= TITLE_THR and e >= EQUIPPED_THR:
                self.log(f"  {label}: ya la traes puesta ({t:.2f})")
                result.append(f"{label}: ✓ ya estaba")
                continue
            self.log(f"  {label}: titulo {t:.2f}, 'Equipado en' {e:.2f} -> la busco")
            ok, why = self._find_and_equip(label, piece, L, key)
            result.append(f"{label}: " + ("✓ equipada" if ok else f"✗ {why}"))
        self.log(f"Set '{name}': " + " · ".join(result))
        return result

    def _find_and_equip(self, label, piece, L, key="pieza"):
        """Busca la miniatura en la cuadricula sin tocar (deslizandola por cada columna, sirve aunque el scroll
        deje las filas a medias); solo se toca donde se parece y se confirma con el titulo. Si no esta, scroll."""
        tm = piece_template(piece)
        if not tm:
            return False, "set guardado con una version vieja: vuelve a guardarlo"
        tapped = 0
        for page in range(MAX_SCROLLS + 1):
            self._check()
            f = self.frames()
            area = M.gray(M._crop(f, M._px_rect(f, L["grid"])), 32, 32)
            self.status(f"{label}: revisando la cuadricula (pagina {page + 1})")
            hits, best = find_in_grid(f, L, tm)
            self._dbg(f, f"{key}_p{page + 1}")
            self.log(f"  {label}: pagina {page + 1}, {len(hits)} parecida(s), mejor {best:.2f}")
            for sc, pos in hits[:3]:
                self._check()
                tapped += 1
                self.status(f"{label}: se parece ({sc:.2f}), la reviso")
                self.touch.tap(pos, jitter=0.004)
                self._sleep(CELL_WAIT)
                ft = self.frames()
                t = score(ft, piece["title"])
                self._dbg(ft, f"{key}_p{page + 1}_toque{tapped}")
                if t < TITLE_THR:
                    self.log(f"    ({sc:.2f}) el titulo no coincide ({t:.2f})")
                    continue
                self.log(f"  {label}: encontrada (miniatura {sc:.2f}, titulo {t:.2f}); Equipar")
                self.touch.tap(L["equip"], jitter=0.004)
                self._sleep(0.9)
                fe = self.frames()
                e = score(fe, piece["equipped"])
                self._dbg(fe, f"{key}_equipar")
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

    def _dbg(self, img, name):
        """Captura de cada paso del ultimo Aplicar, para revisar por que no encontro una pieza."""
        try:
            DEBUG_DIR.mkdir(parents=True, exist_ok=True)
            if img.width() > 1280:
                img = img.scaledToWidth(1280, Qt.TransformationMode.SmoothTransformation)
            img.save(str(DEBUG_DIR / f"{name}.jpg"), "JPG", 85)
        except Exception:
            pass

    def _swipe(self, grid):
        x0, y0, x1, y1 = grid
        cx = (x0 + x1) / 2
        # 55% de la cuadricula (~1.6 filas): asi toda pieza queda completa en alguna pagina
        a, b = [cx, y0 + (y1 - y0) * 0.80], [cx, y0 + (y1 - y0) * 0.25]
        self.touch.down(a)
        for k in range(1, 16):
            t = k / 15
            self.touch.move([a[0], a[1] + (b[1] - a[1]) * t])
            time.sleep(0.03)
        time.sleep(0.25)                                # sostener: que no quede inercia
        self.touch.up(b)
