#!/usr/bin/env python3
"""
kb2pad - GUI para configurar el control virtual (teclado + mouse -> Xbox 360)
y lanzar el juego con scrcpy en ventana sin bordes.

    python app.py

Linux (CachyOS): sudo pacman -S python-pyqt6 python-evdev scrcpy android-tools xdotool
Windows: kb2pad.exe (necesita el driver ViGEmBus y scrcpy para Windows)
"""
import copy
import glob
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from PyQt6.QtCore import (QEvent, QLibraryInfo, QLocale, QPoint, QPointF, QProcess, QProcessEnvironment, QRectF,
                          QSize, Qt, QTimer, QTranslator, QUrl, pyqtSignal)
from PyQt6.QtGui import (QAction, QColor, QDesktopServices, QFont, QGuiApplication, QIcon, QKeySequence,
                         QImage, QPainter, QPen, QPixmap)
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QCompleter, QDialog,
    QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QListWidget, QListWidgetItem, QMenu, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QPushButton, QRadioButton, QScrollArea, QSpinBox, QSplitter, QStyle, QSystemTrayIcon, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

import config as C
import icons
import platform_tools as PT
import phoneinfo as PI
import thermal as T
import vision as V
from keycodes import win_scan_to_code

IS_WINDOWS = os.name == "nt"
FROZEN = getattr(sys, "frozen", False)
HERE = Path(__file__).resolve().parent
ENGINE = HERE / "engine.py"

QT_MOUSE = {
    Qt.MouseButton.LeftButton: "BTN_LEFT",
    Qt.MouseButton.RightButton: "BTN_RIGHT",
    Qt.MouseButton.MiddleButton: "BTN_MIDDLE",
    Qt.MouseButton.BackButton: "BTN_SIDE",
    Qt.MouseButton.ForwardButton: "BTN_EXTRA",
    Qt.MouseButton.TaskButton: "BTN_TASK",
}


def needs_pkexec():
    """Linux: True si el usuario no puede leer /dev/input o escribir /dev/uinput."""
    if IS_WINDOWS:
        return False
    if not os.access("/dev/uinput", os.R_OK | os.W_OK):
        return True
    events = glob.glob("/dev/input/event*")
    return not any(os.access(p, os.R_OK) for p in events)


def no_console(proc):
    """En Windows, que el QProcess no abra ventana de consola (scrcpy, adb)."""
    if not IS_WINDOWS:
        return

    def modifier(args):
        args.flags |= PT.NO_WINDOW

    try:
        proc.setCreateProcessArgumentsModifier(modifier)
    except AttributeError:
        pass


def vigem_installer():
    base = Path(getattr(sys, "_MEIPASS", HERE)) if FROZEN else HERE
    return base / "vigem" / "ViGEmBusSetup_x64.msi"


