"""
kb2pad - overlay de rutas (experimental, por ahora solo para MH Outlanders).

Proceso aparte (kb2pad --routes / python app.py --routes), igual que el HUD: en Wayland corre con
QT_QPA_PLATFORM=xcb para poder ir encima de la ventana de scrcpy. La GUI le manda una linea JSON por stdin:

    {"adb": "...", "scrcpy": "...", "serial": "...", "wid": "...", "data": "/ruta/rutas.json"}

Dos ventanas:
- Lienzo encima del juego: muestra el punto de la salida elegida (se arrastra), el testigo de la ruta y el
  "tap fantasma" del depurador. Ctrl+clic manda un tap al juego; Ctrl+arrastrar desliza.
- Panel: el navbar de rutas (doble clic = ir), las salidas y el testigo de la ruta elegida, el depurador
  (F8 ir/continuar, F10 paso, F11 fase, Shift+F5 detener) y el log.

Lo que escribe en stdout lo muestra la GUI en su log.
"""
import json
import os
import sys
import threading
import time

from PyQt6.QtCore import QObject, QPointF, QRect, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QGuiApplication, QImage, QKeySequence, QPainter, QPen, QShortcut
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QGroupBox, QHBoxLayout, QInputDialog,
                             QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

import macros as M
import mh_sets as SETS
import routes as R

IS_WINDOWS = os.name == "nt"
KEYCODE_BACK = 4
PID_OVERLAY = 61            # dedo del Ctrl+clic y de las rutas (los botones tactiles usan 20+)
LIVE_S = 0.45               # cada cuanto se revisa "¿donde estoy?" con el overlay quieto


def say(msg):
    try:
        print(msg, flush=True)
    except (OSError, ValueError):
        pass


def exclude_from_capture(widget):
    """Windows: que el overlay no salga en la captura de la pantalla (el reconocimiento ve el juego, no
    nuestros dibujos). En Linux se lee la ventana de scrcpy misma y no hace falta."""
    if not IS_WINDOWS:
        return True
    try:
        import ctypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        return bool(u32.SetWindowDisplayAffinity(ctypes.c_void_p(int(widget.winId())), 0x11))
    except (OSError, AttributeError):
        return False


# ================================================================ captura y toques
class Source:
    """Pantalla del juego: la ventana de scrcpy (rapido) o adb screencap (lento, si la ventana no sirve)."""

    def __init__(self, cfg):
        self.wid = cfg.get("wid")
        self.adb, self.serial = cfg.get("adb") or "adb", cfg.get("serial") or ""
        self.fake = [QImage(p) for p in cfg.get("fake_frames") or []]      # pruebas sin celular
        self.fake_i = 0
        self.aspect = None
        self.cap, self.cap_err = None, ""
        self.win_fails = 0
        self.kind = ""
        self.lock = threading.Lock()
        self.log = say

    def grab(self):
        with self.lock:
            if self.fake:
                self.kind = "prueba"
                return self.fake[self.fake_i % len(self.fake)]
            if self.wid and self.win_fails < 3:
                img = self._window()
                if img is not None:
                    self.win_fails, self.kind = 0, "ventana"
                    return img
                self.win_fails += 1
                if self.win_fails == 3:
                    self.log("No pude leer la ventana de scrcpy (" + (self.cap_err or "sale negra") +
                             "); uso adb screencap (mas lento).")
            self.kind = "adb"
            return M.screencap(self.adb, self.serial)

    def _window(self):
        import vision as V
        if self.cap is None and not self.cap_err:
            self.cap, self.cap_err = V.make_capture()
        if self.cap is None:
            return None
        try:
            size = self.cap.size(self.wid)
            if not size or size[0] < 50 or size[1] < 50:
                return None
            img = self.cap.grab(self.wid, 0, 0, size[0], size[1])
        except Exception as exc:                       # una captura rota no debe cerrar el overlay
            self.cap_err = repr(exc)
            return None
        if img is None or M.uniform(img):
            return None
        x, y, w, h = V.content_rect(size[0], size[1], self.aspect)
        return img.copy(QRect(round(x), round(y), round(w), round(h)))


class Touch:
    """Taps y Atras en el celular con un scrcpy-server propio (se conecta al abrir el overlay)."""

    def __init__(self, cfg, log):
        self.cfg, self.log = cfg, log
        self.client = None
        self.err = ""
        self.ready = threading.Event()
        self.fake = bool(cfg.get("fake_frames"))

    def connect_async(self, on_size):
        def run():
            if self.fake:
                self.ready.set()
                return
            from touch import TouchClient, TouchError
            try:
                self.client = TouchClient(self.cfg.get("adb") or "adb", self.cfg.get("scrcpy") or "scrcpy",
                                          self.cfg.get("serial") or "")
                on_size(self.client.w, self.client.h)
                self.log(f"Toques listos ({self.client.w}x{self.client.h})")
            except (TouchError, OSError) as exc:
                self.err = str(exc)
                self.log(f"No conecte los toques: {exc}")
            self.ready.set()

        threading.Thread(target=run, daemon=True).start()

    def _c(self):
        c = self.client
        if c is None or not c.alive:
            if not self.fake:
                self.log("Los toques no estan conectados" + (f" ({self.err})" if self.err else " todavia"))
            return None
        return c

    def down(self, pos):
        c = self._c()
        if c:
            c.down(PID_OVERLAY, pos[0] * c.w, pos[1] * c.h)

    def move(self, pos):
        c = self._c()
        if c:
            c.move(PID_OVERLAY, pos[0] * c.w, pos[1] * c.h)

    def up(self, pos):
        c = self._c()
        if c:
            c.up(PID_OVERLAY, pos[0] * c.w, pos[1] * c.h)

    def tap(self, pos, jitter=0.0):
        """jitter: ruido en fraccion del alto (las rutas usan un poco; Probar y Ctrl+clic, nada)."""
        import math
        import random
        c = self._c()
        if not c:
            return
        ang, rad = random.uniform(0, 2 * math.pi), jitter * c.h * math.sqrt(random.random())
        x, y = pos[0] * c.w + rad * math.cos(ang), pos[1] * c.h + rad * math.sin(ang)
        c.down(PID_OVERLAY, x, y)
        time.sleep(random.uniform(0.05, 0.09))
        c.up(PID_OVERLAY, x, y)

    def back(self):
        c = self._c()
        if c:
            c.key(KEYCODE_BACK)

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None


class RouteActions:
    """Lo que el Runner usa para tocar: con un poco de ruido."""

    def __init__(self, touch):
        self.touch = touch

    def tap(self, pos):
        self.touch.tap(pos, jitter=0.006)

    def back(self):
        self.touch.back()


