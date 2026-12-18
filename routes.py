"""
kb2pad rutas - navegar los menus de un juego como rutas de Express/Laravel (experimental).

- Pantalla = ruta: "/", "/menu", "/menu/aventureros". Puede tener un testigo (zona de la pantalla + 1 a 4
  muestras) para reconocerla; sin testigo se navega "a ciegas" (se supone que llego).
- Salida = controlador: de una pantalla a otra con un tap (o la tecla Atras de Android). Al crear
  "/menu/aventureros" se crean dos salidas: la de entrada (tap en "/menu") y la de regreso (Atras).
  Tambien se pueden agregar salidas sueltas: "/brigada/multijugador" -> "/" con el boton de volver al mundo.
- Ir a una ruta no depende del camino por el que llegaste: primero se reconoce la pantalla actual, se
  busca el camino de salidas mas corto y se ejecuta salida por salida.

Cada salida pasa por cuatro fases (las que recorre F11 en el depurador):
  antes        el middleware: ¿estoy en la pantalla de origen? (puntaje del testigo)
  controlador  una pausa corta (la pantalla termina de animarse) y el tap o el Atras
  espera       hasta que el testigo del destino coincida y se mantenga (o la espera fija si no tiene
               testigo); si sigues en el origen, repite el tap una vez
  despues      ¿llegue? Si no, el depurador se detiene ahi para que corrijas y sigas.

Este modulo no usa ventanas: el overlay (routes_overlay.py) le pasa como capturar y como tocar.
"""
import queue
import random
import threading
import time
from collections import deque

import macros as M

THRESHOLD = 0.75            # puntaje minimo para reconocer una pantalla (filtro de bordes)
MIN_GAP = 0.05              # y ganarle al segundo lugar por esto
BLIND_WAIT = 1.5            # salida hacia una pantalla sin testigo: espera fija
DELAY = 0.6                 # pausa antes del tap: la pantalla termina su animacion de entrada
SETTLE_S = 0.35             # al llegar: el testigo tiene que seguir coincidiendo este tiempo (no a media animacion)
RETRY_S = 1.6               # si sigues en el origen tanto tiempo despues del tap, se repite el tap (una vez)
MAX_BACKS = 3               # pantalla desconocida: Atras a lo mucho 3 veces seguidas
LOOK_S = 2.5                # "¿donde estoy?": sigue mirando este tiempo antes de darla por desconocida
MIN_TRIES = 5               # y al menos estas capturas (con adb screencap cada una tarda ~0.5 s)
LOOK_GAP = 0.15             # pausa entre capturas al mirar
PHASES = ("antes", "controlador", "espera", "despues")


def parent_of(path):
    if path in ("", "/"):
        return None
    head = path.rstrip("/").rsplit("/", 1)[0]
    return head or "/"


def join(parent, name):
    name = name.strip().strip("/").replace(" ", "_")
    return ("/" if parent in ("", "/") else parent.rstrip("/") + "/") + name


def depth(path):
    return 0 if path == "/" else path.count("/")