# ================================================================ captura de teclas
class CaptureDialog(QDialog):
    """Espera una tecla o boton del mouse y regresa su nombre evdev."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Capturar tecla")
        self.setMinimumSize(380, 170)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.result_name = None
        lay = QVBoxLayout(self)
        msg = QLabel("Presiona una tecla, un boton del mouse o gira la rueda\n"
                     "(con el cursor dentro de esta ventana)\n\n"
                     "Se cancela solo en 6 segundos.")
        msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        f = msg.font()
        f.setPointSize(f.pointSize() + 1)
        msg.setFont(f)
        lay.addWidget(msg)
        QTimer.singleShot(6000, self.reject)

    def showEvent(self, ev):
        super().showEvent(ev)
        self.activateWindow()
        self.setFocus()

    def event(self, ev):
        t = ev.type()
        if t == QEvent.Type.ShortcutOverride:
            ev.accept()
            return True
        if t == QEvent.Type.KeyPress:
            if ev.isAutoRepeat():
                return True
            if IS_WINDOWS:
                sc = ev.nativeScanCode()
                code = win_scan_to_code(sc & 0xFF, sc & 0x100, ev.nativeVirtualKey())
                name = C.code_to_name(code) if code else None
            else:
                name = C.code_to_name(ev.nativeScanCode() - 8)   # XKB keycode = evdev + 8
            if name:
                self.result_name = name
                self.accept()
            return True
        if t == QEvent.Type.MouseButtonPress:
            name = QT_MOUSE.get(ev.button())
            if name:
                self.result_name = name
                self.accept()
            return True
        if t == QEvent.Type.Wheel:
            d = ev.angleDelta()
            if abs(d.y()) >= abs(d.x()) and d.y():
                self.result_name = "WHEEL_UP" if d.y() > 0 else "WHEEL_DOWN"
            elif d.x():
                self.result_name = "WHEEL_LEFT" if d.x() > 0 else "WHEEL_RIGHT"
            if self.result_name:
                self.accept()
            return True
        return super().event(ev)


class KeyField(QWidget):
    """Combo editable con todos los nombres + boton para capturar."""
    changed = pyqtSignal()

    def __init__(self, name="", parent=None, allow_empty=False):
        super().__init__(parent)
        self.allow_empty = allow_empty
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.combo = QComboBox()
        self.combo.setEditable(True)
        self.combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.combo.addItems(C.INPUT_NAMES)
        self.combo.setMinimumWidth(170)
        comp = self.combo.completer()
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.label = QLabel()
        self.label.setMinimumWidth(110)
        btn = QPushButton("Capturar")
        btn.clicked.connect(self.capture)
        lay.addWidget(self.combo, 1)
        lay.addWidget(self.label)
        lay.addWidget(btn)
        self.combo.currentTextChanged.connect(self._update)
        self.set_value(name)

    def value(self):
        return self.combo.currentText().strip().upper()

    def set_value(self, name):
        self.combo.setCurrentText(name or "")
        self._update()

    def _update(self):
        n = self.value()
        if not n and self.allow_empty:
            self.label.setText("(sin atajo)")
            self.label.setStyleSheet("color: gray;")
        elif C.is_valid_input(n):
            self.label.setText(C.input_label(n))
            self.label.setStyleSheet("")
        else:
            self.label.setText("desconocida")
            self.label.setStyleSheet("color: #d9534f;")
        self.changed.emit()

    def capture(self):
        dlg = CaptureDialog(self)
        if dlg.exec() and dlg.result_name:
            self.set_value(dlg.result_name)


class OutputPicker(QWidget):
    """Casillas para elegir salidas del control."""
    changed = pyqtSignal()

    def __init__(self, values=(), parent=None):
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        self.boxes = {}
        for i, name in enumerate(C.OUTPUTS):
            cb = QCheckBox(C.output_label(name))
            cb.toggled.connect(self.changed.emit)
            self.boxes[name] = cb
            grid.addWidget(cb, i // 6, i % 6)
        self.set_values(values)

    def values(self):
        return [n for n in C.OUTPUTS if self.boxes[n].isChecked()]

    def set_values(self, values):
        for n, cb in self.boxes.items():
            cb.setChecked(n in values)


# ================================================================ dialogo de asignacion
class BindingDialog(QDialog):
    def __init__(self, b, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Asignacion")
        self.setMinimumWidth(620)
        form = QFormLayout(self)

        self.input = KeyField(b.get("input", ""))
        form.addRow("Tecla / boton:", self.input)

        self.outputs = OutputPicker(b.get("outputs", []))
        form.addRow("Salida(s):", self.outputs)
        form.addRow("", self._hint("Varias salidas se presionan juntas (ej. Y + B)."))

        self.modifier = OutputPicker(b.get("modifier", []))
        form.addRow("Modificador:", self.modifier)
        form.addRow("", self._hint("Combo: el modificador entra primero y la salida despues "
                                   "(ej. LT y luego B = LT+B)."))

        radial_row = QHBoxLayout()
        self.radial = QCheckBox("Menu radial con el mouse mientras se sostiene")
        self.radial.setChecked(bool(b.get("radial")))
        self.hold = QDoubleSpinBox()
        self.hold.setRange(0.0, 3.0)
        self.hold.setSingleStep(0.05)
        self.hold.setDecimals(2)
        self.hold.setSuffix(" s")
        self.hold.setValue(float(b.get("radial_hold", 0.0)))
        radial_row.addWidget(self.radial)
        radial_row.addWidget(QLabel("entra tras sostener:"))
        radial_row.addWidget(self.hold)
        radial_row.addStretch()
        form.addRow("Radial:", radial_row)
        form.addRow("", self._hint("0 s = radial inmediato. Con espera, tocar rapido manda "
                                   "el boton normal y sostener activa el radial."))

        self.camera_only = QCheckBox("Solo cuando el mouse es camara")
        self.camera_only.setChecked(bool(b.get("camera_only")))
        form.addRow("Modo:", self.camera_only)

        self.note = QLineEdit(b.get("note", ""))
        form.addRow("Nota:", self.note)

        self.enabled = QCheckBox("Activa (desmarcada = se queda guardada, pero el control la ignora)")
        self.enabled.setChecked(bool(b.get("enabled", True)))
        form.addRow("", self.enabled)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

        self.modifier.changed.connect(self._sync)
        self.radial.toggled.connect(self._sync)
        self.camera_only.toggled.connect(self._sync)
        self._sync()

    @staticmethod
    def _hint(text):
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: gray;")
        return lbl

    def _sync(self):
        cam = self.camera_only.isChecked()
        combo = bool(self.modifier.values())
        self.modifier.setEnabled(not cam)
        self.radial.setEnabled(not cam and not combo)
        self.hold.setEnabled(self.radial.isEnabled() and self.radial.isChecked())

    def _accept(self):
        if not C.is_valid_input(self.input.value()):
            QMessageBox.warning(self, "Asignacion", "La tecla no es valida.")
            return
        if not self.outputs.values():
            QMessageBox.warning(self, "Asignacion", "Elige al menos una salida.")
            return
        self.accept()

    def binding(self):
        cam = self.camera_only.isChecked()
        mods = [] if cam else self.modifier.values()
        return C.binding(
            self.input.value(),
            self.outputs.values(),
            note=self.note.text().strip(),
            modifier=mods,
            radial=self.radial.isChecked() and not cam and not mods,
            hold=round(self.hold.value(), 2),
            camera_only=cam,
            enabled=self.enabled.isChecked(),
        )


# ================================================================ pestanas
def mode_qicon(mode, active=True):
    """Icono de un modo: la imagen que eligio el usuario o el dibujo por defecto."""
    path = (mode or {}).get("icon_file") or ""
    if path and Path(path).is_file():
        icon = QIcon(path)
        if not icon.isNull():
            if active:
                return icon
            gray = QIcon()
            for size in (16, 22, 24, 32, 48, 64):
                gray.addPixmap(icon.pixmap(size, size, QIcon.Mode.Disabled))
            return gray
    kind = (mode or {}).get("icon") or "gamepad"
    return icons.mode_icon(kind, letter=(mode or {}).get("name", "?"), active=active)


class BindingsTab(QWidget):
    """Modos como plantillas: cada uno tiene su tabla completa, atajo (Alt + tecla) e icono."""
    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.modes = []              # [{"name", "hotkey", "icon", "icon_file", "bindings"}]
        self.start_mode = ""
        self._loading = False
        lay = QVBoxLayout(self)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("Modo:"))
        self.mode_combo = QComboBox()
        self.mode_combo.setMinimumWidth(190)
        self.mode_combo.setIconSize(QSize(22, 22))
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        bar.addWidget(self.mode_combo)
        bar.addWidget(QLabel("  Atajo: Alt +"))
        self.hotkey = KeyField()
        self.hotkey.changed.connect(self._hotkey_changed)
        bar.addWidget(self.hotkey)
        self.btn_icon = QPushButton("Icono")
        self.btn_icon.setIconSize(QSize(22, 22))
        self.icon_menu = QMenu(self)
        for kind, label in icons.ICON_KINDS:
            act = self.icon_menu.addAction(icons.mode_icon(kind, letter="A"), label)
            act.triggered.connect(lambda _c=False, k=kind: self._set_icon(kind=k))
        self.icon_menu.addSeparator()
        self.icon_menu.addAction("Imagen propia (PNG, SVG, ICO)...").triggered.connect(self._pick_icon_file)
        self.btn_icon.setMenu(self.icon_menu)
        bar.addWidget(self.btn_icon)
        bar.addStretch()
        lay.addLayout(bar)

        bar = QHBoxLayout()
        for text, slot in (("Nuevo modo", self.new_mode), ("Renombrar", self.rename_mode),
                           ("Eliminar modo", self.delete_mode), ("Restaurar plantilla", self.restore_mode)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            bar.addWidget(b)
            if text == "Restaurar plantilla":
                self.btn_restore = b
            elif text == "Eliminar modo":
                self.btn_delete = b
        bar.addSpacing(20)
        bar.addWidget(QLabel("Al iniciar el control:"))
        self.start_combo = QComboBox()
        self.start_combo.currentTextChanged.connect(self._start_changed)
        bar.addWidget(self.start_combo)
        bar.addStretch()
        lay.addLayout(bar)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Tecla", "Salida", "Modificador", "Tipo", "Nota"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        for col in range(4):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.doubleClicked.connect(self.edit)
        self.table.itemChanged.connect(self._item_changed)
        self._filling = False
        lay.addWidget(self.table)
        lay.addWidget(BindingDialog._hint("La casilla de cada tecla la activa o desactiva sin borrarla "
                                          "(ej. para dejarle esa tecla a un toque en pantalla)."))

        row = QHBoxLayout()
        for text, slot in (("Agregar", self.add), ("Editar", self.edit),
                           ("Duplicar", self.duplicate), ("Eliminar", self.remove),
                           ("Subir", lambda: self.move(-1)), ("Bajar", lambda: self.move(1)),
                           ("Copiar a todos los modos", self.copy_to_all)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)

    # ---------- datos ----------
    def load(self, cfg):
        self.modes = cfg["modes"]
        self.start_mode = cfg.get("start_mode") or (self.modes[0]["name"] if self.modes else "")
        self._fill_modes(0)

    def store(self, cfg):
        cfg["modes"] = self.modes
        cfg["start_mode"] = self.start_mode

    def mode(self):
        i = self.mode_combo.currentIndex()
        return self.modes[i] if 0 <= i < len(self.modes) else None

    @property
    def bindings(self):
        m = self.mode()
        return m["bindings"] if m else []

    def _label(self, m):
        return m["name"] + (f"   (Alt+{C.input_label(m['hotkey'])})" if m.get("hotkey") else "")

    def _fill_modes(self, select):
        self._loading = True
        self.mode_combo.clear()
        for m in self.modes:
            self.mode_combo.addItem(mode_qicon(m), self._label(m))
        self.start_combo.clear()
        names = [m["name"] for m in self.modes]
        self.start_combo.addItems(names)
        if self.start_mode not in names and names:
            self.start_mode = names[0]
        self.start_combo.setCurrentText(self.start_mode)
        self.mode_combo.setCurrentIndex(max(0, min(select, len(self.modes) - 1)))
        self._loading = False
        self._mode_changed()

    def _mode_changed(self, *_):
        if self._loading:
            return
        m = self.mode()
        self._loading = True
        self.hotkey.set_value(m.get("hotkey", "") if m else "")
        self._loading = False
        self.btn_icon.setIcon(mode_qicon(m) if m else QIcon())
        self.btn_restore.setEnabled(bool(m) and C.default_mode(m["name"]) is not None)
        self.btn_delete.setEnabled(len(self.modes) > 1)
        self.refresh()

    def _refresh_mode_item(self):
        m = self.mode()
        if not m:
            return
        i = self.mode_combo.currentIndex()
        self._loading = True
        self.mode_combo.setItemText(i, self._label(m))
        self.mode_combo.setItemIcon(i, mode_qicon(m))
        self._loading = False
        self.btn_icon.setIcon(mode_qicon(m))

    def _hotkey_changed(self):
        if self._loading:
            return
        value = self.hotkey.value()
        m = self.mode()
        if not m or (value and not C.is_valid_input(value)):
            return
        m["hotkey"] = value
        self._refresh_mode_item()
        self.changed.emit()

    def _set_icon(self, kind=None, path=""):
        m = self.mode()
        if not m:
            return
        if kind:
            m["icon"] = kind
        m["icon_file"] = path
        self._refresh_mode_item()
        self.changed.emit()

    def _pick_icon_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Icono del modo", "",
                                              "Imagenes (*.png *.svg *.ico *.jpg *.jpeg *.webp)")
        if path:
            if QIcon(path).isNull():
                QMessageBox.warning(self, "Icono", "No pude abrir esa imagen.")
                return
            self._set_icon(path=path)

    def _start_changed(self, text):
        if self._loading or not text:
            return
        self.start_mode = text
        self.changed.emit()

    # ---------- tabla ----------
    def refresh(self, select=None):
        rows = self.bindings
        self._filling = True
        self.table.setRowCount(len(rows))
        for r, b in enumerate(rows):
            if b.get("camera_only"):
                kind = "Solo mouse-camara"
            elif b.get("modifier"):
                kind = "Combo"
            elif b.get("radial"):
                hold = float(b.get("radial_hold", 0))
                kind = f"Radial (sostener {hold:.2f} s)" if hold > 0 else "Radial (inmediato)"
            else:
                kind = "Normal"
            cells = [
                f"{C.input_label(b['input'])}   [{b['input']}]",
                " + ".join(C.output_label(o) for o in b.get("outputs", [])),
                " + ".join(C.output_label(o) for o in b.get("modifier", [])),
                kind,
                b.get("note", ""),
            ]
            on = b.get("enabled", True)
            if not on:
                cells[3] = f"Desactivada ({kind})"
            for c, text in enumerate(cells):
                it = QTableWidgetItem(text)
                if c == 0:
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
                    it.setToolTip("Activa / desactivada (se queda guardada)")
                if not on:
                    it.setForeground(QColor(140, 140, 140))
                    f = it.font()
                    f.setItalic(True)
                    it.setFont(f)
                self.table.setItem(r, c, it)
        self._filling = False
        if select is not None and 0 <= select < len(rows):
            self.table.selectRow(select)

    def _item_changed(self, it):
        """Casilla de la columna Tecla: activar / desactivar sin borrar."""
        if self._filling or it.column() != 0:
            return
        r = it.row()
        if not (0 <= r < len(self.bindings)):
            return
        on = it.checkState() == Qt.CheckState.Checked
        if bool(self.bindings[r].get("enabled", True)) == on:
            return
        self.bindings[r]["enabled"] = on
        QTimer.singleShot(0, lambda: self.refresh(r))     # repinta fuera de la señal
        self.changed.emit()

    def current(self):
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    # ---------- acciones sobre asignaciones ----------
    def add(self):
        if not self.mode():
            return
        dlg = BindingDialog(C.binding("", []), self)
        if dlg.exec():
            self.bindings.append(dlg.binding())
            self.refresh(len(self.bindings) - 1)
            self.changed.emit()

    def edit(self, *_):
        r = self.current()
        if r < 0:
            return
        dlg = BindingDialog(self.bindings[r], self)
        if dlg.exec():
            self.bindings[r] = dlg.binding()
            self.refresh(r)
            self.changed.emit()

    def duplicate(self):
        r = self.current()
        if r < 0:
            return
        self.bindings.insert(r + 1, copy.deepcopy(self.bindings[r]))
        self.refresh(r + 1)
        self.changed.emit()

    def remove(self):
        r = self.current()
        if r < 0:
            return
        b = self.bindings[r]
        if QMessageBox.question(self, "Eliminar",
                                f"¿Eliminar {C.input_label(b['input'])} -> "
                                f"{' + '.join(b.get('outputs', []))} del modo {self.mode()['name']}?") \
                == QMessageBox.StandardButton.Yes:
            del self.bindings[r]
            self.refresh(min(r, len(self.bindings) - 1))
            self.changed.emit()

    def move(self, delta):
        r = self.current()
        n = r + delta
        if r < 0 or not (0 <= n < len(self.bindings)):
            return
        self.bindings[r], self.bindings[n] = self.bindings[n], self.bindings[r]
        self.refresh(n)
        self.changed.emit()

    def copy_to_all(self):
        """Pone la asignacion seleccionada igual en los otros modos (reemplaza la misma tecla)."""
        r = self.current()
        cur = self.mode()
        if r < 0 or not cur or len(self.modes) < 2:
            return
        b = self.bindings[r]
        others = [m for m in self.modes if m is not cur]
        if QMessageBox.question(self, "Copiar a todos los modos",
                                f"¿Poner {C.input_label(b['input'])} -> "
                                f"{' + '.join(C.output_label(o) for o in b.get('outputs', []))} "
                                f"igual en {', '.join(m['name'] for m in others)}?") \
                != QMessageBox.StandardButton.Yes:
            return
        key = C.binding_key(b)
        for m in others:
            lst = m["bindings"]
            idx = [i for i, x in enumerate(lst) if C.binding_key(x) == key]
            if idx:
                lst[idx[0]] = copy.deepcopy(b)
                for i in reversed(idx[1:]):
                    del lst[i]
            else:
                lst.append(copy.deepcopy(b))
        self.changed.emit()

    # ---------- modos ----------
    def _ask_name(self, title, current=""):
        name, ok = QInputDialog.getText(self, title, "Nombre del modo:", text=current)
        name = name.strip()
        if not ok or not name:
            return None
        if name in [m["name"] for m in self.modes if m["name"] != current]:
            QMessageBox.warning(self, title, f"Ya hay un modo llamado '{name}'.")
            return None
        return name

    def new_mode(self):
        cur = self.mode()
        name = self._ask_name("Nuevo modo")
        if not name:
            return
        base = copy.deepcopy(cur["bindings"]) if cur else copy.deepcopy(C.COMMON_BINDINGS)
        self.modes.append({"name": name, "hotkey": "", "icon": C.guess_icon(name), "icon_file": "",
                           "bindings": base})
        self._fill_modes(len(self.modes) - 1)
        self.changed.emit()

    def rename_mode(self):
        m = self.mode()
        if not m:
            return
        name = self._ask_name("Renombrar modo", m["name"])
        if not name or name == m["name"]:
            return
        if self.start_mode == m["name"]:
            self.start_mode = name
        m["name"] = name
        self._fill_modes(self.mode_combo.currentIndex())
        self.changed.emit()

    def delete_mode(self):
        m = self.mode()
        if not m or len(self.modes) < 2:
            return
        if QMessageBox.question(self, "Eliminar modo", f"¿Eliminar el modo {m['name']}?") \
                != QMessageBox.StandardButton.Yes:
            return
        self.modes.remove(m)
        if self.start_mode == m["name"]:
            self.start_mode = self.modes[0]["name"]
        self._fill_modes(0)
        self.changed.emit()

    def restore_mode(self):
        m = self.mode()
        d = C.default_mode(m["name"]) if m else None
        if not d:
            return
        if QMessageBox.question(self, "Restaurar plantilla",
                                f"¿Regresar el modo {m['name']} a sus teclas de fabrica?\n"
                                "El atajo y el icono se quedan como estan.") \
                != QMessageBox.StandardButton.Yes:
            return
        m["bindings"] = d["bindings"]
        self.refresh()
        self.changed.emit()


class SticksTab(QWidget):
    changed = pyqtSignal()
    keyboard_settings = pyqtSignal()
    DIRS = ("Arriba", "Abajo", "Izquierda", "Derecha")

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        self.fields = {}
        for key, title in (("move", "Movimiento (stick izquierdo)"),
                           ("camera", "Camara con teclas (stick derecho)"),
                           ("dpad", "D-pad")):
            box = QGroupBox(title)
            form = QFormLayout(box)
            fs = []
            for d in self.DIRS:
                f = KeyField()
                f.changed.connect(self.changed.emit)
                form.addRow(d + ":", f)
                fs.append(f)
            self.fields[key] = fs
            lay.addWidget(box)

        box = QGroupBox("Teclas especiales")
        form = QFormLayout(box)
        self.pause = KeyField()
        self.mouselook = KeyField()
        self.pause.changed.connect(self.changed.emit)
        self.mouselook.changed.connect(self.changed.emit)
        form.addRow("Pausar / reanudar:", self.pause)
        form.addRow("Mouse como camara on/off:", self.mouselook)
        lay.addWidget(box)

        box = QGroupBox("Chat (escribir en el juego)")
        form = QFormLayout(box)
        self.chat = KeyField(allow_empty=True)
        self.mode_back = KeyField(allow_empty=True)
        self.chat_window = QCheckBox("Mandar lo que escribo al celular (la ventana del juego lleva teclado)")
        self.chat_keyboard = QComboBox()
        for key, label in C.CHAT_KEYBOARDS.items():
            self.chat_keyboard.addItem(label, key)
        kb_layout = QPushButton("Idioma del teclado en el celular...")
        kb_layout.setToolTip("Abre en el celular Ajustes > Teclado fisico (con el juego abierto). "
                             "Elige el teclado 'scrcpy' > Español (Latinoamerica) o el de tu teclado.")
        kb_layout.clicked.connect(self.keyboard_settings.emit)
        for f in (self.chat, self.mode_back):
            f.changed.connect(self.changed.emit)
        self.chat_window.toggled.connect(self.changed.emit)
        self.chat_keyboard.currentIndexChanged.connect(self.changed.emit)
        form.addRow("Entrar al chat:  Alt +", self.chat)
        form.addRow("Volver al modo:  Alt +", self.mode_back)
        form.addRow(self.chat_window)
        row = QHBoxLayout()
        row.addWidget(self.chat_keyboard, 1)
        row.addWidget(kb_layout)
        form.addRow("Teclado:", row)
        hint = QLabel("En el chat el teclado deja de ser control (el mouse sigue igual) y lo que escribes "
                      "llega al celular. Se sale con Alt + el atajo de un modo (Alt+1, Alt+2...) o con "
                      "'Volver al modo', que regresa al modo que tenias. Mientras juegas, kb2pad no deja que las "
                      "teclas lleguen al celular. Con 'Teclado fisico', la primera vez configura el idioma "
                      "(boton de arriba, con el juego abierto) para que salgan la ñ y los acentos. En el chat "
                      "solo cuenta el Alt izquierdo (AltGr escribe @). Cambiar esto aplica al abrir el juego.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        form.addRow(hint)
        lay.addWidget(box)

        box = QGroupBox("Perfil de video")
        form = QFormLayout(box)
        self.profile_toggle = KeyField(allow_empty=True)
        self.profile_toggle.changed.connect(self.changed.emit)
        form.addRow("Cambiar de perfil:  Alt +", self.profile_toggle)
        self.cool_toggle = KeyField(allow_empty=True)
        self.cool_toggle.changed.connect(self.changed.emit)
        form.addRow("Perfil Enfriar:  Alt +", self.cool_toggle)
        self.set_save = KeyField(allow_empty=True)
        self.set_save.changed.connect(self.changed.emit)
        form.addRow("Guardar set (MH Outlanders):  Alt +", self.set_save)
        self.set_pick = KeyField(allow_empty=True)
        self.set_pick.changed.connect(self.changed.emit)
        form.addRow("Escoger y aplicar set:  Alt +", self.set_pick)
        hint = QLabel("Cambiar de perfil alterna entre los dos que eliges en la pestaña Juego (por ejemplo, Mejor "
                      "calidad para explorar y Maximo rendimiento para pelear). Perfil Enfriar pone el perfil para "
                      "bajar la temperatura y, otra vez, regresa al que tenias. La ventana del juego se reabre. "
                      "Evita letras que scrcpy usa con Alt (Q cierra scrcpy, P es el boton de encendido, O apaga "
                      "la pantalla...).")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        form.addRow(hint)
        lay.addWidget(box)

        box = QGroupBox("Modos y mouse")
        form = QFormLayout(box)
        self.alt_blocks = QCheckBox("Con Alt presionado no mandar nada al juego "
                                    "(Alt+Tab, Alt+O de scrcpy, cambios de modo)")
        self.hide_cursor = QCheckBox("Ocultar el cursor con el mouse como camara")
        for w in (self.alt_blocks, self.hide_cursor):
            w.toggled.connect(self.changed.emit)
            form.addRow(w)
        hint = QLabel("Los modos, sus atajos y sus iconos se editan en la pestaña Botones. "
                      "El icono del modo actual se ve en la bandeja del sistema.")
        hint.setStyleSheet("color: gray;")
        form.addRow(hint)
        lay.addWidget(box)
        lay.addStretch()

    def load(self, cfg):
        for key, fs in self.fields.items():
            for f, name in zip(fs, cfg["sticks"][key]):
                f.set_value(name)
        self.pause.set_value(cfg["special"]["pause"])
        self.mouselook.set_value(cfg["special"]["mouselook"])
        sp = cfg["special"]
        self.alt_blocks.setChecked(bool(sp.get("alt_blocks", True)))
        self.hide_cursor.setChecked(bool(sp.get("hide_cursor", True)))
        self.chat.set_value(sp.get("chat", ""))
        self.mode_back.set_value(sp.get("mode_back", ""))
        self.chat_window.setChecked(bool(sp.get("chat_window", True)))
        self.chat_keyboard.setCurrentIndex(max(0, self.chat_keyboard.findData(sp.get("chat_keyboard", "uhid"))))
        self.profile_toggle.set_value(sp.get("profile_toggle", ""))
        self.cool_toggle.set_value(sp.get("cool_toggle", ""))
        self.set_save.set_value(sp.get("set_save", ""))
        self.set_pick.set_value(sp.get("set_pick", ""))

    def store(self, cfg):
        for key, fs in self.fields.items():
            cfg["sticks"][key] = [f.value() for f in fs]
        cfg["special"]["pause"] = self.pause.value()
        cfg["special"]["mouselook"] = self.mouselook.value()
        cfg["special"]["alt_blocks"] = self.alt_blocks.isChecked()
        cfg["special"]["hide_cursor"] = self.hide_cursor.isChecked()
        cfg["special"]["chat"] = self.chat.value()
        cfg["special"]["mode_back"] = self.mode_back.value()
        cfg["special"]["chat_window"] = self.chat_window.isChecked()
        cfg["special"]["chat_keyboard"] = self.chat_keyboard.currentData() or "uhid"
        cfg["special"]["profile_toggle"] = self.profile_toggle.value()
        cfg["special"]["cool_toggle"] = self.cool_toggle.value()
        cfg["special"]["set_save"] = self.set_save.value()
        cfg["special"]["set_pick"] = self.set_pick.value()


def _dspin(lo, hi, step, decimals=2, suffix=""):
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setSingleStep(step)
    s.setDecimals(decimals)
    if suffix:
        s.setSuffix(suffix)
    return s


def _ispin(lo, hi, step=1, suffix=""):
    s = QSpinBox()
    s.setRange(lo, hi)
    s.setSingleStep(step)
    if suffix:
        s.setSuffix(suffix)
    return s


class MouseTab(QWidget):
    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)

        box = QGroupBox("Mouse como camara (stick derecho)")
        form = QFormLayout(box)
        self.full_speed = _dspin(50, 20000, 50, 0, " cuentas/s")
        self.anti_dz = _dspin(0.0, 0.6, 0.01)
        self.smoothing = _dspin(0.05, 1.0, 0.05)
        self.invert_y = QCheckBox("Invertir eje vertical")
        form.addRow("Velocidad para 100% de stick:", self.full_speed)
        form.addRow("", self._hint("Mas bajo = mas sensible. La velocidad maxima de giro "
                                   "se ajusta en el juego."))
        form.addRow("Anti zona muerta:", self.anti_dz)
        form.addRow("", self._hint("Sube si los movimientos chicos no mueven la camara."))
        form.addRow("Suavizado:", self.smoothing)
        form.addRow("", self._hint("Mas alto = responde mas rapido, menos suave."))
        form.addRow("", self.invert_y)
        lay.addWidget(box)

        box = QGroupBox("Menu radial")
        form = QFormLayout(box)
        self.radius = _dspin(20, 3000, 10, 0, " cuentas")
        self.radial_dz = _dspin(0.05, 0.9, 0.05)
        self.release_delay = _dspin(0.0, 0.5, 0.01, 2, " s")
        form.addRow("Recorrido del centro al borde:", self.radius)
        form.addRow("", self._hint("Mas bajo = eliges con menos movimiento de mouse."))
        form.addRow("Zona muerta:", self.radial_dz)
        form.addRow("Pausa al soltar:", self.release_delay)
        form.addRow("", self._hint("Al soltar se centra el stick (selecciona) y el boton "
                                   "se suelta despues de esta pausa."))
        lay.addWidget(box)

        box = QGroupBox("Combos")
        form = QFormLayout(box)
        self.combo_delay = _dspin(0.0, 0.5, 0.01, 2, " s")
        form.addRow("Espera entre modificador y boton:", self.combo_delay)
        lay.addWidget(box)
        lay.addStretch()

        for w in (self.full_speed, self.anti_dz, self.smoothing, self.radius,
                  self.radial_dz, self.release_delay, self.combo_delay):
            w.valueChanged.connect(self.changed.emit)
        self.invert_y.toggled.connect(self.changed.emit)

    @staticmethod
    def _hint(text):
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: gray;")
        return lbl

    def load(self, cfg):
        m, r = cfg["mouse"], cfg["radial"]
        self.full_speed.setValue(float(m["full_speed"]))
        self.anti_dz.setValue(float(m["anti_deadzone"]))
        self.smoothing.setValue(float(m["smoothing"]))
        self.invert_y.setChecked(bool(m["invert_y"]))
        self.radius.setValue(float(r["radius"]))
        self.radial_dz.setValue(float(r["deadzone"]))
        self.release_delay.setValue(float(r["release_delay"]))
        self.combo_delay.setValue(float(cfg["combo_delay"]))

    def store(self, cfg):
        cfg["mouse"] = {
            "full_speed": self.full_speed.value(),
            "anti_deadzone": round(self.anti_dz.value(), 3),
            "smoothing": round(self.smoothing.value(), 3),
            "invert_y": self.invert_y.isChecked(),
        }
        cfg["radial"] = {
            "radius": self.radius.value(),
            "deadzone": round(self.radial_dz.value(), 3),
            "release_delay": round(self.release_delay.value(), 3),
        }
        cfg["combo_delay"] = round(self.combo_delay.value(), 3)


class ScrcpyTab(QWidget):
    changed = pyqtSignal()
    apply_video = pyqtSignal()                    # guardar y reabrir la ventana del juego
    log = pyqtSignal(str)
    keyboard_mode = "disabled"        # lo pone la ventana principal (depende del chat)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)

        box = QGroupBox("Celular")
        form = QFormLayout(box)
        row = QHBoxLayout()
        self.scrcpy_dir = QLineEdit()
        self.scrcpy_dir.setPlaceholderText("vacio = buscar scrcpy y adb en el PATH")
        browse = QPushButton("Buscar...")
        browse.clicked.connect(self.browse_scrcpy)
        row.addWidget(self.scrcpy_dir, 1)
        row.addWidget(browse)
        form.addRow("Carpeta de scrcpy:", row)
        if IS_WINDOWS:
            form.addRow("", self._hint("La carpeta donde descomprimiste scrcpy (trae scrcpy.exe y adb.exe)."))
        row = QHBoxLayout()
        self.serial = QComboBox()
        self.serial.setEditable(True)
        self.serial.setMinimumWidth(220)
        detect = QPushButton("Detectar")
        detect.clicked.connect(self.detect_devices)
        row.addWidget(self.serial, 1)
        row.addWidget(detect)
        form.addRow("Serial (cable):", row)
        form.addRow("", self._hint("Vacio = el unico dispositivo conectado."))
        self.connection = QComboBox()
        self.connection.addItem("Cable USB", "usb")
        self.connection.addItem("Red (Wi-Fi)", "wifi")
        form.addRow("Conexion:", self.connection)
        row = QHBoxLayout()
        self.wifi_address = QLineEdit()
        self.wifi_address.setPlaceholderText("192.168.1.50:5555")
        b_setup = QPushButton("Activar red con el cable")
        b_setup.setToolTip("Con el celular conectado por USB: activa adb por Wi-Fi (adb tcpip 5555), "
                           "lee la IP del celular y se conecta. Despues puedes desconectar el cable.")
        b_setup.clicked.connect(self.wifi_setup)
        b_pair = QPushButton("Emparejar...")
        b_pair.setToolTip("Android 11+: Depuracion inalambrica > Vincular con codigo (sin cable)")
        b_pair.clicked.connect(self.wifi_pair)
        b_conn = QPushButton("Conectar")
        b_conn.clicked.connect(self.wifi_connect)
        row.addWidget(self.wifi_address, 1)
        row.addWidget(b_setup)
        row.addWidget(b_pair)
        row.addWidget(b_conn)
        form.addRow("IP del celular:", row)
        self.wifi_hint = self._hint("Misma red que la PC (mejor 5 GHz) y bitrate de 8M a 16M. "
                                    "Si el celular se reinicia, vuelve a activar la red.")
        form.addRow("", self.wifi_hint)
        lay.addWidget(box)

        box = QGroupBox("Video")
        form = QFormLayout(box)
        self.codec = QComboBox()
        self.codec.addItems(["h265", "h264", "av1"])
        self.bitrate = QLineEdit()
        self.max_fps = _ispin(10, 240, 10, " fps")
        self.no_mipmaps = QCheckBox("Sin mipmaps (mas nitido al reducir)")
        self.stay_awake = QCheckBox("Mantener el celular despierto")
        self.encoder = QComboBox()
        self.encoder.setMinimumWidth(260)
        self.btn_encoders = QPushButton("Buscar codificadores")
        self.btn_encoders.setToolTip("Lee del celular sus codificadores de video (scrcpy --list-encoders)")
        self.btn_encoders.clicked.connect(self.refresh_encoders)
        self.encoder_status = QLabel()
        self.encoder_status.setStyleSheet("color: gray;")
        self.max_size = _ispin(0, 8192, 64, " px")
        self.max_size.setSpecialValueText("Original")
        self.no_audio = QCheckBox("Sin audio en la PC (el sonido sale por el celular)")
        self.profile = QComboBox()
        self.profile.addItem("Personalizado", "")
        for key, (label, _desc, _vals) in C.PROFILES.items():
            self.profile.addItem(label + ("  ⚠" if key in C.PROFILE_RISKY else ""), key)
        self.profile.activated.connect(self._profile_chosen)
        self.profile_desc = self._hint("")
        self.profile_a = QComboBox()
        self.profile_b = QComboBox()
        for combo in (self.profile_a, self.profile_b):
            for key, (label, _d, _v) in C.PROFILES.items():
                combo.addItem(label, key)
            combo.currentIndexChanged.connect(self._changed)
        form.addRow("Perfil de video:", self.profile)
        form.addRow("", self.profile_desc)
        row = QHBoxLayout()
        row.addWidget(QLabel("El atajo de perfil (Alt + L) alterna entre"))
        row.addWidget(self.profile_a)
        row.addWidget(QLabel("y"))
        row.addWidget(self.profile_b)
        row.addStretch()
        form.addRow("", row)
        form.addRow("", self._hint("Al cambiar de perfil con el juego abierto, la ventana se reabre (2-3 s en negro; "
                                   "el juego sigue en el celular)."))
        form.addRow("Codec:", self.codec)
        row = QHBoxLayout()
        row.addWidget(self.encoder, 1)
        row.addWidget(self.btn_encoders)
        form.addRow("Codificador:", row)
        form.addRow("", self.encoder_status)
        form.addRow("Bitrate:", self.bitrate)
        form.addRow("FPS maximos:", self.max_fps)
        self.game_fps = QComboBox()
        self.game_fps.addItem("No limitar", 0)
        for n in (30, 40, 45, 60):
            self.game_fps.addItem(f"{n} FPS", n)
        self.game_fps.currentIndexChanged.connect(self._changed)
        form.addRow("Limitar FPS del juego:", self.game_fps)
        form.addRow("", self._hint("Le pide a Android (Game Mode, Android 13+) que limite el juego mientras esta "
                                   "abierto; baja mucho el calor. Algunos celulares o juegos no lo respetan: "
                                   "revisa 'JUEGO' en el HUD. Se quita al cerrar el juego o cambiar de perfil."))
        form.addRow("Resolucion maxima:", self.max_size)
        form.addRow("", self._hint("Lado mayor del video. Con 1920 en un monitor 1080p el celular codifica menos "
                                   "pixeles y llega antes. 'Original' = la resolucion del celular."))
        form.addRow("", self.no_audio)
        form.addRow("", self.no_mipmaps)
        form.addRow("", self.stay_awake)
        lay.addWidget(box)

        # --- optimizacion del codificador (avanzado)
        lowlat_box = QGroupBox("Optimizacion del codificador (avanzado)")
        form = QFormLayout(lowlat_box)
        self.lowlat = QCheckBox("Activar la optimizacion del codificador")
        self.lowlat.setStyleSheet("font-weight: bold;")
        warn = QLabel("Opciones del codificador de video del celular para bajar el retraso. Si el celular no "
                      "reconoce una, la ignora. Si scrcpy no abre o la imagen se ve mal, desactiva esta seccion.")
        warn.setWordWrap(True)
        warn.setStyleSheet("color: #c9a227;")
        form.addRow(warn)
        row = QHBoxLayout()
        self.soc_label = QLabel("sin detectar")
        b_detect = QPushButton("Detectar")
        b_detect.clicked.connect(self.detect_soc)
        row.addWidget(self.soc_label, 1)
        row.addWidget(b_detect)
        form.addRow("Chip del celular:", row)
        self.version_label = QLabel()
        self.version_label.setStyleSheet("color: gray;")
        form.addRow("scrcpy:", self.version_label)
        form.addRow(self.lowlat)
        self.lowlat_checks = {}
        for key, (values, label, warning) in C.LOWLAT_OPTIONS.items():
            chk = QCheckBox(label)
            chk.setToolTip(",".join(values))
            chk.toggled.connect(self._changed)
            self.lowlat_checks[key] = chk
            form.addRow(chk)
            form.addRow("", self._hint(warning))
        row = QHBoxLayout()
        b_auto = QPushButton("Bajar latencia (automatico)")
        b_auto.setToolTip("Detecta el chip y marca lo recomendado (te muestra que cambia antes de aplicar)")
        b_auto.clicked.connect(self.auto_lowlat)
        b_clear = QPushButton("Quitar optimizaciones")
        b_clear.clicked.connect(self.clear_lowlat)
        row.addWidget(b_auto)
        row.addWidget(b_clear)
        row.addStretch()
        form.addRow(row)
        form.addRow("", self._hint("Manual: activa la seccion y marca tu las casillas. Se aplica al abrir el juego."))
        lay.addWidget(lowlat_box)

        box = QGroupBox("Ventana")
        grid = QGridLayout(box)
        self.borderless = QCheckBox("Sin bordes")
        self.set_geometry = QCheckBox("Fijar posicion y tamaño")
        self.force_x11 = QCheckBox("Forzar X11 (si en Wayland no respeta la posicion)")
        self.x = _ispin(-10000, 10000)
        self.y = _ispin(-10000, 10000)
        self.w = _ispin(100, 10000)
        self.h = _ispin(100, 10000)
        self.screen = QComboBox()
        for s in QGuiApplication.screens():
            g = s.geometry()
            self.screen.addItem(f"{s.name()}  {g.width()}x{g.height()} @ {g.x()},{g.y()}")
        fit = QPushButton("Ajustar a la pantalla")
        fit.setToolTip("Del tamaño del video del celular, centrada (sin barras negras)")
        fit.clicked.connect(self.fit_to_screen)
        full = QPushButton("Toda la pantalla")
        full.setToolTip("Ventana del tamaño de la pantalla (el video queda centrado con barras negras)")
        full.clicked.connect(self.full_screen)
        grid.addWidget(self.borderless, 0, 0, 1, 2)
        grid.addWidget(self.set_geometry, 0, 2, 1, 2)
        grid.addWidget(QLabel("X:"), 1, 0)
        grid.addWidget(self.x, 1, 1)
        grid.addWidget(QLabel("Y:"), 1, 2)
        grid.addWidget(self.y, 1, 3)
        grid.addWidget(QLabel("Ancho:"), 2, 0)
        grid.addWidget(self.w, 2, 1)
        grid.addWidget(QLabel("Alto:"), 2, 2)
        grid.addWidget(self.h, 2, 3)
        grid.addWidget(QLabel("Pantalla:"), 3, 0)
        grid.addWidget(self.screen, 3, 1, 1, 1)
        grid.addWidget(fit, 3, 2)
        grid.addWidget(full, 3, 3)
        grid.addWidget(self.force_x11, 4, 0, 1, 4)
        self.force_x11.setVisible(not IS_WINDOWS)
        lay.addWidget(box)

        box = QGroupBox("Generacion de cuadros (Lossless Scaling)")
        form = QFormLayout(box)
        if IS_WINDOWS:
            form.addRow(self._hint("En Windows abre la app Lossless Scaling, elige la ventana de scrcpy y activa "
                                   "LSFG X2. kb2pad no necesita hacer nada."))
        self.lsfg = QCheckBox("Duplicar los cuadros con lsfg-vk (ej. juego a 30 fps -> 60 en pantalla)")
        form.addRow(self.lsfg)
        self.lsfg_mult = QComboBox()
        for n, text in ((2, "x2 (30 -> 60)"), (3, "x3 (30 -> 90)"), (4, "x4 (30 -> 120)")):
            self.lsfg_mult.addItem(text, n)
        form.addRow("Multiplicador:", self.lsfg_mult)
        self.lsfg_flow = _dspin(0.25, 1.0, 0.05, 2)
        form.addRow("Flow scale:", self.lsfg_flow)
        self.lsfg_perf = QCheckBox("Modo rendimiento (modelo mas ligero, un poco menos de calidad)")
        form.addRow(self.lsfg_perf)
        self.dgpu = QCheckBox("Abrir scrcpy en la GPU dedicada (como prime-run; laptops con dos GPUs)")
        form.addRow(self.dgpu)
        row = QHBoxLayout()
        b_check = QPushButton("Revisar lsfg-vk")
        b_check.clicked.connect(self.check_lsfg)
        row.addWidget(b_check)
        row.addStretch()
        form.addRow(row)
        if not IS_WINDOWS:
            form.addRow("", self._hint(
            "Necesita: Lossless Scaling en Steam con la beta \"lsfg-vk\", lsfg-vk 2.0 (sudo pacman -S lsfg-vk) y "
            "scrcpy 4.0+. kb2pad abre scrcpy con Vulkan y le pasa la configuracion por variables (no toca tus "
            "perfiles de lsfg-vk-ui). Para que se vea parejo el juego debe ir a FPS estables (ej. 30 en alta). "
            "Se aplica al abrir el juego."))
        if IS_WINDOWS:
            for w in (self.lsfg, self.lsfg_mult, self.lsfg_flow, self.lsfg_perf, self.dgpu, b_check):
                w.setEnabled(False)
        lay.addWidget(box)

        box = QGroupBox("Filtros de imagen (" + ("ReShade" if IS_WINDOWS else "vkBasalt") + ", experimental)")
        form = QFormLayout(box)
        self.filters = QCheckBox("Aplicar filtros a la imagen del juego (nitidez y color)")
        form.addRow(self.filters)
        row = QHBoxLayout()
        self.f_sharpen = QComboBox()
        self.f_sharpen.addItem("LumaSharpen (el equivalente a DLS)" if IS_WINDOWS else "DLS (con reduccion de ruido)",
                               "dls")
        self.f_sharpen.addItem("CAS (AMD)", "cas")
        self.f_sharpen.addItem("Sin nitidez", "off")
        row.addWidget(self.f_sharpen)
        row.addWidget(QLabel("intensidad:"))
        self.f_sharpness = _dspin(0.0, 1.0, 0.05, 2)
        row.addWidget(self.f_sharpness)
        self.f_denoise_lbl = QLabel("ruido:")
        row.addWidget(self.f_denoise_lbl)
        self.f_denoise = _dspin(0.0, 1.0, 0.05, 2)
        self.f_denoise.setToolTip("Solo DLS: mas alto = marca menos el ruido y los cuadritos del video")
        row.addWidget(self.f_denoise)
        row.addStretch()
        form.addRow("Nitidez:", row)
        row = QHBoxLayout()
        self.f_vibrance = QCheckBox("Vibrance (colores mas vivos)")
        row.addWidget(self.f_vibrance)
        row.addWidget(QLabel("intensidad:"))
        self.f_vib_amount = _dspin(-1.0, 1.0, 0.05, 2)
        self.f_vib_amount.setToolTip("0.25-0.5 se ve natural; mas alto pone naranjas la piel y la madera. "
                                     "Negativo = menos color")
        row.addWidget(self.f_vib_amount)
        row.addStretch()
        form.addRow("Color:", row)
        self.f_deband = QCheckBox("Deband: quita escalones en cielos y degradados (agrega grano fino en hojas)")
        form.addRow(self.f_deband)
        self.f_smaa = QCheckBox("SMAA: suaviza bordes dentados (puede verse un poco mas blando)")
        form.addRow(self.f_smaa)
        row = QHBoxLayout()
        self.f_key = QComboBox()
        for k in C.FILTER_KEYS:
            self.f_key.addItem(k, k)
        row.addWidget(self.f_key)
        row.addWidget(self._hint("prende y apaga los filtros en el juego para comparar (pasa aunque el control "
                                 "este activo)"),
                      1)
        form.addRow("Tecla para comparar:", row)
        row = QHBoxLayout()
        self.f_shaders = QLineEdit()
        self.f_shaders.setPlaceholderText("vacio = buscar Vibrance.fx solo (~/reshade-shaders, /usr/share/reshade...)")
        row.addWidget(self.f_shaders, 1)
        b = QPushButton("...")
        b.clicked.connect(self._pick_shaders)
        row.addWidget(b)
        form.addRow("Shaders de ReShade:", row)
        if IS_WINDOWS:                                  # en Windows los pone el instalador junto a scrcpy.exe
            form.setRowVisible(row, False)
        row = QHBoxLayout()
        b_fcheck = QPushButton("Revisar filtros")
        b_fcheck.clicked.connect(self.check_filters)
        row.addWidget(b_fcheck)
        self.b_fapply = QPushButton("Aplicar ahora (reabre el video)")
        self.b_fapply.setToolTip("Guarda y reabre la ventana del juego para ver los cambios (2-3 s en negro)")
        self.b_fapply.clicked.connect(self.apply_video.emit)
        row.addWidget(self.b_fapply)
        if IS_WINDOWS:
            b_dl = QPushButton("Descargar ReShade")
            b_dl.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://reshade.me")))
            row.addWidget(b_dl)
        row.addStretch()
        form.addRow(row)
        if IS_WINDOWS:
            form.addRow("", self._hint(
                "Necesita ReShade (reshade.me): en el instalador elige el scrcpy.exe de la carpeta de arriba, API "
                "DirectX 10/11/12, y deja marcados los paquetes 'Standard effects' y 'SweetFX'. kb2pad escribe su "
                "propio preset y prende o apaga ReShade al abrir el juego. Inicio abre el menu de ReShade (para "
                "ajustar en vivo); para comparar usa Fin. Recomendado: LumaSharpen 0.5 + Vibrance 0.35."))
        else:
            form.addRow("", self._hint(
            "Necesita: vkBasalt (paru -S vkbasalt) y scrcpy 4.0+. Para el color, los shaders de ReShade: "
            "git clone -b nvidia https://github.com/crosire/reshade-shaders ~/reshade-shaders. kb2pad abre "
            "scrcpy con Vulkan y usa su propia config (no toca ~/.config/vkBasalt). Funciona junto con la "
            "generacion de cuadros. Recomendado: DLS 0.5 / ruido 0.2 + Vibrance 0.35; Deband agrega grano."))
        self._filter_widgets = (self.filters, self.f_sharpen, self.f_sharpness, self.f_denoise, self.f_vibrance,
                                self.f_vib_amount, self.f_deband, self.f_smaa, self.f_key, self.f_shaders, b,
                                b_fcheck, self.b_fapply)
        lay.addWidget(box)

        box = QGroupBox("Al iniciar el juego")
        form = QFormLayout(box)
        self.ask_on_start = QCheckBox("Preguntar al iniciar: abrir una app (con buscador) o solo mostrar la pantalla")
        form.addRow(self.ask_on_start)
        row = QHBoxLayout()
        self.launch_app = QCheckBox("Abrir la app en el celular")
        self.package = QLineEdit()
        self.package.setPlaceholderText("com.garena.game.mho")
        row.addWidget(self.launch_app)
        row.addWidget(self.package, 1)
        form.addRow(row)
        self.wait_landscape = QCheckBox("Esperar a que el celular este en horizontal antes de abrir la ventana")
        form.addRow(self.wait_landscape)
        self.rotate_fit = QComboBox()
        for key, label in C.ROTATE_FIT.items():
            self.rotate_fit.addItem(label, key)
        form.addRow("Al pasar a horizontal:", self.rotate_fit)
        form.addRow("", self._hint("Se revisa todo el tiempo que la ventana este abierta: si sales del juego "
                                   "y vuelves, la ventana se acomoda sola"
                                   + ("." if IS_WINDOWS else " (necesita xdotool; en Wayland abre scrcpy con X11).")))
        lay.addWidget(box)

        box = QGroupBox("Avanzado")
        form = QFormLayout(box)
        self.extra = QLineEdit()
        self.extra.setPlaceholderText("ej. --turn-screen-off --audio-buffer=60")
        form.addRow("Argumentos extra:", self.extra)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setMaximumHeight(70)
        form.addRow("Comando:", self.preview)
        lay.addWidget(box)
        lay.addStretch()

        for w in (self.max_fps, self.x, self.y, self.w, self.h, self.max_size):
            w.valueChanged.connect(self._changed)
        self.no_audio.toggled.connect(self._changed)
        self.lowlat.toggled.connect(self._changed)
        self.lowlat.toggled.connect(self._sync)
        self.lowlat.clicked.connect(self._lowlat_clicked)
        self.encoder.currentIndexChanged.connect(self._changed)
        self.encoder.currentIndexChanged.connect(self._remember_encoder)
        self._enc_choice = {}
        self.codec.currentTextChanged.connect(self._fill_encoders)
        self.enc_proc = QProcess(self)
        self.enc_proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.enc_proc.finished.connect(self._encoders_done)
        no_console(self.enc_proc)
        self.encoders = [tuple(x) for x in load_json_cache(ENCODERS_CACHE, "encoders")]
        self._wanted_encoder = ("", "")
        self._soc = None
        self.enc_timer = QTimer(self)
        self.enc_timer.setSingleShot(True)
        self.enc_timer.timeout.connect(self.enc_proc.kill)
        for w in (self.no_mipmaps, self.stay_awake, self.borderless, self.set_geometry, self.force_x11,
                  self.launch_app, self.wait_landscape, self.ask_on_start, self.lsfg, self.lsfg_perf, self.dgpu):
            w.toggled.connect(self._changed)
        self.lsfg.toggled.connect(self._sync)
        for w in (self.filters, self.f_vibrance, self.f_deband, self.f_smaa):
            w.toggled.connect(self._changed)
            w.toggled.connect(self._sync)
        for w in (self.f_sharpness, self.f_denoise, self.f_vib_amount):
            w.valueChanged.connect(self._changed)
        for w in (self.f_sharpen, self.f_key):
            w.currentIndexChanged.connect(self._changed)
        self.f_sharpen.currentIndexChanged.connect(self._sync)
        self.f_shaders.textChanged.connect(self._changed)
        self.lsfg_mult.currentIndexChanged.connect(self._changed)
        self.lsfg_flow.valueChanged.connect(self._changed)
        self.lsfg_proc = QProcess(self)
        self.lsfg_proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.lsfg_proc.finished.connect(self._lsfg_checked)
        self.lsfg_proc.errorOccurred.connect(self._lsfg_check_failed)
        no_console(self.lsfg_proc)
        self.rotate_fit.currentIndexChanged.connect(self._changed)
        self.connection.currentIndexChanged.connect(self._changed)
        self.wifi_address.textChanged.connect(self._changed)
        self.package.textChanged.connect(self._changed)
        self.scrcpy_dir.textChanged.connect(self._changed)
        self.bitrate.textChanged.connect(self._changed)
        self.extra.textChanged.connect(self._changed)
        self.codec.currentTextChanged.connect(self._changed)
        self.serial.currentTextChanged.connect(self._changed)
        self.set_geometry.toggled.connect(self._sync)
        self.connection.currentIndexChanged.connect(self._sync)

    @staticmethod
    def _hint(text):
        lbl = QLabel(text)
        lbl.setStyleSheet("color: gray;")
        lbl.setWordWrap(True)
        return lbl

    def _sync(self):
        on = self.set_geometry.isChecked()
        for w in (self.x, self.y, self.w, self.h):
            w.setEnabled(on)
        self.wifi_hint.setVisible(self.connection.currentData() == "wifi")
        for chk in self.lowlat_checks.values():
            chk.setEnabled(self.lowlat.isChecked())
        if not IS_WINDOWS:
            for w in (self.lsfg_mult, self.lsfg_flow, self.lsfg_perf):
                w.setEnabled(self.lsfg.isChecked())
        if True:
            on = self.filters.isChecked()
            for w in self._filter_widgets[1:-2]:      # Revisar y Aplicar siempre (para ver que falta / apagar)
                w.setEnabled(on)
            sharp = self.f_sharpen.currentData() != "off"
            self.f_sharpness.setEnabled(on and sharp)
            dls = on and self.f_sharpen.currentData() == "dls" and not IS_WINDOWS     # LumaSharpen no tiene
            self.f_denoise.setEnabled(dls)
            self.f_denoise_lbl.setEnabled(dls)
            self.f_vib_amount.setEnabled(on and self.f_vibrance.isChecked())

    def _changed(self, *_):
        self._update_preview()
        if hasattr(self, "profile"):
            self._sync_profile()
        self.changed.emit()

    def values(self):
        return {
            "scrcpy_dir": self.scrcpy_dir.text().strip(),
            "serial": self.serial.currentText().strip(),
            "codec": self.codec.currentText(),
            "bitrate": self.bitrate.text().strip() or "30M",
            "max_fps": self.max_fps.value(),
            "no_mipmaps": self.no_mipmaps.isChecked(),
            "stay_awake": self.stay_awake.isChecked(),
            "borderless": self.borderless.isChecked(),
            "set_geometry": self.set_geometry.isChecked(),
            "x": self.x.value(), "y": self.y.value(),
            "width": self.w.value(), "height": self.h.value(),
            "force_x11": self.force_x11.isChecked(),
            "lsfg": self.lsfg.isChecked(),
            "lsfg_multiplier": self.lsfg_mult.currentData() or 2,
            "lsfg_flow_scale": round(self.lsfg_flow.value(), 2),
            "lsfg_performance": self.lsfg_perf.isChecked(),
            "dgpu": self.dgpu.isChecked(),
            "filters": self.filters.isChecked(),
            "filter_sharpen": self.f_sharpen.currentData() or "dls",
            "filter_sharpness": round(self.f_sharpness.value(), 2),
            "filter_denoise": round(self.f_denoise.value(), 2),
            "filter_vibrance": self.f_vibrance.isChecked(),
            "filter_vibrance_amount": round(self.f_vib_amount.value(), 2),
            "filter_deband": self.f_deband.isChecked(),
            "filter_smaa": self.f_smaa.isChecked(),
            "filter_toggle_key": self.f_key.currentData() or "Home",
            "filter_shaders": self.f_shaders.text().strip(),
            "extra_args": self.extra.text().strip(),
            "launch_app": self.launch_app.isChecked(),
            "package": self.package.text().strip(),
            "ask_on_start": self.ask_on_start.isChecked(),
            "wait_landscape": self.wait_landscape.isChecked(),
            "rotate_fit": self.rotate_fit.currentData() or "screen",
            "keep_geometry": (self.rotate_fit.currentData() or "screen") != "off",
            "connection": self.connection.currentData() or "usb",
            "wifi_address": self.wifi_address.text().strip(),
            "max_size": self.max_size.value(),
            "game_fps": self.game_fps.currentData() or 0,
            "no_audio": self.no_audio.isChecked(),
            "encoder": self._encoder_value()[0],
            "encoder_codec": self._encoder_value()[1],
            "lowlat_enabled": self.lowlat.isChecked(),
            **{k: chk.isChecked() for k, chk in self.lowlat_checks.items()},
            "soc": self._soc[1] if self._soc else "",
            "soc_vendor": self._soc[0] if self._soc else "",
            "profile_a": self.profile_a.currentData() or "calidad",
            "profile_b": self.profile_b.currentData() or "maximo",
        }

    # ---------- codificador ----------
    def _version(self):
        sc = {"scrcpy_dir": self.scrcpy_dir.text().strip()}
        return PT.scrcpy_version(C.tool_path(sc, "scrcpy")) if C.tool_exists(sc, "scrcpy") else None

    def _encoder_value(self):
        data = self.encoder.currentData()            # "codec|codificador" ("" = automatico)
        if not data:
            return ("", "")
        codec, name = data.split("|", 1)
        return (name, codec)

    def _remember_encoder(self, *_):
        name, ecodec = self._encoder_value()
        self._enc_choice[self.codec.currentText()] = name if ecodec == self.codec.currentText() else ""

    def _fill_encoders(self, *_):
        codec = self.codec.currentText()
        name, ecodec = self._enc_choice.get(codec, ""), codec
        if not name and self._wanted_encoder[1] == codec and codec not in self._enc_choice:
            name = self._wanted_encoder[0]
        self.encoder.blockSignals(True)
        self.encoder.clear()
        self.encoder.addItem("Automatico (el que elija el celular)", "")
        mine = [enc for enc in self.encoders if enc[0] == codec]
        if name and ecodec == codec and not any(enc[1] == name for enc in mine):
            mine.append((codec, name, ""))
        kinds = {"hw": "  (hardware)", "sw": "  (software: lento)", "hybrid": "  (hibrido)"}
        for c, n, t in mine:
            self.encoder.addItem(n + kinds.get(t, ""), f"{c}|{n}")
        idx = self.encoder.findData(f"{codec}|{name}") if name and ecodec == codec else 0
        self.encoder.setCurrentIndex(max(0, idx))
        self.encoder.blockSignals(False)
        if self.encoders:
            self.encoder_status.setText(f"{len(mine)} codificador(es) de {codec} en el celular. Evita los de "
                                        "software (c2.android...).")
        else:
            self.encoder_status.setText("Pulsa 'Buscar codificadores' con el celular conectado.")
        self._update_preview()

    def refresh_encoders(self):
        if self.enc_proc.state() != QProcess.ProcessState.NotRunning:
            return
        sc = self.values()
        if not C.tool_exists(sc, "scrcpy"):
            QMessageBox.warning(self, "scrcpy", "No encontre scrcpy. Elige su carpeta arriba.")
            return
        serial = C.effective_serial(sc)
        self.btn_encoders.setEnabled(False)
        self.encoder_status.setText("Leyendo los codificadores del celular...")
        self.enc_proc.start(C.tool_path(sc, "scrcpy"), (["-s", serial] if serial else []) + ["--list-encoders"])
        self.enc_timer.start(30000)

    def _encoders_done(self, *_):
        self.enc_timer.stop()
        self.btn_encoders.setEnabled(True)
        out = bytes(self.enc_proc.readAllStandardOutput()).decode(errors="replace")
        found = C.parse_encoders(out)
        if not found:
            self.encoder_status.setText("No pude leer los codificadores. ¿El celular esta conectado?")
            return
        self.encoders = found
        save_json_cache(ENCODERS_CACHE, "encoders", found)
        self._fill_encoders()

    # ---------- optimizacion ----------
    def detect_soc(self, quiet=False):
        """Lee el chip del celular (getprop). Regresa el fabricante o None."""
        sc = self.values()
        if not C.tool_exists(sc, "adb"):
            if not quiet:
                QMessageBox.warning(self, "adb", "No encontre adb.")
            return None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        out = PT.run(PT.adb_cmd(C.tool_path(sc, "adb"), C.effective_serial(sc), "shell", "getprop"), timeout=8)
        QApplication.restoreOverrideCursor()
        props = dict(re.findall(r"^\[([^\]]+)\]: \[(.*)\]\s*$", out, re.M))
        if not props:
            if not quiet:
                QMessageBox.warning(self, "Chip", "No pude leer el celular. ¿Esta conectado?")
            return None
        self._soc = C.detect_soc(props, [enc[1] for enc in self.encoders])
        self.soc_label.setText(self._soc[1])
        self._changed()
        return self._soc[0]

    def auto_lowlat(self):
        vendor = self.detect_soc(quiet=True) or (self._soc[0] if self._soc else None)
        if vendor is None:
            QMessageBox.warning(self, "Bajar latencia", "No pude leer el chip del celular. Conectalo y vuelve a "
                                "intentar, o marca las opciones a mano.")
            return
        ver = self._version()
        rec = C.recommended_lowlat(vendor, ver)
        lines, warns = [], []
        for key, on in rec.items():
            values, label, warning = C.LOWLAT_OPTIONS[key]
            if on:
                lines.append(f"• {label}" + ("" if values[0] in label else f"  ({', '.join(values)})"))
                warns.append(f"• {label}: {warning}")
        if ver and ver >= (4, 0):
            lines.append("• Tiempo real: no hace falta, tu scrcpy ya lo trae")
        if vendor not in ("qcom", "mtk"):
            lines.append(f"• {C.SOC_NAMES[vendor]}: no tiene una opcion publica de baja latencia; solo las comunes")
        size_hint = self.max_size.value() == 0
        if size_hint:
            lines.append("• Resolucion maxima: 1920 px (ahora es la original)")
            warns.append("• Resolucion maxima: la imagen se ve un poco menos nitida si tu monitor es mas grande que 1080p.")
        enc = self._encoder_value()[0]
        if enc.startswith("c2.android"):
            lines.append(f"• Codificador: Automatico (ahora es {enc}, que es por software)")
        lines = [f"Chip: {self._soc[1]}"] + [ln[2:] for ln in lines]
        if not confirm_risky(self, "Bajar latencia", lines, [w[2:] for w in warns] or
                             ["Se aplica al abrir el juego."]):
            return
        self.lowlat.setChecked(True)
        for key, on in rec.items():
            self.lowlat_checks[key].setChecked(on)
        if size_hint:
            self.max_size.setValue(1920)
        if enc.startswith("c2.android"):
            self.encoder.setCurrentIndex(0)
        self.log.emit("Bajar latencia: opciones marcadas; guarda y vuelve a abrir el juego")

    def _lowlat_clicked(self, on):
        """Activarla a mano tambien pide la advertencia (una vez por sesion)."""
        if on and not confirm_risky(self, "Optimizacion del codificador", [],
                                    [w for _v, _l, w in C.LOWLAT_OPTIONS.values()]):
            self.lowlat.setChecked(False)

    # ---------- perfiles ----------
    def _set_fields(self, vals):
        if "codec" in vals:
            self.codec.setCurrentText(vals["codec"])
        if "bitrate" in vals:
            self.bitrate.setText(str(vals["bitrate"]))
        if "max_size" in vals:
            self.max_size.setValue(int(vals["max_size"]))
        if "max_fps" in vals:
            self.max_fps.setValue(int(vals["max_fps"]))
        if "game_fps" in vals:
            self.game_fps.setCurrentIndex(max(0, self.game_fps.findData(int(vals["game_fps"]))))
        if "encoder" in vals:
            codec = vals.get("encoder_codec") or self.codec.currentText()
            self._enc_choice[codec] = vals["encoder"]
            self._fill_encoders()
        if "lowlat_enabled" in vals:
            self.lowlat.setChecked(bool(vals["lowlat_enabled"]))
        for k, chk in self.lowlat_checks.items():
            if k in vals:
                chk.setChecked(bool(vals[k]))

    def apply_profile(self, name, ask=True):
        """Pone los valores del perfil. Para Maximo rendimiento pide la advertencia. True si se aplico."""
        if name not in C.PROFILES:
            return False
        vals = C.profile_settings(name, self.values(), self._version(), self.encoders)
        if name in C.PROFILE_RISKY and ask:
            if not self._soc:
                self.detect_soc(quiet=True)
                vals = C.profile_settings(name, self.values(), self._version(), self.encoders)
            label, desc, _ = C.PROFILES[name]
            changes = [f"Perfil {label}: {vals['codec']}, {vals['max_size'] or 'resolucion original'} px, {vals['bitrate']}"]
            if vals.get("encoder"):
                changes.append(f"Codificador de hardware {vals['encoder']}")
            warns = []
            for key, (values, lab, warning) in C.LOWLAT_OPTIONS.items():
                if vals.get(key):
                    changes.append(f"{lab}" + ("" if values[0] in lab else f"  ({', '.join(values)})"))
                    warns.append(f"{lab}: {warning}")
            chip = self._soc[1] if self._soc else "sin detectar (solo las opciones comunes)"
            changes.append(f"Chip: {chip}")
            if not confirm_risky(self, label, changes, warns or [desc]):
                return False
        self._set_fields(vals)
        return True

    def _profile_chosen(self, _index):
        name = self.profile.currentData()
        if name and not self.apply_profile(name):
            self._sync_profile()
            return
        self._sync_profile()

    def _sync_profile(self):
        """El combo de perfil sigue a los campos: si no coinciden con ninguno, 'Personalizado'."""
        name = C.current_profile(self.values())
        self.profile.blockSignals(True)
        self.profile.setCurrentIndex(max(0, self.profile.findData(name)))
        self.profile.blockSignals(False)
        self.profile_desc.setText(C.PROFILES[name][1] if name else
                                  "Tus propios valores. Elige un perfil para llenarlos de un jalon.")

    def clear_lowlat(self):
        for chk in self.lowlat_checks.values():
            chk.setChecked(False)
        self.lowlat.setChecked(False)

    def check_lsfg(self):
        """Corre lsfg-vk-cli healthcheck y muestra el resultado."""
        if self.lsfg_proc.state() != QProcess.ProcessState.NotRunning:
            return
        exe = shutil.which("lsfg-vk-cli") or str(Path.home() / ".local/bin/lsfg-vk-cli")
        env = QProcessEnvironment.systemEnvironment()
        dll, _install = C.find_lsfg_dll()
        if dll:
            env.insert("LSFGVK_DLL_PATH", dll)
        self.lsfg_proc.setProcessEnvironment(env)
        self.lsfg_proc.start(exe, ["healthcheck"])

    def _lsfg_checked(self, code, _status):
        out = bytes(self.lsfg_proc.readAllStandardOutput()).decode(errors="ignore").strip()
        ver = self._version()
        scr = (f"scrcpy {ver[0]}.{ver[1]}" + ("" if ver >= (4, 0) else "  ← necesitas 4.0 o mas nuevo (SDL3)")
               if ver else "scrcpy: no encontrado")
        dll, install = C.find_lsfg_dll()
        if dll:
            dll_txt = f"lsfg-vk.dll: {dll}"
        elif install:
            dll_txt = (f"Lossless Scaling esta en {install}, pero falta lsfg-vk.dll: en Steam ve a Propiedades → "
                       "Betas y elige \"lsfg-vk\".")
        else:
            dll_txt = "No encontre Lossless Scaling en tus bibliotecas de Steam."
        box = QMessageBox.information if code == 0 and dll else QMessageBox.warning
        box(self, "lsfg-vk", f"{out or 'Sin salida'}\n\n{dll_txt}\n{scr}")

    def _pick_shaders(self):
        folder = QFileDialog.getExistingDirectory(self, "Carpeta de shaders de ReShade",
                                                  self.f_shaders.text() or str(Path.home()))
        if folder:
            self.f_shaders.setText(folder)

    def check_filters(self):
        if IS_WINDOWS:
            st = C.reshade_status(self.values())
            fx = st["fx"]
            lines = [f"Carpeta de scrcpy: {st['dir'] or 'no encontre scrcpy.exe (eligela arriba)'}",
                     ("ReShade: instalado (" + ("activo" if st["active"] else "apagado por kb2pad") + ")")
                     if st["installed"] else
                     "ReShade: NO instalado. Descargalo (reshade.me), elige este scrcpy.exe y DirectX 10/11/12.",
                     "Shaders: " + ", ".join(f"{k} {'si' if v else 'NO'}" for k, v in fx.items()) if fx else "",
                     f"Preset que escribe kb2pad: {C.RESHADE_PRESET}"]
            ok = st["installed"] and fx.get("Vibrance.fx")
            (QMessageBox.information if ok else QMessageBox.warning)(
                self, "Filtros de imagen", "\n\n".join(l for l in lines if l))
            return
        layer = C.find_vkbasalt()
        vib = C.find_vibrance(self.f_shaders.text().strip())
        ver = self._version()
        lines = [f"vkBasalt: {layer}" if layer else
                 "vkBasalt: NO instalado. Instalalo con: paru -S vkbasalt (o yay -S vkbasalt)",
                 f"Vibrance.fx: {vib[0]}" if vib else
                 "Vibrance.fx: no lo encontre (solo hace falta para el color). Descargalo con:\n"
                 "git clone -b nvidia https://github.com/crosire/reshade-shaders ~/reshade-shaders\n"
                 "o elige la carpeta donde esta Vibrance.fx (junto a ReShade.fxh).",
                 f"scrcpy: {'.'.join(map(str, ver))}" + ("" if tuple(ver) >= (4, 0) else " (necesita 4.0 o mas nuevo)")
                 if ver else "scrcpy: no lo encontre",
                 f"Config que escribe kb2pad: {C.VKB_CONF}"]
        box = QMessageBox.information if layer and ver and tuple(ver) >= (4, 0) else QMessageBox.warning
        box(self, "Filtros de imagen", "\n\n".join(lines))

    def _lsfg_check_failed(self, _err):
        if self.lsfg_proc.state() == QProcess.ProcessState.NotRunning:
            QMessageBox.warning(self, "lsfg-vk", "No encontre lsfg-vk-cli.\n\nInstalalo con: sudo pacman -S lsfg-vk "
                                "(o desde lsfg-vk.dev).")

    def _update_preview(self):
        try:
            vals = self.values()
            window = None
            if vals["rotate_fit"] == "screen":
                center = QPoint(vals["x"] + vals["width"] // 2, vals["y"] + vals["height"] // 2)
                g = (QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()).geometry()
                window = (g.x(), g.y(), g.width(), g.height())
            cmd = C.build_scrcpy_cmd(vals, window, self._version(), keyboard=self.keyboard_mode)
            env = C.scrcpy_env_overrides(vals, self.keyboard_mode, self._version())
            env.pop("DISABLE_LSFGVK", None)          # detalle interno, no estorba en la vista previa
            env.pop("DISABLE_VKBASALT", None)
            prefix = " ".join(f"{k}={v}" for k, v in env.items())
            self.preview.setPlainText((prefix + " " if prefix else "") + " ".join(cmd))
        except ValueError as exc:
            self.preview.setPlainText(f"Error en argumentos: {exc}")

    def load(self, cfg):
        sc = cfg["scrcpy"]
        self.scrcpy_dir.setText(sc.get("scrcpy_dir", ""))
        self.serial.setCurrentText(sc["serial"])
        self.codec.setCurrentText(sc["codec"])
        self.bitrate.setText(str(sc["bitrate"]))
        self.max_fps.setValue(int(sc["max_fps"]))
        self.no_mipmaps.setChecked(bool(sc["no_mipmaps"]))
        self.stay_awake.setChecked(bool(sc["stay_awake"]))
        self.borderless.setChecked(bool(sc["borderless"]))
        self.set_geometry.setChecked(bool(sc["set_geometry"]))
        self.x.setValue(int(sc["x"]))
        self.y.setValue(int(sc["y"]))
        self.w.setValue(int(sc["width"]))
        self.h.setValue(int(sc["height"]))
        self.force_x11.setChecked(bool(sc["force_x11"]))
        self.lsfg.setChecked(bool(sc.get("lsfg")))
        self.lsfg_mult.setCurrentIndex(max(0, self.lsfg_mult.findData(int(sc.get("lsfg_multiplier") or 2))))
        self.lsfg_flow.setValue(float(sc.get("lsfg_flow_scale") or 1.0))
        self.lsfg_perf.setChecked(bool(sc.get("lsfg_performance")))
        self.dgpu.setChecked(bool(sc.get("dgpu")))
        self.filters.setChecked(bool(sc.get("filters")))
        self.f_sharpen.setCurrentIndex(max(0, self.f_sharpen.findData(sc.get("filter_sharpen", "dls"))))
        self.f_sharpness.setValue(float(sc.get("filter_sharpness", 0.5)))
        self.f_denoise.setValue(float(sc.get("filter_denoise", 0.2)))
        self.f_vibrance.setChecked(bool(sc.get("filter_vibrance", True)))
        self.f_vib_amount.setValue(float(sc.get("filter_vibrance_amount", 0.35)))
        self.f_deband.setChecked(bool(sc.get("filter_deband")))
        self.f_smaa.setChecked(bool(sc.get("filter_smaa")))
        self.f_key.setCurrentIndex(max(0, self.f_key.findData(sc.get("filter_toggle_key", "Home"))))
        self.f_shaders.setText(sc.get("filter_shaders", ""))
        self.extra.setText(sc["extra_args"])
        self.launch_app.setChecked(bool(sc["launch_app"]))
        self.package.setText(sc["package"])
        self.wait_landscape.setChecked(bool(sc["wait_landscape"]))
        self.ask_on_start.setChecked(bool(sc.get("ask_on_start", True)))
        self.rotate_fit.setCurrentIndex(max(0, self.rotate_fit.findData(sc.get("rotate_fit", "screen"))))
        self.connection.setCurrentIndex(max(0, self.connection.findData(sc.get("connection", "usb"))))
        self.wifi_address.setText(sc.get("wifi_address", ""))
        self.max_size.setValue(int(sc.get("max_size") or 0))
        self.game_fps.setCurrentIndex(max(0, self.game_fps.findData(int(sc.get("game_fps") or 0))))
        self.no_audio.setChecked(bool(sc.get("no_audio")))
        self._wanted_encoder = (sc.get("encoder", ""), sc.get("encoder_codec", ""))
        self._enc_choice = {}
        self._fill_encoders()
        self.lowlat.setChecked(bool(sc.get("lowlat_enabled")))
        for k, chk in self.lowlat_checks.items():
            chk.setChecked(bool(sc.get(k)))
        self._soc = (sc.get("soc_vendor", ""), sc.get("soc", "")) if sc.get("soc") else None
        self.profile_a.setCurrentIndex(max(0, self.profile_a.findData(sc.get("profile_a", "calidad"))))
        self.profile_b.setCurrentIndex(max(0, self.profile_b.findData(sc.get("profile_b", "maximo"))))
        self.soc_label.setText(sc.get("soc") or "sin detectar (pulsa Detectar con el celular conectado)")
        ver = self._version()
        self.version_label.setText(f"{ver[0]}.{ver[1]}" + ("  (ya trae tiempo real)" if ver >= (4, 0) else "")
                                   if ver else "no encontrado")
        self._sync()
        self._update_preview()
        self._sync_profile()

    def store(self, cfg):
        cfg["scrcpy"] = self.values()

    def browse_scrcpy(self):
        folder = QFileDialog.getExistingDirectory(self, "Carpeta de scrcpy", self.scrcpy_dir.text())
        if folder:
            self.scrcpy_dir.setText(folder)

    def _adb(self, *args):
        sc = self.values()
        if not C.tool_exists(sc, "adb"):
            raise RuntimeError("no encontre adb. " + (
                "Elige la carpeta de scrcpy (trae adb.exe)." if IS_WINDOWS else "Instala android-tools."))
        return PT.run([C.tool_path(sc, "adb"), *args], timeout=8)

    def detect_devices(self):
        try:
            out = self._adb("devices")
        except RuntimeError as exc:
            QMessageBox.warning(self, "adb", str(exc))
            return
        serials = [ln.split("\t")[0] for ln in out.splitlines()
                   if ln.endswith("\tdevice")]
        current = self.serial.currentText()
        self.serial.clear()
        self.serial.addItems(serials)
        phones = [s for s in serials if not s.startswith("emulator-")]
        if current in serials:
            self.serial.setCurrentText(current)
        elif phones:
            self.serial.setCurrentText(phones[0])
        self.log.emit(f"adb: {len(serials)} dispositivo(s): {', '.join(serials) or 'ninguno'}")
        if not serials:
            QMessageBox.information(self, "adb", "No hay dispositivos. Revisa la depuracion USB.")

    def fit_to_screen(self):
        serial = C.effective_serial(self.values())
        try:
            out = self._adb(*(["-s", serial] if serial else []), "shell", "wm", "size")
        except RuntimeError as exc:
            QMessageBox.warning(self, "adb", str(exc))
            return
        sizes = re.findall(r"(\d+)x(\d+)", out)
        if not sizes:
            QMessageBox.warning(self, "adb", f"No pude leer la resolucion del celular:\n{out}")
            return
        a, b = map(int, sizes[-1])
        vw, vh = max(a, b), min(a, b)            # el juego va en horizontal
        screens = QGuiApplication.screens()
        g = screens[max(0, self.screen.currentIndex())].geometry()
        scale = min(g.width() / vw, g.height() / vh)
        ww, wh = round(vw * scale), round(vh * scale)
        self.set_geometry.setChecked(True)
        self.w.setValue(ww)
        self.h.setValue(wh)
        self.x.setValue(g.x() + (g.width() - ww) // 2)
        self.y.setValue(g.y() + (g.height() - wh) // 2)
        self.log.emit(f"Celular {vw}x{vh} -> ventana {ww}x{wh} centrada en {g.width()}x{g.height()}")

    def full_screen(self):
        screens = QGuiApplication.screens()
        g = screens[max(0, self.screen.currentIndex())].geometry()
        self.set_geometry.setChecked(True)
        self.x.setValue(g.x())
        self.y.setValue(g.y())
        self.w.setValue(g.width())
        self.h.setValue(g.height())
        self.rotate_fit.setCurrentIndex(max(0, self.rotate_fit.findData("screen")))
        self.log.emit(f"Ventana: toda la pantalla {g.width()}x{g.height()} en {g.x()},{g.y()}")

    # ---------- red ----------
    def _adb_path(self):
        sc = self.values()
        if not C.tool_exists(sc, "adb"):
            QMessageBox.warning(self, "adb", "No encontre adb. " + (
                "Elige la carpeta de scrcpy (trae adb.exe)." if IS_WINDOWS else "Instala android-tools."))
            return None
        return C.tool_path(sc, "adb")

    def _set_wifi(self, addr):
        self.wifi_address.setText(addr)
        self.connection.setCurrentIndex(self.connection.findData("wifi"))

    def wifi_setup(self):
        adb = self._adb_path()
        if not adb:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            serial = PT.adb_usb_serial(adb, self.serial.currentText().strip())
            if not serial:
                raise RuntimeError("No veo el celular por cable. Conectalo por USB con la depuracion activada.")
            ip = PT.phone_ip(adb, serial)
            if not ip:
                raise RuntimeError("No pude leer la IP del celular. ¿Esta conectado al Wi-Fi?")
            self.log.emit(f"adb: activando red en {serial} ({ip})")
            PT.run([adb, "-s", serial, "tcpip", "5555"], timeout=8)
            addr = f"{ip}:5555"
            ok, out = False, ""
            for _ in range(6):             # el celular tarda un poco en abrir el puerto
                time.sleep(0.8)
                ok, out = PT.adb_connect(adb, addr)
                if ok:
                    break
        except RuntimeError as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Red", str(exc))
            return
        QApplication.restoreOverrideCursor()
        self.log.emit(f"adb: {out}")
        if ok:
            self._set_wifi(addr)
            QMessageBox.information(self, "Red", f"Conectado a {addr}.\n\nYa puedes desconectar el cable. "
                                    "Guarda para que se use al iniciar el juego.")
        else:
            QMessageBox.warning(self, "Red", f"No me pude conectar a {addr}:\n{out}")

    def wifi_pair(self):
        adb = self._adb_path()
        if not adb:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Emparejar por Wi-Fi (Android 11+)")
        form = QFormLayout(dlg)
        info = QLabel("En el celular: Opciones de desarrollador > Depuracion inalambrica > "
                      "Vincular dispositivo con codigo de vinculacion.")
        info.setWordWrap(True)
        form.addRow(info)
        pair_addr = QLineEdit()
        pair_addr.setPlaceholderText("192.168.1.50:37123  (IP y puerto de vinculacion)")
        code = QLineEdit()
        code.setPlaceholderText("123456")
        conn_addr = QLineEdit()
        conn_addr.setPlaceholderText("192.168.1.50:41234  (IP y puerto de la pantalla principal)")
        form.addRow("Vincular en:", pair_addr)
        form.addRow("Codigo:", code)
        form.addRow("Conectar a:", conn_addr)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if not dlg.exec():
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        out = PT.run([adb, "pair", pair_addr.text().strip(), code.text().strip()], timeout=20).strip()
        self.log.emit(f"adb pair: {out}")
        ok, cout = (False, "")
        if "success" in out.lower() and conn_addr.text().strip():
            ok, cout = PT.adb_connect(adb, conn_addr.text().strip())
            self.log.emit(f"adb: {cout}")
        QApplication.restoreOverrideCursor()
        if ok:
            self._set_wifi(conn_addr.text().strip())
            QMessageBox.information(self, "Red", "Emparejado y conectado. Guarda para usarlo al iniciar.")
        elif "success" in out.lower():
            QMessageBox.information(self, "Red", "Emparejado. Escribe la IP:puerto de la pantalla de "
                                    "Depuracion inalambrica y pulsa Conectar." + (f"\n\n{cout}" if cout else ""))
        else:
            QMessageBox.warning(self, "Red", f"No se pudo emparejar:\n{out or 'sin respuesta'}")

    def wifi_connect(self):
        adb = self._adb_path()
        if not adb:
            return
        addr = C.wifi_address(self.values())
        if not addr:
            QMessageBox.information(self, "Red", "Escribe la IP del celular (ej. 192.168.1.50:5555).")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        ok, out = PT.adb_connect(adb, addr)
        QApplication.restoreOverrideCursor()
        self.log.emit(f"adb: {out or 'sin respuesta'}")
        if ok:
            self._set_wifi(self.wifi_address.text().strip())
        else:
            QMessageBox.warning(self, "Red", f"No me pude conectar a {addr}:\n{out}")


# ================================================================ inicio: app o solo pantalla
APPS_CACHE = C.CONFIG_DIR / "apps.json"
ENCODERS_CACHE = C.CONFIG_DIR / "encoders.json"


def load_json_cache(path, key):
    try:
        with open(path, encoding="utf-8") as f:
            return [list(x) for x in json.load(f).get(key, []) if isinstance(x, (list, tuple))]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def save_json_cache(path, key, items):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({key: [list(x) for x in items]}, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


def load_apps_cache():
    try:
        with open(APPS_CACHE, encoding="utf-8") as f:
            return [tuple(a[:3]) for a in json.load(f).get("apps", []) if len(a) >= 2]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def save_apps_cache(apps):
    try:
        APPS_CACHE.parent.mkdir(parents=True, exist_ok=True)
        with open(APPS_CACHE, "w", encoding="utf-8") as f:
            json.dump({"apps": [list(a) for a in apps]}, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


class LaunchDialog(QDialog):
    """Al iniciar: abrir una app del celular (lista con buscador) o solo mostrar la pantalla."""

    def __init__(self, sc, parent=None):
        super().__init__(parent)
        self.sc = sc
        self.setWindowTitle("Iniciar el celular")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)

        self.r_app = QRadioButton("Abrir una app en el celular")
        self.r_screen = QRadioButton("Solo mostrar la pantalla (no abre nada)")
        lay.addWidget(self.r_app)

        row = QHBoxLayout()
        row.addSpacing(24)
        self.apps = QComboBox()
        self.apps.setEditable(True)
        self.apps.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.apps.lineEdit().setPlaceholderText("Escribe para buscar (nombre o paquete)")
        comp = self.apps.completer()
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.btn_refresh = QPushButton("Actualizar lista")
        self.btn_refresh.clicked.connect(self.refresh)
        row.addWidget(self.apps, 1)
        row.addWidget(self.btn_refresh)
        lay.addLayout(row)

        row = QHBoxLayout()
        row.addSpacing(24)
        self.status = QLabel()
        self.status.setStyleSheet("color: gray;")
        self.status.setWordWrap(True)
        row.addWidget(self.status, 1)
        lay.addLayout(row)

        row = QHBoxLayout()
        row.addSpacing(24)
        self.wait = QCheckBox("Esperar a que el celular este en horizontal antes de abrir la ventana")
        self.wait.setChecked(bool(sc.get("wait_landscape", True)))
        row.addWidget(self.wait)
        lay.addLayout(row)

        lay.addWidget(self.r_screen)
        lay.addSpacing(8)
        self.ask = QCheckBox("Preguntar cada vez (se vuelve a activar en la pestaña Juego)")
        self.ask.setChecked(True)
        lay.addWidget(self.ask)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Iniciar")
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.finished.connect(self._list_done)
        no_console(self.proc)
        self.kill_timer = QTimer(self)
        self.kill_timer.setSingleShot(True)
        self.kill_timer.timeout.connect(self.proc.kill)

        self.r_app.toggled.connect(self._sync)
        (self.r_app if sc.get("launch_app", True) else self.r_screen).setChecked(True)
        self._fill(load_apps_cache())
        if self.apps.count() <= 1:
            QTimer.singleShot(0, self.refresh)
        else:
            self.status.setText(f"{self.apps.count()} apps (lista guardada; 'Actualizar lista' la vuelve a leer)")
        self._sync()

    def _sync(self):
        on = self.r_app.isChecked()
        for w in (self.apps, self.btn_refresh, self.wait):
            w.setEnabled(on)

    def _fill(self, apps):
        current = self.package() if self.apps.count() else (self.sc.get("package") or "")
        apps = sorted(apps, key=lambda a: (bool(a[2]) if len(a) > 2 else False, a[0].lower()))
        if current and not any(a[1] == current for a in apps):
            apps.insert(0, (current, current, False))
        self.apps.clear()
        for a in apps:
            name, pkg = a[0], a[1]
            system = len(a) > 2 and a[2]
            text = pkg if name == pkg else f"{name}   ({pkg})"
            self.apps.addItem(text + ("   · sistema" if system else ""), pkg)
        idx = self.apps.findData(current)
        if idx >= 0:
            self.apps.setCurrentIndex(idx)

    def package(self):
        text = self.apps.currentText().strip()
        idx = self.apps.findText(text)
        if idx >= 0:
            return self.apps.itemData(idx)
        if re.fullmatch(r"[A-Za-z][\w]*(\.[\w]+)+", text):
            return text
        low = text.lower()
        for i in range(self.apps.count()):
            if low and low in self.apps.itemText(i).lower():
                return self.apps.itemData(i)
        return ""

    def refresh(self):
        if self.proc.state() != QProcess.ProcessState.NotRunning:
            return
        sc = self.sc
        serial = C.effective_serial(sc)
        if not C.tool_exists(sc, "scrcpy"):
            self._fallback()
            return
        self.status.setText("Buscando las apps del celular... (tarda unos segundos)")
        self.btn_refresh.setEnabled(False)
        args = (["-s", serial] if serial else []) + ["--list-apps"]
        self.proc.start(C.tool_path(sc, "scrcpy"), args)
        self.kill_timer.start(30000)

    def _list_done(self, *_):
        self.kill_timer.stop()
        self.btn_refresh.setEnabled(self.r_app.isChecked())
        out = bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
        apps = PT.parse_app_list(out)
        if apps:
            save_apps_cache(apps)
            self._fill(apps)
            self.status.setText(f"{len(apps)} apps en el celular")
        else:
            self._fallback(out)

    def _fallback(self, out=""):
        sc = self.sc
        apps = []
        if C.tool_exists(sc, "adb"):
            res = PT.run(PT.adb_cmd(C.tool_path(sc, "adb"), C.effective_serial(sc),
                                    "shell", "pm", "list", "packages", "-3"), timeout=10)
            apps = PT.parse_pm_packages(res)
        if apps:
            save_apps_cache(apps)
            self._fill(apps)
            self.status.setText(f"{len(apps)} apps (solo paquetes: tu scrcpy no tiene --list-apps)")
        else:
            last = [ln for ln in out.splitlines() if ln.strip()][-1:] or [""]
            self.status.setText("No pude leer las apps. ¿El celular esta conectado?  " + last[0][:120])

    def reject(self):
        self.proc.kill()
        super().reject()

    def _accept(self):
        if self.r_app.isChecked() and not self.package():
            QMessageBox.information(self, "Iniciar", "Elige una app de la lista (o escribe su paquete).")
            return
        self.proc.kill()
        self.accept()

    def choice(self):
        launch = self.r_app.isChecked()
        out = {"launch_app": launch, "ask_on_start": self.ask.isChecked()}
        if launch:
            out["package"] = self.package()
            out["wait_landscape"] = self.wait.isChecked()
        return out


class CursorBlanker(QWidget):
    """Ventana invisible encima del juego con cursor en blanco, mientras el mouse es camara.
    No recibe clics (el mouse esta capturado por el control) ni toma el foco."""

    def __init__(self):
        flags = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint |
                 Qt.WindowType.WindowDoesNotAcceptFocus)
        if IS_WINDOWS:
            flags |= Qt.WindowType.Tool
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.setWindowTitle("kb2pad-cursor")

    def paintEvent(self, _ev):
        # alfa 1/255: invisible, pero la ventana si "cuenta" para el cursor (con alfa 0 Windows la ignora)
        QPainter(self).fillRect(self.rect(), QColor(0, 0, 0, 1))

    def cover(self, screen):
        if IS_WINDOWS:
            self.setGeometry(screen.geometry())
            self.show()
            self.raise_()
            try:      # el cursor cambia hasta que Windows lo "mueve": se reacomoda en el mismo lugar
                import ctypes
                from ctypes import wintypes
                pt = wintypes.POINT()
                ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
                ctypes.windll.user32.SetCursorPos(pt.x, pt.y)
            except (OSError, AttributeError):
                pass
        else:
            self.setScreen(screen)
            self.setGeometry(screen.geometry())
            self.showFullScreen()
            self.raise_()


FPS_LINE = re.compile(r"(\d+) fps(?: \(\+(\d+) frames? skipped\))?\s*$")


# ================================================================ seguridad (opciones que calientan)
SESSION = {"safety_ok": False}       # la advertencia se acepta una vez por sesion de la app
SAFETY_SECONDS = 8


class SafetyDialog(QDialog):
    """Advertencia antes de activar opciones que exigen mas al celular. El boton Aceptar se habilita
    despues de unos segundos para que dé tiempo de leerla."""

    def __init__(self, title, changes, warnings, parent=None, wait=SAFETY_SECONDS):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        head = QLabel("⚠  Esto hace trabajar mas al celular y puede calentarlo")
        head.setStyleSheet("font-weight: bold; font-size: 14px; color: #c9a227;")
        lay.addWidget(head)
        body = QLabel()
        body.setWordWrap(True)
        body.setTextFormat(Qt.TextFormat.PlainText)
        text = ""
        if changes:
            text += "Se va a activar:\n" + "\n".join(f"• {c}" for c in changes) + "\n\n"
        text += "Advertencias:\n" + "\n".join(f"• {w}" for w in warnings)
        text += ("\n\n• Un celular caliente baja su rendimiento solo (se siente como tirones) y el calor "
                 "constante desgasta la bateria.\n• kb2pad vigila la temperatura mientras juegas y te avisa; "
                 "si llega a peligro hace lo que elegiste en 'Temperatura y HUD'.\n• Si ves la imagen mal o el "
                 "celular muy caliente, cambia a otro perfil o pulsa 'Quitar optimizaciones'.")
        body.setText(text)
        body.setContentsMargins(4, 4, 8, 4)
        body.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setWidget(body)
        area.setMinimumHeight(340)
        lay.addWidget(area, 1)
        self.resize(620, 470)
        self.bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.bb.button(QDialogButtonBox.StandardButton.Ok)
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)
        self.left = wait
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)
        self._tick(first=True)
        if wait > 0:
            self.timer.start()

    def _tick(self, first=False):
        if not first:
            self.left -= 1
        if self.left > 0:
            self.ok.setEnabled(False)
            self.ok.setText(f"Entiendo ({self.left})")
        else:
            self.timer.stop()
            self.ok.setEnabled(True)
            self.ok.setText("Entiendo, activar")


def confirm_risky(parent, title, changes, warnings):
    """True si el usuario acepta. La cuenta regresiva solo la primera vez en la sesion."""
    dlg = SafetyDialog(title, changes, warnings, parent, wait=0 if SESSION["safety_ok"] else SAFETY_SECONDS)
    if dlg.exec():
        SESSION["safety_ok"] = True
        return True
    return False


# ================================================================ HUD (proceso aparte)
class HudClient:
    """Lanza el HUD (app.py --hud / kb2pad.exe --hud) y le manda lineas JSON."""

    def __init__(self, parent, log):
        self.log = log
        self.proc = QProcess(parent)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._out)
        self.proc.finished.connect(self._finished)
        no_console(self.proc)
        self.last = None
        self.wanted = False

    def running(self):
        return self.proc.state() != QProcess.ProcessState.NotRunning

    def start(self):
        self.wanted = True
        if self.running():
            return
        args = ([] if FROZEN else ["-u", str(HERE / "app.py")]) + ["--hud"]
        env = QProcessEnvironment.systemEnvironment()
        if C.wayland_session():
            env.insert("QT_QPA_PLATFORM", "xcb")     # en Wayland una ventana no puede ir encima de otra; en X11 si
        self.proc.setProcessEnvironment(env)
        self.last = None
        self.proc.start(sys.executable, args)

    def send(self, msg):
        if not self.running():
            return
        data = json.dumps(msg, ensure_ascii=False)
        if data == self.last:
            return
        self.last = data
        self.proc.write((data + "\n").encode("utf-8"))

    def stop(self):
        self.wanted = False
        if self.running():
            self.proc.closeWriteChannel()
            QTimer.singleShot(1500, lambda: self.running() and self.proc.kill())

    def _out(self):
        try:
            data = bytes(self.proc.readAllStandardOutput()).decode(errors="replace").strip()
        except RuntimeError:                       # la app se esta cerrando
            return
        if data:
            self.log(f"[hud] {data[-300:]}")

    def _finished(self, code, _status):
        if self.wanted and code != 0:
            self.log(f"[hud] no pudo abrirse (codigo {code})" + (
                "; en Wayland necesita las librerias de X11 de Qt (paquete xcb-util-cursor)" if C.wayland_session()
                else "") + ". La temperatura sigue en la bandeja y en la barra de la app.")
        self.wanted = False


class RoutesClient:
    """Lanza el overlay de rutas (app.py --routes / kb2pad.exe --routes) y le pasa su config por stdin."""

    def __init__(self, parent, log, on_closed, on_state=None, on_line=None, on_event=None):
        self.log, self.on_closed = log, on_closed
        self.on_state, self.on_line, self.on_event = on_state, on_line, on_event
        self._buf = ""
        self.proc = QProcess(parent)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._out)
        self.proc.finished.connect(self._finished)
        no_console(self.proc)

    def running(self):
        return self.proc.state() != QProcess.ProcessState.NotRunning

    def start(self, cfg):
        args = ([] if FROZEN else ["-u", str(HERE / "app.py")]) + ["--routes"]
        env = QProcessEnvironment.systemEnvironment()
        if C.wayland_session():
            env.insert("QT_QPA_PLATFORM", "xcb")     # igual que el HUD: en X11 si puede ir encima de scrcpy
        self.proc.setProcessEnvironment(env)
        self.proc.start(sys.executable, args)
        self.proc.write((json.dumps(cfg, ensure_ascii=False) + "\n").encode("utf-8"))

    def send(self, obj):
        if self.running():
            self.proc.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))

    def stop(self):
        if self.running():
            self.proc.write(b"quit\n")
            self.proc.closeWriteChannel()
            if not self.proc.waitForFinished(1500):
                self.proc.kill()

    def _out(self):
        try:
            data = bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
        except RuntimeError:                       # la app se esta cerrando
            return
        self._buf += data
        *lines, self._buf = self._buf.split("\n")
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if line.startswith("@") and not line.startswith("@state "):   # eventos: "@sets" (cambio un set)
                if self.on_event:
                    self.on_event(line)
                continue
            if line.startswith("@state "):              # el depurador del overlay (para la pestaña)
                try:
                    st = json.loads(line[7:])
                except ValueError:
                    continue
                if self.on_state:
                    self.on_state(st)
                continue
            self.log(f"[rutas] {line}")
            if self.on_line:
                self.on_line(line)

    def _finished(self, code, _status):
        if code != 0:
            self.log(f"[rutas] el overlay se cerro con codigo {code}")
        self.on_closed()


# ================================================================ pestaña temperatura y HUD
class ThermalTab(QWidget):
    changed = pyqtSignal()
    test_hud = pyqtSignal()
    ACTIONS = {"stream": "Cerrar la transmision (scrcpy)",
               "stream_game": "Cerrar la transmision y el juego (puedes perder lo no guardado)",
               "notify": "Solo avisar"}
    CORNERS = {"tl": "Arriba a la izquierda", "tr": "Arriba a la derecha",
               "bl": "Abajo a la izquierda", "br": "Abajo a la derecha"}

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)

        box = QGroupBox("Temperatura del celular")
        form = QFormLayout(box)
        self.enabled = QCheckBox("Revisar la temperatura mientras el juego esta abierto (con adb, cada pocos segundos)")
        self.interval = _ispin(2, 60, 1, " s")
        self.warn = _dspin(30, 80, 0.5, 1, " °C")
        self.critical = _dspin(30, 80, 0.5, 1, " °C")
        self.danger = _dspin(30, 90, 0.5, 1, " °C")
        self.action = QComboBox()
        for k, label in self.ACTIONS.items():
            self.action.addItem(label, k)
        self.notify = QCheckBox("Notificacion del sistema solo al llegar a critico y a peligro")
        self.tray_icon = QCheckBox("Icono con la temperatura en la bandeja del sistema")
        form.addRow(self.enabled)
        form.addRow("Revisar cada:", self.interval)
        form.addRow("Aviso:", self.warn)
        form.addRow("", self._hint("El HUD, la barra de la app y el icono de la bandeja se ponen amarillos."))
        form.addRow("Critico:", self.critical)
        form.addRow("", self._hint("Naranja + una notificacion del sistema (se repite cada 10 min como maximo)."))
        form.addRow("Peligro:", self.danger)
        form.addRow("Al llegar a peligro:", self.action)
        form.addRow("", self._hint("Rojo + notificacion de peligro. La accion se hace si sigue en peligro dos "
                                   "lecturas seguidas (para no reaccionar a un pico)."))
        form.addRow(self.notify)
        form.addRow(self.tray_icon)
        form.addRow("", self._hint(
            "Cuenta la temperatura de la piel o de la bateria del celular (la mas alta). La del CPU sube a 70-80 °C "
            "en juegos y es normal: se muestra pero no dispara avisos. Tambien cuenta el estado termico de Android "
            "(moderado = aviso, severo = critico, critico o mas = peligro). Lo que mas calienta es el juego: bajar "
            "sus FPS en sus ajustes ayuda mas que bajar la calidad del video."))
        self.reading = QLabel("Sin lecturas todavia (empiezan al abrir el juego).")
        self.reading.setWordWrap(True)
        form.addRow("Ultima lectura:", self.reading)
        lay.addWidget(box)

        box = QGroupBox("HUD sobre el juego")
        form = QFormLayout(box)
        self.hud = QCheckBox("Mostrar un cuadro con datos del celular encima del juego")
        self.corner = QComboBox()
        for k, label in self.CORNERS.items():
            self.corner.addItem(label, k)
        self.layout_ = QComboBox()
        self.layout_.addItem("Vertical (un dato por renglon)", "vertical")
        self.layout_.addItem("Horizontal (todo en un renglon)", "horizontal")
        self.theme = QComboBox()
        for k, t in C.HUD_THEMES.items():
            self.theme.addItem(t["label"], k)
        self.font_size = _ispin(7, 24, 1, " pt")
        self.status_colors = QCheckBox("Colores segun el valor (verde = bien, amarillo/naranja = ojo, rojo = mal)")
        self.fields = QListWidget()
        self.fields.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.fields.setMaximumHeight(210)
        self.fields.itemChanged.connect(lambda *_: self.changed.emit())
        self.fields.model().rowsMoved.connect(lambda *_: self.changed.emit())
        b_up = QPushButton("Subir")
        b_down = QPushButton("Bajar")
        b_up.clicked.connect(lambda: self._move_field(-1))
        b_down.clicked.connect(lambda: self._move_field(1))
        side = QVBoxLayout()
        side.addWidget(b_up)
        side.addWidget(b_down)
        side.addStretch()
        row = QHBoxLayout()
        row.addWidget(self.fields, 1)
        row.addLayout(side)
        b_test = QPushButton("Probar HUD (5 s)")
        b_test.clicked.connect(self.test_hud.emit)
        form.addRow(self.hud)
        form.addRow("Que mostrar:", row)
        form.addRow("", self._hint("Marca los datos y ordenalos arrastrando o con Subir/Bajar."))
        form.addRow("Disposicion:", self.layout_)
        form.addRow("Estilo:", self.theme)
        form.addRow("Tamaño de letra:", self.font_size)
        form.addRow(self.status_colors)
        form.addRow("Esquina:", self.corner)
        form.addRow("", b_test)
        form.addRow("", self._hint("No recibe clics ni toma el foco. En Linux con Wayland usa X11 (XWayland) para "
                                   "poder ir encima de la ventana del juego. Tambien se activa o apaga desde el "
                                   "menu del icono de la bandeja."))
        lay.addWidget(box)
        lay.addStretch()

        for w in (self.enabled, self.notify, self.tray_icon, self.hud, self.status_colors):
            w.toggled.connect(self.changed.emit)
        for w in (self.interval, self.warn, self.critical, self.danger, self.font_size):
            w.valueChanged.connect(self.changed.emit)
        for w in (self.action, self.corner, self.layout_, self.theme):
            w.currentIndexChanged.connect(self.changed.emit)

    def _move_field(self, delta):
        row = self.fields.currentRow()
        new = row + delta
        if row < 0 or not 0 <= new < self.fields.count():
            return
        item = self.fields.takeItem(row)
        self.fields.insertItem(new, item)
        self.fields.setCurrentRow(new)
        self.changed.emit()

    def _fill_fields(self, fields):
        self.fields.blockSignals(True)
        self.fields.clear()
        for key, on in fields:
            item = QListWidgetItem(C.HUD_FIELDS.get(key, key))
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable |
                          Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsDragEnabled)
            item.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
            self.fields.addItem(item)
        self.fields.blockSignals(False)

    def hud_values(self):
        return {
            "enabled": self.hud.isChecked(), "corner": self.corner.currentData() or "tl",
            "layout": self.layout_.currentData() or "vertical", "theme": self.theme.currentData() or "oscuro",
            "font_size": self.font_size.value(), "status_colors": self.status_colors.isChecked(),
            "fields": [[self.fields.item(i).data(Qt.ItemDataRole.UserRole),
                        self.fields.item(i).checkState() == Qt.CheckState.Checked]
                       for i in range(self.fields.count())],
        }

    @staticmethod
    def _hint(text):
        lbl = QLabel(text)
        lbl.setStyleSheet("color: gray;")
        lbl.setWordWrap(True)
        return lbl

    def load(self, cfg):
        th, hud = cfg["thermal"], cfg["hud"]
        self.enabled.setChecked(bool(th.get("enabled", True)))
        self.interval.setValue(int(th.get("interval", 5)))
        self.warn.setValue(float(th.get("warn", 42)))
        self.critical.setValue(float(th.get("critical", 46)))
        self.danger.setValue(float(th.get("danger", 50)))
        self.action.setCurrentIndex(max(0, self.action.findData(th.get("danger_action", "stream"))))
        self.notify.setChecked(bool(th.get("notify", True)))
        self.tray_icon.setChecked(bool(th.get("tray_icon", True)))
        self.hud.setChecked(bool(hud.get("enabled", True)))
        self.corner.setCurrentIndex(max(0, self.corner.findData(hud.get("corner", "tl"))))
        self.layout_.setCurrentIndex(max(0, self.layout_.findData(hud.get("layout", "vertical"))))
        self.theme.setCurrentIndex(max(0, self.theme.findData(hud.get("theme", "oscuro"))))
        self.font_size.setValue(int(hud.get("font_size", 10)))
        self.status_colors.setChecked(bool(hud.get("status_colors", True)))
        self._fill_fields(hud.get("fields") or C.DEFAULT_CONFIG["hud"]["fields"])

    def store(self, cfg):
        cfg["thermal"] = {
            "enabled": self.enabled.isChecked(), "interval": self.interval.value(),
            "warn": self.warn.value(), "critical": self.critical.value(), "danger": self.danger.value(),
            "danger_action": self.action.currentData() or "stream",
            "notify": self.notify.isChecked(), "tray_icon": self.tray_icon.isChecked(),
        }
        cfg["hud"] = self.hud_values()


# ================================================================ ventana principal
# ================================================================ toques en pantalla
def _qt_input_name(ev):
    """Nombre evdev de una tecla de un QKeyEvent (o None)."""
    if IS_WINDOWS:
        sc = ev.nativeScanCode()
        code = win_scan_to_code(sc & 0xFF, sc & 0x100, ev.nativeVirtualKey())
        return C.code_to_name(code) if code else None
    return C.code_to_name(ev.nativeScanCode() - 8)   # XKB keycode = evdev + 8


class ChordCaptureDialog(QDialog):
    """Graba una tecla o una combinacion: presiona todo junto y suelta."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Grabar tecla o combinacion")
        self.setMinimumSize(420, 190)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.held, self.chord = set(), []
        lay = QVBoxLayout(self)
        msg = QLabel("Presiona una tecla o boton del mouse, o varios a la vez\n"
                     "(ej. Click izq + Click der) y suelta.\n"
                     "Con el cursor dentro de esta ventana.")
        msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl = QLabel("...")
        self.lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        f = self.lbl.font()
        f.setPointSize(f.pointSize() + 3)
        f.setBold(True)
        self.lbl.setFont(f)
        lay.addWidget(msg)
        lay.addWidget(self.lbl)
        self.timer = QTimer(self, singleShot=True, interval=8000, timeout=self.reject)
        self.timer.start()

    def showEvent(self, ev):
        super().showEvent(ev)
        self.activateWindow()
        self.setFocus()

    def _press(self, name):
        if not name:
            return
        self.timer.stop()
        self.held.add(name)
        if name not in self.chord:
            self.chord.append(name)
        self.lbl.setText(C.chord_label(self.chord))

    def _release(self, name):
        self.held.discard(name)
        if not self.held and self.chord:
            self.accept()

    def event(self, ev):
        t = ev.type()
        if t == QEvent.Type.ShortcutOverride:
            ev.accept()
            return True
        if t in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            if not ev.isAutoRepeat():
                name = _qt_input_name(ev)
                (self._press if t == QEvent.Type.KeyPress else self._release)(name)
            return True
        if t in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            self._press(QT_MOUSE.get(ev.button()))
            return True
        if t == QEvent.Type.MouseButtonRelease:
            self._release(QT_MOUSE.get(ev.button()))
            return True
        if t == QEvent.Type.Wheel and not self.chord:
            d = ev.angleDelta()
            if abs(d.y()) >= abs(d.x()) and d.y():
                self.chord = ["WHEEL_UP" if d.y() > 0 else "WHEEL_DOWN"]
            elif d.x():
                self.chord = ["WHEEL_LEFT" if d.x() > 0 else "WHEEL_RIGHT"]
            if self.chord:
                self.accept()
            return True
        return super().event(ev)


