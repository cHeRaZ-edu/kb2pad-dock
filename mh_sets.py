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

TITLE_THR = 0.80            # el mismo nombre da ~0.94-0.97; otra pieza < 0.4 (con tus capturas)
EQUIPPED_THR = 0.80
VERIFY_THR = 0.80           # icono en Equipamiento: el mismo da ~0.97-1.0, otro < 0.4
THUMB_THR = 0.60            # miniatura: la correcta da ~0.77-0.91 (entre capturas), las demas < 0.65
POSE_WAIT = 2.5            # captura de Equipamiento al guardar: que el personaje ya haya posado
SCREEN_WAIT = 0.7           # al entrar a la pantalla de pieza (animacion)
CELL_WAIT = 0.4             # tras tocar una celda, el panel cambia (luego se espera al titulo)
TITLE_WAIT = 3.0            # maximo para que el titulo / 'Equipado en' aparezca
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


def _slide(frame, layout, feats, nw, nh, mask, win_w, win_h, xoff, thr, shift=SHIFT):
    """Desliza una plantilla (nw x nh px, ventana de win_w x win_h en fracciones del frame, a xoff del borde
    izquierdo de cada columna) de arriba a abajo por cada columna de la cuadricula.
    -> (encontradas [(score, [x, y] centro para tocar)], mejor score visto)"""
    tc, te = feats
    if not tc or not te:
        return [], -1.0
    x0, y0, x1, y1 = layout["grid"]
    cols, rows = int(layout.get("cols", 3)), int(layout.get("rows", 3))
    pw, ph = (x1 - x0) / cols, (y1 - y0) / rows
    sx, sy = nw / win_w, nh / win_h
    mx = shift / sx
    W, H = round((x1 - x0 + 2 * mx) * sx), round((y1 - y0) * sy)
    if H < nh or W < nw:
        return [], -1.0
    sxa, sya = W / (x1 - x0 + 2 * mx), H / (y1 - y0)
    chans = _rgb(M._crop(frame, M._px_rect(frame, [x0 - mx, y0, x1 + mx, y1])), W, H)
    hps = [M.highpass(c, W, H) for c in chans]
    offs = [y * W + x for x, y in mask]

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
        xc = min(W - nw, max(0, round((mx + c * pw + xoff) * sxa)))
        # 1a pasada: solo color (tolera estar corrido); 2a: color + bordes alrededor de los 3 mejores
        coarse = sorted(((at(xc, yb, False), yb) for yb in range(0, H - nh + 1, STEP)), reverse=True)
        peaks = []
        for _sc, yb in coarse:
            if len(peaks) >= 3:
                break
            if all(abs(yb - p) > gap for p in peaks):
                peaks.append(yb)
        for yp in peaks:
            sc, bx, by = max((at(xb, yb), xb, yb)
                             for yb in range(max(0, yp - STEP), min(H - nh, yp + STEP) + 1)
                             for xb in range(max(0, xc - shift), min(W - nw, xc + shift) + 1))
            best = max(best, sc)
            if sc >= thr:
                found.append((sc, [x0 - mx + (bx + nw / 2) / sxa, y0 + (by + nh / 2) / sya]))
    found.sort(key=lambda t: -t[0])
    return found, best


def find_in_grid(frame, layout, tm, thr=None):
    """Busca la miniatura (de la pantalla de pieza) en la cuadricula visible, este como este el scroll."""
    x0, y0, x1, y1 = layout["grid"]
    pw = (x1 - x0) / int(layout.get("cols", 3))
    ph = (y1 - y0) / int(layout.get("rows", 3))
    return _slide(frame, layout, _tfeats(tm), TW, TH, MASK, pw * (1 - 2 * INNER), ph * (1 - 2 * INNER),
                  INNER * pw, THUMB_THR if thr is None else thr)


# ---------- iconos de la pantalla de Equipamiento (las 6 piezas en una sola captura)
# El dibujo es el mismo que en la cuadricula pero mas chico y sin pulgar ni numero (van abajo, fuera del
# icono). En la cuadricula el icono mide icon_k x el ancho de la celda (fijo por celular): se mide solo al
# guardar, comparando con la pieza seleccionada de cada pantalla.
IN = 24                     # icono comparado a 24x24
ICON_PAD = 0.12             # sin el marco del icono
ICON_THR = 0.62
ICON_KS = [round(0.50 + 0.01 * i, 2) for i in range(41)]     # 0.50 .. 0.90 (0.02 de error ya baja mucho)


