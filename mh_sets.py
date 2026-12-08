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
Aplicar: por cada pieza, ruta a su pantalla. Si el titulo ya coincide, se deja. Si no, se tocan las celdas
en orden de parecido con la miniatura hasta que el titulo coincida, se toca Equipar y se confirma con
"Equipado en". Si no esta en lo visible, scroll y otra vez.

Limitacion conocida: si mejoraste la pieza (IV -> V) el titulo cambia y ya no coincide.
"""
import datetime
import random
import time

import config as C
import macros as M

SETS_PATH = C.CONFIG_DIR / "mh_outlanders_sets.json"
SLOTS = [("arma", "Arma"), ("cabeza", "Cabeza"), ("pecho", "Pecho"), ("brazos", "Brazos"),
         ("cintura", "Cintura"), ("piernas", "Piernas")]
GUESS = {"arma": ("arma",), "cabeza": ("yelmo", "cabeza", "casco"), "pecho": ("cota", "pecho"),
         "brazos": ("braz",), "cintura": ("faja", "cintura", "cinto"), "piernas": ("greba", "pierna")}
LAYOUT_KEYS = [("title", "Titulo", "rect"), ("equipped", "'Equipado en…'", "rect"), ("grid", "Cuadricula", "rect"),
               ("equip", "Boton Equipar", "point")]

TITLE_THR = 0.90            # el mismo nombre da ~0.95+; otra pieza < 0.4 (con tus capturas)
EQUIPPED_THR = 0.80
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


def layout_missing(data):
    return [label for key, label, _kind in LAYOUT_KEYS if not data["layout"].get(key)]


def cell_rects(layout):
    x0, y0, x1, y1 = layout["grid"]
    cols, rows = int(layout.get("cols", 3)), int(layout.get("rows", 3))
    w, h = (x1 - x0) / cols, (y1 - y0) / rows
    pad = 0.06                                  # un poco hacia adentro: sin el marco de la celda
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


def thumb(frame, rect):
    """Miniatura de una celda en gris (para ordenar candidatas)."""
    return M.gray(M._crop(frame, M._px_rect(frame, rect)), 24, 28)


def ncc(a, b):
    pa, pb = M._prep(a), M._prep(b)
    if not pa or not pb:
        return -1.0
    return sum(x * y for x, y in zip(pa, pb))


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
        for key, label, route in slots:
            self._check()
            if not route:
                self.log(f"  {label}: sin ruta, no se guarda")
                continue
            self._goto(label, route)
            f = self.frames()
            pieces[key] = {"title": grab(f, L["title"]), "equipped": grab(f, L["equipped"]),
                           "thumb": thumb(f, cells[0])}
            self.log(f"  {label}: guardada")
        if not pieces:
            raise SetError("no se guardo ninguna pieza")

        def put(d):
            d["sets"][name] = {"pieces": pieces, "saved": datetime.datetime.now().isoformat(timespec="minutes")}
        update(put, self.path)
        self.log(f"Set '{name}' guardado ({len(pieces)} piezas).")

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
        cells = cell_rects(L)
        tried = 0
        for page in range(MAX_SCROLLS + 1):
            self._check()
            f = self.frames()
            area = M.gray(M._crop(f, M._px_rect(f, L["grid"])), 32, 32)
            order = sorted(range(len(cells)), key=lambda i: ncc(thumb(f, cells[i]), piece["thumb"]), reverse=True)
            for n, i in enumerate(order):
                self._check()
                tried += 1
                self.status(f"{label}: probando celda {n + 1}/{len(order)} (pagina {page + 1})")
                self.touch.tap(center(cells[i]), jitter=0.004)
                self._sleep(CELL_WAIT)
                t = score(self.frames(), piece["title"])
                if t < TITLE_THR:
                    continue
                self.log(f"  {label}: la encontre (titulo {t:.2f}); Equipar")
                self.touch.tap(L["equip"], jitter=0.004)
                self._sleep(0.9)
                e = score(self.frames(), piece["equipped"])
                if e >= EQUIPPED_THR:
                    return True, ""
                return False, f"toque Equipar pero no veo 'Equipado en' ({e:.2f})"
            # nada en lo visible: scroll hacia abajo (arrastre lento, sin inercia)
            self.status(f"{label}: scroll ({page + 1})")
            self._swipe(L["grid"])
            self._sleep(0.5)
            f2 = self.frames()
            if same_area(area, M.gray(M._crop(f2, M._px_rect(f2, L["grid"])), 32, 32)):
                break                                   # ya no se mueve: fin del inventario
        return False, f"no la encontre ({tried} celdas)"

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