class ScreenCanvas(QWidget):
    """Captura del celular; un click elige el punto."""
    picked = pyqtSignal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pix = None
        self.pos = None
        self.radius = None            # fraccion del alto (circulo alrededor del punto)
        self.box = None               # fraccion del alto (cuadro del icono a reconocer)
        self.others = []              # [(nombre, (x, y))]
        self.setMinimumSize(640, 300)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def area(self):
        if not self.pix:
            return None
        pw, ph = self.pix.width(), self.pix.height()
        s = min(self.width() / pw, self.height() / ph)
        w, h = pw * s, ph * s
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(20, 20, 24))
        r = self.area()
        if r is None:
            p.setPen(QColor(170, 170, 170))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       "Sin captura. Abre el juego en el celular y presiona 'Capturar pantalla'.")
            return
        p.drawPixmap(r.toRect(), self.pix)

        def at(pos):
            return QPointF(r.x() + pos[0] * r.width(), r.y() + pos[1] * r.height())

        for name, pos in self.others:
            c = at(pos)
            p.setPen(QPen(QColor(255, 255, 255, 150), 2))
            p.setBrush(QColor(255, 255, 255, 40))
            p.drawEllipse(c, 10, 10)
            p.drawText(QPointF(c.x() + 14, c.y() + 5), name)
        if self.pos is not None:
            c = at(self.pos)
            if self.radius:
                rr = self.radius * r.height()
                p.setPen(QPen(QColor(80, 180, 255), 2, Qt.PenStyle.DashLine))
                p.setBrush(QColor(80, 180, 255, 40))
                p.drawEllipse(c, rr, rr)
            if self.box:
                bs = self.box * r.height()
                p.setPen(QPen(QColor(255, 210, 60), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(QRectF(c.x() - bs / 2, c.y() - bs / 2, bs, bs))
            p.setPen(QPen(QColor(255, 70, 70), 3))
            p.setBrush(QColor(255, 70, 70, 90))
            p.drawEllipse(c, 14, 14)
            p.drawLine(QPointF(c.x() - 22, c.y()), QPointF(c.x() + 22, c.y()))
            p.drawLine(QPointF(c.x(), c.y() - 22), QPointF(c.x(), c.y() + 22))

    def _pick_at(self, pt):
        r = self.area()
        if r is None:
            return
        x = (pt.x() - r.x()) / r.width()
        y = (pt.y() - r.y()) / r.height()
        if 0 <= x <= 1 and 0 <= y <= 1:
            self.pos = (round(x, 4), round(y, 4))
            self.picked.emit(*self.pos)
            self.update()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self._pick_at(ev.position())

    def mouseMoveEvent(self, ev):
        if ev.buttons() & Qt.MouseButton.LeftButton:
            self._pick_at(ev.position())


class ScreenPickDialog(QDialog):
    """Elegir un punto sobre una captura de la pantalla del celular (adb screencap)."""
    shot_cache = None                 # la ultima captura (se comparte entre dialogos)

    def __init__(self, sc, pos, title="Posicion en la pantalla", radius=None, others=(), parent=None, box=None):
        super().__init__(parent)
        self.sc = sc
        self.setWindowTitle(title)
        self.resize(1100, 640)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Haz click (o arrastra) donde esta el boton del juego. La captura tiene que ser "
                             "con el juego abierto y el celular en horizontal."))
        self.canvas = ScreenCanvas()
        self.canvas.pos = tuple(pos) if pos else None
        self.canvas.radius = radius
        self.canvas.others = list(others)
        self.canvas.box = box
        self.canvas.pix = ScreenPickDialog.shot_cache
        lay.addWidget(self.canvas, 1)
        row = QHBoxLayout()
        self.btn_shot = QPushButton("Capturar pantalla")
        self.btn_shot.clicked.connect(self.capture)
        row.addWidget(self.btn_shot)
        self.status = QLabel()
        row.addWidget(self.status, 1)
        row.addWidget(QLabel("X:"))
        self.sx = _dspin(0, 1, 0.005, 4)
        row.addWidget(self.sx)
        row.addWidget(QLabel("Y:"))
        self.sy = _dspin(0, 1, 0.005, 4)
        row.addWidget(self.sy)
        self.sbox = None
        if box is not None:
            row.addWidget(QLabel("Icono:"))
            self.sbox = _dspin(0.02, 0.3, 0.005, 3)
            self.sbox.setValue(box)
            self.sbox.setToolTip("Lado del cuadro amarillo (fraccion del alto de la pantalla): solo el icono, "
                                 "sin la letra del boton de abajo")
            self.sbox.valueChanged.connect(self._spin)
            row.addWidget(self.sbox)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        row.addWidget(buttons)
        lay.addLayout(row)
        p = self.canvas.pos or (0.5, 0.5)
        self.sx.setValue(p[0])
        self.sy.setValue(p[1])
        self.canvas.picked.connect(lambda x, y: (self.sx.setValue(x), self.sy.setValue(y)))
        self.sx.valueChanged.connect(self._spin)
        self.sy.valueChanged.connect(self._spin)
        self.proc = QProcess(self)
        no_console(self.proc)
        self.proc.finished.connect(self._shot_done)
        if self.canvas.pix is None:
            QTimer.singleShot(0, self.capture)

    def _spin(self, *_):
        self.canvas.pos = (round(self.sx.value(), 4), round(self.sy.value(), 4))
        if self.sbox is not None:
            self.canvas.box = self.sbox.value()
        self.canvas.update()

    def box_value(self):
        return round(self.sbox.value(), 3) if self.sbox is not None else None

    def value(self):
        return [round(self.sx.value(), 4), round(self.sy.value(), 4)]

    def capture(self):
        if self.proc.state() != QProcess.ProcessState.NotRunning:
            return
        if not C.tool_exists(self.sc, "adb"):
            self.status.setText("No encontre adb (revisa la carpeta de scrcpy en la pestaña Juego).")
            return
        serial = C.effective_serial(self.sc)
        self.status.setText("Capturando...")
        self.btn_shot.setEnabled(False)
        self.proc.start(C.tool_path(self.sc, "adb"),
                        (["-s", serial] if serial else []) + ["exec-out", "screencap", "-p"])

    def _shot_done(self, *_):
        self.btn_shot.setEnabled(True)
        data = bytes(self.proc.readAllStandardOutput())
        pix = QPixmap()
        if not data or not pix.loadFromData(data, "PNG"):
            err = bytes(self.proc.readAllStandardError()).decode(errors="ignore").strip()
            self.status.setText("No pude capturar" + (f": {err[:120]}" if err else " (¿celular conectado?)"))
            return
        ScreenPickDialog.shot_cache = pix
        self.canvas.pix = pix
        self.status.setText(f"Captura {pix.width()}x{pix.height()}" +
                            ("  (esta en vertical: gira el juego y vuelve a capturar)"
                             if pix.width() < pix.height() else ""))
        self.canvas.update()