def _ikeep(x, y):
    fx, fy = (x + 0.5) / IN, (y + 0.5) / IN
    if fx < 0.25 and fy < 0.25:
        return False        # elemento (armas)
    if fx > 0.70 and fy < 0.30:
        return False        # retrato de quien la trae puesta (en la cuadricula)
    if fx > 0.75 and fy > 0.75:
        return False        # esquina del marco
    return True


IMASK = [(x, y) for y in range(IN) for x in range(IN) if _ikeep(x, y)]
OVERVIEW_KEYS = [("icon_arma", "Icono del arma", "rect"), ("icons", "Iconos de armadura", "rect")]


def summary(what, name, out, error=None):
    """Resumen corto para la notificacion: {"ok", "title", "body"}."""
    if error:
        verb = "guardar" if what == "set_save" else "aplicar"
        return {"ok": False, "title": f"No se pudo {verb} '{name}'", "body": str(error)}
    if what == "set_save":
        return {"ok": True, "title": f"Set '{name}' guardado", "body": f"{out} piezas"}
    out = list(out or [])
    ver = next((r for r in out if r.startswith("verificacion")), "")
    pieces = [r for r in out if not r.startswith("verificacion")]
    fails = [r.split(":")[0] for r in pieces if "✗" in r]
    ok = not fails
    if ver:
        a, _, b = ver.rsplit(" ", 1)[-1].partition("/")
        ok = ok and a == b
    body = (ver.replace("verificacion en Equipamiento", "Verificado") if ver else
            f"{len(pieces) - len(fails)}/{len(pieces)} piezas")
    if fails:
        body += " · fallo: " + ", ".join(fails)
    return {"ok": ok, "title": f"Set '{name}' " + ("aplicado" if ok else "aplicado con errores"), "body": body}


def overview_missing(data):
    return [label for key, label, _kind in OVERVIEW_KEYS if not data["layout"].get(key)]


def icon_rects(layout, aspect):
    """Rectangulos de los 6 iconos en Equipamiento. 'icons' va del borde de arriba del yelmo al de abajo
    de las grebas; cada icono es cuadrado (aspect = ancho/alto del frame en pixeles)."""
    out = {}
    if layout.get("icon_arma"):
        out["arma"] = list(layout["icon_arma"])
    if layout.get("icons"):
        x0, y0, x1, y1 = layout["icons"]
        ih = (x1 - x0) * aspect
        step = max(0.0, (y1 - y0 - ih) / 4)
        for i, key in enumerate(("cabeza", "pecho", "brazos", "cintura", "piernas")):
            out[key] = [x0, y0 + i * step, x1, y0 + i * step + ih]
    return out


def icon_template(frame, rect):
    img = M._crop(frame, M._px_rect(frame, rect))
    w, h = img.width(), img.height()
    img = img.copy(round(w * ICON_PAD), round(h * ICON_PAD), round(w * (1 - 2 * ICON_PAD)),
                   round(h * (1 - 2 * ICON_PAD)))
    return {"rgb": [list(c) for c in _rgb(img, IN, IN)]}


def _ifeats(tm):
    col, edge = [], []
    for c in tm["rgb"]:
        hp = M.highpass(c, IN, IN)
        for x, y in IMASK:
            col.append(c[y * IN + x])
            edge.append(hp[y * IN + x])
    return M._prep(col), M._prep(edge)


def _icon_win(frame, layout, k):
    x0, _y0, x1, _y1 = layout["grid"]
    pw = (x1 - x0) / int(layout.get("cols", 3))
    ww = k * pw
    return ww, ww * frame.width() / max(1, frame.height()), (pw - ww) / 2


def find_icon(frame, layout, tm, k, thr=None):
    """Busca el icono de Equipamiento en la cuadricula visible (tamaño icon_k)."""
    ww, wh, xoff = _icon_win(frame, layout, k)
    return _slide(frame, layout, _ifeats(tm), IN, IN, IMASK, ww, wh, xoff,
                  ICON_THR if thr is None else thr, shift=4)


def find_icon_near(frame, layout, tm, k, thr=None):
    """find_icon con el tamaño medido y uno arriba y uno abajo."""
    found, best = [], -1.0
    for kk in (k - 0.01, k, k + 0.01):
        h, b = find_icon(frame, layout, tm, kk, thr)
        found += h
        best = max(best, b)
    return merge_hits(found, layout), best


