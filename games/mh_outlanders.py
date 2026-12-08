"""
Sets de MH Outlanders (experimental) - solo sirve para Monster Hunter Outlanders.

Primer paso del gestor de sets: llegar solo a la pantalla de Aventureros desde donde estes. La pestaña:
1. Aprende las pantallas: con el juego en cada una, "Capturar como esta pantalla" guarda su testigo.
2. Dice en que pantalla estas ("¿Donde estoy?").
3. Navega a Menu / Aventurero (Atributo o Equipamiento), o solo simula lo que haria.
4. Deja ajustar los puntos que toca (sobre una captura) y probarlos uno por uno.

Las coordenadas salen de capturas del POCO F7 (2772x1280) y estan de 0 a 1, igual que los botones tactiles.
Datos: CONFIG_DIR/mh_outlanders.json (muestras, puntos y modo de Atras).
"""
import atexit
import threading

from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QGroupBox, QHBoxLayout, QHeaderView,
                             QLabel, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
                             QWidget)

import config as C
import macros as M

DATA_PATH = C.CONFIG_DIR / "mh_outlanders.json"

# La ruta de arriba a la izquierda ("Aventurero/Equipamiento/Arma"). Empieza despues de la hora de la barra
# de estado (que a veces se dibuja encima) y llega hasta donde termina "/Arma".
CRUMB = {"rect": (0.120, 0.012, 0.335, 0.085), "size": (128, 20), "filter": "hp"}

PROFILE = {
    "id": "mh_outlanders",
    "threshold": 0.80,
    "min_gap": 0.06,
    "screens": {
        "campo": {"label": "Campo (aldea)", "no_back": True,
                  "hint": "En la aldea, sin menus abiertos (se reconoce por el boton de cuadritos de arriba a "
                          "la derecha).",
                  "witness": {"rect": (0.893, 0.020, 0.940, 0.105), "size": (24, 20)}},
        "menu": {"label": "Menu", "hint": "El menu principal abierto (se reconoce por el boton Aventureros).",
                 "witness": {"rect": (0.672, 0.500, 0.735, 0.605), "size": (26, 20)}},
        "aventurero_atributo": {"label": "Aventurero/Atributo", "witness": CRUMB, "threshold": 0.70},
        "aventurero_equipamiento": {"label": "Aventurero/Equipamiento", "witness": CRUMB, "threshold": 0.70},
        "equip_arma": {"label": "Aventurero/Equipamiento/Arma", "witness": CRUMB, "threshold": 0.70},
        "equip_cabeza": {"label": "Aventurero/Equipamiento/Armadura de cabeza", "witness": CRUMB,
                         "threshold": 0.70},
        "aventureros_lista": {"label": "Aventureros (lista)", "witness": CRUMB, "threshold": 0.70,
                              "hint": "La lista que sale al tocar el retrato de abajo a la izquierda."},
    },
    "points": {
        "abrir_menu": ((0.916, 0.059), "Campo: boton del menu (cuadritos, arriba a la derecha)"),
        "cerrar_menu": ((0.914, 0.046), "Menu: cerrar (X)"),
        "menu_aventureros": ((0.703, 0.547), "Menu: Aventureros"),
        "tab_atributo": ((0.914, 0.164), "Aventurero: pestaña Atributo (columna derecha, 1a)"),
        "tab_equipamiento": ((0.914, 0.294), "Aventurero: pestaña Equipamiento (columna derecha, 2a)"),
        "atras": ((0.908, 0.046), "Flecha de regresar (solo si Atras = 'toque en pantalla')"),
    },
    "edges": [
        {"from": "campo", "to": "menu", "point": "abrir_menu"},
        {"from": "menu", "to": "campo", "point": "cerrar_menu"},
        {"from": "menu", "to": "aventurero_atributo", "point": "menu_aventureros"},
        {"from": "aventurero_atributo", "to": "aventurero_equipamiento", "point": "tab_equipamiento"},
        {"from": "aventurero_equipamiento", "to": "aventurero_atributo", "point": "tab_atributo"},
    ],
    "targets": ["aventurero_atributo", "aventurero_equipamiento", "menu", "campo"],
}