def _pos_text(pos):
    return f"({pos[0]:.3f}, {pos[1]:.3f})"


class TouchButtonDialog(QDialog):
    def __init__(self, b, sc, modes, others=(), parent=None, scorer=None):
        super().__init__(parent)
        self.vis = C.touch_vision(b.get("vision"))
        self.scorer = scorer          # (pos, lado, plantilla, proporcion) -> puntaje en vivo o None
        self.setWindowTitle("Boton tactil")
        self.setMinimumWidth(560)
        self.sc = sc
        self.all_modes = modes
        mode_names = [m["name"] for m in modes]
        self.others = list(others)
        self.pos = list(b.get("pos") or [0.5, 0.5])
        form = QFormLayout(self)

        self.name = QLineEdit(b.get("name", ""))
        self.name.setPlaceholderText("ej. Consumir, Fijar parte, Compañero")
        form.addRow("Nombre:", self.name)

        box = QVBoxLayout()
        self.inputs = QListWidget()
        self.inputs.setMaximumHeight(110)
        for chord in b.get("inputs") or []:
            self._add_item(chord)
        box.addWidget(self.inputs)
        row = QHBoxLayout()
        for text, slot in (("Agregar tecla o combinacion...", self.add_chord), ("Quitar", self.remove_chord)):
            btn = QPushButton(text)
            btn.clicked.connect(slot)
            row.addWidget(btn)
        row.addStretch()
        box.addLayout(row)
        form.addRow("Se activa con:", box)
        form.addRow("", BindingDialog._hint("Cada renglon es una forma de activarlo (ej. 'E' o 'Click izq + "
                                            "Click der'). Si una combinacion se cumple, sus teclas no disparan "
                                            "otros toques ni el control."))

        row = QHBoxLayout()
        self.lbl_pos = QLabel(_pos_text(self.pos))
        btn = QPushButton("Elegir en la pantalla...")
        btn.clicked.connect(self.pick)
        row.addWidget(self.lbl_pos)
        row.addWidget(btn)
        row.addStretch()
        form.addRow("Posicion:", row)

        row = QHBoxLayout()
        self.radial = QCheckBox("Radial: mientras se sostiene, el mouse arrastra el dedo")
        self.radial.setChecked(bool(b.get("radial")))
        self.radial_r = _dspin(0.02, 0.6, 0.01, 2)
        self.radial_r.setValue(float(b.get("radial_r", 0.12)))
        row.addWidget(self.radial)
        row.addWidget(QLabel("alcance:"))
        row.addWidget(self.radial_r)
        row.addStretch()
        form.addRow("Tipo:", row)
        form.addRow("", BindingDialog._hint("Para el menu de objetos o fijar partes: tocar rapido = toque normal; "
                                            "sostener = abres el menu y eliges con el mouse; al soltar se "
                                            "levanta el dedo donde quedo. Alcance = fraccion del alto de la "
                                            "pantalla."))
        self.radial.toggled.connect(self.radial_r.setEnabled)
        self.radial_r.setEnabled(self.radial.isChecked())

        self.press = QComboBox()
        for key, text in C.TOUCH_PRESS.items():
            self.press.addItem(text, key)
        self.press.setCurrentIndex(max(0, self.press.findData(b.get("press", "hold"))))
        form.addRow("Al presionar:", self.press)
        form.addRow("", BindingDialog._hint("Tap al presionar = un toque corto aunque sostengas la tecla (ej. "
                                            "guardar el arma sin que se quede presionado). El radial siempre es "
                                            "Mantener."))
        self.radial.toggled.connect(lambda on: self.press.setEnabled(not on))
        self.press.setEnabled(not self.radial.isChecked())

        self.modes = QListWidget()
        self.modes.setMaximumHeight(90)
        for n in mode_names:
            it = QListWidgetItem(n)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if n in (b.get("modes") or []) else Qt.CheckState.Unchecked)
            self.modes.addItem(it)
        form.addRow("Solo en modos:", self.modes)
        form.addRow("", BindingDialog._hint("Ninguno marcado = en todos los modos."))

        self.share = QCheckBox("Tambien mandar la tecla al control (compartir la accion)")
        self.share.setChecked(bool(b.get("share")))
        form.addRow("Compartir:", self.share)
        form.addRow("", BindingDialog._hint("Si la tecla tambien es boton del control: marcado = toca la pantalla "
                                            "y ademas manda su boton (ej. Shift: guardar el arma y correr). "
                                            "Desmarcado = solo el toque."))

        box = QVBoxLayout()
        self.vis_on = QCheckBox("Solo tocar si en su posicion se ve este icono (experimental)")
        box.addWidget(self.vis_on)
        row = QHBoxLayout()
        self.vis_preview = QLabel()
        self.vis_preview.setFixedSize(64, 64)
        self.vis_preview.setStyleSheet("background: #15171c; border: 1px solid #444;")
        self.vis_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.vis_preview)
        col = QVBoxLayout()
        line = QHBoxLayout()
        btn = QPushButton("Capturar icono...")
        btn.clicked.connect(self.capture_icon)
        line.addWidget(btn)
        self.btn_more = QPushButton("Agregar otra captura...")
        self.btn_more.setToolTip("El mismo icono, en el mismo lugar, pero con otro fondo detras")
        self.btn_more.clicked.connect(self.capture_more)
        line.addWidget(self.btn_more)
        self.btn_clear_more = QPushButton("Quitar extras")
        self.btn_clear_more.clicked.connect(self.clear_more)
        line.addWidget(self.btn_clear_more)
        line.addStretch()
        col.addLayout(line)
        self.vis_count = QLabel()
        col.addWidget(self.vis_count)
        line = QHBoxLayout()
        line.addWidget(QLabel("Parecido minimo:"))
        self.vis_thr = _dspin(0.3, 0.99, 0.01, 2)
        self.vis_thr.setValue(self.vis["threshold"])
        line.addWidget(self.vis_thr)
        line.addStretch()
        col.addLayout(line)
        self.vis_live = QLabel()
        col.addWidget(self.vis_live)
        row.addLayout(col, 1)
        box.addLayout(row)
        form.addRow("Reconocer:", box)
        form.addRow("", BindingDialog._hint(
            "Para botones que cambian segun la situacion (ej. guardar el arma, que con el arma guardada se "
            "vuelve saltar): captura el icono correcto y el toque solo ocurre si al presionar se ve ese icono. "
            "Recorta solo el icono, sin la letra del boton (asi no importa si usas control Xbox o PlayStation). "
            "'En vivo' muestra que tanto se parece ahorita en la ventana del juego (1 = igual).\n"
            "Recomendado: captura el mismo icono 2 o 3 veces con fondos distintos detras (desierto, pasto, "
            "agua o cueva) con 'Agregar otra captura'. kb2pad compara solo los pixeles que no cambian entre "
            "capturas (el icono) y el fondo deja de importar: con una sola captura un fondo muy distinto (pasto "
            "azul) puede bajar el parecido a 0.4-0.5. Captura siempre el mismo estado (ej. arma desenvainada)."))
        self.vis_on.setChecked(self.vis["on"])
        self.vis_on.toggled.connect(self._vis_sync)
        self._vis_sync()
        self.vis_timer = QTimer(self)
        self.vis_timer.setInterval(250)
        self.vis_timer.timeout.connect(self._vis_tick)
        self.vis_timer.start()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _add_item(self, chord):
        it = QListWidgetItem(f"{C.chord_label(chord)}    [{' + '.join(chord)}]")
        it.setData(Qt.ItemDataRole.UserRole, list(chord))
        self.inputs.addItem(it)

    def add_chord(self):
        dlg = ChordCaptureDialog(self)
        if dlg.exec() and dlg.chord:
            chords = [self.inputs.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.inputs.count())]
            if sorted(dlg.chord) not in [sorted(c) for c in chords]:
                self._add_item(dlg.chord)

    def remove_chord(self):
        for it in self.inputs.selectedItems():
            self.inputs.takeItem(self.inputs.row(it))

    def pick(self):
        dlg = ScreenPickDialog(self.sc, self.pos, "Posicion del boton", others=self.others, parent=self,
                               box=self.vis["side"] if self.vis["tpl"] else None)
        if dlg.exec():
            self.pos = dlg.value()
            self.lbl_pos.setText(_pos_text(self.pos))
            if self.vis["tpl"]:
                self.vis_live.setText("Moviste el boton: vuelve a capturar el icono")

    # --- reconocer el icono
    def capture_icon(self):
        dlg = ScreenPickDialog(self.sc, self.pos, "Icono del boton: centra el cuadro amarillo en el icono",
                               others=self.others, parent=self, box=self.vis["side"])
        if not dlg.exec():
            return
        pix = ScreenPickDialog.shot_cache
        if pix is None:
            QMessageBox.warning(self, "Icono", "No hay captura del celular.")
            return
        img = pix.toImage()
        if img.width() < img.height():
            QMessageBox.warning(self, "Icono", "La captura esta en vertical: gira el juego y vuelve a capturar.")
            return
        self.pos = dlg.value()
        self.lbl_pos.setText(_pos_text(self.pos))
        self.vis["side"] = dlg.box_value()
        self.vis["tpl"] = V.template_from_shot(img, self.pos, self.vis["side"])
        self.vis["extra"] = []                 # otra posicion o tamaño: las capturas extra ya no cuadran
        self.vis["aspect"] = round(img.width() / img.height(), 4)
        self.vis_on.setChecked(True)
        self._vis_sync()

    def capture_more(self):
        """Otra captura del mismo icono (misma posicion y tamaño) con otro fondo detras."""
        if not self.vis["tpl"]:
            return
        dlg = ScreenPickDialog(self.sc, self.pos, "Otra captura: el mismo icono con otro fondo (la posicion no "
                                                  "cambia)", others=self.others, parent=self, box=self.vis["side"])
        old = ScreenPickDialog.shot_cache
        dlg.canvas.pix = None                  # siempre una captura nueva del celular
        QTimer.singleShot(0, dlg.capture)
        for w in (dlg.sx, dlg.sy, dlg.sbox):
            w.setEnabled(False)
        dlg.canvas.setEnabled(False)
        if not dlg.exec():
            return
        pix = ScreenPickDialog.shot_cache
        if pix is old:
            QMessageBox.warning(self, "Icono", "Espera a que aparezca la captura nueva antes de aceptar.")
            return
        img = pix.toImage() if pix is not None else None
        if img is None or img.width() < img.height():
            QMessageBox.warning(self, "Icono", "No hay captura en horizontal del celular.")
            return
        if self.vis["aspect"] and abs(img.width() / img.height() - self.vis["aspect"]) > 0.02:
            QMessageBox.warning(self, "Icono", "Esta captura tiene otra resolucion que la primera: vuelve a "
                                               "capturar el icono desde cero.")
            return
        extra = self.vis.setdefault("extra", [])
        extra.append(V.template_from_shot(img, self.pos, self.vis["side"]))
        del extra[:-3]                         # maximo 4 capturas en total
        self._vis_sync()

    def clear_more(self):
        self.vis["extra"] = []
        self._vis_sync()

    def _vis_sync(self, *_):
        tpl = self.vis["tpl"]
        if tpl:
            img = QImage(bytes(tpl), V.TPL, V.TPL, V.TPL, QImage.Format.Format_Grayscale8)
            self.vis_preview.setPixmap(QPixmap.fromImage(img.scaled(
                64, 64, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)))
        else:
            self.vis_preview.setText("sin\nicono")
        n = len(V.vision_tpls(self.vis))
        self.vis_count.setText("" if not tpl else f"{n} captura(s)" + (
            " · el fondo se ignora" if n > 1 else " · recomendado: agrega 1 o 2 con otro fondo"))
        self.btn_more.setEnabled(bool(tpl) and n < V.MAX_TPLS)
        self.btn_clear_more.setEnabled(n > 1)
        self.vis_thr.setEnabled(self.vis_on.isChecked())
        if not tpl and self.vis_on.isChecked():
            self.vis_live.setText("Captura el icono primero")

    def _vis_tick(self):
        if not self.vis["tpl"] or not self.isVisible():
            return
        score = self.scorer(self.pos, self.vis["side"], V.vision_tpls(self.vis), self.vis["aspect"]) \
            if self.scorer else None
        if score is None:
            self.vis_live.setText("En vivo: abre el juego para ver el parecido")
            return
        ok = score >= self.vis_thr.value()
        self.vis_live.setText(f"En vivo: {score:.2f}  →  {'si se ve' if ok else 'no se ve'}")
        self.vis_live.setStyleSheet(f"color: {'#3fbf3f' if ok else '#ff9a3c'};")

    def _accept(self):
        if not self.inputs.count():
            QMessageBox.warning(self, "Boton tactil", "Agrega al menos una tecla o combinacion.")
            return
        clash = C.touch_clashes(self.all_modes, self.button())
        if clash and not self.share.isChecked():
            modes = []
            for ms in clash.values():
                modes += [m for m in ms if m not in modes]
            keys = ", ".join(f"'{C.input_label(n)}'" for n in clash)
            ans = QMessageBox.question(
                self, "Compartir acciones",
                f"{keys} tambien es boton del control en {', '.join(modes)}.\n\n"
                f"¿Estas seguro de compartir las acciones de {', '.join(modes)}?\n\n"
                "Si: la tecla toca la pantalla y ademas manda su boton del control.\n"
                "No: solo el toque (el control deja de recibir esa tecla mientras los toques estan conectados).",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.No)
            if ans == QMessageBox.StandardButton.Cancel:
                return
            self.share.setChecked(ans == QMessageBox.StandardButton.Yes)
        self.accept()

    def button(self):
        chords = [self.inputs.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.inputs.count())]
        modes = [self.modes.item(i).text() for i in range(self.modes.count())
                 if self.modes.item(i).checkState() == Qt.CheckState.Checked]
        vis = dict(self.vis, on=self.vis_on.isChecked(), threshold=round(self.vis_thr.value(), 2))
        return C.touch_button(self.name.text().strip(), self.pos, chords, self.radial.isChecked(),
                              round(self.radial_r.value(), 3), modes, self.share.isChecked(),
                              self.press.currentData(), vis)