# ================================================================ modelo
class RouteMap:
    """Pantallas y salidas (se guarda como JSON)."""

    def __init__(self, data=None):
        data = data or {}
        self.screens = dict(data.get("screens") or {})
        self.exits = [dict(e) for e in data.get("exits") or [] if e.get("from") and e.get("to")]
        self.screens.setdefault("/", {})
        self._next = max([int(e.get("id", 0)) for e in self.exits] + [0]) + 1
        for e in self.exits:
            if "id" not in e:
                e["id"] = self._new_id()

    def _new_id(self):
        self._next += 1
        return self._next - 1

    def to_data(self):
        return {"version": 1, "screens": self.screens, "exits": self.exits}

    @classmethod
    def load(cls, path):
        return cls(M.load_data(path))

    def save(self, path):
        M.save_data(path, self.to_data())

    # ---------- pantallas
    def paths(self):
        """Ordenadas como arbol: padre antes que hijos."""
        return sorted(self.screens, key=lambda p: [s for s in p.split("/") if s])

    def add_route(self, parent, name):
        """Nueva pantalla hija + su salida de entrada (tap) y de regreso (Atras). Regresa la ruta.
        Hija de un grupo: la entrada es la pestaña (se puede tocar desde cualquier hermana) y el regreso
        va al padre del grupo (Atras cierra toda la pantalla, no solo la pestaña)."""
        path = join(parent, name)
        if path in self.screens or path == "/":
            raise ValueError(f"ya existe {path}")
        self.screens[path] = {}
        self.exits.append({"id": self._new_id(), "from": parent, "to": path, "type": "tap", "pos": [0.5, 0.5],
                           "press": "tap", "wait": 4.0, "delay": DELAY})
        if not self.is_group(parent):
            self.exits.append({"id": self._new_id(), "from": path, "to": parent, "type": "back",
                               "pos": [0.95, 0.05], "press": "tap", "wait": 4.0, "delay": DELAY})
        return path

    # ---------- grupos (como Route::group): una pantalla que abre en su ultima pestaña
    def is_group(self, path):
        return bool((self.screens.get(path) or {}).get("group"))

    def set_group(self, path, on):
        """Grupo: no tiene pantalla propia; entrar te deja en cualquiera de sus hijas (la ultima pestaña que
        usaste). Sus salidas (las pestañas y el regreso) valen desde cualquier hija."""
        if path == "/":
            raise ValueError("la raiz no puede ser grupo")
        scr = self.screens.setdefault(path, {})
        if not on:
            scr.pop("group", None)
            return
        scr["group"] = True
        scr.pop("witness", None)
        # el regreso de cada hija era "volver al grupo": ahora lo da el grupo (heredado), se quitan
        kids = {p for p in self.screens if parent_of(p) == path}
        self.exits = [e for e in self.exits if not (e["from"] in kids and e["to"] == path)]

    def is_alone(self, path):
        return bool((self.screens.get(path) or {}).get("alone"))

    def set_alone(self, path, on):
        """Pantalla aparte: es hija de un grupo (se entra desde cualquier pestaña, ej. el libro de reflexiones),
        pero su pantalla ya no tiene las pestañas: no usa las salidas del grupo. Su regreso (la flecha) vuelve
        al grupo, a la pestaña de donde saliste."""
        scr = self.screens.setdefault(path, {})
        if not on:
            scr.pop("alone", None)
            return
        group = next((g for g in self._groups_raw(path)), None)
        if group is None:
            raise ValueError(f"{path} no esta dentro de un grupo")
        scr["alone"] = True
        if not self.exits_from(path):
            self.exits.append({"id": self._new_id(), "from": path, "to": group, "type": "tap", "pos": [0.95, 0.05],
                               "press": "tap", "wait": 4.0, "delay": DELAY})

    def _groups_raw(self, path):
        out, p = [], parent_of(path)
        while p is not None:
            if self.is_group(p):
                out.append(p)
            p = parent_of(p)
        return out

    def groups_above(self, path):
        """Grupos cuyas salidas valen desde path (el mas cercano primero). Una pantalla aparte corta la
        herencia: ni ella ni sus hijas usan las pestañas de los grupos de arriba."""
        out, p = [], path
        while p is not None:
            if self.is_alone(p):
                break
            p = parent_of(p)
            if p is not None and self.is_group(p):
                out.append(p)
        return out

    def in_group(self, group, path):
        """path es una pestaña (o hija de una pestaña) del grupo; las pantallas aparte no cuentan."""
        return bool(path) and path.startswith(group.rstrip("/") + "/") and group in self.groups_above(path)

    def lands_in(self, to, sid):
        """¿Reconocer sid cuenta como haber llegado a to? (a un grupo se llega en cualquiera de sus hijas)"""
        return sid == to or (sid is not None and self.is_group(to) and self.in_group(to, sid))

    def can_see(self, path):
        """Hay forma de reconocer que llegaste: testigo propio o (grupo) el de alguna hija."""
        if self.witness(path):
            return True
        return self.is_group(path) and any(self.witness(p) for p in self.screens if self.in_group(path, p))

    def add_exit(self, frm, to, kind="tap"):
        e = {"id": self._new_id(), "from": frm, "to": to, "type": kind, "pos": [0.5, 0.5], "press": "tap",
             "wait": 4.0, "delay": DELAY}
        self.exits.append(e)
        return e

    def remove_route(self, path):
        """Borra la pantalla, sus hijas y todas las salidas que las tocan."""
        if path == "/":
            raise ValueError("la raiz no se borra")
        gone = {p for p in self.screens if p == path or p.startswith(path.rstrip("/") + "/")}
        for p in gone:
            del self.screens[p]
        self.exits = [e for e in self.exits if e["from"] not in gone and e["to"] not in gone]

    def remove_exit(self, eid):
        self.exits = [e for e in self.exits if e["id"] != eid]

    def exit(self, eid):
        return next((e for e in self.exits if e["id"] == eid), None)

    def exits_from(self, path, inherited=False):
        """Salidas de path; con inherited, tambien las de los grupos que lo contienen (pestañas, regreso)."""
        own = [e for e in self.exits if e["from"] == path]
        if not inherited:
            return own
        for g in self.groups_above(path):
            own += [e for e in self.exits if e["from"] == g and e["to"] != path]
        return own

    # ---------- testigos
    def witness(self, path):
        w = (self.screens.get(path) or {}).get("witness")
        return w if w and w.get("samples") else None

    def set_witness(self, path, frame, rect):
        rect = [round(min(rect[0], rect[2]), 4), round(min(rect[1], rect[3]), 4),
                round(max(rect[0], rect[2]), 4), round(max(rect[1], rect[3]), 4)]
        w = {"rect": rect, "size": M.witness_size(frame, rect), "filter": "hp"}
        w["samples"] = [M.sample(frame, w)]
        self.screens.setdefault(path, {})["witness"] = w
        return w

    def add_sample(self, path, frame):
        w = (self.screens.get(path) or {}).get("witness")
        if not w:
            raise ValueError("primero dibuja el testigo")
        w["samples"] = (w.get("samples") or []) + [M.sample(frame, w)]
        del w["samples"][:-M.MAX_SAMPLES]
        return len(w["samples"])

    def clear_witness(self, path):
        (self.screens.get(path) or {}).pop("witness", None)

    def recognizer(self):
        prof = {"threshold": THRESHOLD, "min_gap": MIN_GAP,
                "screens": {p: {"label": p, "witness": self.witness(p)} for p in self.screens if self.witness(p)}}
        return M.Recognizer(prof, {p: s["witness"]["samples"] for p, s in prof["screens"].items()})

    # ---------- camino
    def route(self, start, goal):
        """Salidas del camino mas corto de start a goal (BFS), [] si ya estas, None si no hay."""
        if self.lands_in(goal, start):
            return []
        prev, q = {start: None}, deque([start])          # nodo -> (nodo anterior, salida)
        while q:
            cur = q.popleft()
            for e in self.exits_from(cur, inherited=True):
                if e["to"] in prev:
                    continue
                prev[e["to"]] = (cur, e)
                if e["to"] == goal:
                    path, s = [], goal
                    while prev[s] is not None:
                        path.append(prev[s][1])
                        s = prev[s][0]
                    return path[::-1]
                q.append(e["to"])
        return None


