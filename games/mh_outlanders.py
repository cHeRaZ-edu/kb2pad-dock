"""
MH Outlanders (exclusivo de ese juego): Navegacion y Sets.

- Navegacion: las rutas del juego ("/", "/menu", "/menu/aventureros"...). Se crean, se prueban y se depuran
  en el overlay encima del juego (routes_overlay.py); aqui solo se ven, se exportan e importan.
- Sets: primera version, arma + 5 armaduras del aventurero seleccionado (mh_sets.py). Despues: aventurero,
  tipo del predestinado, reflexiones, camarada y rostros.

Las rutas se guardan en CONFIG_DIR/mh_outlanders_rutas.json.
"""
import shutil

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QPixmap
from PyQt6.QtWidgets import (QComboBox, QFileDialog, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
                             QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QTreeWidget,
                             QTreeWidgetItem, QVBoxLayout, QWidget)

import config as C
import mh_sets as SETS
import routes as R

DATA_PATH = C.CONFIG_DIR / "mh_outlanders_rutas.json"


class MHOutlandersTab(QWidget):
    open_overlay = pyqtSignal()
    set_cmd = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        intro = QLabel("<b>Solo para Monster Hunter Outlanders (experimental).</b> Dos partes: la "
                       "<b>navegacion</b> (rutas entre pantallas del juego) y los <b>sets</b>, que usan esas rutas "
                       "para llegar a la pantalla del aventurero.")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        g = QGroupBox("Navegacion")
        gl = QVBoxLayout(g)
        how = QLabel("Las rutas se crean y se prueban en el <b>overlay encima del juego</b>: navbar de rutas, "
                     "taps que arrastras sobre el juego, testigos (el icono que confirma que llegaste) y un "
                     "depurador paso a paso (F8 / F10 / F11). Ctrl+clic manda un tap al juego. Mientras el overlay "
                     "esta abierto el control se pausa.")
        how.setWordWrap(True)
        gl.addWidget(how)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Ruta", "Testigo", "Salidas"])
        self.tree.setColumnWidth(0, 320)
        self.tree.setMinimumHeight(220)
        gl.addWidget(self.tree)
        row = QHBoxLayout()
        self.btn_open = QPushButton("Abrir overlay de rutas")
        self.btn_open.clicked.connect(self.open_overlay.emit)
        row.addWidget(self.btn_open)
        for text, slot in (("Recargar", self.reload), ("Exportar...", self.export), ("Importar...", self.import_)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch()
        gl.addLayout(row)
        self.lbl = QLabel()
        self.lbl.setWordWrap(True)
        gl.addWidget(self.lbl)
        lay.addWidget(g)

        g = QGroupBox("Depurador de rutas (lo que pasa en el overlay)")
        gl = QVBoxLayout(g)
        self.lbl_stack = QLabel("—")
        self.lbl_stack.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_stack.setWordWrap(True)
        self.lbl_dbg = QLabel("<span style='color:gray'>sin correr</span>")
        self.lbl_dbg.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_dbg.setWordWrap(True)
        gl.addWidget(self.lbl_stack)
        gl.addWidget(self.lbl_dbg)
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(1500)
        self.logbox.setMinimumHeight(180)
        mono = QFont("monospace")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.logbox.setFont(mono)
        gl.addWidget(self.logbox)
        row = QHBoxLayout()
        row.addStretch()
        b = QPushButton("Limpiar log")
        b.clicked.connect(self.logbox.clear)
        row.addWidget(b)
        gl.addLayout(row)
        lay.addWidget(g)

        g = QGroupBox("Sets (arma + armaduras del aventurero seleccionado)")
        gl = QVBoxLayout(g)
        info = QLabel("Primera version, sin OCR: el nombre de cada pieza se compara como imagen. Usa el overlay "
                      "(si esta cerrado se abre solo) y la pantalla de pieza calibrada (overlay → Editar → 'Pantalla de "
                      "pieza'). Despues: aventurero, reflexiones, camarada y rostros.")
        info.setWordWrap(True)
        gl.addWidget(info)
        self.lbl_sets = QLabel()
        self.lbl_sets.setWordWrap(True)
        gl.addWidget(self.lbl_sets)
        form = QGridLayout()
        self.cmb_slots = {}
        for i, (key, label) in enumerate(SETS.SLOTS):
            cmb = QComboBox()
            cmb.currentIndexChanged.connect(lambda _i, k=key: self._slot_changed(k))
            self.cmb_slots[key] = cmb
            form.addWidget(QLabel(label + ":"), i // 2, (i % 2) * 2)
            form.addWidget(cmb, i // 2, (i % 2) * 2 + 1)
        gl.addLayout(form)
        self.lst_sets = QListWidget()
        self.lst_sets.setMinimumHeight(90)
        self.lst_sets.currentItemChanged.connect(lambda *_: self._show_set())
        gl.addWidget(self.lst_sets)
        # la pantalla de equipamiento tal como estaba al guardar (el set de un vistazo)
        self.lbl_overview = QLabel()
        self.lbl_overview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_overview.setMinimumHeight(260)
        gl.addWidget(self.lbl_overview)
        # lo que se busca de cada pieza: su miniatura y su nombre, tal como se capturaron
        self.set_view = QWidget()
        self.set_grid = QGridLayout(self.set_view)
        self.set_grid.setContentsMargins(0, 4, 0, 4)
        self.set_cells = {}
        for i, (key, label) in enumerate(SETS.SLOTS):
            r, c = i // 3, (i % 3)
            cellw = QWidget()
            cellw.setFixedHeight(172)
            box = QVBoxLayout(cellw)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(2)
            cap = QLabel(f"<b>{label}</b>")
            cap.setFixedHeight(20)
            th = QLabel()
            th.setFixedHeight(100)
            th.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ti = QLabel()
            ti.setFixedHeight(40)
            ti.setAlignment(Qt.AlignmentFlag.AlignCenter)
            for w in (cap, th, ti):
                box.addWidget(w)
            self.set_grid.addWidget(cellw, r, c)
            self.set_cells[key] = (th, ti)
        self.set_grid.setVerticalSpacing(10)
        self.set_view.setMinimumHeight(2 * 172 + 10 + 8)      # que el layout no encime las filas
        gl.addWidget(self.set_view)
        self.lbl_set_info = QLabel()
        self.lbl_set_info.setWordWrap(True)
        gl.addWidget(self.lbl_set_info)
        row = QHBoxLayout()
        for text, slot in (("Guardar set actual...", self._save_set), ("Aplicar", self._apply_set),
                           ("Borrar", self._delete_set), ("Detener", lambda: self.set_cmd.emit({"cmd": "set_stop"}))):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch()
        gl.addLayout(row)
        lay.addWidget(g)
        lay.addStretch()
        self.reload()

    # ---------- sets
    def reload_sets(self):
        rmap = R.RouteMap.load(DATA_PATH)
        paths = [p for p in rmap.paths() if p != "/" and not rmap.is_group(p)]
        data = SETS.load()
        guess = SETS.guess_slots(paths)
        changed = False
        for key, cmb in self.cmb_slots.items():
            cur = data["slots"].get(key) or guess.get(key) or ""
            if cur and not data["slots"].get(key):
                data["slots"][key] = cur
                changed = True
            cmb.blockSignals(True)
            cmb.clear()
            cmb.addItem("—", "")
            for p in paths:
                cmb.addItem(p, p)
            cmb.setCurrentIndex(max(0, cmb.findData(cur)))
            cmb.blockSignals(False)
        if changed:
            SETS.update(lambda d: d["slots"].update({k: v for k, v in data["slots"].items() if v}))
        self.lst_sets.clear()
        for name, st in sorted(data["sets"].items()):
            it = QListWidgetItem(f"{name}   ·   {len(st.get('pieces') or {})} piezas   ·   {st.get('saved', '')}")
            it.setData(Qt.ItemDataRole.UserRole, name)
            self.lst_sets.addItem(it)
        if self.lst_sets.count():
            self.lst_sets.setCurrentRow(0)
        self._show_set()
        miss = SETS.layout_missing(data)
        omiss = SETS.overview_missing(data)
        self.lbl_sets.setText(("Pantalla de pieza calibrada ✓" if not miss else
                               "<span style='color:#b08800'>Falta calibrar en el overlay: " + ", ".join(miss) +
                               "</span>") +
                              (" · Iconos de Equipamiento ✓" if not omiss else
                               " · <span style='color:#b08800'>Iconos de Equipamiento sin calibrar (overlay → Editar → "
                               "'Icono del arma' e 'Iconos de armadura', en la pantalla de Equipamiento)</span>"))

    def _show_set(self):
        name = self._current_set()
        st = SETS.load()["sets"].get(name) if name else None
        pieces = (st or {}).get("pieces") or {}
        ov = QPixmap((st or {}).get("overview") or "")
        if ov.isNull():
            self.lbl_overview.clear()
            self.lbl_overview.setText("" if not st else "Sin captura de equipamiento (vuelve a guardar el set)")
        else:
            w = max(400, self.lbl_overview.width() - 8)
            self.lbl_overview.setPixmap(ov.scaled(w, 420, Qt.AspectRatioMode.KeepAspectRatio,
                                                  Qt.TransformationMode.SmoothTransformation))
        old = False
        for key, (th, ti) in self.set_cells.items():
            prev = (pieces.get(key) or {}).get("preview") or {}
            for lbl, what in ((th, "thumb"), (ti, "title")):
                pix = QPixmap(prev[what]) if prev.get(what) else QPixmap()
                if pix.isNull():
                    lbl.clear()
                    lbl.setText("—" if key not in pieces else "sin vista previa")
                    old = old or key in pieces
                else:
                    lbl.setPixmap(pix.scaledToHeight(lbl.height() - 4, Qt.TransformationMode.SmoothTransformation))
        if not st:
            self.lbl_set_info.setText("")
        elif old or any(not SETS.piece_template(p) for p in pieces.values()):
            self.lbl_set_info.setText("<span style='color:#b08800'>Este set se guardo con una version anterior: "
                                      "ponte el set en el juego y vuelve a guardarlo con el mismo nombre.</span>")
        else:
            self.lbl_set_info.setText(f"Guardado {st.get('saved', '')} · así se capturó cada pieza (miniatura y "
                                      "nombre); al aplicar se busca esto.")

    def _slot_changed(self, key):
        val = self.cmb_slots[key].currentData() or ""

        def put(d):
            if val:
                d["slots"][key] = val
            else:
                d["slots"].pop(key, None)
        SETS.update(put)

    def _current_set(self):
        it = self.lst_sets.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _save_set(self):
        name, ok = QInputDialog.getText(self, "Guardar set", "Nombre del set (con el set puesto en el juego):")
        name = name.strip()
        if not ok or not name:
            return
        if name in SETS.load()["sets"] and QMessageBox.question(self, "Guardar set", f"¿Reemplazar '{name}'?") != \
                QMessageBox.StandardButton.Yes:
            return
        self.set_cmd.emit({"cmd": "set_save", "name": name})

    def _apply_set(self):
        name = self._current_set()
        if name:
            self.set_cmd.emit({"cmd": "set_apply", "name": name})

    def _delete_set(self):
        name = self._current_set()
        if not name or QMessageBox.question(self, "Borrar set", f"¿Borrar '{name}'?") != \
                QMessageBox.StandardButton.Yes:
            return
        SETS.update(lambda d: d["sets"].pop(name, None))
        SETS.delete_previews(name)
        self.reload_sets()

    # ---------- depurador (lo manda el overlay)
    PHASES = ("antes", "controlador", "espera", "despues")

    def debug_log(self, line):
        self.logbox.appendPlainText(line)

    def debug_state(self, d):
        if d.get("done"):
            self.lbl_dbg.setText("<span style='color:gray'>sin correr</span>")
            return
        if d.get("stack"):
            at = d.get("at")
            self.lbl_stack.setText("pila: " + "  →  ".join(f"<b>{s}</b>" if s == at else s for s in d["stack"]))
        phase = d.get("phase") or ""
        parts = []
        if phase:
            parts.append("fase: " + "  ".join(f"<b style='color:#1f6feb'>[{x}]</b>" if x == phase else x
                                              for x in self.PHASES) + ("" if phase in self.PHASES else
                                                                       f"  <b>{phase}</b>"))
        for k, v in (d.get("vars") or {}).items():
            parts.append(f"{k}: <b>{v}</b>")
        if d.get("paused"):
            col = "#d73a49" if phase == "error" else "#b08800"
            parts.append(f"<span style='color:{col}'>⏸ {d.get('reason', '')}</span><br>"
                         "<span style='color:gray'>En el overlay: F8 seguir · F10 paso · F11 fase · Shift+F5 "
                         "detener</span>")
        self.lbl_dbg.setText("<br>".join(parts))

    def reload(self):
        rmap = R.RouteMap.load(DATA_PATH)
        self.tree.clear()
        items = {}
        for path in rmap.paths():
            w = rmap.witness(path)
            n = len(rmap.exits_from(path))
            it = QTreeWidgetItem([path, "grupo" if rmap.is_group(path) else f"✓ {len(w['samples'])}" if w else "—",
                                  str(n)])
            parent = R.parent_of(path)
            if parent in items:
                items[parent].addChild(it)
            else:
                self.tree.addTopLevelItem(it)
            items[path] = it
        self.tree.expandAll()
        total = len(rmap.screens)
        blind = sum(1 for p in rmap.screens if not rmap.witness(p) and not rmap.is_group(p))
        self.lbl.setText(f"{total} ruta(s), {blind} sin testigo (a ciegas). Archivo: {DATA_PATH}"
                         if total > 1 else "Todavia no hay rutas: abre el overlay con el juego abierto.")
        self.reload_sets()

    def export(self):
        if not DATA_PATH.exists():
            QMessageBox.information(self, "Exportar", "Todavia no hay rutas guardadas.")
            return
        dest, _f = QFileDialog.getSaveFileName(self, "Exportar rutas", "mh_outlanders_rutas.json", "JSON (*.json)")
        if dest:
            shutil.copyfile(DATA_PATH, dest)

    def import_(self):
        src, _f = QFileDialog.getOpenFileName(self, "Importar rutas", "", "JSON (*.json)")
        if not src:
            return
        rmap = R.RouteMap.load(src)
        if len(rmap.screens) <= 1 and not rmap.exits:
            QMessageBox.warning(self, "Importar", "Ese archivo no tiene rutas.")
            return
        if DATA_PATH.exists() and QMessageBox.question(self, "Importar", "¿Reemplazar las rutas actuales?") != \
                QMessageBox.StandardButton.Yes:
            return
        rmap.save(DATA_PATH)
        self.reload()