class TouchTab(QWidget):
    """Toques en la pantalla del celular: botones tactiles, radial tactil y mouse-camara por toque."""
    changed = pyqtSignal()

    def __init__(self, sc_provider, modes_provider, parent=None, scorer=None):
        super().__init__(parent)
        self.scorer = scorer
        self.sc_provider = sc_provider
        self.modes_provider = modes_provider
        self.buttons = []
        self.cam_pos = [0.72, 0.45]
        self.zoom_pos = [0.55, 0.45]
        lay = QVBoxLayout(self)

        box = QGroupBox("Toques en pantalla")
        v = QVBoxLayout(box)
        self.enabled = QCheckBox("Activar toques en la pantalla del celular")
        v.addWidget(self.enabled)
        v.addWidget(BindingDialog._hint(
            "Se conectan solos cuando el control y el juego estan abiertos (un segundo scrcpy-server, solo de "
            "control). Una tecla que usa un toque deja de ir al control mientras los toques estan conectados; "
            "si no se conectan, todo sigue funcionando con el control."))
        lay.addWidget(box)

        box = QGroupBox("Mouse-camara por toque")
        form = QFormLayout(box)
        self.camera = QCheckBox("Con mouse-camara activado, el mouse arrastra un dedo (en vez del stick derecho)")
        form.addRow(self.camera)
        row = QHBoxLayout()
        self.lbl_cam = QLabel()
        btn = QPushButton("Elegir en la pantalla...")
        btn.clicked.connect(self.pick_camera)
        row.addWidget(self.lbl_cam)
        row.addWidget(btn)
        row.addStretch()
        form.addRow("Donde baja el dedo:", row)
        form.addRow("", BindingDialog._hint("Una zona libre de la pantalla donde deslizar mueve la camara "
                                            "(sin botones encima)."))
        self.cam_mode = QComboBox()
        self.cam_mode.addItem("Deslizar: el dedo sigue al mouse y recentra en el borde", "drag")
        self.cam_mode.addItem("Vector: no se suelta mientras mueves el mouse (sin radio)", "vector")
        form.addRow("Modo:", self.cam_mode)
        form.addRow("", BindingDialog._hint("Vector: el dedo sigue al mouse sin radio y nunca regresa presionado; "
                                            "se levanta solo cuando paras el mouse (o en el borde de la pantalla). "
                                            "Deslizar: igual, pero se recentra al llegar al radio."))
        self.cam_radius = _dspin(0.02, 0.6, 0.01, 2)
        form.addRow("Recorrido (Deslizar):", self.cam_radius)
        form.addRow("", BindingDialog._hint("Fraccion del alto de la pantalla. Mas grande = se recentra menos "
                                            "(mas fluido), pero la zona libre tiene que ser mas grande. Al "
                                            "recentrar, el dedo baja del lado contrario al movimiento."))
        self.cam_smooth = _dspin(0.0, 0.95, 0.05, 2)
        form.addRow("Suavizado:", self.cam_smooth)
        form.addRow("", BindingDialog._hint("0 = el dedo brinca directo a donde va el mouse. Mas alto = mas fluido, "
                                            "con un poco mas de retraso (0.5 ≈ 1 frame)."))
        self.sens = _dspin(0.05, 20.0, 0.05, 2)
        form.addRow("Sensibilidad:", self.sens)
        form.addRow("", BindingDialog._hint("Pixeles del celular por cada cuenta del mouse (camara y radial tactil)."))
        lay.addWidget(box)

        box = QGroupBox("Zoom con la rueda (pellizco)")
        form = QFormLayout(box)
        self.zoom = QCheckBox("Con mouse-camara activado, la rueda hace zoom con dos dedos")
        form.addRow(self.zoom)
        form.addRow("", BindingDialog._hint("Un dedo se queda quieto y el otro se aleja (rueda arriba) o se acerca "
                                            "(rueda abajo). Mientras tanto la rueda no manda sus botones del control "
                                            "(desactiva o deja sus asignaciones, como prefieras)."))
        row = QHBoxLayout()
        self.lbl_zoom = QLabel()
        btn = QPushButton("Elegir en la pantalla...")
        btn.clicked.connect(self.pick_zoom)
        row.addWidget(self.lbl_zoom)
        row.addWidget(btn)
        row.addStretch()
        form.addRow("Dedo quieto:", row)
        self.zoom_gap = _dspin(0.04, 0.6, 0.01, 2)
        form.addRow("Separacion inicial:", self.zoom_gap)
        self.zoom_step = _dspin(0.005, 0.3, 0.005, 3)
        form.addRow("Zoom por clic:", self.zoom_step)
        form.addRow("", BindingDialog._hint("Fracciones del alto de la pantalla. El segundo dedo empieza a la "
                                            "derecha del primero."))
        self.zoom_invert = QCheckBox("Invertir (rueda arriba = alejar)")
        form.addRow(self.zoom_invert)
        lay.addWidget(box)

        box = QGroupBox("Botones tactiles")
        v = QVBoxLayout(box)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Nombre", "Se activa con", "Posicion", "Tipo", "Modos"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setMinimumHeight(180)
        hdr = self.table.horizontalHeader()
        for col in (0, 2, 3, 4):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.doubleClicked.connect(self.edit)
        v.addWidget(self.table)
        row = QHBoxLayout()
        for text, slot in (("Agregar", self.add), ("Editar", self.edit), ("Duplicar", self.duplicate),
                           ("Eliminar", self.remove)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch()
        v.addLayout(row)
        lay.addWidget(box)
        lay.addStretch()

        self.enabled.toggled.connect(self._sync)
        for w in (self.enabled, self.camera):
            w.toggled.connect(self.changed.emit)
        for w in (self.cam_radius, self.cam_smooth, self.sens, self.zoom_gap, self.zoom_step):
            w.valueChanged.connect(self.changed.emit)
        for w in (self.zoom, self.zoom_invert):
            w.toggled.connect(self.changed.emit)
        self.cam_mode.currentIndexChanged.connect(self.changed.emit)

    def _sync(self, *_):
        on = self.enabled.isChecked()
        for w in self.findChildren(QGroupBox)[1:]:
            w.setEnabled(on)

    def load(self, cfg):
        t = cfg["touch"]
        self.enabled.setChecked(bool(t["enabled"]))
        self.camera.setChecked(bool(t["camera"]))
        self.cam_pos = list(t["camera_pos"])
        self.lbl_cam.setText(_pos_text(self.cam_pos))
        self.cam_radius.setValue(float(t["camera_radius"]))
        self.cam_smooth.setValue(float(t["camera_smooth"]))
        self.cam_mode.setCurrentIndex(max(0, self.cam_mode.findData(t.get("camera_mode", "drag"))))
        self.sens.setValue(float(t["sensitivity"]))
        self.zoom.setChecked(bool(t["zoom"]))
        self.zoom_pos = list(t["zoom_pos"])
        self.lbl_zoom.setText(_pos_text(self.zoom_pos))
        self.zoom_gap.setValue(float(t["zoom_gap"]))
        self.zoom_step.setValue(float(t["zoom_step"]))
        self.zoom_invert.setChecked(bool(t["zoom_invert"]))
        self.buttons = copy.deepcopy(t["buttons"])
        self.refresh()
        self._sync()

    def store(self, cfg):
        cfg["touch"] = {
            "enabled": self.enabled.isChecked(),
            "camera": self.camera.isChecked(),
            "camera_pos": list(self.cam_pos),
            "camera_radius": round(self.cam_radius.value(), 3),
            "camera_smooth": round(self.cam_smooth.value(), 3),
            "camera_mode": self.cam_mode.currentData(),
            "sensitivity": round(self.sens.value(), 3),
            "zoom": self.zoom.isChecked(),
            "zoom_pos": list(self.zoom_pos),
            "zoom_gap": round(self.zoom_gap.value(), 3),
            "zoom_step": round(self.zoom_step.value(), 3),
            "zoom_invert": self.zoom_invert.isChecked(),
            "buttons": self.buttons,
        }

    def refresh(self, select=None):
        self.table.setRowCount(len(self.buttons))
        for r, b in enumerate(self.buttons):
            press = {"hold": "Toque", "tap": "Tap al presionar", "tap_up": "Tap al soltar",
                     "toggle": "Alternar"}.get(b.get("press", "hold"), "Toque")
            kind = f"Radial (alcance {b.get('radial_r', 0.12):.2f})" if b.get("radial") else press
            if b.get("share"):
                kind += " + control"
            if (b.get("vision") or {}).get("on"):
                n = 1 + len(b["vision"].get("extra") or [])
                kind += " + icono" + (f" ({n} capturas)" if n > 1 else "")
            cells = [b.get("name") or f"Toque {r + 1}", C.touch_inputs_label(b.get("inputs") or []),
                     _pos_text(b["pos"]), kind, ", ".join(b.get("modes") or []) or "Todos"]
            for c, text in enumerate(cells):
                self.table.setItem(r, c, QTableWidgetItem(text))
        if select is not None and 0 <= select < len(self.buttons):
            self.table.selectRow(select)

    def current(self):
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _others(self, skip=-1):
        out = [(b.get("name") or f"Toque {i + 1}", b["pos"]) for i, b in enumerate(self.buttons) if i != skip]
        if self.camera.isChecked():
            out.append(("Camara", self.cam_pos))
        return out

    def _dialog(self, b, skip=-1):
        return TouchButtonDialog(b, self.sc_provider(), self.modes_provider(), self._others(skip), self,
                                 scorer=self.scorer)

    def add(self):
        dlg = self._dialog(C.touch_button())
        if dlg.exec():
            self.buttons.append(dlg.button())
            self.refresh(len(self.buttons) - 1)
            self.changed.emit()

    def edit(self, *_):
        r = self.current()
        if r < 0:
            return
        dlg = self._dialog(self.buttons[r], r)
        if dlg.exec():
            self.buttons[r] = dlg.button()
            self.refresh(r)
            self.changed.emit()

    def duplicate(self):
        r = self.current()
        if r < 0:
            return
        self.buttons.insert(r + 1, copy.deepcopy(self.buttons[r]))
        self.refresh(r + 1)
        self.changed.emit()

    def remove(self):
        r = self.current()
        if r < 0:
            return
        del self.buttons[r]
        self.refresh(min(r, len(self.buttons) - 1))
        self.changed.emit()

    def pick_zoom(self):
        others = [(b.get("name") or f"Toque {i + 1}", b["pos"]) for i, b in enumerate(self.buttons)]
        dlg = ScreenPickDialog(self.sc_provider(), self.zoom_pos, "Dedo quieto del zoom",
                               radius=self.zoom_gap.value(), others=others, parent=self)
        if dlg.exec():
            self.zoom_pos = dlg.value()
            self.lbl_zoom.setText(_pos_text(self.zoom_pos))
            self.changed.emit()

    def pick_camera(self):
        others = [(b.get("name") or f"Toque {i + 1}", b["pos"]) for i, b in enumerate(self.buttons)]
        dlg = ScreenPickDialog(self.sc_provider(), self.cam_pos, "Zona de la camara",
                               radius=self.cam_radius.value(), others=others, parent=self)
        if dlg.exec():
            self.cam_pos = dlg.value()
            self.lbl_cam.setText(_pos_text(self.cam_pos))
            self.changed.emit()


class MainWindow(QMainWindow):
    def __init__(self, path):
        super().__init__()
        self.path = Path(path)
        self.dirty = False
        self._loading = False
        self.resize(1050, 820)

        try:
            self.cfg = C.load_config(self.path)
        except ValueError as exc:
            QMessageBox.critical(None, "kb2pad", f"{exc}\n\nSe usaran los valores por defecto.")
            self.cfg = C.default_config()

        central = QWidget()
        root = QVBoxLayout(central)

        # --- barra de control
        bar = QHBoxLayout()
        self.btn_engine = QPushButton("Iniciar control")
        self.btn_engine.clicked.connect(self.toggle_engine)
        self.lbl_engine = QLabel()
        self.btn_game = QPushButton("Iniciar juego")
        self.btn_game.clicked.connect(self.toggle_game)
        self.lbl_game = QLabel()
        self.btn_all = QPushButton("Iniciar todo")
        self.btn_all.clicked.connect(self.start_all)
        self.btn_save = QPushButton("Guardar")
        self.btn_save.clicked.connect(self.save)
        self.lbl_mode_icon = QLabel()
        self.lbl_mode = QLabel()
        self.lbl_phone = QLabel()
        self.lbl_phone.setToolTip("Temperatura y bateria del celular (mientras el juego esta abierto)")
        for w in (self.btn_engine, self.lbl_engine, self.btn_game, self.lbl_game, self.btn_all,
                  self.lbl_mode_icon, self.lbl_mode, self.lbl_phone):
            bar.addWidget(w)
        bar.addStretch()
        bar.addWidget(self.btn_save)
        root.addLayout(bar)

        # --- pestanas
        self.tabs = QTabWidget()
        self.t_bind = BindingsTab()
        self.t_sticks = SticksTab()
        self.t_mouse = MouseTab()
        self.t_scrcpy = ScrcpyTab()
        def scrolled(widget):
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setFrameShape(QScrollArea.Shape.NoFrame)
            area.setWidget(widget)
            return area

        self.tabs.addTab(self.t_bind, "Botones")
        self.tabs.addTab(scrolled(self.t_sticks), "Sticks y teclas especiales")
        self.tabs.addTab(scrolled(self.t_mouse), "Mouse y radial")
        self.t_touch = TouchTab(lambda: self.t_scrcpy.values(), lambda: self.t_bind.modes,
                                scorer=self._vision_score)
        self.tabs.addTab(scrolled(self.t_touch), "Toques en pantalla")
        self.tabs.addTab(scrolled(self.t_scrcpy), "Juego (scrcpy)")
        self.t_thermal = ThermalTab()
        self.tabs.addTab(scrolled(self.t_thermal), "Temperatura y HUD")
        self.t_thermal.changed.connect(self.mark_dirty)
        self.t_thermal.test_hud.connect(self.test_hud)
        self.t_thermal.changed.connect(lambda: hasattr(self, "hud") and self._update_hud())
        # --- MH Outlanders (experimental, solo ese juego): rutas de navegacion y, despues, sets
        self.routes = RoutesClient(self, self.append_log, self._routes_closed,
                                   on_state=lambda st: self.t_mh and self.t_mh.debug_state(st),
                                   on_line=lambda line: self.t_mh and self.t_mh.debug_log(line),
                                   on_event=self._routes_event)
        try:
            from games.mh_outlanders import MHOutlandersTab
            self.t_mh = MHOutlandersTab()
            self.t_mh.open_overlay.connect(self.open_routes)
            self.t_mh.set_cmd.connect(self._set_cmd)
            self.tabs.addTab(scrolled(self.t_mh), "MH Outlanders")
        except Exception as exc:                     # un modulo experimental no debe impedir abrir kb2pad
            self.t_mh = None
            print(f"MH Outlanders: no se pudo cargar ({exc!r})", flush=True)
        for t in (self.t_bind, self.t_sticks, self.t_mouse, self.t_touch, self.t_scrcpy):
            t.changed.connect(self.mark_dirty)
        self.t_scrcpy.log.connect(self.append_log)
        self.t_scrcpy.apply_video.connect(self._apply_video_now)
        self.t_sticks.keyboard_settings.connect(self.open_keyboard_settings)

        # --- pestaña Desarrollo: el log completo y la depuracion (se muestra desde Archivo → Modo desarrollo)
        self.t_dev = QWidget()
        dv = QVBoxLayout(self.t_dev)
        row = QHBoxLayout()
        self.chk_debug = QCheckBox("Mostrar teclas en el log")
        self.chk_debug.toggled.connect(self.toggle_debug)
        row.addWidget(self.chk_debug)
        self.chk_errlog = QCheckBox("Guardar errores en error.log (tambien los cierres de golpe)")
        self.chk_errlog.toggled.connect(self._dev_errlog)
        row.addWidget(self.chk_errlog)
        row.addStretch()
        for text, slot in (("Abrir error.log", self._open_crash_log), ("Copiar log", self._copy_log),
                           ("Limpiar", lambda: self.logbox.clear())):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        dv.addLayout(row)
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(3000)
        mono = QFont("monospace")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.logbox.setFont(mono)
        dv.addWidget(self.logbox, 1)
        self.dev_index = self.tabs.addTab(self.t_dev, "Desarrollo")
        root.addWidget(self.tabs, 1)
        self.setCentralWidget(central)
        self.statusBar().setSizeGripEnabled(False)   # sin el log a la vista, lo importante sale aqui

        # --- menu
        menu = self.menuBar().addMenu("Archivo")
        act = QAction("Guardar", self)
        act.setShortcut(QKeySequence.StandardKey.Save)
        act.triggered.connect(self.save)
        menu.addAction(act)
        act = QAction("Recargar desde el archivo", self)
        act.triggered.connect(self.reload_from_disk)
        menu.addAction(act)
        act = QAction("Abrir config en el editor", self)
        act.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path))))
        menu.addAction(act)
        menu.addSeparator()
        act = QAction("Restaurar valores por defecto", self)
        act.triggered.connect(self.restore_defaults)
        menu.addAction(act)
        menu.addSeparator()
        self.act_dev = QAction("Modo desarrollo (pestaña con el log)", self)
        self.act_dev.setCheckable(True)
        self.act_dev.toggled.connect(self._dev_toggle)
        menu.addAction(self.act_dev)
        if IS_WINDOWS:
            menu.addSeparator()
            act = QAction("Instalar ViGEmBus (driver del control virtual)", self)
            act.triggered.connect(self.install_vigem)
            menu.addAction(act)
        menu.addSeparator()
        act = QAction("Salir", self)
        act.triggered.connect(self.close)
        menu.addAction(act)

        # --- procesos
        self.engine = QProcess(self)
        self.vision = V.VisionWatcher(self._vision_wid, self._vision_send, self.append_log, self)
        self._vision_find_t = 0.0
        self.engine.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.engine.readyReadStandardOutput.connect(
            lambda: self._read_proc(self.engine, "control"))
        self.engine.stateChanged.connect(self.update_status)
        self.engine.finished.connect(self._engine_finished)
        self.engine.errorOccurred.connect(lambda err: self.append_log(f"[control] error: {err.name}"))

        self.game = QProcess(self)
        self.game.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.game.readyReadStandardOutput.connect(lambda: self._read_proc(self.game, "juego"))
        self.game.stateChanged.connect(self.update_status)
        self.game.finished.connect(lambda code, _s: self.append_log(f"[juego] termino (codigo {code})"))
        self.game.errorOccurred.connect(lambda err: self.append_log(f"[juego] error: {err.name}"))
        self.game.started.connect(self._on_game_started)
        no_console(self.engine)
        no_console(self.game)
        self.game.finished.connect(self._game_finished)
        self._restart_video = False
        self._game_gen = 0

        # temperatura del celular, HUD y FPS del video
        self.thermal_proc = QProcess(self)
        self.thermal_proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.thermal_proc.finished.connect(self._thermal_done)
        no_console(self.thermal_proc)
        self.thermal_timer = QTimer(self)
        self.thermal_timer.timeout.connect(self._thermal_poll)
        self._thermal_info = None
        self._thermal_level = T.OK
        self._thermal_reason = ""
        self._danger_hits = 0
        self._danger_done = False
        self._last_crit_notify = -1e9
        self._video_fps = None
        self._fps_skipped = 0
        self._lsfg_mult = None                    # xN de lsfg-vk en este scrcpy (None = apagado)
        self._hud_test_until = 0.0
        self.hud = HudClient(self, self.append_log)
        # datos del celular (modelo, chip, GPU) y FPS del juego en el celular
        self.info_proc = QProcess(self)
        self.info_proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.info_proc.finished.connect(self._device_info_done)
        no_console(self.info_proc)
        self.fps_proc = QProcess(self)
        self.fps_proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.fps_proc.finished.connect(self._fps_done)
        no_console(self.fps_proc)
        self.fps_timer = QTimer(self)
        self.fps_timer.setInterval(2000)
        self.fps_timer.timeout.connect(self._fps_poll)
        self._device_info = None
        self._dev_fps, self._dev_last_frame, self._flip_prev = None, {}, None
        self._fps_misses = 0
        self._focus_pkg = ""
        self._game_fps_applied = None            # (paquete, respaldo de game_overlay) si se limito el juego
        self._before_cool = None

        # Linux: avisar al control si el juego tiene el foco (escudo del teclado)
        self._game_keyboard = "disabled"
        self._game_focused = False
        self.focus_timer = QTimer(self)
        self.focus_timer.setInterval(250)
        self.focus_timer.timeout.connect(self._focus_tick)
        if not IS_WINDOWS:
            self.focus_timer.start()

        # espera de rotacion antes de abrir scrcpy
        self.wait_timer = QTimer(self)
        self.wait_timer.setInterval(700)
        self.wait_timer.timeout.connect(self._wait_landscape_tick)
        self.wait_deadline = 0.0

        # acomodar la ventana cada vez que el celular pasa a horizontal
        self.geo_timer = QTimer(self)
        self.geo_timer.setInterval(800)
        self.geo_timer.timeout.connect(self._fit_tick)
        self.geo_wid = None
        self.geo_misses = 0
        self.geo_fails = 0

        icon = QIcon.fromTheme("input-gaming")
        if icon.isNull():
            icon = self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        self.setWindowIcon(icon)
        self._connected = False
        self._paused = False
        self._mouselook = False
        self._chat = False
        self._mode_name = ""
        self.blanker = CursorBlanker()
        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(icon, self)
            self.tray.setToolTip(C.APP_NAME)
            self.tray.activated.connect(self._tray_activated)
            menu = QMenu(self)
            act = menu.addAction("Mostrar kb2pad")
            act.triggered.connect(lambda: (self.showNormal(), self.activateWindow()))
            self.act_hud = menu.addAction("HUD sobre el juego")
            self.act_hud.setCheckable(True)
            self.act_hud.triggered.connect(self._tray_toggle_hud)
            menu.addSeparator()
            act = menu.addAction("Salir")
            act.triggered.connect(self.close)
            self.tray.setContextMenu(menu)
            self.tray.show()
        self.temp_tray = QSystemTrayIcon(self) if self.tray else None
        if self.temp_tray:
            self.temp_tray.activated.connect(self._tray_activated)
        self._update_tray()

        self.load_into_ui()
        self.update_status()
        self.append_log(f"Config: {self.path}")
        if needs_pkexec():
            self.append_log("Sin permisos directos a /dev/input o /dev/uinput: el control se "
                            "iniciara con pkexec (te pedira tu contraseña).")

    def install_vigem(self):
        msi = vigem_installer()
        if not msi.is_file():
            QMessageBox.warning(self, "ViGEmBus", f"No encontre el instalador:\n{msi}")
            return
        self.append_log(f"Abriendo el instalador de ViGEmBus: {msi}")
        try:
            os.startfile(str(msi))       # noqa: windows
        except OSError as exc:
            QMessageBox.warning(self, "ViGEmBus", f"No pude abrir el instalador: {exc}")

    # ---------- config <-> UI ----------
    def load_into_ui(self):
        self._loading = True
        self.t_scrcpy.keyboard_mode = C.scrcpy_keyboard(self.cfg["special"],
                                                        IS_WINDOWS or PT.window_tool_missing() is None)
        self.t_bind.load(self.cfg)
        self.t_sticks.load(self.cfg)
        self.t_mouse.load(self.cfg)
        self.t_touch.load(self.cfg)
        self.t_scrcpy.load(self.cfg)
        self.t_thermal.load(self.cfg)
        dev = self.cfg["dev"]
        self.act_dev.setChecked(bool(dev.get("enabled")))
        self._dev_toggle(bool(dev.get("enabled")))
        self.chk_errlog.setChecked(bool(dev.get("error_log")))
        set_crash_log(bool(dev.get("error_log")))
        if self.tray:
            self.act_hud.setChecked(bool(self.cfg["hud"].get("enabled", True)))
        self._loading = False
        self.set_dirty(False)

    def collect(self):
        self.t_sticks.store(self.cfg)
        self.t_mouse.store(self.cfg)
        self.t_touch.store(self.cfg)
        self.t_scrcpy.store(self.cfg)
        self.t_thermal.store(self.cfg)
        self.t_bind.store(self.cfg)
        return self.cfg

    def mark_dirty(self):
        if not self._loading:
            self.set_dirty(True)

    def set_dirty(self, dirty):
        self.dirty = dirty
        self.setWindowTitle(("* " if dirty else "") + f"{C.APP_NAME} {C.APP_VERSION} - control virtual")

    def save(self, quiet=False):
        cfg = self.collect()
        errors, warnings = C.validate(cfg)
        if errors:
            QMessageBox.critical(self, "No se guardo",
                                 "Corrige esto primero:\n\n" + "\n".join(f"- {e}" for e in errors))
            return False
        C.save_config(cfg, self.path)
        self.set_dirty(False)
        self._update_tray()
        self.append_log("Config guardada" + (" y enviada al control" if self.engine_running() else ""))
        for w in warnings:
            self.append_log(f"Aviso: {w}")
        if self.engine_running():
            self.engine.write(b"reload\n")
        self._vision_sync()
        if warnings and not quiet:
            QMessageBox.information(self, "Guardado con avisos", "\n".join(f"- {w}" for w in warnings))
        return True

    def reload_from_disk(self):
        if self.dirty and QMessageBox.question(
                self, "Recargar", "Perderas los cambios sin guardar. ¿Continuar?") \
                != QMessageBox.StandardButton.Yes:
            return
        try:
            self.cfg = C.load_config(self.path)
        except ValueError as exc:
            QMessageBox.critical(self, "kb2pad", str(exc))
            return
        self.load_into_ui()
        self.append_log("Config recargada desde el archivo")

    def restore_defaults(self):
        if QMessageBox.question(self, "Restaurar",
                                "¿Volver a los botones, modos y teclas por defecto?\n"
                                "La pestaña Juego (scrcpy) se queda como esta. Se aplica al guardar.") \
                != QMessageBox.StandardButton.Yes:
            return
        scrcpy = self.collect()["scrcpy"]
        self.cfg = C.default_config()
        self.cfg["scrcpy"] = scrcpy
        self.load_into_ui()
        self.set_dirty(True)

    # ---------- procesos ----------
    def engine_running(self):
        return self.engine.state() != QProcess.ProcessState.NotRunning

    def game_running(self):
        return self.game.state() != QProcess.ProcessState.NotRunning

    def update_status(self, *_):
        on_e, on_g = self.engine_running(), self.game_running()
        self.lbl_engine.setText("● activo" if on_e else "○ detenido")
        self.lbl_engine.setStyleSheet("color: #3c9a3c;" if on_e else "color: gray;")
        self.btn_engine.setText("Detener control" if on_e else "Iniciar control")
        waiting = hasattr(self, "wait_timer") and self.wait_timer.isActive()
        if waiting:
            self.lbl_game.setText("◌ esperando horizontal")
            self.lbl_game.setStyleSheet("color: #c9a227;")
            self.btn_game.setText("Cancelar")
            return
        self.lbl_game.setText("● abierto" if on_g else "○ cerrado")
        self.lbl_game.setStyleSheet("color: #3c9a3c;" if on_g else "color: gray;")
        self.btn_game.setText("Cerrar juego" if on_g else "Iniciar juego")

    def _read_proc(self, proc, tag):
        data = bytes(proc.readAllStandardOutput()).decode(errors="replace")
        for line in data.splitlines():
            if line.strip():
                if tag == "juego":
                    m = FPS_LINE.search(line)
                    if m:                          # --print-fps: va al HUD, no al log
                        self._video_fps = int(m.group(1))
                        self._fps_skipped = int(m.group(2) or 0)
                        self._update_hud()
                        continue
                self.append_log(f"[{tag}] {line}")
                if tag == "juego" and "vkBasalt err" in line and not getattr(self, "_vkb_err", False):
                    self._vkb_err = True
                    self.append_log("[filtros] vkBasalt fallo (si scrcpy se cerro, fue eso): revisa la carpeta de "
                                    "shaders con 'Revisar filtros' o apaga Filtros de imagen")
                if tag == "control":
                    self._engine_line(line.strip())

    def _engine_line(self, line):
        if line.startswith("Modo: "):
            self._mode_changed(line[6:].strip())
        elif line.startswith("Mouse = camara"):
            self._set_mouselook(True)
        elif line.startswith("Mouse = normal"):
            self._set_mouselook(False)
        elif line == "Chat: ON":
            self._chat = True
            self._update_tray()
        elif line == "Chat: OFF":
            self._chat = False
            self._update_tray()
        elif line == "ACTIVO":
            self._connected, self._paused = True, False
            self._update_tray()
            self._touch_link()
        elif line == "PAUSADO":
            self._paused = True
            self._update_tray()
        elif line == "Perfil: alternar":
            self.toggle_profile()
        elif line == "Perfil: enfriar":
            self.toggle_cool()
        elif line == "Set: guardar":
            self._quick_save_set()
        elif line == "Set: escoger":
            self._quick_pick_set()

    def _mode_changed(self, name):
        self._mode_name = name
        self._update_tray()

    def _update_tray(self):
        """Icono del modo actual en la bandeja y en la barra de la app; gris si el control
        esta detenido o en pausa."""
        mode = C.find_mode(self.cfg, self._mode_name) if self._connected else None
        active = self._connected and not self._paused
        if self._connected and self._chat:
            icon = icons.mode_icon("keyboard", active=active)
            text = "Chat: el teclado escribe" + ("" if active else " (en pausa)")
        elif mode:
            icon = mode_qicon(mode, active)
            state = "" if active else " (en pausa)"
            text = f"Modo: {mode['name']}{state}"
        else:
            icon = icons.mode_icon("gamepad", active=False)
            text = "Control detenido"
        self.lbl_mode_icon.setPixmap(icon.pixmap(22, 22))
        self.lbl_mode.setText(text if self._connected else "")
        self.lbl_mode.setStyleSheet("font-weight: bold;")
        if self.tray:
            self.tray.setIcon(icon)
            busy = getattr(self, "_set_busy", "")
            self.tray.setToolTip(f"{C.APP_NAME} - {text}" + (f"\n{busy}" if busy else ""))
        if hasattr(self, "hud"):
            self._update_hud()

    def _game_screen(self):
        sc = self.cfg["scrcpy"]
        center = QPoint(int(sc["x"]) + int(sc["width"]) // 2, int(sc["y"]) + int(sc["height"]) // 2)
        return QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()

    def _set_mouselook(self, on):
        if on == self._mouselook:
            return
        self._mouselook = on
        if on and self.cfg["special"].get("hide_cursor", True):
            self.blanker.cover(self._game_screen())
        else:
            self.blanker.hide()

    # ---------- overlay de rutas (MH Outlanders)
    def open_routes(self, headless=False):
        """headless: sin ventanas, solo para guardar/aplicar un set (ve el juego, toca y navega; se cierra solo)."""
        if self.routes.running():
            if not headless:
                self.routes.send({"cmd": "show"})     # estaba corriendo un set sin ventanas: mostrarlo
            return
        if not self.game_running():
            QMessageBox.information(self, "Rutas", "Abre el juego primero (Iniciar juego): el overlay va encima "
                                    "de la ventana de scrcpy.")
            return
        from games.mh_outlanders import DATA_PATH
        sc = self.collect()["scrcpy"]
        wid = self._vision_wid() or self._find_game_window()
        geo = PT.window_geometry(wid) if wid else None
        if wid is None:
            self.append_log("[rutas] no encontre la ventana de scrcpy" + ("" if IS_WINDOWS else
                            " (xdotool solo ve ventanas X11; activa 'Forzar X11' en la pestaña Juego)") +
                            "; el overlay usara toda la pantalla y adb para capturar")
        cfg = {"adb": C.tool_path(sc, "adb"), "scrcpy": C.tool_path(sc, "scrcpy"),
               "serial": C.effective_serial(sc), "wid": wid, "rect": list(geo) if geo else None,
               "data": str(DATA_PATH), "headless": bool(headless)}
        if self.engine_running():
            self.engine.write(b"pause on\n")          # el mouse y el teclado son del overlay mientras editas
            self.append_log("[rutas] control en pausa mientras " +
                            ("se aplica/guarda el set" if headless else "el overlay esta abierto"))
        self.routes.start(cfg)

    def _set_cmd(self, cmd):
        if not self.routes.running():
            if cmd.get("cmd") == "set_stop":
                return
            self.open_routes(headless=True)           # ve el juego y toca, sin mostrar ventanas
            if not self.routes.running():
                return                                # (no se pudo: el juego esta cerrado, ya se aviso)
        self.routes.send(cmd)                         # si apenas arranco, la orden espera en su stdin

    def _quick_ready(self, title):
        """¿Se puede abrir una ventanita de sets ahora? (juego abierto, nada corriendo)"""
        if self.t_mh is None or getattr(self, "_quick_dlg", None) is not None:
            return False
        why = ("Abre el juego primero" if not self.game_running() else
               "Ya se esta guardando o aplicando un set" if self.routes.running() else "")
        if why and self.tray:
            self.tray.showMessage(title, why, QSystemTrayIcon.MessageIcon.Warning, 5000)
        return not why

    def _quick_run(self, dlg, cmd):
        """Muestra la ventanita (con el control en pausa para que el teclado escriba) y manda la orden."""
        if self.engine_running():
            self.engine.write(b"pause on\n")
        self._quick_dlg = dlg
        try:
            name = dlg.ask()
        finally:
            self._quick_dlg = None
        if name:
            self._set_cmd({"cmd": cmd, "name": name})      # la pausa sigue hasta que termine
        elif self.engine_running() and not self.routes.running():
            self.engine.write(b"pause off\n")

    def _quick_save_set(self):
        """Alt + U jugando: ventanita con el nombre y a guardar el set puesto, sin ir a la app."""
        if self._quick_ready("Guardar set"):
            from games.mh_outlanders import QuickSaveDialog
            self._quick_run(QuickSaveDialog(self.t_mh.set_names(), self.t_mh.current_set_name()), "set_save")

    def _quick_pick_set(self):
        """Alt + A jugando: lista de sets guardados; Enter aplica el elegido."""
        if not self._quick_ready("Aplicar set"):
            return
        if not self.t_mh.set_names():
            if self.tray:
                self.tray.showMessage("Aplicar set", "Todavia no hay sets guardados (Alt + U guarda el que traes)",
                                      QSystemTrayIcon.MessageIcon.Information, 5000)
            return
        from games.mh_outlanders import QuickPickDialog
        self._quick_run(QuickPickDialog(self.t_mh.current_set_name()), "set_apply")

    def _routes_event(self, ev):
        """Eventos del proceso de rutas: @sets (cambio un set), @setbusy texto, @setdone {json}."""
        if ev == "@sets":
            if self.t_mh:
                self.t_mh.reload_sets()
        elif ev.startswith("@setbusy "):
            self._set_busy = ev[9:]
            self._update_tray()
        elif ev.startswith("@setdone "):
            try:
                d = json.loads(ev[9:])
            except ValueError:
                return
            self._set_busy = ""
            self._update_tray()
            self.append_log(f"[sets] {d.get('title', '')}: {d.get('body', '')}")
            if self.tray:
                icon = (QSystemTrayIcon.MessageIcon.Information if d.get("ok") else
                        QSystemTrayIcon.MessageIcon.Warning)
                self.tray.showMessage(d.get("title", "Sets"), d.get("body", ""), icon, 8000)
            if self.t_mh:
                self.t_mh.set_result(d)

    def _routes_closed(self):
        if self.engine_running():
            self.engine.write(b"pause off\n")
            self.append_log("[rutas] rutas cerradas: control activo otra vez")
        if self.t_mh is not None:
            self.t_mh.reload()

    def append_log(self, text):
        self.logbox.appendPlainText(text)
        if not text.startswith("[fps]"):
            self.statusBar().showMessage(text, 6000)

    # ---------- desarrollo ----------
    def _dev_toggle(self, on):
        self.tabs.setTabVisible(self.dev_index, on)
        if on:
            self.tabs.setCurrentIndex(self.dev_index)
        if not self._loading and bool(self.cfg["dev"].get("enabled")) != on:
            self.cfg["dev"]["enabled"] = on
            self.mark_dirty()

    def _dev_errlog(self, on):
        set_crash_log(on)
        if not self._loading and bool(self.cfg["dev"].get("error_log")) != on:
            self.cfg["dev"]["error_log"] = on
            self.mark_dirty()
        if on and not self._loading:
            self.append_log(f"Errores en {CRASH_LOG}")

    def _open_crash_log(self):
        if not CRASH_LOG.exists():
            QMessageBox.information(self, "error.log", f"Todavia no hay errores guardados.\n\n{CRASH_LOG}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(CRASH_LOG)))

    def _copy_log(self):
        QGuiApplication.clipboard().setText(self.logbox.toPlainText())
        self.statusBar().showMessage("Log copiado", 3000)

    def ensure_saved(self):
        if self.dirty:
            return self.save(quiet=True)
        if not self.path.exists():
            C.save_config(self.collect(), self.path)
        return True

    def _engine_finished(self, code, _status):
        self.append_log(f"[control] termino (codigo {code})")
        self._set_mouselook(False)
        self.vision.stop()
        self._connected, self._paused, self._chat = False, False, False
        self._game_focused = False
        self._update_tray()
        if IS_WINDOWS and code == 3:
            if QMessageBox.question(
                    self, "Falta ViGEmBus",
                    "El control virtual necesita el driver ViGEmBus.\n\n¿Abrir el instalador ahora? "
                    "(pide permisos de administrador; despues vuelve a iniciar el control)") \
                    == QMessageBox.StandardButton.Yes:
                self.install_vigem()

    def toggle_engine(self):
        if self.engine_running():
            self.stop_engine()
        else:
            self.start_engine()

    def start_engine(self):
        if self.engine_running():
            return
        if not self.ensure_saved():
            return
        if IS_WINDOWS:
            # mismo .exe en modo motor (o app.py --engine si corre desde el codigo)
            args = ([] if FROZEN else ["-u", str(HERE / "app.py")]) + ["--engine", "--config", str(self.path)]
            if self.chk_debug.isChecked():
                args.append("--debug")
            self.append_log("[control] iniciando...")
            self.engine.start(sys.executable, args)
            return
        args = ["-u", str(ENGINE), "--config", str(self.path)]
        if self.chk_debug.isChecked():
            args.append("--debug")
        if needs_pkexec():
            if not shutil.which("pkexec"):
                QMessageBox.critical(self, "Permisos",
                                     "No tengo permisos para /dev/input ni pkexec disponible.\n"
                                     "Revisa el README (grupo input + regla udev).")
                return
            program, args = "pkexec", [sys.executable] + args
        else:
            program = sys.executable
        self.append_log("[control] iniciando" + (" con pkexec..." if program == "pkexec" else "..."))
        self.engine.start(program, args)

    def stop_engine(self):
        if not self.engine_running():
            return
        self.engine.write(b"quit\n")
        self.engine.closeWriteChannel()
        QTimer.singleShot(3000, self._kill_engine_if_alive)

    def _kill_engine_if_alive(self):
        if self.engine_running():
            self.append_log("[control] no respondio, forzando cierre")
            self.engine.kill()

    def toggle_debug(self, on):
        if self.engine_running():
            self.engine.write(b"debug on\n" if on else b"debug off\n")

    def toggle_game(self):
        if self.wait_timer.isActive():
            self.wait_timer.stop()
            self.append_log("[juego] espera cancelada")
            self.update_status()
        elif self.game_running():
            self.game.terminate()
            self._kill_game_later()
        else:
            self.start_game()

    def start_game(self):
        if self.game_running() or self.wait_timer.isActive():
            return
        if not self.ensure_saved():
            return
        sc = self.cfg["scrcpy"]
        if not C.tool_exists(sc, "scrcpy"):
            QMessageBox.critical(self, "scrcpy", "No encontre scrcpy.\n\n" + (
                "Descarga scrcpy para Windows (github.com/Genymobile/scrcpy/releases), descomprimelo "
                "y elige esa carpeta en la pestaña Juego." if IS_WINDOWS else
                "Instalalo: sudo pacman -S scrcpy"))
            return
        try:
            C.build_scrcpy_cmd(sc)
        except ValueError as exc:
            QMessageBox.critical(self, "scrcpy", f"Argumentos extra invalidos: {exc}")
            return
        if sc.get("connection") == "wifi" and C.wifi_address(sc) and not self._wifi_connect(sc):
            return

        if sc.get("ask_on_start", True):
            dlg = LaunchDialog(sc, self)
            if not dlg.exec():
                return
            sc.update(dlg.choice())
            C.save_config(self.cfg, self.path)       # recuerda la eleccion (y la app) para la proxima
            self._loading = True
            self.t_scrcpy.load(self.cfg)
            self._loading = False

        launch = bool(sc.get("launch_app") and sc.get("package"))
        if launch:
            args = PT.adb_cmd(C.tool_path(sc, "adb"), C.effective_serial(sc), "shell", "monkey",
                              "-p", sc["package"], "-c", "android.intent.category.LAUNCHER", "1")
            PT.spawn(args)
            self.append_log(f"[juego] abriendo {sc['package']} en el celular")
        else:
            self.append_log("[juego] solo pantalla (no abro ninguna app)")

        if launch and sc.get("wait_landscape"):
            self.wait_deadline = time.monotonic() + 25
            self.append_log("[juego] esperando a que el celular este en horizontal...")
            self.wait_timer.start()
            self.update_status()
            return
        self._launch_scrcpy()

    def _wifi_connect(self, sc):
        """Modo red: adb connect antes de abrir scrcpy (si ya estaba conectado no tarda nada)."""
        if not C.tool_exists(sc, "adb"):
            QMessageBox.critical(self, "Red", "No encontre adb para conectarme por Wi-Fi.")
            return False
        addr = C.wifi_address(sc)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        ok, out = PT.adb_connect(C.tool_path(sc, "adb"), addr)
        QApplication.restoreOverrideCursor()
        self.append_log(f"[red] {out or 'sin respuesta de adb'}")
        if not ok:
            QMessageBox.warning(self, "Red", f"No me pude conectar al celular en {addr}.\n\n{out}\n\n"
                                "Revisa que este en la misma red. Si se reinicio, conecta el cable y usa "
                                "'Activar red con el cable' en la pestaña Juego (o cambia a Cable USB).")
        return ok

    def _wait_landscape_tick(self):
        sc = self.cfg["scrcpy"]
        rot = PT.device_rotation(C.tool_path(sc, "adb"), C.effective_serial(sc))
        if rot in (1, 3):
            self.wait_timer.stop()
            self.append_log("[juego] celular en horizontal")
            QTimer.singleShot(400, self._launch_scrcpy)   # deja terminar la animacion de giro
        elif time.monotonic() > self.wait_deadline:
            self.wait_timer.stop()
            self.append_log("[juego] no detecte horizontal en 25 s" +
                            (" (no pude leer la rotacion)" if rot is None else "") + ", abro de todos modos")
            self._launch_scrcpy()

    def _launch_scrcpy(self):
        if self.game_running():
            return
        sc = self.cfg["scrcpy"]
        window = self._screen_rect() if sc.get("rotate_fit") == "screen" else None
        self._game_keyboard = self._keyboard_mode()
        if self.cfg["special"].get("chat_window", True) and self._game_keyboard == "disabled":
            self.append_log("[juego] sin teclado para el chat: instala xdotool para que kb2pad sepa cuando "
                            "el juego tiene el foco")
        self.geo_wid = None
        hud = self.cfg["hud"]
        ver = PT.scrcpy_version(C.tool_path(sc, "scrcpy"))
        cmd = C.build_scrcpy_cmd(sc, window, ver, self._game_keyboard,
                                 print_fps=bool(hud.get("enabled", True) and (
                                     C.hud_field_on(self.cfg, "video_fps")
                                     or (C.hud_field_on(self.cfg, "lsfg") and C.lsfg_active(sc, ver)))))
        env = QProcessEnvironment.systemEnvironment()
        overrides = C.scrcpy_env_overrides(sc, self._game_keyboard, ver)
        for k, v in overrides.items():
            env.insert(k, v)
        self._lsfg_mult = None
        if sc.get("lsfg") and not IS_WINDOWS:
            dll, install = C.find_lsfg_dll() if C.lsfg_active(sc, ver) else (None, None)
            if C.lsfg_active(sc, ver) and not dll:
                # sin el dll lsfg-vk tumba a scrcpy: mejor abrirlo sin generacion de cuadros y avisar
                env.remove("LSFGVK_ENV")
                env.insert("DISABLE_LSFGVK", "1")
                if not C.filters_active(sc, ver):
                    cmd = [t for t in cmd if t != "--render-driver=vulkan"]
                self.append_log("[juego] generacion de cuadros apagada: no encontre lsfg-vk.dll. " + (
                    f"Lossless Scaling esta en {install} pero sin la beta: en Steam ve a Propiedades → Betas "
                    "y elige \"lsfg-vk\"." if install else
                    "Instala Lossless Scaling en Steam y elige la beta \"lsfg-vk\" (Propiedades → Betas)."))
            elif C.lsfg_active(sc, ver):
                self._lsfg_mult = int(overrides.get("LSFGVK_MULTIPLIER") or 2)
                self.append_log(f"[juego] generacion de cuadros: x{overrides.get('LSFGVK_MULTIPLIER')} con lsfg-vk "
                                f"(flow {overrides.get('LSFGVK_FLOW_SCALE')}"
                                + (", rendimiento" if sc.get("lsfg_performance") else "") + ")")
            else:
                self.append_log("[juego] generacion de cuadros apagada: necesita scrcpy 4.0 o mas nuevo")
        if IS_WINDOWS:
            for n in C.reshade_apply(sc):
                self.append_log(f"[filtros] {n}")
        elif "DISABLE_VKBASALT" in overrides:
            env.remove("ENABLE_VKBASALT")            # los filtros los decide la pestaña, no el entorno
        elif C.filters_active(sc, ver):
            conf, notes = C.write_vkbasalt_config(sc)
            for n in notes:
                self.append_log(f"[filtros] {n}")
            if conf:
                fx = C.filter_effects(sc, vibrance="sin color" not in " ".join(notes))
                self.append_log(f"[filtros] {' + '.join(fx)} (tecla {sc.get('filter_toggle_key', 'End')} "
                                "para comparar)")
            else:
                env.remove("ENABLE_VKBASALT")
                env.remove("VKBASALT_CONFIG_FILE")
                env.insert("DISABLE_VKBASALT", "1")
                if not C.lsfg_active(sc, ver):
                    cmd = [t for t in cmd if t != "--render-driver=vulkan"]
        elif sc.get("filters") and not IS_WINDOWS:
            self.append_log("[filtros] apagados: necesitan scrcpy 4.0 o mas nuevo")
        self._vkb_err = False
        self.game.setProcessEnvironment(env)
        self.append_log("[juego] " + " ".join(cmd))
        self._game_gen += 1
        if "--print-fps" in cmd and not IS_WINDOWS and shutil.which("stdbuf"):
            # scrcpy escribe sus mensajes sin vaciar el bufer: por tuberia los FPS saldrian cada ~5 min
            cmd = ["stdbuf", "-oL", *cmd]
        self.game.start(cmd[0], cmd[1:])
        self.update_status()

    def _screen_rect(self, geo=None):
        """Rectangulo de la pantalla donde esta la ventana (o donde se configuro)."""
        scr = None
        if geo:
            x, y, w, h = geo
            scr = QGuiApplication.screenAt(QPoint(x + w // 2, y + h // 2))
        g = (scr or self._game_screen()).geometry()
        return g.x(), g.y(), g.width(), g.height()

    def _touch_link(self, on=True):
        """Toques en pantalla: el motor se conecta al celular cuando el control y el juego estan abiertos
        (asi adb ya corre como tu usuario aunque el motor use pkexec)."""
        if self.engine_running() and (not on or self.game_running()):
            self.engine.write(b"touch on\n" if on else b"touch off\n")
        self._vision_sync()

    # ---------- reconocer iconos (botones tactiles)
    def _vision_send(self, line):
        if self.engine_running():
            self.engine.write(line.encode() + b"\n")

    def _vision_wid(self):
        """Ventana de scrcpy (se busca a lo mucho una vez por segundo)."""
        if not self.game_running():
            return None
        now = time.monotonic()
        if self.geo_wid is None and now - self._vision_find_t > 1.0:
            self._vision_find_t = now
            self.geo_wid = self._find_game_window()
        return self.geo_wid

    def _vision_sync(self):
        """Arranca/para la revision de iconos segun la config guardada, el control y el juego."""
        if not hasattr(self, "vision"):
            return
        self.vision.stop()
        self.vision.configure(copy.deepcopy(self.cfg))
        if self.engine_running() and self.game_running():
            self.vision.start()

    def _vision_score(self, pos, side, tpls, aspect):
        if not self.game_running():
            return None
        return self.vision.score_at(pos, side, tpls, aspect)

    def _on_game_started(self):
        sc = self.cfg["scrcpy"]
        QTimer.singleShot(1500, self._touch_link)
        self._thermal_start()
        self._apply_hud_state()
        QTimer.singleShot(2500, self._device_info_poll)
        if int(sc.get("game_fps") or 0):
            QTimer.singleShot(6000, self._apply_game_fps)     # el juego ya tiene el foco
        if sc.get("rotate_fit", "screen") == "off":
            return
        missing = PT.window_tool_missing()
        if missing:
            self.append_log(f"[juego] para acomodar la ventana al girar {missing}")
            return
        self.geo_wid = None
        self.geo_misses = 0
        self.geo_fails = 0
        QTimer.singleShot(1200, self.geo_timer.start)

    def _find_game_window(self):
        pid = self.game.processId()
        return PT.find_window(pid) if pid else None

    def _fit_tick(self):
        """Cada vez que la ventana pasa a horizontal (abriste el juego, volviste del menu del cel...)
        la acomoda: toda la pantalla o la posicion fija. En vertical no se toca."""
        if not self.game_running():
            self.geo_timer.stop()
            return
        sc = self.cfg["scrcpy"]
        mode = sc.get("rotate_fit", "screen")
        if mode == "off":
            return
        if self.geo_wid is None:
            self.geo_wid = self._find_game_window()
            if self.geo_wid is None:
                self.geo_misses += 1
                if self.geo_misses == 12:
                    self.append_log("[juego] no encontre la ventana de scrcpy para acomodarla" + ("" if IS_WINDOWS
                                    else " (xdotool solo ve ventanas X11; activa 'Forzar X11' en la pestaña Juego)"))
                return
        geo = PT.window_geometry(self.geo_wid)
        if geo is None:
            self.geo_wid = None
            return
        x, y, w, h = geo
        if w <= h:
            self.geo_fails = 0                      # en vertical (menus del cel): no se toca
            return
        if mode == "fixed":
            tx, ty, tw, th = int(sc["x"]), int(sc["y"]), int(sc["width"]), int(sc["height"])
        else:
            tx, ty, tw, th = self._screen_rect(geo)
        if max(abs(x - tx), abs(y - ty), abs(w - tw), abs(h - th)) <= 2:
            self.geo_fails = 0
            return
        if self.geo_fails >= 4:
            return                                  # no acepta ese tamaño: no insistir hasta el proximo giro
        self.geo_fails += 1
        PT.set_window_geometry(self.geo_wid, tx, ty, tw, th)
        if self.geo_fails == 1:
            self.append_log(f"[juego] ventana ajustada a {tw}x{th} en {tx},{ty}")
        elif self.geo_fails == 4:
            self.append_log(f"[juego] la ventana no acepta {tw}x{th} (se queda {w}x{h})")

    # ---------- chat / escudo del teclado ----------
    def _keyboard_mode(self):
        """Teclado de la ventana de scrcpy. En Linux el escudo necesita xdotool (saber si el juego tiene el foco)."""
        return C.scrcpy_keyboard(self.cfg["special"], IS_WINDOWS or PT.window_tool_missing() is None)

    def _focus_tick(self):
        """Linux: avisa al control si la ventana del juego tiene el foco, para que solo ahi se
        trague las teclas (en otras ventanas escribes normal)."""
        focused = False
        if self.engine_running() and self.game_running() and self._game_keyboard != "disabled":
            if self.geo_wid is None:
                self.geo_wid = self._find_game_window()
            focused = self.geo_wid is not None and PT.active_window() == str(self.geo_wid)
        if focused != self._game_focused:
            self._game_focused = focused
            if self.engine_running():
                self.engine.write(b"focus on\n" if focused else b"focus off\n")

    def open_keyboard_settings(self):
        """Ajustes > Teclado fisico en el celular (para elegir el idioma del teclado 'scrcpy')."""
        sc = self.collect()["scrcpy"]
        if not C.tool_exists(sc, "adb"):
            QMessageBox.warning(self, "adb", "No encontre adb.")
            return
        if not self.game_running() or self._game_keyboard != "uhid":
            QMessageBox.information(self, "Teclado", "El teclado 'scrcpy' solo aparece en el celular mientras la "
                                    "ventana del juego esta abierta con 'Teclado fisico'. Abre el juego y vuelve "
                                    "a pulsar este boton.")
            return
        PT.spawn(PT.adb_cmd(C.tool_path(sc, "adb"), C.effective_serial(sc), "shell", "am", "start",
                            "-a", "android.settings.HARD_KEYBOARD_SETTINGS"))
        self.append_log("[chat] abriendo Ajustes > Teclado fisico en el celular: elige 'scrcpy' y el idioma "
                        "de tu teclado (ej. Español (Latinoamerica))")

    # ---------- bandeja ----------
    def _tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.showNormal()
            self.activateWindow()

    def _tray_toggle_hud(self, on):
        self.t_thermal.hud.setChecked(on)
        self.cfg["hud"]["enabled"] = on
        if not self.dirty or self.save(quiet=True):
            pass
        self._apply_hud_state()

    def _notify(self, title, body, danger=False):
        self.append_log(f"[temperatura] {title}: {body}")
        if not self.cfg["thermal"].get("notify", True):
            return
        if self.tray:
            icon = QSystemTrayIcon.MessageIcon.Critical if danger else QSystemTrayIcon.MessageIcon.Warning
            self.tray.showMessage(title, body, icon, 20000 if danger else 12000)
        elif danger:
            box = QMessageBox(QMessageBox.Icon.Critical, title, body, QMessageBox.StandardButton.Ok, self)
            box.setModal(False)
            box.show()

    # ---------- temperatura ----------
    def _thermal_start(self):
        th = self.cfg["thermal"]
        if not th.get("enabled", True):
            return
        if not self.thermal_timer.isActive():
            self._thermal_info, self._thermal_level, self._thermal_reason = None, T.OK, ""
            self._danger_hits, self._danger_done = 0, False
        self.thermal_timer.setInterval(max(2, int(th.get("interval", 5))) * 1000)
        self.thermal_timer.start()
        QTimer.singleShot(1500, self._thermal_poll)

    def _thermal_stop(self):
        self.thermal_timer.stop()
        self._thermal_info, self._thermal_level, self._thermal_reason = None, T.OK, ""
        self._update_thermal_ui()

    def _thermal_poll(self):
        if self.thermal_proc.state() != QProcess.ProcessState.NotRunning or not self.game_running():
            return
        sc = self.cfg["scrcpy"]
        if not C.tool_exists(sc, "adb"):
            return
        cmd = PT.adb_cmd(C.tool_path(sc, "adb"), C.effective_serial(sc), "shell", T.SHELL_CMD)
        self.thermal_proc.start(cmd[0], cmd[1:])

    def _thermal_done(self, *_):
        out = bytes(self.thermal_proc.readAllStandardOutput()).decode(errors="replace")
        info = T.parse(out)
        if not info["temps"] and info["status"] is None:
            return
        th = self.cfg["thermal"]
        prev = self._thermal_level
        level, reason = T.classify(info, float(th.get("warn", 42)), float(th.get("critical", 46)),
                                   float(th.get("danger", 50)), prev)
        self._thermal_info, self._thermal_level, self._thermal_reason = info, level, reason
        if level >= T.CRITICAL and prev < T.CRITICAL and time.monotonic() - self._last_crit_notify > 600:
            self._last_crit_notify = time.monotonic()
            if level == T.CRITICAL:
                cool = self.cfg["special"].get("cool_toggle")
                self._notify("Celular caliente", f"{reason}. " + (f"Alt + {C.input_label(cool)} pone el perfil "
                             "Enfriar; " if cool else "") + "tambien ayuda bajar los FPS del juego o dejar descansar "
                             "el celular.")
        if level == T.DANGER:
            self._danger_hits += 1
        else:
            self._danger_hits = 0
            if level < T.CRITICAL:
                self._danger_done = False
        if level == T.DANGER and self._danger_hits >= 2 and not self._danger_done:
            self._danger_action(reason)
        self._update_thermal_ui()

    def _danger_action(self, reason):
        self._danger_done = True
        th, sc = self.cfg["thermal"], self.cfg["scrcpy"]
        act = th.get("danger_action", "stream")
        body = f"{reason}."
        if act in ("stream", "stream_game") and self.game_running():
            self._restart_video = False
            self.game.terminate()
            body += " Cerre la transmision"
            if act == "stream_game" and sc.get("package") and C.tool_exists(sc, "adb"):
                PT.spawn(PT.adb_cmd(C.tool_path(sc, "adb"), C.effective_serial(sc), "shell", "am", "force-stop",
                                    sc["package"]))
                body += " y el juego"
            body += ". Deja que el celular se enfrie antes de seguir."
        else:
            body += " Deja descansar el celular o baja los FPS del juego."
        self._notify("PELIGRO: el celular esta muy caliente", body, danger=True)

    def _update_thermal_ui(self):
        info, level = self._thermal_info, self._thermal_level
        colors = ["#3c9a3c", "#c9a227", "#e0701c", "#d63a3a"]
        m = T.metric(info) if info else None
        if info:
            text = f"📱 {m[0]:.0f} °C" if m else "📱 ?"
            if info["battery_level"] is not None:
                text += f" · {info['battery_level']}%" + (" ⚡" if info["charging"] else "")
            self.lbl_phone.setText(text)
            self.lbl_phone.setStyleSheet(f"color: {colors[level]}; font-weight: bold;")
            parts = [f"{k} {v:.1f} °C" for k, v in sorted(info["temps"].items())]
            self.t_thermal.reading.setText(", ".join(parts) + f"; estado de Android: {T.status_name(info['status'])}"
                                           + (f"; {T.LEVELS[level]}: {self._thermal_reason}" if level else ""))
        else:
            self.lbl_phone.setText("")
        if self.temp_tray:
            if info and m and self.cfg["thermal"].get("tray_icon", True):
                self.temp_tray.setIcon(icons.temp_icon(m[0], level))
                self.temp_tray.setToolTip(f"Celular {m[0]:.1f} °C ({m[1]})"
                                          + (f" - {T.LEVELS[level]}" if level else ""))
                self.temp_tray.show()
            else:
                self.temp_tray.hide()
        self._update_hud()

    # ---------- HUD ----------
    def _apply_hud_state(self):
        if self.cfg["hud"].get("enabled", True) and self.game_running():
            self.hud.start()
            QTimer.singleShot(800, self._update_hud)
            if C.hud_field_on(self.cfg, "device_fps") and not self.fps_timer.isActive():
                self._dev_fps, self._dev_last_frame, self._flip_prev = None, {}, None
                self._fps_misses = 0
                self.fps_timer.start()
        elif time.monotonic() > self._hud_test_until:
            self.hud.stop()
            self.fps_timer.stop()

    # --- datos del celular para el HUD ---
    def _device_info_poll(self):
        sc = self.cfg["scrcpy"]
        if self.info_proc.state() != QProcess.ProcessState.NotRunning or not C.tool_exists(sc, "adb"):
            return
        cmd = PT.adb_cmd(C.tool_path(sc, "adb"), C.effective_serial(sc), "shell", PI.INFO_CMD)
        self.info_proc.start(cmd[0], cmd[1:])

    def _device_info_done(self, *_):
        out = bytes(self.info_proc.readAllStandardOutput()).decode(errors="replace")
        info = PI.parse_info(out)
        if info["phone"] != "?" or info["gpu"]:
            self._device_info = info
            self.append_log(f"[celular] {info['phone']} · {info['soc']}" + (f" · {info['gpu']}" if info["gpu"] else ""))
            self._update_hud()

    def _fps_poll(self):
        sc = self.cfg["scrcpy"]
        if not self.game_running() or not C.hud_field_on(self.cfg, "device_fps"):
            self.fps_timer.stop()
            return
        if self.fps_proc.state() != QProcess.ProcessState.NotRunning or not C.tool_exists(sc, "adb"):
            return
        cmd = PT.adb_cmd(C.tool_path(sc, "adb"), C.effective_serial(sc), "shell", PI.FPS_SCRIPT)
        self.fps_proc.start(cmd[0], cmd[1:])

    def _fps_done(self, *_):
        out = bytes(self.fps_proc.readAllStandardOutput()).decode(errors="replace")
        layers, counter, focus = PI.parse_fps(out)
        if focus:
            self._focus_pkg = focus
        now = time.monotonic()
        value = None
        timed = [(name, last, fps) for name, last, fps in layers if last is not None]
        layer = timed[0][0] if timed else (layers[0][0] if layers else "")
        if timed:                                 # tiempos de los frames de las capas del juego
            # la capa que sigue recibiendo frames (al entrar a una caceria la vieja se queda quieta)
            fresh = [(fps, name) for name, last, fps in timed if self._dev_last_frame.get(name) != last]
            self._dev_last_frame = {name: last for name, last, _f in timed}
            value = max(fresh)[0] if fresh else 0
            if fresh:
                layer = max(fresh)[1]
        elif counter is not None:                 # respaldo: frames que dibuja la pantalla
            if self._flip_prev and counter >= self._flip_prev[0] and now > self._flip_prev[1]:
                value = round((counter - self._flip_prev[0]) / (now - self._flip_prev[1]))
            self._flip_prev = (counter, now)
        self._dev_fps = value
        if value is None:
            self._fps_misses += 1
            if self._fps_misses == 3:             # una vez por juego: para saber que da el celular
                focus = re.search(r"FOCUS=(.*)", out)
                self.append_log("[fps] no pude leer los FPS del juego. App con el foco: "
                                f"'{focus.group(1).strip() if focus else '?'}', capa: '{layer or 'no encontrada'}'. "
                                "Salida: " + " ".join(out.split())[:400])
        else:
            self._fps_misses = 0
        self._update_hud()

    # --- armar el HUD ---
    @staticmethod
    def _scale(value, steps):
        """Color segun el valor: steps = [(limite, color), ...] de menor a mayor; el ultimo sin limite."""
        for limit, color in steps:
            if limit is None or value < limit:
                return color
        return steps[-1][1]

    def _hud_rows(self, hv, sample=False):
        th = self.cfg["thermal"]
        warn, crit, danger = float(th.get("warn", 42)), float(th.get("critical", 46)), float(th.get("danger", 50))
        colors = hv.get("status_colors", True)
        theme = C.HUD_THEMES.get(hv.get("theme"), C.HUD_THEMES["oscuro"])
        G, LG, Y, O, R = theme.get("status") or ("#3fbf3f", "#9be36d", "#ffd24d", "#ff9a3c", "#ff5050")

        def col(c):
            return c if colors else "text"

        def temp_c(v):
            return col(self._scale(v, [(warn - 4, G), (warn, LG), (crit, Y), (danger, O), (None, R)]))

        def chip_c(v):
            return col(self._scale(v, [(60, G), (72, LG), (82, Y), (90, O), (None, R)]))

        def fps_c(v):
            return col(G if v >= 55 else LG if v >= 40 else Y if v >= 28 else O if v >= 20 else R)

        info = self._thermal_info
        dev = self._device_info or {}
        dev_fps, vid_fps, skipped = self._dev_fps, self._video_fps, self._fps_skipped
        lsfg = self._lsfg_mult
        if sample:
            lsfg = lsfg or (int(self.cfg["scrcpy"].get("lsfg_multiplier") or 2) if self.cfg["scrcpy"].get("lsfg")
                            else None)
            info = info or {"status": 0, "temps": {"piel": 41.3, "cpu": 71.0, "gpu": 58.0, "bateria": 38.5},
                            "battery_level": 72, "charging": True}
            dev = dev or {"phone": "Tu telefono", "soc": "Snapdragon (ejemplo)", "gpu": "Adreno (ejemplo)"}
            dev_fps = 60 if dev_fps is None else dev_fps
            vid_fps = 59 if vid_fps is None else vid_fps
        rows = []
        if self._thermal_level >= T.CRITICAL:
            cool = self.cfg["special"].get("cool_toggle")
            tip = f"Alt+{C.input_label(cool)} = Enfriar" if cool and C.current_profile(self.cfg["scrcpy"]) != "enfriar" \
                else "baja los FPS del juego"
            rows.append([[f"!! CALIENTE: {tip}", ["#e9edf2", Y, O, R][self._thermal_level]]])
        for key, on in hv.get("fields") or []:
            if not on:
                continue
            if key == "temp":
                m = T.metric(info) if info else None
                row = [["TEMP ", "key"], [f"{m[0]:.1f}°C", temp_c(m[0])] if m else ["--", "key"]]
                if info and info.get("status") is not None:
                    st = info["status"]
                    row.append([f"  {T.status_name(st)}", col([G, LG, Y, O, R, R, R][min(st, 6)]) if st else "key"])
                rows.append(row)
            elif key == "temps":
                if not info:
                    continue
                row = []
                for k, lab, cf in (("cpu", "CPU", chip_c), ("gpu", "GPU", chip_c), ("bateria", "BAT", temp_c)):
                    if k in info["temps"]:
                        row += [[("  " if row else "") + lab + " ", "key"], [f"{info['temps'][k]:.0f}°", cf(info["temps"][k])]]
                if row:
                    rows.append(row)
            elif key == "battery":
                lvl = info.get("battery_level") if info else None
                if lvl is None:
                    continue
                bars, c = ((4, G) if lvl >= 88 else (3, LG) if lvl >= 63 else (2, LG) if lvl >= 38 else
                           (1, O) if lvl >= 13 else (0, R))
                row = [["[" + "█" * bars + " " * (4 - bars) + "]", col(c)], [f" {lvl}%", col(c)]]
                if info.get("charging"):
                    row.append([" ⚡", col(Y)])
                rows.append(row)
            elif key == "device_fps":
                rows.append([["JUEGO ", "key"], [f"{dev_fps} fps", fps_c(dev_fps)] if dev_fps is not None
                             else ["-- fps", "key"]])
            elif key == "video_fps":
                if IS_WINDOWS and not sample:
                    # en Windows scrcpy no vacia su salida por tuberia: los FPS llegarian cada varios minutos
                    rows.append([["VIDEO ", "key"], ["n/d en Windows", "key"]])
                    continue
                row = [["VIDEO ", "key"], [f"{vid_fps} fps", fps_c(vid_fps)] if vid_fps is not None
                       else ["-- fps", "key"]]
                if skipped:
                    row.append([f"  ({skipped} saltados)", col(O)])
                rows.append(row)
            elif key == "lsfg":
                if IS_WINDOWS:
                    continue                      # en Windows lo hace la app de Lossless Scaling (su propio contador)
                if not lsfg:
                    rows.append([["LSFG ", "key"], ["apagado", "key"]])
                    continue
                row = [["LSFG ", "key"], [f"x{lsfg}", col(G)]]
                if vid_fps is not None:
                    # estimado: los cuadros reales que llegan por el multiplicador (lsfg-vk no reporta su conteo)
                    row += [["  → ", "key"], [f"~{vid_fps * lsfg} fps", fps_c(vid_fps * lsfg)]]
                rows.append(row)
            elif key == "soc":
                rows.append([["CHIP ", "key"], [dev.get("soc") or "...", "text"]])
            elif key == "gpu":
                rows.append([["GPU ", "key"], [dev.get("gpu") or "...", "text"]])
            elif key == "phone":
                rows.append([["CEL ", "key"], [dev.get("phone") or "...", "text"]])
            elif key == "profile":
                prof = C.current_profile(self.cfg["scrcpy"])
                mode = ("Chat" if self._chat else self._mode_name or "control") if self._connected else "control detenido"
                rows.append([[C.PROFILES[prof][0] if prof else "Personalizado", "text"], ["  ·  ", "key"],
                             [mode, "text"]])
        return rows

    def _update_hud(self):
        if not self.hud.running():
            return
        testing = time.monotonic() < self._hud_test_until
        if not testing and not (self.cfg["hud"].get("enabled", True) and self.game_running()):
            self.hud.send({"show": False})
            return
        hv = self.t_thermal.hud_values()             # el aspecto sigue a la pestaña (se ve al momento)
        rect = None
        if self.game_running():
            if self.geo_wid is None:
                self.geo_wid = self._find_game_window()
            rect = PT.window_geometry(self.geo_wid) if self.geo_wid else None
        theme = C.HUD_THEMES.get(hv["theme"], C.HUD_THEMES["oscuro"])
        self.hud.send({"show": True, "rows": self._hud_rows(hv, sample=testing), "level": self._thermal_level,
                       "rect": list(rect or self._screen_rect()), "corner": hv["corner"],
                       "layout": hv["layout"], "font_size": hv["font_size"],
                       "theme": {k: theme[k] for k in ("bg", "key", "text", "outline")}})

    def test_hud(self):
        self._hud_test_until = time.monotonic() + 5
        self.hud.start()
        QTimer.singleShot(900, self._update_hud)
        QTimer.singleShot(5200, self._apply_hud_state)

    # ---------- perfiles de video ----------
    def toggle_profile(self):
        sc = self.collect()["scrcpy"]
        a, b = sc.get("profile_a", "calidad"), sc.get("profile_b", "maximo")
        self.switch_profile(b if C.current_profile(sc) == a else a)

    def toggle_cool(self):
        """Alt+E: perfil Enfriar; otra vez, regresa al perfil que tenias."""
        sc = self.collect()["scrcpy"]
        current = C.current_profile(sc)
        if current == "enfriar":
            self.switch_profile(self._before_cool or sc.get("profile_a", "calidad"))
        else:
            self._before_cool = current or None
            self.switch_profile("enfriar")

    def switch_profile(self, target):
        if target in C.PROFILE_RISKY and not SESSION["safety_ok"]:
            self.showNormal()                     # la advertencia sale sobre la app
            self.raise_()
            self.activateWindow()
        if not self.t_scrcpy.apply_profile(target):
            self.append_log("[perfil] cambio cancelado")
            return
        if not self.save(quiet=True):
            return
        self.append_log(f"[perfil] {C.PROFILES[target][0]}" + (" (reabriendo la ventana del juego)"
                                                               if self.game_running() else ""))
        if self.game_running():
            self.restart_video()
        self._apply_game_fps()
        self._update_hud()

    # ---------- limite de FPS del juego (Game Mode de Android) ----------
    def _game_package(self):
        sc = self.cfg["scrcpy"]
        return self._focus_pkg or (sc.get("package") if sc.get("launch_app") else "") or sc.get("package", "")

    def _adb_shell(self, script, timeout=8):
        sc = self.cfg["scrcpy"]
        if not C.tool_exists(sc, "adb"):
            return ""
        return PT.run(PT.adb_cmd(C.tool_path(sc, "adb"), C.effective_serial(sc), "shell", script), timeout=timeout)

    def _apply_game_fps(self):
        """Pone o quita el limite de FPS del juego segun el perfil (game_fps). Android 13+: modo bateria de
        Game Mode con un FPS fijo. Se guarda lo que habia en game_overlay para regresarlo al quitarlo."""
        want = int(self.cfg["scrcpy"].get("game_fps") or 0) if self.game_running() else 0
        if want and not self._game_fps_applied:
            pkg = self._game_package()
            if not re.fullmatch(r"[A-Za-z][\w.]+", pkg or ""):
                self.append_log("[enfriar] no se que juego limitar (abre el juego primero)")
                return
            backup = self._adb_shell(f"device_config get game_overlay {pkg}").strip()
            out = self._adb_shell(f"device_config put game_overlay {pkg} mode=3,fps={want}; "
                                  f"cmd game mode battery {pkg}")
            self._game_fps_applied = (pkg, "" if backup in ("", "null") else backup)
            self.append_log(f"[enfriar] pedi a Android limitar {pkg} a {want} FPS (Game Mode, modo bateria)"
                            + (f": {out.strip()[:200]}" if out.strip() else "")
                            + ". Mira 'JUEGO' en el HUD para ver si el celular lo respeta.")
        elif not want and self._game_fps_applied:
            self._remove_game_fps()

    def _remove_game_fps(self):
        if not self._game_fps_applied:
            return
        pkg, backup = self._game_fps_applied
        self._game_fps_applied = None
        restore = (f"device_config put game_overlay {pkg} '{backup}'" if backup
                   else f"device_config delete game_overlay {pkg}")
        self._adb_shell(f"cmd game mode standard {pkg}; {restore}")
        self.append_log(f"[enfriar] quite el limite de FPS de {pkg}")

    def _kill_game_later(self):
        """Si la ventana no cierra en 3 s, forzarla; solo esa (no una que se abra despues)."""
        gen = self._game_gen
        QTimer.singleShot(3000, lambda: gen == self._game_gen and self.game_running() and self.game.kill())

    def _apply_video_now(self):
        if not self.save(quiet=True):
            return
        if self.game_running():
            self.append_log("[juego] reabriendo la ventana con la config nueva")
            self.restart_video()
        else:
            self.append_log("Guardado: se aplica al abrir el juego")

    def restart_video(self):
        """Reabre la ventana de scrcpy con la config actual (el juego sigue en el celular)."""
        if not self.game_running():
            return
        self._restart_video = True
        self.game.terminate()
        self._kill_game_later()

    def _game_finished(self, *_):
        self.geo_timer.stop()
        self._video_fps = None
        self._lsfg_mult = None
        if self._restart_video:
            self._restart_video = False
            QTimer.singleShot(400, self._launch_scrcpy)
            return
        self._thermal_stop()
        self._touch_link(False)
        self._dev_fps = None
        self._remove_game_fps()
        self._apply_hud_state()

    def start_all(self):
        if not self.engine_running():
            self.start_engine()
            # scrcpy detecta controles conectados despues, pero damos tiempo a que exista
            QTimer.singleShot(1500, self.start_game)
        else:
            self.start_game()

    # ---------- cierre ----------
    def closeEvent(self, ev):
        if self.dirty:
            ans = QMessageBox.question(
                self, "Salir", "Hay cambios sin guardar. ¿Guardar antes de salir?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard |
                QMessageBox.StandardButton.Cancel)
            if ans == QMessageBox.StandardButton.Cancel:
                ev.ignore()
                return
            if ans == QMessageBox.StandardButton.Save and not self.save(quiet=True):
                ev.ignore()
                return
        self._restart_video = False
        self._remove_game_fps()
        self.hud.wanted = False
        if self.hud.running():
            self.hud.proc.kill()
        self.routes.stop()
        if self.temp_tray:
            self.temp_tray.hide()
        if self.game_running():
            self.game.terminate()
            if not self.game.waitForFinished(2000):
                self.game.kill()
        if self.engine_running():
            self.engine.write(b"quit\n")
            self.engine.closeWriteChannel()
            if not self.engine.waitForFinished(2500):
                self.engine.kill()
        self.blanker.close()
        if self.tray:
            self.tray.hide()
        ev.accept()


CRASH_LOG = C.CONFIG_DIR / "error.log"
_crash_file = None


def set_crash_log(on):
    """Modo desarrollo: errores de Python y cierres de golpe (faulthandler: un fallo nativo, p. ej. en
    ctypes, no deja traceback normal) a CONFIG_DIR/error.log."""
    global _crash_file
    import faulthandler
    if on and _crash_file is None:
        try:
            C.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            _crash_file = open(CRASH_LOG, "a", encoding="utf-8", buffering=1)
            _crash_file.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} kb2pad {C.APP_VERSION} =====\n")
            faulthandler.enable(_crash_file, all_threads=True)
        except OSError:
            _crash_file = None
    elif not on and _crash_file is not None:
        faulthandler.disable()
        _crash_file.close()
        _crash_file = None


def _install_crash_log():
    """Siempre: un error de Python no cierra la app (PyQt llama al hook y sigue); sale en el log."""
    import traceback

    def hook(etype, value, tb):
        text = "".join(traceback.format_exception(etype, value, tb))
        sys.__stderr__ and sys.__stderr__.write(text)
        if _crash_file:
            _crash_file.write(text)
        win = next((w for w in QApplication.topLevelWidgets() if isinstance(w, MainWindow)), None)
        if win is not None:
            win.append_log(f"[error] {etype.__name__}: {value}" + (f" (detalle en {CRASH_LOG})" if _crash_file
                                                                   else " (activa error.log en Desarrollo)"))
    sys.excepthook = hook                      # PyQt llama al hook y sigue, en vez de cerrar la app


def main():
    if "--hud" in sys.argv:                    # HUD sobre el juego (proceso aparte)
        import hud
        sys.exit(hud.main(sys.argv[:1]))
    if "--routes" in sys.argv:                 # overlay de rutas (proceso aparte)
        import routes_overlay
        sys.exit(routes_overlay.main(sys.argv[:1]))
    if "--engine" in sys.argv:                 # modo motor (el .exe se lanza a si mismo)
        argv = [a for a in sys.argv[1:] if a != "--engine"]
        if IS_WINDOWS:
            import engine_win
            sys.exit(engine_win.main(argv))
        import engine
        sys.exit(engine.main(argv))

    _install_crash_log()
    app = QApplication(sys.argv)
    app.setApplicationName(C.APP_NAME)
    app.setApplicationVersion(C.APP_VERSION)
    # botones estandar (Si/No, Aceptar/Cancelar) en español
    tr = QTranslator(app)
    if tr.load(QLocale("es"), "qtbase", "_", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(tr)
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    path = Path(args[0]).expanduser() if args else C.CONFIG_PATH
    win = MainWindow(path)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