# ================================================================ lienzo sobre el juego
class Canvas(QWidget):
    def __init__(self, ctl):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint |
                         Qt.WindowType.Tool)
        self.ctl = ctl
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("kb2pad-rutas")
        self.setMouseTracking(True)
        self.mode = ""                  # "" | "witness"
        self.drag = None                # ("point", eid) | ("witness", start, end) | ("ctrl", last)
        self.ghost = None
        self.aspect = None
        self.status = ""                # linea del depurador
        self.msg, self.msg_t = "", 0.0  # aviso corto (lo ultimo del log)
        self.msg_timer = QTimer(self)
        self.msg_timer.setSingleShot(True)
        self.msg_timer.timeout.connect(self.update)

    def toast(self, msg):
        self.msg, self.msg_t = msg.strip(), time.monotonic()
        self.msg_timer.start(4000)
        self.update()

    # ---------- coordenadas: 0-1 sobre el video (sin las barras negras)
    def video(self):
        w, h = self.width(), self.height()
        a = self.aspect
        if not a or a <= 0:
            return QRectF(0, 0, w, h)
        if w / max(h, 1) > a:
            cw, ch = h * a, h
        else:
            cw, ch = w, w / a
        return QRectF((w - cw) / 2, (h - ch) / 2, cw, ch)

    def to_norm(self, p):
        r = self.video()
        return [min(1.0, max(0.0, (p.x() - r.x()) / r.width())), min(1.0, max(0.0, (p.y() - r.y()) / r.height()))]

    def to_px(self, n):
        r = self.video()
        return QPointF(r.x() + n[0] * r.width(), r.y() + n[1] * r.height())

    # ---------- dibujo
    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))         # casi invisible, pero recibe los clics
        p.setPen(QPen(QColor(80, 200, 255, 200), 2, Qt.PenStyle.DashLine))
        p.drawRect(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        r = self.video()
        ctl = self.ctl
        f = QFont()
        f.setBold(True)
        p.setFont(f)
        # testigo de la ruta elegida (solo en modo edicion)
        w = ctl.rmap.witness(ctl.sel) if ctl.sel and ctl.edit else None
        if w:
            x0, y0, x1, y1 = w["rect"]
            box = QRectF(r.x() + x0 * r.width(), r.y() + y0 * r.height(), (x1 - x0) * r.width(),
                         (y1 - y0) * r.height())
            p.setPen(QPen(QColor(60, 220, 230), 2))
            p.setBrush(QColor(60, 220, 230, 30))
            p.drawRect(box)
            p.drawText(box.bottomLeft() + QPointF(2, 14), f"testigo de {ctl.sel}")
        # pantalla de pieza para los sets (calibracion), solo en edicion
        lay = ctl.sets_layout if ctl.edit and ctl.show_layout else {}
        mag = QColor(230, 90, 230)
        for key, label, kind in SETS.LAYOUT_KEYS + SETS.OVERVIEW_KEYS:
            v = lay.get(key)
            if not v:
                continue
            p.setPen(QPen(mag, 2))
            if kind == "point":
                c = self.to_px(v)
                p.setBrush(QColor(230, 90, 230, 120))
                p.drawEllipse(c, 10, 10)
                p.drawText(c + QPointF(14, 4), label)
                continue
            x0, y0, x1, y1 = v
            box = QRectF(r.x() + x0 * r.width(), r.y() + y0 * r.height(), (x1 - x0) * r.width(), (y1 - y0) * r.height())
            p.setBrush(QColor(230, 90, 230, 25))
            p.drawRect(box)
            p.drawText(box.topLeft() + QPointF(2, -4), label)
            if key == "icons":
                p.setPen(QPen(QColor(230, 90, 230, 200), 1, Qt.PenStyle.DashLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                for k2, ir in SETS.icon_rects({"icons": v}, r.width() / max(1.0, r.height())).items():
                    p.drawRect(QRectF(self.to_px(ir[:2]), self.to_px(ir[2:])))
            if key == "grid":
                p.setPen(QPen(QColor(230, 90, 230, 160), 1, Qt.PenStyle.DashLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                for cell in SETS.cell_rects(lay):
                    a0, b0 = self.to_px(cell[:2]), self.to_px(cell[2:])
                    p.drawRect(QRectF(a0, b0))
        if self.drag and self.drag[0] == "witness":
            a, b = self.to_px(self.drag[1]), self.to_px(self.drag[2])
            p.setPen(QPen(QColor(60, 220, 230), 2, Qt.PenStyle.DashLine))
            p.setBrush(QColor(60, 220, 230, 40))
            p.drawRect(QRectF(a, b).normalized())
        # punto de la salida elegida
        e = ctl.rmap.exit(ctl.sel_exit) if ctl.sel_exit is not None and ctl.edit else None
        if e and e["type"] == "tap":
            c = self.to_px(e["pos"])
            p.setPen(QPen(QColor(255, 255, 255), 2))
            p.setBrush(QColor(40, 200, 90, 170))
            p.drawEllipse(c, 13, 13)
            p.drawLine(QPointF(c.x() - 20, c.y()), QPointF(c.x() + 20, c.y()))
            p.drawLine(QPointF(c.x(), c.y() - 20), QPointF(c.x(), c.y() + 20))
            p.setPen(QColor(255, 255, 255))
            p.drawText(c + QPointF(18, -10), f"{e['from']} → {e['to']}")
        # tap fantasma del depurador
        if self.ghost:
            c = self.to_px(self.ghost)
            p.setPen(QPen(QColor(255, 80, 80), 3, Qt.PenStyle.DashLine))
            p.setBrush(QColor(255, 80, 80, 50))
            p.drawEllipse(c, 22, 22)
        # arriba: modo, depurador y el ultimo aviso
        if self.mode == "witness":
            lines = [("Arrastra un rectangulo sobre lo que identifica " + str(ctl.sel) + "  (Esc cancela)",
                      QColor(60, 230, 230))]
        elif self.mode.startswith("layout:"):
            key = self.mode.split(":", 1)[1]
            what = {"title": "Arrastra un rectangulo sobre el NOMBRE de la pieza (panel derecho)",
                    "equipped": "Arrastra un rectangulo sobre la linea 'Equipado en …'",
                    "grid": "Arrastra un rectangulo que cubra las celdas visibles de 'En posesion' (3x3)",
                    "equip": "Haz clic sobre el boton Equipar / Mejorar (abajo a la derecha)",
                    "icon_arma": "En Equipamiento: arrastra un rectangulo justo sobre el ICONO del arma (solo el dibujo)",
                    "icons": "En Equipamiento: del borde de ARRIBA del icono del yelmo al borde de ABAJO del icono "
                             "de las grebas, solo el ancho del icono"}[key]
            lines = [(what + "  (Esc cancela)", QColor(230, 120, 230))]
        else:
            lines = [("✎ EDICION · clic: mover el punto · Ctrl+clic: tap al juego · E: salir" if ctl.edit else
                      "RUTAS · Ctrl+clic: tap al juego · E: editar", QColor(255, 200, 80) if ctl.edit else
                      QColor(150, 220, 255))]
        if self.status:
            lines.append((self.status, QColor(255, 210, 77) if self.status.startswith("⏸") else
                          QColor(120, 220, 140)))
        if self.msg and time.monotonic() - self.msg_t < 4.0:
            lines.append((self.msg, QColor(200, 200, 200)))
        fm = p.fontMetrics()
        y = 6
        for text, col in lines:
            tw = min(fm.horizontalAdvance(text) + 20, self.width() - 20)
            box = QRectF((self.width() - tw) / 2, y, tw, fm.height() + 8)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(10, 12, 16, 200))
            p.drawRoundedRect(box, 6, 6)
            p.setPen(col)
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, fm.elidedText(text, Qt.TextElideMode.ElideRight, int(tw - 12)))
            y += fm.height() + 12
        if ctl.edit:
            p.setPen(QPen(QColor(255, 200, 80, 220), 3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(self.rect()).adjusted(2, 2, -2, -2))

    # ---------- mouse
    def mousePressEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        n = self.to_norm(ev.position())
        if ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.drag = ("ctrl", n)
            self.ctl.touch.down(n)
            return
        if not self.ctl.edit:
            return                      # fuera de edicion un clic no mueve nada
        if self.mode == "layout:equip":
            self.mode = ""
            self.ctl.finish_layout("equip", [round(n[0], 4), round(n[1], 4)])
            self.update()
            return
        if self.mode == "witness" or self.mode.startswith("layout:"):
            self.drag = ("witness", n, n)
            self.update()
            return
        e = self.ctl.rmap.exit(self.ctl.sel_exit) if self.ctl.sel_exit is not None else None
        if e and e["type"] == "tap":
            c = self.to_px(e["pos"])
            if (c - ev.position()).manhattanLength() < 40:
                self.drag = ("point", e["id"])
                return
            # clic lejos del punto: el punto salta ahi
            e["pos"] = [round(n[0], 4), round(n[1], 4)]
            self.drag = ("point", e["id"])
            self.update()

    def mouseMoveEvent(self, ev):
        if not self.drag:
            return
        n = self.to_norm(ev.position())
        kind = self.drag[0]
        if kind == "ctrl":
            self.ctl.touch.move(n)
            self.drag = ("ctrl", n)
        elif kind == "witness":
            self.drag = ("witness", self.drag[1], n)
            self.update()
        elif kind == "point":
            e = self.ctl.rmap.exit(self.drag[1])
            if e:
                e["pos"] = [round(n[0], 4), round(n[1], 4)]
                self.update()

    def mouseReleaseEvent(self, ev):
        if not self.drag or ev.button() != Qt.MouseButton.LeftButton:
            return
        d, self.drag = self.drag, None
        n = self.to_norm(ev.position())
        if d[0] == "ctrl":
            self.ctl.touch.up(n)
        elif d[0] == "witness":
            mode, self.mode = self.mode, ""
            a, b = d[1], n
            rect = [round(min(a[0], b[0]), 4), round(min(a[1], b[1]), 4), round(max(a[0], b[0]), 4),
                    round(max(a[1], b[1]), 4)]
            if abs(a[0] - b[0]) > 0.005 and abs(a[1] - b[1]) > 0.005:
                if mode.startswith("layout:"):
                    self.ctl.finish_layout(mode.split(":", 1)[1], rect)
                else:
                    self.ctl.finish_witness([a[0], a[1], b[0], b[1]])
            else:
                self.ctl.log("El rectangulo salio muy chico; vuelve a dibujarlo.")
        elif d[0] == "point":
            self.ctl.point_moved(d[1])
        self.update()

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key.Key_Escape and (self.mode or self.drag):
            self.mode, self.drag = "", None
            self.update()
            return
        super().keyPressEvent(ev)


# ================================================================ panel
class _Bridge(QObject):
    log = pyqtSignal(str)
    where = pyqtSignal(object, float, bool, object)
    state = pyqtSignal(object)
    ghost = pyqtSignal(object)
    refresh = pyqtSignal()
    aspect = pyqtSignal(float)
    quit = pyqtSignal()
    cmd = pyqtSignal(object)
    status = pyqtSignal(str)
    job_done = pyqtSignal()


class Hooks:
    """Del Runner (hilo) a la interfaz: todo por señales de Qt."""

    def __init__(self, bridge):
        self.b = bridge

    def log(self, msg):
        self.b.log.emit(msg)

    def where(self, path, score, recognized, scores):
        self.b.where.emit(path, float(score or 0.0), bool(recognized), dict(scores or {}))

    def state(self, d):
        self.b.state.emit(dict(d))

    def ghost(self, pos):
        self.b.ghost.emit(pos)


class Panel(QWidget):
    def __init__(self, ctl):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.ctl = ctl
        self.setWindowTitle(ctl.title)
        self.setStyleSheet("QWidget{background:#14171c;color:#e6edf3} QGroupBox{border:1px solid #2d333b;"
                           "border-radius:6px;margin-top:14px;padding-top:4px} QGroupBox::title{left:8px;"
                           "subcontrol-origin:margin;color:#8b949e} QPushButton{background:#21262d;border:1px "
                           "solid #30363d;border-radius:5px;padding:4px 8px} QPushButton:hover{background:#30363d}"
                           " QPushButton:disabled{color:#6e7681} QTreeWidget,QListWidget,QPlainTextEdit{"
                           "background:#0d1117;border:1px solid #30363d} QComboBox,QDoubleSpinBox{background:#0d1117;"
                           "border:1px solid #30363d;padding:2px}")
        lay = QVBoxLayout(self)
        self.lbl_here = QLabel("Aqui: …")
        f = self.lbl_here.font()
        f.setPointSize(f.pointSize() + 2)
        f.setBold(True)
        self.lbl_here.setFont(f)
        lay.addWidget(self.lbl_here)

        # navbar
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Ruta", "Testigo"])
        self.tree.setColumnWidth(0, 210)
        self.tree.setMinimumHeight(150)
        self.tree.currentItemChanged.connect(lambda *_: ctl.select(self.current_path()))
        self.tree.itemDoubleClicked.connect(lambda *_: ctl.go("continue"))
        lay.addWidget(self.tree, 1)
        row = QHBoxLayout()
        self.btn_go = QPushButton("▶ Ir F8")
        self.btn_step = QPushButton("⤼ Paso F10")
        self.btn_into = QPushButton("⤓ Fase F11")
        self.btn_stop = QPushButton("⏹")
        self.btn_stop.setToolTip("Detener (Shift+F5)")
        for b, m in ((self.btn_go, "continue"), (self.btn_step, "step"), (self.btn_into, "into")):
            b.clicked.connect(lambda _c=False, m=m: ctl.go(m))
            row.addWidget(b)
        self.btn_stop.clicked.connect(ctl.stop)
        row.addWidget(self.btn_stop)
        self.btn_bp = QPushButton("●")
        self.btn_bp.setToolTip("Breakpoint: al correr, se detiene al llegar a esta ruta")
        self.btn_bp.clicked.connect(ctl.toggle_bp)
        row.addWidget(self.btn_bp)
        lay.addLayout(row)
        self.btn_edit = QPushButton("✎ Editar  (E)")
        self.btn_edit.setCheckable(True)
        self.btn_edit.setToolTip("Solo en modo edicion se ven y se mueven los puntos y los testigos")
        self.btn_edit.setStyleSheet("QPushButton:checked{background:#1f6feb;border-color:#58a6ff}")
        self.btn_edit.toggled.connect(ctl.set_edit)
        lay.addWidget(self.btn_edit)

        # --- edicion (solo visible en modo edicion)
        self.edit_box = QWidget()
        el = QVBoxLayout(self.edit_box)
        el.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.btn_add = QPushButton("+ Ruta")
        self.btn_add.setToolTip("Ruta hija de la seleccionada (crea su entrada con tap y su regreso con Atras)")
        self.btn_add.clicked.connect(ctl.add_route)
        self.btn_exit = QPushButton("+ Salida")
        self.btn_exit.setToolTip("Otra salida desde la ruta seleccionada a cualquier ruta")
        self.btn_exit.clicked.connect(ctl.add_exit)
        self.btn_del = QPushButton("Borrar ruta")
        self.btn_del.clicked.connect(ctl.delete_route)
        for b in (self.btn_add, self.btn_exit, self.btn_del):
            row.addWidget(b)
        el.addLayout(row)
        self.chk_group = QCheckBox("Grupo: abre en su ultima pestaña (sin pantalla propia)")
        self.chk_group.setToolTip("Como Route::group. Ej. /menu/aventureros: al tocar Aventureros el juego te deja "
                                  "en la ultima pestaña que usaste (atributos, equipo...). Las pantallas reales son "
                                  "las hijas; sus pestañas y el regreso se pueden usar desde cualquier hija.")
        self.chk_group.toggled.connect(ctl.toggle_group)
        el.addWidget(self.chk_group)
        self.chk_alone = QCheckBox("Pantalla aparte: no usa las pestañas del grupo")
        self.chk_alone.setToolTip("Para una ruta dentro de un grupo que abre otra pantalla sin las pestañas (ej. el "
                                  "libro de reflexiones). Su regreso (la flecha) vuelve al grupo.")
        self.chk_alone.toggled.connect(ctl.toggle_alone)
        el.addWidget(self.chk_alone)

        g = QGroupBox("Salidas")
        self.g_exits = g
        gl = QVBoxLayout(g)
        self.exits = QListWidget()
        self.exits.setMinimumHeight(78)
        self.exits.currentItemChanged.connect(lambda *_: ctl.select_exit(self.current_exit()))
        gl.addWidget(self.exits)
        row = QHBoxLayout()
        self.cmb_type = QComboBox()
        self.cmb_type.addItem("Tap", "tap")
        self.cmb_type.addItem("Atras de Android", "back")
        self.cmb_type.currentIndexChanged.connect(lambda *_: ctl.exit_changed())
        row.addWidget(self.cmb_type, 1)
        self.btn_test = QPushButton("▶ Probar")
        self.btn_test.setToolTip("Hace esta salida una vez (sin revisar nada)")
        self.btn_test.clicked.connect(ctl.test_exit)
        row.addWidget(self.btn_test)
        gl.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("pausa"))
        self.spin_delay = QDoubleSpinBox()
        self.spin_delay.setRange(0.0, 5.0)
        self.spin_delay.setSingleStep(0.1)
        self.spin_delay.setSuffix(" s")
        self.spin_delay.setToolTip("Pausa antes del tap: si la pantalla acaba de aparecer, el juego ignora el tap "
                                   "mientras se anima")
        self.spin_delay.valueChanged.connect(lambda *_: ctl.exit_changed())
        row.addWidget(self.spin_delay)
        row.addWidget(QLabel("espera max"))
        self.spin_wait = QDoubleSpinBox()
        self.spin_wait.setRange(0.5, 20.0)
        self.spin_wait.setSingleStep(0.5)
        self.spin_wait.setSuffix(" s")
        self.spin_wait.valueChanged.connect(lambda *_: ctl.exit_changed())
        row.addWidget(self.spin_wait)
        self.btn_del_exit = QPushButton("✕")
        self.btn_del_exit.setToolTip("Borrar esta salida")
        self.btn_del_exit.clicked.connect(ctl.delete_exit)
        row.addWidget(self.btn_del_exit)
        gl.addLayout(row)
        self.lbl_exit = QLabel()
        self.lbl_exit.setWordWrap(True)
        self.lbl_exit.setStyleSheet("color:#8b949e")
        gl.addWidget(self.lbl_exit)
        el.addWidget(g)

        g = QGroupBox("Testigo (middleware)")
        self.g_wit = g
        gl = QVBoxLayout(g)
        self.lbl_wit = QLabel()
        self.lbl_wit.setWordWrap(True)
        gl.addWidget(self.lbl_wit)
        row = QHBoxLayout()
        self.btn_draw = QPushButton("Dibujar")
        self.btn_draw.setToolTip("Con el juego en esta pantalla: arrastra un rectangulo sobre un icono o texto que "
                                 "solo esta pantalla tenga")
        self.btn_draw.clicked.connect(ctl.draw_witness)
        self.btn_sample = QPushButton("+ Muestra")
        self.btn_sample.setToolTip("Otra muestra de la misma zona (mejor con otro fondo). Hasta 4.")
        self.btn_sample.clicked.connect(ctl.add_sample)
        self.btn_clear = QPushButton("Quitar")
        self.btn_clear.clicked.connect(ctl.clear_witness)
        for b in (self.btn_draw, self.btn_sample, self.btn_clear):
            row.addWidget(b)
        gl.addLayout(row)
        el.addWidget(g)

        g = QGroupBox("Pantalla de pieza (para los sets)")
        gl = QVBoxLayout(g)
        self.lbl_layout = QLabel()
        self.lbl_layout.setWordWrap(True)
        gl.addWidget(self.lbl_layout)
        row = QHBoxLayout()
        for key, label, _kind in SETS.LAYOUT_KEYS:
            b = QPushButton(label)
            b.setToolTip("Con el juego en una pantalla de pieza (Arma, Cabeza...), marca esta parte")
            b.clicked.connect(lambda _c=False, k=key: ctl.draw_layout(k))
            row.addWidget(b)
        gl.addLayout(row)
        gl.addWidget(QLabel("En la pantalla de Equipamiento (iconos de las 6 piezas):"))
        row = QHBoxLayout()
        for key, label, _kind in SETS.OVERVIEW_KEYS:
            b = QPushButton(label)
            b.setToolTip("Con el juego en Aventurero/Equipamiento, marca esta parte")
            b.clicked.connect(lambda _c=False, k=key: ctl.draw_layout(k))
            row.addWidget(b)
        gl.addLayout(row)
        el.addWidget(g)
        lay.addWidget(self.edit_box)
        self.edit_box.setVisible(False)

        hint = QLabel("Ctrl+clic: tap al juego · E: editar · Esc: cerrar\nEl depurador y el log estan en kb2pad, "
                      "pestaña MH Outlanders")
        hint.setStyleSheet("color:#8b949e")
        lay.addWidget(hint)
        self.resize(380, 430)

    def current_path(self):
        it = self.tree.currentItem()
        return it.data(0, Qt.ItemDataRole.UserRole) if it else None

    def current_exit(self):
        it = self.exits.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def closeEvent(self, ev):
        self.ctl.quit()
        ev.accept()


# ================================================================ controlador
class Overlay(QObject):
    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.title = cfg.get("title") or "Rutas · MH Outlanders"
        self.path = cfg.get("data")
        from pathlib import Path
        self.path = Path(self.path) if self.path else None
        self.rmap = R.RouteMap.load(self.path) if self.path else R.RouteMap()
        self.sel, self.sel_exit = "/", None
        self.edit = False
        self.sets_layout = SETS.load()["layout"]
        self.show_layout = True
        self.job = None                       # hilo de un set (guardar/aplicar)
        self.job_stop = threading.Event()
        self.here, self.here_score, self.here_ok = None, 0.0, False
        self.assumed = None
        self.runner = None
        self.rec = self.rmap.recognizer()
        self.closing = False
        self.b = _Bridge()
        self.b.log.connect(self._log)
        self.b.where.connect(self._where)
        self.b.state.connect(self._state)
        self.b.ghost.connect(self._ghost)
        self.b.refresh.connect(self.refresh)
        self.b.aspect.connect(self._aspect)
        self.b.quit.connect(self.quit)
        self.b.cmd.connect(self.command)
        self.b.status.connect(self._status)
        self.b.job_done.connect(self._job_done)
        self.source = Source(cfg)
        self.source.log = self.b.log.emit
        self.touch = Touch(cfg, self.b.log.emit)
        self.canvas = Canvas(self)
        self.panel = Panel(self)
        for key, slot in (("F8", lambda: self.go("continue")), ("F10", lambda: self.go("step")),
                          ("F11", lambda: self.go("into")), ("Shift+F5", self.stop), ("Esc", self._esc),
                          ("E", lambda: self.panel.btn_edit.toggle())):
            for w in (self.canvas, self.panel):
                sc = QShortcut(QKeySequence(key), w)
                sc.setContext(Qt.ShortcutContext.WindowShortcut)
                sc.activated.connect(slot)
        self.geo = None
        self.geo_timer = QTimer(self)
        self.geo_timer.setInterval(700)
        self.geo_timer.timeout.connect(self._follow)
        self.raiser = QTimer(self)
        self.raiser.setInterval(1500)
        self.raiser.timeout.connect(self._raise)

    # ---------- arranque / cierre
    def start(self):
        self.headless = bool(self.cfg.get("headless"))
        self._follow()
        self.geo_timer.start()
        if self.headless:
            self._log("Rutas sin ventanas (para un set): se cierra solo al terminar.")
        else:
            self.show_windows()
        self.refresh()
        self.touch.connect_async(lambda w, h: self.b.aspect.emit(w / h))
        if self.source.fake:
            self._aspect(self.source.fake[0].width() / max(1, self.source.fake[0].height()))
        threading.Thread(target=self._live, daemon=True).start()
        if not self.headless:
            self._log("Overlay de rutas abierto. Elige una ruta en el navbar; con '+ Ruta' creas hijas.")

    def show_windows(self):
        """Muestra el lienzo y el panel (si arranco sin ventanas para un set y luego pides el overlay)."""
        self.headless = False
        self.canvas.show()
        self.panel.show()
        self._place_panel()
        for w in (self.canvas, self.panel):
            if not exclude_from_capture(w):
                self._log("Windows no dejo ocultar el overlay de la captura: si el reconocimiento falla, "
                          "mueve el panel fuera del juego.")
                break
        self.raiser.start()
        self.canvas.update()

    def quit(self):
        if self.closing:
            return
        self.closing = True
        self.job_stop.set()
        if self.runner and self.runner.running:
            self.runner.command("stop")
        self.save()
        self.touch.close()
        QApplication.instance().quit()

    def _esc(self):
        if self.canvas.mode or self.canvas.drag:
            self.canvas.mode, self.canvas.drag = "", None
            self.canvas.update()
            return
        self.quit()

    def _aspect(self, a):
        self.canvas.aspect = a
        self.source.aspect = a
        self.canvas.update()

    def _follow(self):
        """El lienzo cubre la ventana de scrcpy (se reacomoda si se mueve)."""
        g = None
        wid = self.cfg.get("wid")
        if wid and not self.cfg.get("fake_frames"):
            try:
                import platform_tools as PT
                g = PT.window_geometry(int(wid) if IS_WINDOWS else wid)
            except Exception:
                g = None
        if g is None:
            g = self.cfg.get("rect")
        if g is None:
            s = QGuiApplication.primaryScreen().geometry()
            g = (s.x(), s.y(), s.width(), s.height())
        g = tuple(int(v) for v in g)
        if g != self.geo:
            self.geo = g
            self.canvas.setGeometry(*g)

    def _place_panel(self):
        if not self.geo:
            return
        x, y, w, h = self.geo
        scr = (QGuiApplication.screenAt(self.canvas.geometry().center()) or QGuiApplication.primaryScreen()).geometry()
        pw = self.panel.width()
        px = x - pw - 8 if x - pw - 8 >= scr.left() else x + 8          # a la izquierda del juego si cabe
        self.panel.setGeometry(px, max(scr.top() + 30, y + 30), pw, min(self.panel.height(), scr.height() - 80))

    def _raise(self):
        if self.canvas.isVisible():
            self.canvas.raise_()
        if self.panel.isVisible():
            self.panel.raise_()

    # ---------- log / guardar
    def _log(self, msg):
        say(msg)
        self.canvas.toast(msg)

    log = _log

    def save(self):
        if self.path:
            try:
                self.rmap.save(self.path)
            except OSError as exc:
                self._log(f"No pude guardar {self.path}: {exc}")

    def changed(self, witness=False):
        if witness:
            self.rec = self.rmap.recognizer()
        self.save()
        self.refresh()

    # ---------- "¿donde estoy?" en vivo
    def _live(self):
        warned = False
        while not self.closing:
            if self.runner is None or not self.runner.running:
                try:
                    img = self.source.grab()
                    # empate entre testigos parecidos: se queda en la que ya reconocia
                    sid, score, sc = self.rec.identify(img, [self.here] if self.here_ok else [])
                    cur = sid
                    if cur is None and self.assumed and not self.rmap.witness(self.assumed):
                        cur = self.assumed
                    self.b.where.emit(cur, float(score or 0), sid is not None, sc)
                    warned = False
                except M.MacroError as exc:
                    if not warned:
                        self.b.log.emit(f"Sin captura: {exc}")
                        warned = True
                except Exception as exc:
                    if not warned:
                        self.b.log.emit(f"Error al reconocer: {exc!r}")
                        warned = True
            time.sleep(LIVE_S if self.source.kind != "adb" else 0.1)

    def _where(self, path, score, ok, scores):
        prev = self.here
        self.here, self.here_score, self.here_ok = path, score, ok
        tied = self.rec.ties(scores) if path is None and scores else []
        if path is None and len(tied) > 1:
            txt = ("Aqui: <span style='color:#ff9a3c'>? empate " +
                   " / ".join(f"{t} {scores[t]:.2f}" for t in tied[:3]) + "</span>")
        elif path is None:
            txt = "Aqui: <span style='color:#ff9a3c'>? desconocida</span>"
        elif ok:
            txt = f"Aqui: <span style='color:#3fdc6f'>{path} ✓ {score:.2f}</span>"
        else:
            txt = f"Aqui: <span style='color:#ffd24d'>{path} (a ciegas)</span>"
        src = self.source.kind
        self.panel.lbl_here.setText(txt + (f" <span style='color:#6e7681;font-size:small'>· {src}</span>"
                                           if src else ""))
        if self.sel and self.rmap.witness(self.sel) and self.sel in scores:
            self._wit_label(scores.get(self.sel))
        if prev != path:
            self._paint_tree()

    # ---------- navbar
    def refresh(self):
        p = self.panel
        cur = self.sel
        p.tree.blockSignals(True)
        p.tree.clear()
        items = {}
        for path in self.rmap.paths():
            parent = R.parent_of(path)
            name = "/" if path == "/" else "/" + path.rsplit("/", 1)[1]
            it = QTreeWidgetItem([name, ""])
            it.setData(0, Qt.ItemDataRole.UserRole, path)
            it.setToolTip(0, path)
            if parent in items:
                items[parent].addChild(it)
            else:
                p.tree.addTopLevelItem(it)
            items[path] = it
        p.tree.expandAll()
        if cur in items:
            p.tree.setCurrentItem(items[cur])
        p.tree.blockSignals(False)
        self._paint_tree()
        self.select(cur if cur in items else "/", keep_exit=True)
        self._layout_label()

    def _paint_tree(self):
        p = self.panel
        stack = []
        root = p.tree.invisibleRootItem()
        stack.extend(root.child(i) for i in range(root.childCount()))
        while stack:
            it = stack.pop()
            path = it.data(0, Qt.ItemDataRole.UserRole)
            scr = self.rmap.screens.get(path) or {}
            name = "/" if path == "/" else "/" + path.rsplit("/", 1)[1]
            group = self.rmap.is_group(path)
            it.setText(0, ("● " if scr.get("bp") else "") + ("⧉ " if group else "↗ " if scr.get("alone") else "")
                       + name)
            w = self.rmap.witness(path)
            it.setText(1, "grupo" if group else f"✓ {len(w['samples'])}" if w else "—")
            here = path == self.here
            f = it.font(0)
            f.setBold(here)
            it.setFont(0, f)
            color = QColor("#3fdc6f") if here and self.here_ok else QColor("#ffd24d") if here else \
                QColor("#ff6b6b") if scr.get("bp") else QColor("#e6edf3")
            it.setForeground(0, color)
            stack.extend(it.child(i) for i in range(it.childCount()))

    def select(self, path, keep_exit=False):
        if not path:
            return
        self.sel = path
        p = self.panel
        p.g_exits.setTitle(f"Salidas de {path}")
        p.g_wit.setTitle(f"Testigo de {path} (middleware)")
        prev = self.sel_exit if keep_exit else None
        p.exits.blockSignals(True)
        p.exits.clear()
        entries = [e for e in self.rmap.exits if e["to"] == path and e["from"] == R.parent_of(path)]
        rows = [(e, f"⇢ entrada desde {e['from']}") for e in entries]
        rows += [(e, ("⇠ regreso a " if e["to"] == R.parent_of(path) else "→ ") + e["to"])
                 for e in self.rmap.exits_from(path)]
        for g in self.rmap.groups_above(path):        # pestañas y regreso del grupo: valen desde aqui
            rows += [(e, f"↥ {e['to']}  (del grupo)") for e in self.rmap.exits_from(g) if e["to"] != path]
        first = None
        for e, label in rows:
            kind = "Atras" if e["type"] == "back" else "tap"
            it = QListWidgetItem(f"{label}   ({kind})")
            it.setData(Qt.ItemDataRole.UserRole, e["id"])
            p.exits.addItem(it)
            if e["id"] == prev or (first is None and prev is None):
                first = it
        p.exits.blockSignals(False)
        if first is not None:
            p.exits.setCurrentItem(first)
        self.select_exit(p.current_exit())
        p.chk_group.blockSignals(True)
        p.chk_group.setChecked(self.rmap.is_group(path))
        p.chk_group.setEnabled(path != "/")
        p.chk_group.blockSignals(False)
        p.chk_alone.blockSignals(True)
        p.chk_alone.setChecked(self.rmap.is_alone(path))
        p.chk_alone.setVisible(bool(self.rmap._groups_raw(path)))
        p.chk_alone.blockSignals(False)
        self._wit_label()
        p.btn_del.setEnabled(path != "/")

    def _wit_label(self, now=None):
        w = self.rmap.witness(self.sel)
        p = self.panel
        group = self.rmap.is_group(self.sel)
        p.btn_draw.setEnabled(not group)
        if group:
            p.lbl_wit.setText("Es un grupo: no tiene pantalla propia, se reconoce por sus rutas hijas "
                              "(ponle testigo a cada una).")
            p.btn_sample.setEnabled(False)
            p.btn_clear.setEnabled(False)
            return
        if not w:
            p.lbl_wit.setText("Sin testigo: a esta ruta se llega a ciegas. Abre la pantalla en el juego y "
                              "presiona Dibujar.")
        else:
            txt = f"{len(w['samples'])} muestra(s), zona {w['size'][0]}x{w['size'][1]}"
            if now is not None:
                col = "#3fdc6f" if now >= R.THRESHOLD else "#ff9a3c"
                txt += f" · <span style='color:{col}'>ahora {now:.2f}</span>"
            p.lbl_wit.setText(txt)
        p.btn_sample.setEnabled(bool(w))
        p.btn_clear.setEnabled(bool(w))

    def select_exit(self, eid):
        self.sel_exit = eid
        p = self.panel
        e = self.rmap.exit(eid) if eid is not None else None
        for w in (p.cmb_type, p.spin_wait, p.spin_delay, p.btn_test, p.btn_del_exit):
            w.setEnabled(e is not None)
        if e:
            for w in (p.cmb_type, p.spin_wait, p.spin_delay):
                w.blockSignals(True)
            p.cmb_type.setCurrentIndex(max(0, p.cmb_type.findData(e["type"])))
            p.spin_wait.setValue(float(e.get("wait", 4.0)))
            p.spin_delay.setValue(float(e.get("delay", R.DELAY)))
            for w in (p.cmb_type, p.spin_wait, p.spin_delay):
                w.blockSignals(False)
            where = (f"cualquier pestaña de {e['from']} (grupo)" if self.rmap.is_group(e["from"]) else
                     f"la pantalla {e['from']}")
            if e["type"] == "tap":
                p.lbl_exit.setText(f"Este tap se hace en {where}. Arrastra (o haz clic) el punto verde sobre el "
                                   "juego para moverlo.")
            else:
                p.lbl_exit.setText(f"Tecla Atras de Android estando en {where}.")
        else:
            p.lbl_exit.setText("")
        self.canvas.update()

    # ---------- edicion
    def add_route(self):
        parent = self.sel or "/"
        name, ok = QInputDialog.getText(self.panel, "Nueva ruta", f"Nombre (hija de {parent}):")
        if not ok or not name.strip():
            return
        try:
            path = self.rmap.add_route(parent, name)
        except ValueError as exc:
            self._log(str(exc))
            return
        entry = next(e for e in self.rmap.exits if e["to"] == path and e["from"] == parent)
        self.sel, self.sel_exit = path, entry["id"]
        self.changed()
        self._log(f"Ruta {path} creada. Pon el juego en {parent} y coloca el punto verde donde se toca para "
                  f"entrar; prueba con ▶ Probar.")

    def add_exit(self):
        frm = self.sel or "/"
        targets = [p for p in self.rmap.paths() if p != frm]
        if not targets:
            return
        to, ok = QInputDialog.getItem(self.panel, "Nueva salida", f"Desde {frm} hacia:", targets, 0, False)
        if not ok:
            return
        e = self.rmap.add_exit(frm, to)
        self.sel_exit = e["id"]
        self.changed()
        self._log(f"Salida {frm} → {to}: coloca el punto verde (con el juego en {frm}).")

    def delete_route(self):
        path = self.sel
        if not path or path == "/":
            return
        if QMessageBox.question(self.panel, "Borrar", f"¿Borrar {path} y sus rutas hijas?") != \
                QMessageBox.StandardButton.Yes:
            return
        self.rmap.remove_route(path)
        self.sel = R.parent_of(path) or "/"
        self.changed(witness=True)

    def delete_exit(self):
        if self.sel_exit is None:
            return
        self.rmap.remove_exit(self.sel_exit)
        self.sel_exit = None
        self.changed()

    def exit_changed(self):
        e = self.rmap.exit(self.sel_exit) if self.sel_exit is not None else None
        if not e:
            return
        e["type"] = self.panel.cmb_type.currentData()
        e["wait"] = round(self.panel.spin_wait.value(), 2)
        e["delay"] = round(self.panel.spin_delay.value(), 2)
        self.save()
        self.select(self.sel, keep_exit=True)

    def point_moved(self, eid):
        e = self.rmap.exit(eid)
        if e:
            self.save()
            self._log(f"Punto {e['from']} → {e['to']}: ({e['pos'][0]:.3f}, {e['pos'][1]:.3f})")

    def toggle_group(self, on):
        path = self.sel
        try:
            self.rmap.set_group(path, on)
        except ValueError as exc:
            self._log(str(exc))
            return
        if on:
            self._log(f"{path} ahora es grupo: crea sus pestañas como hijas (+ Ruta), cada una con su testigo. "
                      "El tap de cada pestaña vale desde cualquier hija.")
        self.changed(witness=True)

    def toggle_alone(self, on):
        path = self.sel
        try:
            self.rmap.set_alone(path, on)
        except ValueError as exc:
            self._log(str(exc))
            return
        if on:
            self._log(f"{path} es pantalla aparte: pon su regreso (la flecha ←) en 'Salidas' y su testigo en algo "
                      "fijo de esa pantalla.")
        self.changed()

    def toggle_bp(self):
        scr = self.rmap.screens.setdefault(self.sel, {})
        scr["bp"] = not scr.get("bp")
        if not scr["bp"]:
            scr.pop("bp")
        self.save()
        self._paint_tree()

    def test_exit(self):
        e = self.rmap.exit(self.sel_exit) if self.sel_exit is not None else None
        if not e:
            return
        if e["type"] == "back":
            self._log(f"Probar: Atras ({e['from']} → {e['to']})")
            threading.Thread(target=self.touch.back, daemon=True).start()
        else:
            self._log(f"Probar: tap ({e['pos'][0]:.3f}, {e['pos'][1]:.3f}) ({e['from']} → {e['to']})")
            threading.Thread(target=self.touch.tap, args=(list(e["pos"]),), daemon=True).start()

    # ---------- sets: calibracion de la pantalla de pieza
    def _layout_label(self):
        miss = SETS.layout_missing({"layout": self.sets_layout})
        omiss = SETS.overview_missing({"layout": self.sets_layout})
        txt = ("Pieza calibrada ✓ (se ve en morado)" if not miss else
               "Falta: " + ", ".join(miss) + ". Abre una pantalla de pieza (Arma, Cabeza…).")
        txt += ("  ·  Iconos de Equipamiento ✓" if not omiss else
                "  ·  Iconos de Equipamiento (opcional, mejora la busqueda): falta " + ", ".join(omiss))
        if self.sets_layout.get("icon_k"):
            txt += f" (tamaño en la cuadricula {self.sets_layout['icon_k']})"
        self.panel.lbl_layout.setText(txt)

    def draw_layout(self, key):
        if not self.edit:
            self.panel.btn_edit.setChecked(True)
        self.canvas.mode = "layout:" + key
        self.canvas.activateWindow()
        self.canvas.update()

    def finish_layout(self, key, value):
        def put(d):
            d["layout"][key] = value
        self.sets_layout = SETS.update(put)["layout"]
        self._layout_label()
        self._log(f"Pantalla de pieza: {key} guardado.")
        say("@sets")                          # la pestaña de kb2pad se actualiza
        self.canvas.update()

    # ---------- sets: comandos de la pestaña (por stdin)
    def command(self, c):
        what = c.get("cmd")
        if what == "show":
            if self.headless:
                self.show_windows()
                self._log("Overlay de rutas abierto.")
            else:
                self.panel.raise_()
                self.panel.activateWindow()
            return
        if what == "set_stop":
            self.job_stop.set()
            if self.runner and self.runner.running:
                self.runner.command("stop")
            return
        if what not in ("set_save", "set_apply"):
            return
        if (self.job and self.job.is_alive()) or (self.runner and self.runner.running):
            self._log("Ya hay algo corriendo; detenlo primero.")
            return
        name = (c.get("name") or "").strip()
        if not name:
            return
        self.job_stop.clear()
        job = SETS.SetJob(self.source.grab, self.touch, self._navigate, self.b.log.emit, self.b.status.emit,
                          self.job_stop)

        def run():
            out, err = None, None
            try:
                if not self.touch.ready.wait(20):           # el overlay acaba de abrir: esperar los toques
                    raise SETS.SetError("los toques no conectaron")
                out = (job.save if what == "set_save" else job.apply)(name)
            except (SETS.SetError, M.MacroError) as exc:
                err = exc
                self.b.log.emit(f"Set '{name}': {exc}")
            except Exception as exc:
                err = f"error inesperado {exc!r}"
                self.b.log.emit(f"Set '{name}': {err}")
            finally:
                say("@setdone " + json.dumps(SETS.summary(what, name, out, err), ensure_ascii=False))
                self.b.job_done.emit()

        busy = ("Guardando" if what == "set_save" else "Aplicando") + f" el set '{name}'…"
        self._log(busy)
        say("@setbusy " + busy)
        self.job = threading.Thread(target=run, daemon=True)
        self.job.start()

    def _navigate(self, goal):
        """Desde el hilo del set: corre una ruta y espera (si se pausa por error, espera tu F8)."""
        r = R.Runner(self.rmap, self.source.grab, RouteActions(self.touch), Hooks(self.b), [])
        self.runner = r
        r.start(goal, "continue", assumed=self.assumed, last=self.here if self.here_ok else None)
        r.thread.join()
        self.assumed = r.assumed
        return r.reached and not self.job_stop.is_set()

    def _status(self, text):
        self.canvas.status = "🛡 " + text
        self.canvas.update()

    def _job_done(self):
        self.canvas.status = ""
        self.canvas.update()
        say("@sets")
        if self.headless:
            QTimer.singleShot(300, self.quit)     # sin ventanas: era solo para el set

    def set_edit(self, on):
        """Modo edicion: solo asi se ven y se mueven los puntos y los testigos (un clic suelto ya no los mueve)."""
        self.edit = bool(on)
        if not on:
            self.canvas.mode, self.canvas.drag = "", None
        self.panel.edit_box.setVisible(self.edit)
        self.panel.adjustSize()
        self.panel.resize(380, self.panel.sizeHint().height())
        self.canvas.update()
        say("Modo edicion " + ("activado" if on else "desactivado"))

    def draw_witness(self):
        if not self.edit:
            self.panel.btn_edit.setChecked(True)
        self.canvas.mode = "witness"
        self.canvas.activateWindow()
        self.canvas.update()
        self._log(f"Con el juego en {self.sel}: arrastra un rectangulo sobre algo que solo esa pantalla tenga.")

    def finish_witness(self, rect):
        path = self.sel

        def job():
            try:
                frame = self.source.grab()
                w = self.rmap.set_witness(path, frame, rect)
                self.b.log.emit(f"Testigo de {path}: zona {w['size'][0]}x{w['size'][1]} guardada.")
            except M.MacroError as exc:
                self.b.log.emit(f"No pude capturar: {exc}")
                return
            self.rec = self.rmap.recognizer()
            self.save()
            self.b.refresh.emit()

        threading.Thread(target=job, daemon=True).start()

    def add_sample(self):
        path = self.sel

        def job():
            try:
                n = self.rmap.add_sample(path, self.source.grab())
                self.b.log.emit(f"Muestra {n} de {path} guardada.")
            except (M.MacroError, ValueError) as exc:
                self.b.log.emit(str(exc))
                return
            self.rec = self.rmap.recognizer()
            self.save()
            self.b.refresh.emit()

        threading.Thread(target=job, daemon=True).start()

    def clear_witness(self):
        self.rmap.clear_witness(self.sel)
        self.changed(witness=True)

    # ---------- depurador
    def go(self, mode):
        if self.job and self.job.is_alive() and not (self.runner and self.runner.paused):
            self._log("Hay un set corriendo (Detener en la pestaña MH Outlanders).")
            return
        r = self.runner
        if r and r.running:
            if r.paused:
                r.command(mode)
            elif mode in ("step", "into"):
                r.command(mode)                       # se detiene en el siguiente punto
            return
        goal = self.sel or "/"
        bps = [p for p, s in self.rmap.screens.items() if s.get("bp")]
        self.runner = R.Runner(self.rmap, self.source.grab, RouteActions(self.touch), Hooks(self.b), bps)
        self.runner.start(goal, mode, assumed=self.assumed or (self.here if not self.here_ok else None),
                          last=self.here if self.here_ok else None)
        self.canvas.status = f"▶ ir a {goal}"
        self.canvas.update()

    def stop(self):
        if self.runner and self.runner.running:
            self.runner.command("stop")

    def _ghost(self, pos):
        self.canvas.ghost = pos
        self.canvas.update()

    def _state(self, d):
        """El detalle va a la pestaña MH Outlanders de kb2pad; sobre el juego, una linea."""
        say("@state " + json.dumps(d, ensure_ascii=False, default=str))
        if d.get("done"):
            self.canvas.status = ""
            if self.runner:
                self.assumed = self.runner.assumed
        elif d.get("paused"):
            self.canvas.status = f"⏸ {d.get('reason', '')}   ·   F8 seguir · F10 paso · F11 fase · Shift+F5 detener"
            if getattr(self, "headless", False):
                self.show_windows()               # una ruta se atoro: aparece el overlay para que lo arregles
                self._log("La ruta se pauso: se abrio el overlay para que la revises (F8 sigue).")
        elif d.get("stack"):
            to = d.get("to") or ""
            self.canvas.status = f"▶ {d.get('at', '')} → {to}   ·   fase: {d.get('phase', '')}"
        self.canvas.update()


# ================================================================ main
def main(argv=None):
    if IS_WINDOWS:
        try:
            import engine_win
            engine_win._fix_stdio()
        except Exception:  # noqa: BLE001
            pass
    stream = getattr(sys.stdin, "buffer", None) or sys.stdin
    raw = stream.readline()
    try:
        cfg = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
    except ValueError:
        cfg = {}
    app = QApplication(list(argv or sys.argv[:1]))
    app.setQuitOnLastWindowClosed(False)
    ov = Overlay(cfg)
    ov.start()

    def watch_stdin():                         # la GUI cierra stdin = cerrar el overlay
        try:
            for line in stream:
                text = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
                text = text.strip()
                if text == "quit":
                    break
                if text.startswith("{"):
                    try:
                        ov.b.cmd.emit(json.loads(text))
                    except ValueError:
                        pass
        except (OSError, ValueError):
            pass
        ov.b.quit.emit()                       # señal: el cierre corre en el hilo de Qt

    threading.Thread(target=watch_stdin, daemon=True).start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