def merge_hits(hits, layout):
    """Junta candidatos de varias busquedas: dos a menos de media celda son la misma pieza."""
    x0, y0, x1, y1 = layout["grid"]
    pw = (x1 - x0) / int(layout.get("cols", 3))
    ph = (y1 - y0) / int(layout.get("rows", 3))
    out = []
    for sc, p in sorted(hits, key=lambda t: -t[0]):
        if all(abs(p[0] - q[0]) > pw / 2 or abs(p[1] - q[1]) > ph / 2 for _s, q in out):
            out.append((sc, p))
    return out


def icon_k_in_cell(frame, layout, cell_index, tm):
    """¿De que tamaño sale el icono en la cuadricula? Prueba tamaños en la celda donde se sabe que esta
    (la seleccionada al guardar). -> (k, score)"""
    x0, y0, x1, y1 = layout["grid"]
    cols, rows = int(layout.get("cols", 3)), int(layout.get("rows", 3))
    pw, ph = (x1 - x0) / cols, (y1 - y0) / rows
    r, c = divmod(cell_index, cols)
    one = dict(layout, grid=[x0 + c * pw, y0 + r * ph, x0 + (c + 1) * pw, y0 + (r + 1) * ph], cols=1, rows=1)
    best = (-1.0, None)
    for k in ICON_KS:
        _hits, sc = find_icon(frame, one, tm, k, thr=2.0)
        if sc > best[0]:
            best = (sc, k)
    return best[1], best[0]


