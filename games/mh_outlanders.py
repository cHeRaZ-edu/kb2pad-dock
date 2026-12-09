"""
MH Outlanders (exclusivo de ese juego): Navegacion y Sets.

- Navegacion: las rutas del juego ("/", "/menu", "/menu/aventureros"...). Se crean, se prueban y se depuran
  en el overlay encima del juego (routes_overlay.py); aqui solo se ven, se exportan e importan.
- Sets: primera version, arma + 5 armaduras del aventurero seleccionado (mh_sets.py). Despues: aventurero,
  tipo del predestinado, reflexiones, camarada y rostros.

Las rutas se guardan en CONFIG_DIR/mh_outlanders_rutas.json.
"""
import shutil

from PyQt6.QtCore import QEvent, QSize, pyqtSignal
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (QApplication, QCompleter, QDialog, QLineEdit, QComboBox, QFileDialog, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
                             QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QTreeWidget,
                             QTreeWidgetItem, QVBoxLayout, QWidget)

import config as C
import mh_sets as SETS
import routes as R

PIECE_ROW = 58                 # alto de cada pieza en la vista del set
DATA_PATH = C.CONFIG_DIR / "mh_outlanders_rutas.json"


class QuickSaveDialog(QDialog):
    """Ventanita encima del juego (Alt + U): solo el nombre del set. Enter guarda, Esc cancela."""

    def __init__(self, names, current=None):
        super().__init__(None, Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint |
                         Qt.WindowType.FramelessWindowHint)
        self.names = set(names)
        self.setWindowTitle("Guardar set")
        self.setStyleSheet("QDialog{background:#14171c;border:1px solid #d29922;border-radius:8px}"
                           "QLabel{color:#e6edf3} QLineEdit{background:#0d1117;color:#e6edf3;border:1px solid "
                           "#30363d;border-radius:4px;padding:6px;font-size:16px}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.addWidget(QLabel("<b>Guardar el set que traes puesto</b>"))
        self.edit = QLineEdit(current or "")
        self.edit.selectAll()
        self.edit.setPlaceholderText("nombre del set")
        comp = QCompleter(sorted(self.names))
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.edit.setCompleter(comp)
        self.edit.textChanged.connect(self._hint)
        self.edit.returnPressed.connect(self.accept)
        lay.addWidget(self.edit)
        self.lbl = QLabel()
        self.lbl.setStyleSheet("color:#8b949e")
        lay.addWidget(self.lbl)
        self.setFixedWidth(380)
        self._hint(self.edit.text())

    def _hint(self, text):
        t = text.strip()
        self.lbl.setText("Enter: guardar · Esc: cancelar" if not t else
                         (f"Enter reemplaza '{t}' · Esc: cancelar" if t in self.names else
                          "Enter: guardar como set nuevo · Esc: cancelar"))

    def ask(self):
        scr = QApplication.primaryScreen().availableGeometry()
        self.adjustSize()
        self.move(scr.center().x() - self.width() // 2, scr.top() + scr.height() // 4)
        self.show()
        self.raise_()
        self.activateWindow()
        self.edit.setFocus()
        ok = self.exec() == QDialog.DialogCode.Accepted
        return self.edit.text().strip() if ok else ""


def set_strip(name, pieces, size=34):
    """Los 6 iconos de un set en una fila (para la lista de Alt + A)."""
    pix = QPixmap(size * 6 + 5 * 3, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    d = SETS.preview_dir(name)
    for i, (key, _label) in enumerate(SETS.SLOTS):
        pc = pieces.get(key) or {}
        src = QPixmap(str(d / f"{key}_icon.png")) if pc.get("icon") else QPixmap()
        if src.isNull() and (pc.get("preview") or {}).get("thumb"):
            src = QPixmap(pc["preview"]["thumb"])
        x = i * (size + 3)
        p.setPen(QColor("#5a4a1e"))
        p.drawRect(x, 0, size - 1, size - 1)
        if not src.isNull():
            s = src.scaled(size - 4, size - 4, Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(x + (size - s.width()) // 2, (size - s.height()) // 2, s)
    p.end()
    return pix


class QuickPickDialog(QDialog):
    """Ventanita encima del juego (Alt + A): tus sets con sus 6 iconos. Escribe para filtrar, flechas para
    elegir, Enter aplica, Esc cancela."""

    def __init__(self, current=None):
        super().__init__(None, Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint |
                         Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle("Aplicar set")
        self.setStyleSheet("QDialog{background:#14171c;border:1px solid #d29922;border-radius:8px}"
                           "QLabel{color:#e6edf3} QLineEdit{background:#0d1117;color:#e6edf3;border:1px solid "
                           "#30363d;border-radius:4px;padding:6px;font-size:15px} QListWidget{background:#0d1117;"
                           "color:#e6edf3;border:1px solid #30363d;font-size:14px} QListWidget::item{padding:4px}"
                           "QListWidget::item:selected{background:#3a2f12;color:#f0c75e}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.addWidget(QLabel("<b>Aplicar un set</b>"))
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("escribe para filtrar")
        self.edit.textChanged.connect(self._filter)
        self.edit.returnPressed.connect(self.accept)
        self.edit.installEventFilter(self)
        lay.addWidget(self.edit)
        self.lst = QListWidget()
        self.lst.setIconSize(QSize(34 * 6 + 15, 34))
        self.lst.itemActivated.connect(lambda *_: self.accept())
        data = SETS.load()["sets"]
        for name in sorted(data, key=str.lower):
            it = QListWidgetItem(QIcon(set_strip(name, data[name].get("pieces") or {})), "  " + name)
            it.setData(Qt.ItemDataRole.UserRole, name)
            self.lst.addItem(it)
            if name == current:
                self.lst.setCurrentItem(it)
        if self.lst.currentRow() < 0 and self.lst.count():
            self.lst.setCurrentRow(0)
        self.lst.setFixedHeight(min(8, max(1, self.lst.count())) * 46 + 6)
        lay.addWidget(self.lst)
        hint = QLabel("↑ ↓ elegir · Enter aplicar · Esc cancelar")
        hint.setStyleSheet("color:#8b949e")
        lay.addWidget(hint)
        self.setFixedWidth(560)

    def eventFilter(self, obj, ev):
        if obj is self.edit and ev.type() == QEvent.Type.KeyPress and ev.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            vis = [i for i in range(self.lst.count()) if not self.lst.item(i).isHidden()]
            if vis:
                cur = self.lst.currentRow()
                pos = vis.index(cur) if cur in vis else -1
                pos = max(0, pos - 1) if ev.key() == Qt.Key.Key_Up else min(len(vis) - 1, pos + 1)
                self.lst.setCurrentRow(vis[pos])
            return True
        return super().eventFilter(obj, ev)

    def _filter(self, text):
        t = text.strip().lower()
        first = None
        for i in range(self.lst.count()):
            it = self.lst.item(i)
            hide = bool(t) and t not in it.data(Qt.ItemDataRole.UserRole).lower()
            it.setHidden(hide)
            if not hide and first is None:
                first = i
        cur = self.lst.currentItem()
        if first is not None and (cur is None or cur.isHidden()):
            self.lst.setCurrentRow(first)

    def ask(self):
        scr = QApplication.primaryScreen().availableGeometry()
        self.adjustSize()
        self.move(scr.center().x() - self.width() // 2, scr.top() + scr.height() // 5)
        self.show()
        self.raise_()
        self.activateWindow()
        self.edit.setFocus()
        if self.exec() != QDialog.DialogCode.Accepted:
            return ""
        it = self.lst.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it and not it.isHidden() else ""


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
        info = QLabel("Sin OCR: cada pieza se reconoce por imagen. Guardar y Aplicar trabajan solos, sin ventanas; el "
                      "overlay solo hace falta para calibrar (overlay → Editar → 'Pantalla de pieza') o si una ruta se "
                      "atora (entonces aparece solo). Despues: aventurero, reflexiones, camarada y rostros.")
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
        # lista de sets | las 6 piezas en vertical (como en el juego) | vista previa grande
        body = QHBoxLayout()
        self.lst_sets = QListWidget()
        self.lst_sets.setFixedWidth(230)
        self.lst_sets.setFixedHeight(PIECE_ROW * 6 + 12)
        self.lst_sets.currentItemChanged.connect(lambda *_: self._show_set())
        body.addWidget(self.lst_sets)
        col = QWidget()
        col.setFixedWidth(300)
        cl = QVBoxLayout(col)
        cl.setContentsMargins(6, 0, 6, 0)
        cl.setSpacing(0)
        self.set_cells = {}
        for key, label in SETS.SLOTS:
            roww = QWidget()
            roww.setFixedHeight(PIECE_ROW)
            rl = QHBoxLayout(roww)
            rl.setContentsMargins(0, 2, 0, 2)
            ic = QLabel()
            ic.setFixedSize(PIECE_ROW - 6, PIECE_ROW - 6)
            ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ic.setStyleSheet("border:1px solid #5a4a1e;border-radius:3px")
            txt = QVBoxLayout()
            txt.setSpacing(0)
            cap = QLabel(label)
            cap.setStyleSheet("color:#8b949e;font-size:11px")
            ti = QLabel()
            ti.setFixedHeight(24)
            txt.addWidget(cap)
            txt.addWidget(ti)
            rl.addWidget(ic)
            rl.addLayout(txt, 1)
            cl.addWidget(roww)
            self.set_cells[key] = (ic, ti)
        cl.addStretch()
        body.addWidget(col)
        self.lbl_overview = QLabel()
        self.lbl_overview.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.lbl_overview.setFixedHeight(PIECE_ROW * 6 + 12)
        self.lbl_overview.setMinimumWidth(200)
        body.addWidget(self.lbl_overview, 1)
        gl.addLayout(body)
        self.lbl_set_info = QLabel()
        self.lbl_set_info.setWordWrap(True)
        gl.addWidget(self.lbl_set_info)
        row = QHBoxLayout()
        for text, slot in (("Guardar set actual...", self._save_set), ("Aplicar", self._apply_set),
                           ("Borrar", self._delete_set), ("Detener", lambda: self.set_cmd.emit({"cmd": "set_stop"}))):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        self.lbl_set_result = QLabel()
        row.addWidget(self.lbl_set_result)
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
            it = QListWidgetItem(f"{name}\n{len(st.get('pieces') or {})} piezas · {str(st.get('saved', '')).replace('T', ' ')}")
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
            self.lbl_overview.setPixmap(ov.scaled(max(200, self.lbl_overview.width()), self.lbl_overview.height(),
                                                  Qt.AspectRatioMode.KeepAspectRatio,
                                                  Qt.TransformationMode.SmoothTransformation))
        old = False
        d = SETS.preview_dir(name) if name else None
        for key, (ic, ti) in self.set_cells.items():
            p = pieces.get(key) or {}
            prev = p.get("preview") or {}
            icon = QPixmap(str(d / f"{key}_icon.png")) if d and p.get("icon") else QPixmap()
            if icon.isNull() and prev.get("thumb"):
                icon = QPixmap(prev["thumb"])                     # sets sin iconos de Equipamiento
            title = QPixmap(prev["title"]) if prev.get("title") else QPixmap()
            if icon.isNull():
                ic.clear()
                ic.setText("—")
            else:
                ic.setPixmap(icon.scaled(ic.width() - 4, ic.height() - 4, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation))
            if title.isNull():
                ti.clear()
                ti.setText("" if key not in pieces else "sin vista previa")
                old = old or key in pieces
            else:
                ti.setPixmap(title.scaledToHeight(22, Qt.TransformationMode.SmoothTransformation))
        if not st:
            self.lbl_set_info.setText("")
        elif old or any(not SETS.piece_template(p) for p in pieces.values()):
            self.lbl_set_info.setText("<span style='color:#b08800'>Este set se guardo con una version anterior: "
                                      "ponte el set en el juego y vuelve a guardarlo con el mismo nombre.</span>")
        else:
            icons = sum(1 for p in pieces.values() if p.get("icon"))
            self.lbl_set_info.setText(f"Guardado {st.get('saved', '')}" +
                                      (" · con iconos de Equipamiento" if icons else
                                       " · sin iconos de Equipamiento (calibralos y vuelve a guardarlo)"))

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if hasattr(self, "lbl_overview"):
            self._show_set()

    def set_result(self, d):
        """Como termino el ultimo Guardar/Aplicar (tambien sale en la notificacion de la bandeja)."""
        color = "#3fb950" if d.get("ok") else "#d29922"
        self.lbl_set_result.setText(f"<span style='color:{color}'>{'✓' if d.get('ok') else '⚠'} "
                                    f"{d.get('title', '')} · {d.get('body', '')}</span>")

    def _slot_changed(self, key):
        val = self.cmb_slots[key].currentData() or ""

        def put(d):
            if val:
                d["slots"][key] = val
            else:
                d["slots"].pop(key, None)
        SETS.update(put)

    def set_names(self):
        return list(SETS.load()["sets"])

    def current_set_name(self):
        return self._current_set()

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
