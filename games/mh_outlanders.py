"""
MH Outlanders (exclusivo de ese juego): Navegacion y Sets.

- Navegacion: las rutas del juego ("/", "/menu", "/menu/aventureros"...). Se crean, se prueban y se depuran
  en el overlay encima del juego (routes_overlay.py); aqui solo se ven, se exportan e importan.
- Sets: el gestor de sets (aventurero, tipo del predestinado, reflexiones, arma, armaduras, camarada,
  rostros). Se habilita cuando la navegacion llegue a la pantalla del aventurero.

Las rutas se guardan en CONFIG_DIR/mh_outlanders_rutas.json.
"""
import shutil

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (QFileDialog, QGroupBox, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

import config as C
import routes as R

DATA_PATH = C.CONFIG_DIR / "mh_outlanders_rutas.json"


class MHOutlandersTab(QWidget):
    open_overlay = pyqtSignal()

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

        g = QGroupBox("Sets")
        gl = QVBoxLayout(g)
        sets = QLabel("Todavia no. Un set va a guardar aventurero (y el tipo del predestinado: asalto, disruptor o "
                      "soporte), reflexiones, arma, armaduras, camarada y rostros. Se habilita cuando la "
                      "navegacion llegue a la pantalla del aventurero.")
        sets.setWordWrap(True)
        sets.setEnabled(False)
        gl.addWidget(sets)
        lay.addWidget(g)
        lay.addStretch()
        self.reload()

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