def icon_score(frame, rect, tm):
    """El icono que esta ahora en Equipamiento vs el guardado (misma pantalla, +/- 2 px)."""
    x0, y0, x1, y1 = rect
    w, h = x1 - x0, y1 - y0
    m = 2.0 / IN
    big = [x0 + w * (ICON_PAD - m * (1 - 2 * ICON_PAD)), y0 + h * (ICON_PAD - m * (1 - 2 * ICON_PAD)),
           x1 - w * (ICON_PAD - m * (1 - 2 * ICON_PAD)), y1 - h * (ICON_PAD - m * (1 - 2 * ICON_PAD))]
    n = IN + 4
    chans = _rgb(M._crop(frame, M._px_rect(frame, big)), n, n)
    hps = [M.highpass(c, n, n) for c in chans]
    tc, te = _ifeats(tm)
    best = -1.0
    for dy in range(5):
        for dx in range(5):
            offs = [(y + dy) * n + x + dx for x, y in IMASK]
            qc = M._prep([c[o] for c in chans for o in offs])
            qe = M._prep([hp[o] for hp in hps for o in offs])
            if qc and qe and tc and te:
                best = max(best, (_dot(tc, qc) + _dot(te, qe)) / 2)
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
        cells = cell_rects(L, pad=0.0)
        pieces = {}
        overview, icons = self._capture_overview(name, slots, L)
        ks = []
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
            msg = f"  {label}: guardada (miniatura de la celda {sel + 1})"
            if key in icons:
                pieces[key]["icon"] = icons[key]
                k, sc = icon_k_in_cell(f, L, sel, icons[key])
                msg += f"; icono de Equipamiento en la celda: {sc:.2f} (tamaño {k})"
                if k and sc >= 0.6:
                    ks.append(k)
            self.log(msg)
        if not pieces:
            raise SetError("no se guardo ninguna pieza")
        icon_k = sorted(ks)[len(ks) // 2] if ks else None

        def put(d):
            d["sets"][name] = {"pieces": pieces, "saved": datetime.datetime.now().isoformat(timespec="minutes"),
                               "overview": overview}
            if icon_k:
                d["layout"]["icon_k"] = icon_k
        update(put, self.path)
        if icons and icon_k:
            self.log(f"  Tamaño del icono en la cuadricula: {icon_k} (de {len(ks)} piezas)")
        elif icons:
            self.log("  (no pude medir el tamaño del icono en la cuadricula; se busca solo con la miniatura)")
        self.log(f"Set '{name}' guardado ({len(pieces)} piezas).")
        return len(pieces)

    def _parent(self, slots):
        route = next((r for _k, _l, r in slots if r), None)
        return route.rstrip("/").rsplit("/", 1)[0] if route else ""

    def _capture_overview(self, name, slots, L):
        """Captura completa de la pantalla de Equipamiento (las 6 piezas con nombre, rareza y efectos del set) y,
        si esta calibrada, los 6 iconos. -> (ruta de la captura, {pieza: icono})"""
        parent = self._parent(slots)
        if not parent:
            return "", {}
        try:
            self._goto("Equipamiento", parent)
        except SetError as exc:
            self.log(f"  (sin captura de equipamiento: {exc})")
            return "", {}
        self.status("Equipamiento: esperando la pose del personaje para la captura")
        self._sleep(POSE_WAIT)                  # al entrar el personaje se acomoda: captura cuando ya poso
        d = preview_dir(name)
        d.mkdir(parents=True, exist_ok=True)
        frame = self.frames()
        icons = {}
        rects = icon_rects(L, frame.width() / max(1, frame.height()))
        for key, _label, route in slots:
            if route and key in rects:
                icons[key] = icon_template(frame, rects[key])
                M._crop(frame, M._px_rect(frame, rects[key])).scaledToHeight(
                    72, Qt.TransformationMode.SmoothTransformation).save(str(d / f"{key}_icon.png"), "PNG")
        path = d / "equipamiento.png"
        img = frame
        if img.width() > 1600:
            img = img.scaledToWidth(1600, Qt.TransformationMode.SmoothTransformation)
        ok = img.save(str(path), "PNG")
        self.log("  Equipamiento: captura guardada" + (f" + {len(icons)} iconos" if icons else
                                                       " (iconos sin calibrar: overlay > Editar)"))
        return (str(path) if ok else ""), icons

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
        result += self._verify(st, slots, L)
        self.log(f"Set '{name}': " + " · ".join(result))
        return result

    def _verify(self, st, slots, L):
        """Al final, en Equipamiento: ¿los 6 iconos son los guardados?"""
        keys = [(k, lbl) for k, lbl, r in slots if r and (st["pieces"].get(k) or {}).get("icon")]
        parent = self._parent(slots)
        if not keys or not parent:
            return []
        try:
            self._goto("Equipamiento", parent)
        except SetError as exc:
            return [f"verificacion: {exc}"]
        f = self.frames()
        self._dbg(f, "verificacion")
        rects = icon_rects(L, f.width() / max(1, f.height()))
        good = 0
        for k, lbl in keys:
            if k not in rects:
                continue
            sc = icon_score(f, rects[k], st["pieces"][k]["icon"])
            ok = sc >= VERIFY_THR
            good += ok
            self.log(f"  verificacion {lbl}: {'✓' if ok else '✗'} ({sc:.2f})")
        return [f"verificacion en Equipamiento: {good}/{len(keys)}"]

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
            msg = f"  {label}: pagina {page + 1}, miniatura {best:.2f}"
            if piece.get("icon") and L.get("icon_k"):
                ih, ib = find_icon_near(f, L, piece["icon"], L["icon_k"])
                hits = merge_hits(hits + ih, L)
                msg += f", icono {ib:.2f}"
            self._dbg(f, f"{key}_p{page + 1}")
            self.log(msg + f" -> {len(hits)} parecida(s)")
            for sc, pos in hits[:3]:
                self._check()
                tapped += 1
                self.status(f"{label}: se parece ({sc:.2f}), la reviso")
                self.touch.tap(pos, jitter=0.004)
                self._sleep(CELL_WAIT)
                t, ft = self._wait_score(piece["title"], TITLE_THR, TITLE_WAIT)
                self._dbg(ft, f"{key}_p{page + 1}_toque{tapped}")
                if t < TITLE_THR:
                    self.log(f"    ({sc:.2f}) el titulo no coincide ({t:.2f})")
                    continue
                self.log(f"  {label}: encontrada (miniatura {sc:.2f}, titulo {t:.2f}); Equipar")
                self.touch.tap(L["equip"], jitter=0.004)
                self._sleep(0.9)
                e, fe = self._wait_score(piece["equipped"], EQUIPPED_THR, TITLE_WAIT)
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

    def _wait_score(self, w, thr, timeout):
        """El panel entra con animacion y la captura llega con retraso: revisa varias veces hasta que pase
        el umbral o se acabe el tiempo. -> (mejor score, frame de ese score)"""
        end = time.monotonic() + timeout
        best, bf = -1.0, None
        while True:
            f = self.frames()
            sc = score(f, w)
            if sc > best:
                best, bf = sc, f
            if sc >= thr or time.monotonic() >= end:
                return best, bf
            self._sleep(0.2)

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