def default_points():
    return {k: list(v[0]) for k, v in PROFILE["points"].items()}


# ================================================================ vista previa
class ShotView(QWidget):
    """La ultima captura con la zona testigo de cada pantalla y los puntos de la ruta."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pix = None
        self.sid = None
        self.points = {}
        self.setMinimumHeight(260)

    def set_shot(self, img, sid, points):
        self.pix = QPixmap.fromImage(img)
        self.sid, self.points = sid, dict(points)
        self.update()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(20, 20, 24))
        if self.pix is None:
            p.setPen(QColor(170, 170, 170))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Sin captura todavia")
            return
        pw, ph = self.pix.width(), self.pix.height()
        s = min(self.width() / pw, self.height() / ph)
        r = QRectF((self.width() - pw * s) / 2, (self.height() - ph * s) / 2, pw * s, ph * s)
        p.drawPixmap(r.toRect(), self.pix)
        drawn = set()
        for sid, scr in PROFILE["screens"].items():
            x0, y0, x1, y1 = scr["witness"]["rect"]
            key = (x0, y0, x1, y1)
            hit = sid == self.sid
            if key in drawn and not hit:
                continue
            drawn.add(key)
            p.setPen(QPen(QColor(80, 220, 120) if hit else QColor(255, 210, 60, 160), 3 if hit else 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(r.x() + x0 * r.width(), r.y() + y0 * r.height(),
                              (x1 - x0) * r.width(), (y1 - y0) * r.height()))
        p.setPen(QPen(QColor(255, 80, 80), 2))
        for name, (x, y) in self.points.items():
            c = QPointF(r.x() + x * r.width(), r.y() + y * r.height())
            p.drawEllipse(c, 6, 6)
            p.drawText(QPointF(c.x() + 8, c.y() + 4), name)


# ================================================================ pestaña
class _Bridge(QObject):
    log = pyqtSignal(str)
    shot = pyqtSignal(QImage, object, object)
    done = pyqtSignal()


class SetsMHTab(QWidget):
    """Pestaña "Sets MH Outlanders" (experimental)."""

    def __init__(self, sc_getter, pick_point, main_log=None, parent=None):
        super().__init__(parent)
        self.sc_getter = sc_getter              # -> valores de la pestaña Juego (adb, serial)
        self.pick_point = pick_point            # (sc, pos, titulo) -> [x, y] o None
        self.main_log = main_log
        self.data = M.load_data(DATA_PATH)
        self.data.setdefault("samples", {})
        pts = default_points()
        pts.update({k: v for k, v in (self.data.get("points") or {}).items() if k in pts})
        self.data["points"] = pts
        self.data.setdefault("back", "android")
        self.phone = None
        self.phone_key = None
        self.busy = False
        self.stop_ev = threading.Event()
        self.bridge = _Bridge()
        self.bridge.log.connect(self._log)
        self.bridge.shot.connect(self._on_shot)
        self.bridge.done.connect(self._done)
        atexit.register(self._close_phone)

        lay = QVBoxLayout(self)
        intro = QLabel("<b>Experimental, solo para Monster Hunter Outlanders.</b> Primer paso del gestor de sets: "
                       "llegar solo a la pantalla del Aventurero desde donde estes. Antes de navegar, enseñale "
                       "las pantallas: abre cada una en el juego y presiona <i>Capturar como esta pantalla</i> "
                       "(1 a 4 veces, mejor con fondos distintos).")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        # --- 1. pantallas
        g = QGroupBox("1. Pantallas que reconoce")
        gl = QVBoxLayout(g)
        self.tbl = QTableWidget(0, 3)
        self.tbl.setHorizontalHeaderLabels(["Pantalla", "Muestras", "Ultimo puntaje"])
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.verticalHeader().setVisible(False)
        self.screen_ids = list(PROFILE["screens"])
        self.tbl.setRowCount(len(self.screen_ids))
        for row, sid in enumerate(self.screen_ids):
            it = QTableWidgetItem(PROFILE["screens"][sid]["label"])
            it.setToolTip(PROFILE["screens"][sid].get("hint", "La ruta de arriba a la izquierda dice esto."))
            self.tbl.setItem(row, 0, it)
            self.tbl.setItem(row, 1, QTableWidgetItem())
            self.tbl.setItem(row, 2, QTableWidgetItem())
        self.tbl.selectRow(0)
        self.tbl.setMinimumHeight(240)
        gl.addWidget(self.tbl)
        row = QHBoxLayout()
        self.btn_sample = QPushButton("Capturar como esta pantalla")
        self.btn_sample.setToolTip("Con el juego en la pantalla seleccionada en la tabla: guarda su testigo")
        self.btn_sample.clicked.connect(self.capture_sample)
        self.btn_clear = QPushButton("Borrar muestras")
        self.btn_clear.clicked.connect(self.clear_samples)
        self.btn_where = QPushButton("¿Donde estoy?")
        self.btn_where.clicked.connect(self.where)
        for b in (self.btn_sample, self.btn_clear, self.btn_where):
            row.addWidget(b)
        row.addStretch()
        self.lbl_where = QLabel()
        row.addWidget(self.lbl_where)
        gl.addLayout(row)
        lay.addWidget(g)

        # --- 2. navegar
        g = QGroupBox("2. Ir a una pantalla")
        gl = QHBoxLayout(g)
        self.cmb_target = QComboBox()
        for sid in PROFILE["targets"]:
            self.cmb_target.addItem(PROFILE["screens"][sid]["label"], sid)
        gl.addWidget(self.cmb_target)
        self.chk_dry = QCheckBox("Solo simular (no toca el celular)")
        self.chk_dry.setChecked(True)
        gl.addWidget(self.chk_dry)
        self.btn_go = QPushButton("Ir")
        self.btn_go.clicked.connect(self.go)
        self.btn_stop = QPushButton("Detener")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_ev.set)
        gl.addWidget(self.btn_go)
        gl.addWidget(self.btn_stop)
        gl.addStretch()
        lay.addWidget(g)

        # --- 3. puntos
        g = QGroupBox("3. Toques de la ruta")
        gl = QVBoxLayout(g)
        self.tbl_pts = QTableWidget(0, 2)
        self.tbl_pts.setHorizontalHeaderLabels(["Punto", "Posicion"])
        self.tbl_pts.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_pts.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_pts.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_pts.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_pts.verticalHeader().setVisible(False)
        self.point_ids = list(PROFILE["points"])
        self.tbl_pts.setRowCount(len(self.point_ids))
        for r, pid in enumerate(self.point_ids):
            self.tbl_pts.setItem(r, 0, QTableWidgetItem(PROFILE["points"][pid][1]))
            self.tbl_pts.setItem(r, 1, QTableWidgetItem())
        self.tbl_pts.selectRow(0)
        self.tbl_pts.setMinimumHeight(210)
        gl.addWidget(self.tbl_pts)
        row = QHBoxLayout()
        self.btn_pick = QPushButton("Elegir en captura...")
        self.btn_pick.clicked.connect(self.edit_point)
        self.btn_tap = QPushButton("Tocar este punto")
        self.btn_tap.setToolTip("Prueba: un tap real en el celular")
        self.btn_tap.clicked.connect(self.test_tap)
        self.btn_reset = QPushButton("Restablecer")
        self.btn_reset.clicked.connect(self.reset_point)
        for b in (self.btn_pick, self.btn_tap, self.btn_reset):
            row.addWidget(b)
        row.addStretch()
        row.addWidget(QLabel("Atras:"))
        self.cmb_back = QComboBox()
        self.cmb_back.addItem("Tecla Atras de Android", "android")
        self.cmb_back.addItem("Toque en pantalla (punto 'atras')", "tap")
        self.cmb_back.setCurrentIndex(max(0, self.cmb_back.findData(self.data["back"])))
        self.cmb_back.currentIndexChanged.connect(self._back_changed)
        row.addWidget(self.cmb_back)
        self.btn_back = QPushButton("Probar Atras")
        self.btn_back.clicked.connect(self.test_back)
        row.addWidget(self.btn_back)
        gl.addLayout(row)
        lay.addWidget(g)

        # --- captura y log
        self.view = ShotView()
        lay.addWidget(self.view, 1)
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(1000)
        self.logbox.setMinimumHeight(140)
        lay.addWidget(self.logbox)
        self._refresh()

    # ---------- datos
    def _save(self):
        try:
            M.save_data(DATA_PATH, self.data)
        except OSError as exc:
            self._log(f"No pude guardar {DATA_PATH}: {exc}")

    def _refresh(self, scores=None):
        for row, sid in enumerate(self.screen_ids):
            n = len(self.data["samples"].get(sid) or [])
            self.tbl.item(row, 1).setText(f"{n}/{M.MAX_SAMPLES}" if n else "falta")
            if scores is not None:
                v = scores.get(sid)
                self.tbl.item(row, 2).setText("" if v is None else f"{v:.2f}")
        for r, pid in enumerate(self.point_ids):
            x, y = self.data["points"][pid]
            self.tbl_pts.item(r, 1).setText(f"({x:.3f}, {y:.3f})")

    def _log(self, text):
        self.logbox.appendPlainText(text)
        if self.main_log:
            self.main_log(f"[sets MH] {text}")

    def _get_phone(self):
        sc = self.sc_getter() or {}
        key = (C.tool_path(sc, "adb"), C.effective_serial(sc), C.tool_path(sc, "scrcpy"))
        if self.phone is None or self.phone_key != key:
            self._close_phone()
            self.phone = M.Phone(sc, log=self.bridge.log.emit)
            self.phone_key = key
        return self.phone

    def _close_phone(self):
        if self.phone is not None:
            self.phone.close()
            self.phone = None

    # ---------- trabajo en segundo plano (adb tarda)
    def _run(self, fn):
        if self.busy:
            return
        self.busy = True
        self.stop_ev.clear()
        for b in (self.btn_sample, self.btn_clear, self.btn_where, self.btn_go, self.btn_tap, self.btn_back,
                  self.btn_pick):
            b.setEnabled(False)
        self.btn_stop.setEnabled(True)
        phone = self._get_phone()

        def work():
            try:
                fn(phone)
            except M.MacroError as exc:
                self.bridge.log.emit(f"Error: {exc}")
            except Exception as exc:                 # un error de la macro no debe tumbar kb2pad
                self.bridge.log.emit(f"Error inesperado: {exc!r}")
            finally:
                self.bridge.done.emit()

        threading.Thread(target=work, daemon=True).start()

    def _done(self):
        self.busy = False
        for b in (self.btn_sample, self.btn_clear, self.btn_where, self.btn_go, self.btn_tap, self.btn_back,
                  self.btn_pick):
            b.setEnabled(True)
        self.btn_stop.setEnabled(False)

    def _on_shot(self, img, sid, scores):
        self.view.set_shot(img, sid, self.data["points"])
        self._refresh(scores or {})
        if scores:
            label = PROFILE["screens"][sid]["label"] if sid else "no la reconozco"
            best = max(scores.values())
            self.lbl_where.setText(f"Pantalla: <b>{label}</b> ({best:.2f})")

    def _recognizer(self):
        return M.Recognizer(PROFILE, self.data["samples"])

    # ---------- 1. pantallas
    def _selected_screen(self):
        row = self.tbl.currentRow()
        return self.screen_ids[row] if 0 <= row < len(self.screen_ids) else None

    def capture_sample(self):
        sid = self._selected_screen()
        if not sid:
            return
        witness = PROFILE["screens"][sid]["witness"]

        def job(phone):
            img = phone.shot()
            s = M.sample(img, witness)
            lst = self.data["samples"].setdefault(sid, [])
            lst.append(s)
            del lst[:-M.MAX_SAMPLES]                 # se quedan las 4 mas recientes
            self._save()
            rec = self._recognizer()
            got, score, scores = rec.identify(img)
            self.bridge.shot.emit(img, got, scores)
            label = PROFILE["screens"][sid]["label"]
            self.bridge.log.emit(f"Muestra {len(lst)} de '{label}' guardada.")
            others = sorted(((v, k) for k, v in scores.items() if k != sid), reverse=True)
            if others and others[0][0] >= rec_threshold(others[0][1]):
                self.bridge.log.emit(f"  Ojo: '{PROFILE['screens'][others[0][1]]['label']}' tambien se parece "
                                     f"({others[0][0]:.2f}). ¿Seguro que estabas en '{label}'?")

        self._run(job)

    def clear_samples(self):
        sid = self._selected_screen()
        if sid and self.data["samples"].pop(sid, None) is not None:
            self._save()
            self._log(f"Muestras de '{PROFILE['screens'][sid]['label']}' borradas.")
            self._refresh()

    def where(self):
        def job(phone):
            img = phone.shot()
            sid, score, scores = self._recognizer().identify(img)
            self.bridge.shot.emit(img, sid, scores)
            if not scores:
                self.bridge.log.emit("Todavia no hay muestras: captura las pantallas primero (paso 1).")
                return
            top = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:3]
            self.bridge.log.emit("¿Donde estoy? " + (PROFILE["screens"][sid]["label"] if sid else "no la reconozco")
                                 + "  |  " + ", ".join(f"{PROFILE['screens'][k]['label']} {v:.2f}" for k, v in top))

        self._run(job)

    # ---------- 2. navegar
    def go(self):
        goal = self.cmb_target.currentData()
        dry = self.chk_dry.isChecked()
        missing = [PROFILE["screens"][s]["label"] for s in ("campo", "menu", "aventurero_atributo")
                   if not self.data["samples"].get(s)]
        if missing:
            self._log("Faltan muestras de: " + ", ".join(missing) + ". Sin ellas no se orienta.")

        def job(phone):
            nav = M.Navigator(PROFILE, phone, self._recognizer(), self.data["points"], self.data["back"],
                              log=self.bridge.log.emit, on_shot=self.bridge.shot.emit, stop=self.stop_ev,
                              dry_run=dry)
            nav.go(goal)

        self._run(job)

    # ---------- 3. puntos
    def _selected_point(self):
        r = self.tbl_pts.currentRow()
        return self.point_ids[r] if 0 <= r < len(self.point_ids) else None

    def edit_point(self):
        pid = self._selected_point()
        if not pid:
            return
        val = self.pick_point(self.sc_getter() or {}, self.data["points"][pid], PROFILE["points"][pid][1])
        if val:
            self.data["points"][pid] = [round(val[0], 4), round(val[1], 4)]
            self._save()
            self._refresh()
            self.view.points = dict(self.data["points"])
            self.view.update()

    def reset_point(self):
        pid = self._selected_point()
        if pid:
            self.data["points"][pid] = list(PROFILE["points"][pid][0])
            self._save()
            self._refresh()

    def test_tap(self):
        pid = self._selected_point()
        if not pid:
            return
        pos = self.data["points"][pid]

        def job(phone):
            self.bridge.log.emit(f"Toque de prueba: {PROFILE['points'][pid][1]} ({pos[0]:.3f}, {pos[1]:.3f})")
            phone.tap(pos)

        self._run(job)

    def _back_changed(self):
        self.data["back"] = self.cmb_back.currentData()
        self._save()

    def test_back(self):
        mode, pos = self.data["back"], self.data["points"]["atras"]

        def job(phone):
            self.bridge.log.emit("Atras de prueba (" + ("tecla de Android" if mode == "android" else "toque") + ")")
            if mode == "android":
                phone.back()
            else:
                phone.tap(pos)

        self._run(job)


def rec_threshold(sid):
    scr = PROFILE["screens"][sid]
    return scr.get("threshold", PROFILE["threshold"])