# ================================================================ ejecucion
class Stop(Exception):
    pass


class Runner:
    """Lleva el juego a una ruta, con pausas de depurador.

    frames()  -> QImage de la pantalla del juego (lanza M.MacroError si no hay)
    actions   -> objeto con tap(pos) y back()
    hooks     -> objeto con log(str), where(ruta, puntaje, reconocida, puntajes), state(dict), ghost(pos|None)
    Comandos (desde la interfaz): continue (F8), step (F10), into (F11), stop.
    """

    def __init__(self, rmap, frames, actions, hooks, breakpoints=()):
        self.rmap, self.frames, self.actions, self.h = rmap, frames, actions, hooks
        self.rec = rmap.recognizer()
        self.breakpoints = set(breakpoints)
        self.cmds = queue.Queue()
        self.mode = "continue"
        self.assumed = None                     # pantalla sin testigo a la que se supone que llegaste
        self.last = None                        # ultima pantalla reconocida (desempata testigos parecidos)
        self._tie_said = set()
        self.thread = None
        self.paused = False
        self.reached = False
        self._bp_done = None

    # ---------- control desde la interfaz
    def start(self, goal, mode="continue", assumed=None, last=None):
        self.mode, self.assumed = mode, assumed
        self.last = last
        self.reached = False
        self.thread = threading.Thread(target=self._main, args=(goal,), daemon=True)
        self.thread.start()

    def command(self, cmd):
        self.cmds.put(cmd)

    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    # ---------- internos
    def _state(self, **kw):
        kw.setdefault("paused", self.paused)
        kw.setdefault("mode", self.mode)
        self.h.state(kw)

    def _pause(self, reason, **info):
        """Espera un comando. Regresa el modo con el que sigue; Stop si lo detuvieron."""
        self.paused = True
        self._state(reason=reason, **info)
        while True:
            try:
                cmd = self.cmds.get(timeout=0.25)
            except queue.Empty:
                continue
            if cmd == "stop":
                self.paused = False
                raise Stop()
            if cmd in ("continue", "step", "into"):
                self.paused = False
                self.mode = cmd
                self._state(reason="", **info)
                return cmd

    def _check_stop(self):
        try:
            while True:
                cmd = self.cmds.get_nowait()
                if cmd == "stop":
                    raise Stop()
                if cmd in ("step", "into"):            # F10/F11 mientras corre: se detiene en el siguiente punto
                    self.mode = cmd
        except queue.Empty:
            pass

    def _expect(self, *paths):
        """Pantallas que cuentan como esperadas: las rutas y, si son grupo, sus hijas."""
        out = []
        for p in paths:
            if not p:
                continue
            out.append(p)
            if self.rmap.is_group(p):
                out += [c for c in self.rmap.screens if self.rmap.in_group(p, c)]
        return out

    def _say_tie(self, scores):
        tied = self.rec.ties(scores)
        key = tuple(sorted(tied))
        if len(tied) > 1 and key not in self._tie_said:
            self._tie_said.add(key)
            self.h.log("  empate de testigos: " + ", ".join(f"{t} {scores[t]:.2f}" for t in tied) +
                       " (se parecen: ponle a una algo que la otra no tenga)")

    def _look(self, wait=LOOK_S, prefer=()):
        """¿Donde estoy? No decide con una sola captura: si no reconoce la pantalla (todavia esta animando,
        el icono no ha aparecido), sigue mirando hasta wait segundos y al menos MIN_TRIES capturas."""
        prefer = self._expect(*prefer, self.last)
        t0, tries = time.monotonic(), 0
        while True:
            self._check_stop()
            img = self.frames()
            tries += 1
            sid, score, scores = self.rec.identify(img, prefer)
            if sid is not None or not self.rec.ms:
                break
            self.h.where(None, score, False, scores)
            if time.monotonic() - t0 >= wait and tries >= MIN_TRIES:
                self._say_tie(scores)
                break
            time.sleep(LOOK_GAP)
        if sid is not None:
            self.last = sid
        cur = sid
        if cur is None and self.assumed and not self.rmap.witness(self.assumed):
            cur = self.assumed
        self.h.where(cur, score, sid is not None, scores)
        return cur, score, scores

    def _score_of(self, scores, path):
        v = scores.get(path)
        return None if v is None else round(v, 2)

    def _main(self, goal):
        try:
            self._run(goal)
        except Stop:
            self.h.log("Detenido.")
        except M.MacroError as exc:
            self.h.log(f"Error: {exc}")
        except Exception as exc:                       # el depurador no debe tumbar el overlay
            self.h.log(f"Error inesperado: {exc!r}")
        finally:
            self.paused = False
            self.h.ghost(None)
            self._state(done=True, reason="")

    def _run(self, goal):
        self.h.log(f"Ir a {goal}" + {"step": "  (paso a paso, F10)", "into": "  (por fases, F11)"}.get(self.mode, ""))
        backs = 0
        for _ in range(40):
            self._check_stop()
            cur, score, scores = self._look()
            if self.rmap.lands_in(goal, cur):
                self.reached = True
                self.h.log(f"Llegue a {goal}" + (f" ({cur})." if cur != goal else "."))
                self._state(stack=[cur], at=cur, phase="listo")
                return
            if cur is None:
                if not self.rec.ms:
                    self._pause("Todavia ninguna ruta tiene testigo: no se en que pantalla estoy. Dibuja el testigo "
                                "de esta pantalla y sigue con F8.", phase="error")
                    self.rec = self.rmap.recognizer()
                    continue
                if backs >= MAX_BACKS:
                    self._pause(f"No reconozco la pantalla (ya presione Atras {backs} veces). Ponle testigo a "
                                "esta pantalla o navega con Ctrl+clic y sigue con F8.", phase="error")
                    backs = 0
                    continue
                backs += 1
                self.h.log(f"Pantalla desconocida: Atras ({backs}/{MAX_BACKS})")
                self.actions.back()
                time.sleep(1.2)
                self.assumed = None
                continue
            path = self.rmap.route(cur, goal)
            if not path:
                self._pause(f"No hay ruta de {cur} a {goal}. Agrega una salida y sigue con F8.", phase="error",
                            at=cur)
                continue
            stack = [cur] + [e["to"] for e in path]
            e = path[0]
            info = {"stack": stack, "at": cur, "exit": e["id"], "to": e["to"]}
            # breakpoint: se detiene al llegar a esa pantalla (una vez por llegada)
            if cur in self.breakpoints and self._bp_done != cur:
                self._bp_done = cur
                self._pause(f"Breakpoint en {cur}", phase="antes", **info)
            elif self.mode in ("step", "into"):
                self._pause(f"Siguiente: {cur} → {e['to']}", phase="antes", **info)
            if self._exit(e, scores, info):
                backs = 0
                if self._bp_done != e["to"]:
                    self._bp_done = None
            else:
                self._pause(f"No llegue a {e['to']}. Mueve el punto o vuelve a capturar el testigo y sigue con "
                            "F8 (vuelvo a mirar donde estoy).", phase="error", **info)
                self.rec = self.rmap.recognizer()
        self.h.log("Demasiados pasos sin llegar; me detengo.")

    def _exit(self, e, scores, info):
        """Ejecuta una salida por fases. True si llego (o se supone, si el destino no tiene testigo)."""
        frm, to = e["from"], e["to"]
        # antes: middleware
        s_from = self._score_of(scores, frm)
        self._state(phase="antes", vars={"origen": frm, "testigo origen": s_from if s_from is not None else
                                         "sin testigo"}, **info)
        if self.mode == "into":
            self._pause("Fase: controlador", phase="controlador", **info)
        # controlador (antes, una pausa: si la pantalla acaba de aparecer, el juego ignora el tap a media
        # animacion)
        pos = e.get("pos")
        what = "Atras (Android)" if e["type"] == "back" else f"tap ({pos[0]:.3f}, {pos[1]:.3f})"
        self.h.ghost(pos if e["type"] == "tap" else None)
        self._state(phase="controlador", vars={"accion": what, "pausa antes": f"{float(e.get('delay', DELAY))} s"},
                    **info)
        time.sleep(float(e.get("delay", DELAY)) + random.uniform(0, 0.15))
        self._check_stop()
        self.h.log(f"  {frm} → {to}: {what}")

        def act():
            if e["type"] == "back":
                self.actions.back()
            else:
                self.actions.tap(pos)

        act()
        self.h.ghost(None)
        # espera
        if self.mode == "into":
            self._pause("Fase: espera", phase="espera", **info)
        t0 = time.monotonic()
        arrived, score, retried = False, None, False
        if self.rmap.can_see(to):
            limit = float(e.get("wait", 4.0))
            since = None                              # desde cuando coincide el destino
            expect = self._expect(to)
            tries = 0
            time.sleep(random.uniform(0.25, 0.45))
            # no basta el tiempo: con capturas lentas (adb) se veia 2-3 veces y se daba por perdido
            while time.monotonic() - t0 < limit or tries < MIN_TRIES or since is not None:
                self._check_stop()
                img = self.frames()
                tries += 1
                sid, score, sc = self.rec.identify(img, expect)
                self.h.where(sid, score, sid is not None, sc)
                now = time.monotonic()
                if self.rmap.lands_in(to, sid):
                    since = since or now
                    if now - since >= SETTLE_S:      # estable: ya no esta a media animacion
                        arrived = True
                        self.last = sid
                        break
                    # (sin tope aqui: con capturas lentas el destino puede aparecer ya pasado el limite y
                    # hay que darle al menos una captura mas para confirmarlo; si parpadea, since vuelve a
                    # None y el ciclo termina por tiempo)
                else:
                    since = None
                    # el tap no entro (seguimos en el origen reconocido): se repite una vez
                    if not retried and sid is not None and (sid == frm or self.rmap.lands_in(frm, sid)) \
                            and now - t0 >= RETRY_S:
                        retried = True
                        self.h.log(f"    sigo en {frm}: repito el {'Atras' if e['type'] == 'back' else 'tap'}")
                        act()
                time.sleep(random.uniform(0.12, 0.25))
            if not arrived:
                self._say_tie(sc)
            self.assumed = None
        else:
            time.sleep(BLIND_WAIT + random.uniform(0, 0.3))
            arrived = True
            self.assumed = to
            self.h.where(to, 0.0, False, {})
        waited = round(time.monotonic() - t0, 2)
        # despues
        vars_ = {"espera": f"{waited} s", "destino": to,
                 "testigo destino": (round(score, 2) if score is not None else "sin testigo (a ciegas)")}
        self._state(phase="despues", vars=vars_, **info)
        if self.mode == "into":
            self._pause("Fase: despues " + ("✓" if arrived else "✗"), phase="despues", vars=vars_, **info)
        self.h.log(f"    {'✓ llegue' if arrived else '✗ no llegue'} a {to} ({waited} s)")
        return arrived
