import asyncio
import json
import math
import os
from pathlib import Path
import socket
import sys
import tempfile
import time

from keyring.backends.macOS import Keyring
from PySide6.QtCore import QEvent, QLocale, QPoint, QPointF, QProcess, QRect, QRectF, QSettings, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QActionGroup, QAction, QColor, QCursor, QIcon, QImage, QInputDevice, QKeySequence, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QMenu, QMenuBar, QPushButton, QStackedWidget, QVBoxLayout, QWidget)

from avent_account import read_temperature, request_code, verify
from region import COUNTRY_ROUTING

RESOURCES = Path(getattr(sys, "_MEIPASS", Path(__file__).parent / ".build"))
WIDTH, HEIGHT = 1920, 1080
FRAME_SIZE = WIDTH * HEIGHT * 3
SERVICE = "Nursery View"
ACCOUNT = "Baby Monitor+ session"
MIN_ZOOM, MAX_ZOOM = 1.0, 8.0
RESIZE_MARGIN = 8
DEFAULT_WATCH_SIZE = (540, 304)
DEFAULT_LOGIN_SIZE = (460, 320)
ZOOM_PRESETS = (1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0)


class Work(QThread):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, func, args, parent):
        super().__init__(parent)
        self.func, self.args = func, args

    def run(self):
        try:
            self.done.emit(asyncio.run(self.func(*self.args)))
        except Exception as error:
            if isinstance(error, ValueError):
                self.failed.emit(str(error))
            elif hasattr(error, "code"):
                self.failed.emit(f"Account service returned {error.code}. Check your details and retry.")
            else:
                self.failed.emit("Could not reach the account service. Check the connection and retry.")
        finally:
            self.args = ()


class VideoCanvas(QWidget):
    """Frameless pure-video surface supporting zoom, pan, window move, and edge resize."""

    view_changed = Signal()
    context_menu_requested = Signal(QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._frame = None
        self.temperature_text = ""
        self._placeholder = ""
        self._zoom = 1.0
        self._cx = 0.5
        self._cy = 0.5
        self._mode = None
        self._resize_edges = Qt.Edge(0)
        self._drag_origin_global = QPointF()
        self._drag_last_pos = QPointF()
        self._drag_start_geo = QRect()

    @property
    def zoom(self):
        return self._zoom

    @property
    def center(self):
        return (self._cx, self._cy)

    def set_frame(self, pixmap):
        self._frame = pixmap
        self._placeholder = ""
        self._clamp_pan()
        self.update()

    def clear_frame(self, placeholder=""):
        self._frame = None
        self._placeholder = placeholder
        self.update()

    def set_view(self, zoom, cx, cy):
        self._zoom = max(MIN_ZOOM, min(MAX_ZOOM, float(zoom)))
        if abs(self._zoom - 1.0) < 0.01:
            self._zoom = 1.0
        self._cx = float(cx)
        self._cy = float(cy)
        self._clamp_pan()
        self.update()

    def _metrics(self):
        fw = self._frame.width() if self._frame else WIDTH
        fh = self._frame.height() if self._frame else HEIGHT
        ww = max(1, self.width())
        wh = max(1, self.height())
        base_scale = min(ww / fw, wh / fh)
        scale = base_scale * self._zoom
        return fw, fh, ww, wh, base_scale, scale, fw * scale, fh * scale

    def _clamp_pan(self):
        _, _, ww, wh, _, _, disp_w, disp_h = self._metrics()
        vis_w = ww / disp_w
        vis_h = wh / disp_h
        if vis_w >= 1.0:
            self._cx = 0.5
        else:
            half = vis_w / 2.0
            self._cx = max(half, min(1.0 - half, self._cx))
        if vis_h >= 1.0:
            self._cy = 0.5
        else:
            half = vis_h / 2.0
            self._cy = max(half, min(1.0 - half, self._cy))

    def can_pan(self):
        _, _, ww, wh, _, _, disp_w, disp_h = self._metrics()
        return (disp_w > ww + 0.5) or (disp_h > wh + 0.5)

    def set_zoom(self, new_zoom, anchor=None):
        fw, fh, ww, wh, base_scale, _, disp_w, disp_h = self._metrics()
        new_zoom = max(MIN_ZOOM, min(MAX_ZOOM, float(new_zoom)))
        if abs(new_zoom - 1.0) < 0.01:
            new_zoom = 1.0
        if anchor is None:
            mx, my = ww / 2.0, wh / 2.0
        else:
            mx, my = anchor.x(), anchor.y()
        vx = self._cx + (mx - ww / 2.0) / disp_w
        vy = self._cy + (my - wh / 2.0) / disp_h
        self._zoom = new_zoom
        new_scale = base_scale * self._zoom
        new_disp_w = fw * new_scale
        new_disp_h = fh * new_scale
        self._cx = vx - (mx - ww / 2.0) / new_disp_w
        self._cy = vy - (my - wh / 2.0) / new_disp_h
        self._clamp_pan()
        self._update_cursor(self.mapFromGlobal(QCursor.pos()))
        self.update()
        self.view_changed.emit()

    def zoom_by(self, factor, anchor=None):
        self.set_zoom(self._zoom * factor, anchor)

    def pan_by_pixels(self, dx, dy):
        if not self.can_pan():
            return
        _, _, _, _, _, _, disp_w, disp_h = self._metrics()
        self._cx -= dx / disp_w
        self._cy -= dy / disp_h
        self._clamp_pan()
        self.update()
        self.view_changed.emit()

    def reset_view(self):
        self._zoom = 1.0
        self._cx = 0.5
        self._cy = 0.5
        self._update_cursor(self.mapFromGlobal(QCursor.pos()))
        self.update()
        self.view_changed.emit()

    def _edges_at(self, pos):
        edges = Qt.Edge(0)
        x, y, w, h = pos.x(), pos.y(), self.width(), self.height()
        if x <= RESIZE_MARGIN:
            edges |= Qt.Edge.LeftEdge
        elif x >= w - RESIZE_MARGIN:
            edges |= Qt.Edge.RightEdge
        if y <= RESIZE_MARGIN:
            edges |= Qt.Edge.TopEdge
        elif y >= h - RESIZE_MARGIN:
            edges |= Qt.Edge.BottomEdge
        return edges

    def _update_cursor(self, pos):
        if self._mode in ("pan", "move"):
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        edges = self._edges_at(pos)
        left = bool(edges & Qt.Edge.LeftEdge)
        right = bool(edges & Qt.Edge.RightEdge)
        top = bool(edges & Qt.Edge.TopEdge)
        bottom = bool(edges & Qt.Edge.BottomEdge)
        if (left and top) or (right and bottom):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif (right and top) or (left and bottom):
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        elif left or right:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif top or bottom:
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#000000"))
        if self._frame is not None:
            _, _, ww, wh, _, scale, disp_w, disp_h = self._metrics()
            dx = ww / 2.0 - self._cx * disp_w
            dy = wh / 2.0 - self._cy * disp_h
            target = QRectF(dx, dy, disp_w, disp_h)
            draw_rect = target.intersected(QRectF(0.0, 0.0, float(ww), float(wh)))
            if not draw_rect.isEmpty():
                src = QRectF(
                    (draw_rect.left() - dx) / scale,
                    (draw_rect.top() - dy) / scale,
                    draw_rect.width() / scale,
                    draw_rect.height() / scale,
                )
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                painter.drawPixmap(draw_rect, self._frame, src)
                if self.temperature_text:
                    self.draw_temperature(painter, draw_rect.toAlignedRect())
        elif self._placeholder:
            painter.setPen(QColor("#cccccc"))
            painter.drawText(
                self.rect().adjusted(16, 16, -16, -16),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._placeholder,
            )

    def draw_temperature(self, painter, bounds):
        text = self.temperature_text
        corner = self.temperature_corner
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = painter.font()
        font.setPixelSize(max(12, min(28, bounds.height() // 18)))
        font.setBold(True)
        painter.setFont(font)
        rect = painter.fontMetrics().boundingRect(text).adjusted(-10, -5, 10, 5)
        rect.moveLeft(bounds.x() + (8 if corner.endswith("left") else bounds.width() - rect.width() - 8))
        rect.moveTop(bounds.y() + (8 if corner.startswith("Top") else bounds.height() - rect.height() - 8))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 170))
        painter.drawRoundedRect(rect, 7, 7)
        painter.setPen(Qt.GlobalColor.white)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        pos = event.position()
        edges = self._edges_at(pos)
        mods = event.modifiers()
        # Cmd (ControlModifier on macOS) or Option (AltModifier) always moves the window.
        force_move = bool(mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier))
        win = self.window()
        if edges and not force_move:
            self._mode = "resize"
            self._resize_edges = edges
            self._drag_origin_global = event.globalPosition()
            self._drag_start_geo = win.geometry()
        elif not force_move and self.can_pan():
            self._mode = "pan"
            self._drag_last_pos = pos
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        else:
            self._mode = "move"
            self._drag_origin_global = event.globalPosition()
            self._drag_start_geo = win.geometry()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        event.accept()

    def mouseMoveEvent(self, event):
        if self._mode == "pan":
            delta = event.position() - self._drag_last_pos
            self._drag_last_pos = event.position()
            self.pan_by_pixels(delta.x(), delta.y())
            event.accept()
            return
        if self._mode == "move":
            delta = (event.globalPosition() - self._drag_origin_global).toPoint()
            self.window().move(self._drag_start_geo.topLeft() + delta)
            event.accept()
            return
        if self._mode == "resize":
            win = self.window()
            delta = (event.globalPosition() - self._drag_origin_global).toPoint()
            geo = QRect(self._drag_start_geo)
            min_w = max(160, win.minimumWidth())
            min_h = max(90, win.minimumHeight())
            edges = self._resize_edges
            if edges & Qt.Edge.LeftEdge:
                new_left = min(geo.right() - min_w + 1, geo.left() + delta.x())
                geo.setLeft(new_left)
            if edges & Qt.Edge.RightEdge:
                new_right = max(geo.left() + min_w - 1, geo.right() + delta.x())
                geo.setRight(new_right)
            if edges & Qt.Edge.TopEdge:
                new_top = min(geo.bottom() - min_h + 1, geo.top() + delta.y())
                geo.setTop(new_top)
            if edges & Qt.Edge.BottomEdge:
                new_bottom = max(geo.top() + min_h - 1, geo.bottom() + delta.y())
                geo.setBottom(new_bottom)
            # Hold Shift while dragging a corner to lock to the video aspect ratio.
            horiz = bool(edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge))
            vert = bool(edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge))
            if horiz and vert and (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                aspect = WIDTH / HEIGHT
                target_h = max(min_h, round(geo.width() / aspect))
                if edges & Qt.Edge.TopEdge:
                    geo.setTop(geo.bottom() - target_h + 1)
                else:
                    geo.setBottom(geo.top() + target_h - 1)
            win.setGeometry(geo)
            event.accept()
            return
        self._update_cursor(event.position())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._mode is not None:
            moved_or_resized = self._mode in ("move", "resize")
            self._mode = None
            self._resize_edges = Qt.Edge(0)
            self._update_cursor(event.position())
            if moved_or_resized:
                self.view_changed.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._zoom > 1.0:
                self.reset_view()
            else:
                self.set_zoom(2.0, event.position())
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):
        mods = event.modifiers()
        zoom_mod = bool(mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier))
        is_touchpad = (
            event.device().type() == QInputDevice.DeviceType.TouchPad
            or event.phase() != Qt.ScrollPhase.NoScrollPhase
        )
        if zoom_mod or not is_touchpad:
            dy = event.angleDelta().y()
            if dy == 0:
                dy = event.pixelDelta().y() * 2
            if dy != 0:
                self.zoom_by(1.0015 ** dy, event.position())
            event.accept()
            return
        if self.can_pan():
            pd = event.pixelDelta()
            if not pd.isNull():
                self.pan_by_pixels(pd.x(), pd.y())
            else:
                ad = event.angleDelta()
                self.pan_by_pixels(ad.x() * 0.5, ad.y() * 0.5)
        event.accept()

    def event(self, ev):
        if ev.type() == QEvent.Type.NativeGesture:
            if ev.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                self.zoom_by(math.exp(ev.value()), ev.position())
                ev.accept()
                return True
        return super().event(ev)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_by(1.25)
        elif key in (Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
            self.zoom_by(1.0 / 1.25)
        elif key == Qt.Key.Key_0:
            self.reset_view()
        elif key == Qt.Key.Key_Left:
            self.pan_by_pixels(40, 0)
        elif key == Qt.Key.Key_Right:
            self.pan_by_pixels(-40, 0)
        elif key == Qt.Key.Key_Up:
            self.pan_by_pixels(0, 40)
        elif key == Qt.Key.Key_Down:
            self.pan_by_pixels(0, -40)
        else:
            return super().keyPressEvent(event)
        event.accept()

    def contextMenuEvent(self, event):
        self.context_menu_requested.emit(event.globalPos())
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._clamp_pan()
        self.update()


class Viewer(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Nursery View")
        self.always_on_top = True
        self.frameless_mode = False
        self.settings = QSettings("ee.local", "Nursery View")
        self.always_on_top = self.settings.value("always_on_top", True, type=bool)
        self.setWindowFlags(self._flags_for(frameless=False))
        self.resize(*DEFAULT_LOGIN_SIZE)
        self.work = self.config = self.challenge = None
        self.bridge = self.decoder = self.private_dir = None
        self.last_frame = None
        self.cameras = []
        self.current_camera_index = 0
        self.buffer = bytearray()

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setAccessibleName("Connection status")
        self.root_layout = QVBoxLayout(self)
        self.pages = QStackedWidget()
        self.root_layout.addWidget(self.pages, 1)
        self.root_layout.addWidget(self.status)

        login = QWidget()
        form = QFormLayout(login)
        title = QLabel("<h2>Connect your monitor</h2>")
        header = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(QApplication.windowIcon().pixmap(48, 48))
        header.addWidget(logo)
        header.addWidget(title, 1)
        form.addRow(header)
        form.addRow(QLabel("Sign in with the account you use in Philips Avent Baby Monitor+."))
        self.email, self.password, self.code = QLineEdit(), QLineEdit(), QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.country = QComboBox()
        for iso in sorted(COUNTRY_ROUTING):
            territory = QLocale.codeToTerritory(iso)
            self.country.addItem(f"{QLocale.territoryToString(territory)} ({iso})", iso)
        self.country.setCurrentIndex(max(0, self.country.findData("EE")))
        form.addRow("Email", self.email)
        form.addRow("Password", self.password)
        form.addRow("Account country", self.country)
        self.code.setMaxLength(6)
        form.addRow("Email code", self.code)
        self.code_label = form.labelForField(self.code)
        self.remember = QCheckBox("Keep me signed in using Mac Keychain")
        form.addRow(self.remember)
        self.submit = QPushButton("Send email code")
        self.submit.clicked.connect(self.sign_in)
        self.code.returnPressed.connect(self.sign_in)
        self.password.returnPressed.connect(self.sign_in)
        self.reset = QPushButton("Start over")
        self.reset.clicked.connect(self.reset_login)
        row = QHBoxLayout()
        row.addWidget(self.submit)
        row.addWidget(self.reset)
        form.addRow(row)
        self.pages.addWidget(login)

        self.canvas = VideoCanvas()
        self.canvas.setMinimumSize(160, 90)
        self.canvas.context_menu_requested.connect(self.show_context_menu)
        self.canvas.view_changed.connect(self._schedule_save_state)
        self.pages.addWidget(self.canvas)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(300)
        self._save_timer.timeout.connect(self._save_watch_state)

        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.tick)

        self.temp_settings = QSettings("ee.local.nursery-view", SERVICE)
        self.temperature = self.temperature_job = None
        self.next_temperature = 0
        self._setup_menubar()
        self.update_temperature()
        self.reset_login()

    def update_temperature(self):
        text = ""
        if self.show_temperature.isChecked():
            unit = self.units.checkedAction().text()
            value = self.temperature
            if value is not None and unit == "°F":
                value = value * 1.8 + 32
            text = f"{value:.1f} {unit}" if value is not None else f"— {unit}"
        self.canvas.temperature_text = text
        self.canvas.temperature_corner = self.corner.checkedAction().text()
        self.canvas.update()

    def choice_menu(self, menu, name, choices):
        submenu = menu.addMenu(name)
        group = QActionGroup(submenu)
        selected = self.temp_settings.value(name, choices[0])
        if selected not in choices:
            selected = choices[0]
        for choice in choices:
            action = submenu.addAction(choice)
            action.setCheckable(True)
            group.addAction(action)
            action.setChecked(choice == selected)

        def changed(action):
            self.temp_settings.setValue(name, action.text())
            self.update_temperature()

        group.triggered.connect(changed)
        return group

    def toggle_temperature(self, enabled):
        self.temp_settings.setValue("visible", enabled)
        self.temperature = None
        self.next_temperature = 0
        self.update_temperature()

    def poll_temperature(self, now):
        if (not self.show_temperature.isChecked() or self.temperature_job
                or now < self.next_temperature):
            return
        self.next_temperature = now + 30
        job = Work(read_temperature, (self.config, self.cameras[self.current_camera_index]["camera_id"]), self)
        self.temperature_job = job
        job.done.connect(self.temperature_result)
        job.failed.connect(self.temperature_failed)
        job.finished.connect(job.deleteLater)
        job.start()

    def temperature_failed(self, _message):
        self.temperature_result(None)

    def temperature_result(self, value):
        if self.sender() is self.temperature_job:
            self.temperature_job = None
            self.temperature = value
            self.update_temperature()

    def _flags_for(self, frameless):
        flags = Qt.WindowType.Window
        if self.always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        if frameless:
            flags |= Qt.WindowType.FramelessWindowHint
        return flags

    def _setup_menubar(self):
        # Parentless QMenuBar populates the native macOS menu bar without adding window chrome.
        self.menubar = QMenuBar(None)
        view_menu = self.menubar.addMenu("View")

        menu = view_menu.addMenu("Temperature")
        self.show_temperature = menu.addAction("Show on video")
        self.show_temperature.setCheckable(True)
        self.show_temperature.setChecked(self.temp_settings.value("visible", True, type=bool))
        self.show_temperature.toggled.connect(self.toggle_temperature)
        self.units = self.choice_menu(menu, "Units", ["°C", "°F"])
        self.corner = self.choice_menu(menu, "Position", [
            "Top right", "Top left", "Bottom right", "Bottom left"])

        act_zoom_in = QAction("Zoom In", self)
        act_zoom_in.setShortcuts([QKeySequence.StandardKey.ZoomIn, QKeySequence("Ctrl+=")])
        act_zoom_in.triggered.connect(lambda: self.canvas.zoom_by(1.25))
        view_menu.addAction(act_zoom_in)

        act_zoom_out = QAction("Zoom Out", self)
        act_zoom_out.setShortcut(QKeySequence.StandardKey.ZoomOut)
        act_zoom_out.triggered.connect(lambda: self.canvas.zoom_by(1.0 / 1.25))
        view_menu.addAction(act_zoom_out)

        act_reset_zoom = QAction("Reset Zoom", self)
        act_reset_zoom.setShortcut(QKeySequence("Ctrl+0"))
        act_reset_zoom.triggered.connect(self.canvas.reset_view)
        view_menu.addAction(act_reset_zoom)

        act_fit_aspect = QAction("Fit Window to 16:9", self)
        act_fit_aspect.triggered.connect(self.fit_window_aspect)
        view_menu.addAction(act_fit_aspect)

        view_menu.addSeparator()
        self.act_on_top = QAction("Always on Top", self)
        self.act_on_top.setCheckable(True)
        self.act_on_top.setChecked(self.always_on_top)
        self.act_on_top.toggled.connect(self.set_always_on_top)
        view_menu.addAction(self.act_on_top)

        cam_menu = self.menubar.addMenu("Camera")
        act_reconnect = QAction("Reconnect", self)
        act_reconnect.setShortcut(QKeySequence("Ctrl+R"))
        act_reconnect.triggered.connect(self.reconnect_if_watching)
        cam_menu.addAction(act_reconnect)

        act_sign_out = QAction("Sign Out…", self)
        act_sign_out.triggered.connect(self.sign_out_if_watching)
        cam_menu.addAction(act_sign_out)

    def _apply_window_mode(self, frameless):
        was_visible = self.isVisible()
        self.frameless_mode = frameless
        if frameless:
            self.root_layout.setContentsMargins(0, 0, 0, 0)
            self.root_layout.setSpacing(0)
            self.status.hide()
            self.setMinimumSize(160, 90)
        else:
            self.root_layout.setContentsMargins(12, 12, 12, 12)
            self.root_layout.setSpacing(6)
            self.status.show()
            self.setMinimumSize(360, 260)
        self.setWindowFlags(self._flags_for(frameless))
        if frameless:
            self._restore_watch_state()
        else:
            self.resize(*DEFAULT_LOGIN_SIZE)
        if was_visible:
            self.show()
            self.raise_()
            self.activateWindow()
        if frameless:
            self.canvas.setFocus()

    def _restore_watch_state(self):
        saved_zoom = self.settings.value("watch_zoom", 1.0, type=float)
        saved_cx = self.settings.value("watch_cx", 0.5, type=float)
        saved_cy = self.settings.value("watch_cy", 0.5, type=float)
        self.canvas.set_view(saved_zoom, saved_cx, saved_cy)
        rect = self.settings.value("watch_rect", type=QRect)
        if isinstance(rect, QRect) and rect.isValid() and rect.width() >= 160 and rect.height() >= 90:
            on_screen = any(screen.availableGeometry().intersects(rect) for screen in QApplication.screens())
            if on_screen:
                self.setGeometry(rect)
                return
        self.resize(*DEFAULT_WATCH_SIZE)

    def _schedule_save_state(self):
        if self.frameless_mode:
            self._save_timer.start()

    def _save_watch_state(self):
        if not self.frameless_mode:
            return
        self.settings.setValue("watch_rect", self.geometry())
        self.settings.setValue("watch_zoom", self.canvas.zoom)
        cx, cy = self.canvas.center
        self.settings.setValue("watch_cx", cx)
        self.settings.setValue("watch_cy", cy)
        self.settings.setValue("always_on_top", self.always_on_top)

    def set_always_on_top(self, enabled):
        enabled = bool(enabled)
        if enabled == self.always_on_top:
            return
        self.always_on_top = enabled
        self.act_on_top.setChecked(enabled)
        geo = self.geometry()
        was_visible = self.isVisible()
        self.setWindowFlags(self._flags_for(self.frameless_mode))
        self.setGeometry(geo)
        if was_visible:
            self.show()
            self.raise_()
            self.activateWindow()
        self.settings.setValue("always_on_top", self.always_on_top)

    def fit_window_aspect(self):
        if not self.frameless_mode:
            return
        geo = self.geometry()
        new_h = max(90, round(geo.width() * HEIGHT / WIDTH))
        self.resize(geo.width(), new_h)
        self._schedule_save_state()

    def show_context_menu(self, global_pos):
        menu = QMenu(self)
        zoom_pct = round(self.canvas.zoom * 100)
        header = menu.addAction(f"Zoom: {zoom_pct}%")
        header.setEnabled(False)

        menu.addAction("Zoom In (+)", lambda: self.canvas.zoom_by(1.25))
        menu.addAction("Zoom Out (-)", lambda: self.canvas.zoom_by(1.0 / 1.25))
        act_reset = menu.addAction("Reset Zoom (100%)", self.canvas.reset_view)
        act_reset.setEnabled(self.canvas.zoom > 1.0)

        zoom_sub = menu.addMenu("Set Zoom Level")
        for level in ZOOM_PRESETS:
            act = zoom_sub.addAction(f"{int(level * 100)}%")
            act.setCheckable(True)
            act.setChecked(abs(self.canvas.zoom - level) < 0.05)
            act.triggered.connect(lambda _checked=False, z=level: self.canvas.set_zoom(z))

        menu.addAction("Fit Window to 16:9", self.fit_window_aspect)

        temperature = menu.addMenu("Temperature")
        temperature.addAction(self.show_temperature)
        temperature.addMenu("Units").addActions(self.units.actions())
        temperature.addMenu("Position").addActions(self.corner.actions())

        if len(self.cameras) > 1:
            menu.addSeparator()
            cam_sub = menu.addMenu("Camera")
            for idx, cam in enumerate(self.cameras):
                act = cam_sub.addAction(cam["camera_name"])
                act.setCheckable(True)
                act.setChecked(idx == self.current_camera_index)
                act.triggered.connect(lambda _checked=False, i=idx: self.select_camera(i))

        menu.addSeparator()
        menu.addAction("Reconnect", self.connect_camera)
        act_top = menu.addAction("Always on Top")
        act_top.setCheckable(True)
        act_top.setChecked(self.always_on_top)
        act_top.toggled.connect(self.set_always_on_top)
        menu.addSeparator()
        menu.addAction("Sign Out…", self.sign_out)
        menu.addAction("Quit Nursery View", self.close)
        menu.exec(global_pos)
        menu.deleteLater()

    def reset_login(self):
        self.challenge = None
        self.code.clear()
        for field in (self.code, self.code_label, self.reset):
            field.hide()
        for field in (self.email, self.password, self.country):
            field.setEnabled(True)
        self.submit.setText("Send email code")
        self.status.clear()

    def restore(self):
        try:
            saved = Keyring().get_password(SERVICE, ACCOUNT)
            if saved:
                self.load_cameras(json.loads(saved))
        except Exception:
            self.status.setText("Saved session unavailable. You can sign in again.")

    def sign_in(self):
        if self.work or not self.email.text().strip() or not self.password.text():
            return
        args = (self.email.text().strip(), self.password.text())
        if self.challenge:
            if len(self.code.text()) != 6 or not self.code.text().isdigit():
                self.status.setText("Enter the six-digit code from your email.")
                return
            fn, args = verify, (*args, self.code.text(), self.challenge)
            self.status.setText("Verifying and finding cameras…")
        else:
            fn, args = request_code, (*args, self.country.currentData())
            self.status.setText("Requesting an email code…")
        self.pages.widget(0).setEnabled(False)
        job = Work(fn, args, self)
        self.work = job
        job.done.connect(self.account_result)
        job.failed.connect(self.status.setText)
        job.finished.connect(self.job_finished)
        job.start()

    def job_finished(self):
        self.pages.widget(0).setEnabled(True)
        self.work.deleteLater()
        self.work = None

    def account_result(self, result):
        if isinstance(result, tuple):
            self.challenge = result
            for field in (self.email, self.password, self.country):
                field.setEnabled(False)
            for field in (self.code, self.code_label, self.reset):
                field.show()
            self.submit.setText("Verify and open camera")
            self.status.setText("Check your email for the verification code.")
            QTimer.singleShot(0, self.code.setFocus)
        else:
            self.password.clear()
            self.code.clear()
            self.challenge = None
            self.load_cameras(result)
            if self.remember.isChecked():
                try:
                    Keyring().set_password(SERVICE, ACCOUNT, json.dumps(result))
                except Exception:
                    pass

    def load_cameras(self, config):
        self.config = config
        self.cameras = list(config["cameras"])
        self.current_camera_index = 0
        self.pages.setCurrentIndex(1)
        self._apply_window_mode(frameless=True)
        self.connect_camera()

    def select_camera(self, index):
        if 0 <= index < len(self.cameras) and index != self.current_camera_index:
            self.current_camera_index = index
            self.connect_camera()

    def reconnect_if_watching(self):
        if self.config and self.cameras:
            self.connect_camera()

    def sign_out_if_watching(self):
        if self.config:
            self.sign_out()

    def sign_out(self):
        self._save_watch_state()
        self.stop_stream()
        try:
            vault = Keyring()
            if vault.get_password(SERVICE, ACCOUNT):
                vault.delete_password(SERVICE, ACCOUNT)
        except Exception:
            self.canvas.clear_frame("Could not remove saved session from Keychain.\nRight-click to retry Sign Out.")
            return
        self.config = None
        self.cameras = []
        self.current_camera_index = 0
        self.pages.setCurrentIndex(0)
        self._apply_window_mode(frameless=False)
        self.reset_login()

    def connect_camera(self, *_):
        self.stop_stream()
        self.canvas.clear_frame("Connecting…")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        camera = dict(self.cameras[self.current_camera_index], camera_name="monitor")
        config = dict(self.config, cameras=[camera], bridge_port=self.port)
        self.private_dir = tempfile.TemporaryDirectory(prefix="nursery-view-")
        self.bridge = QProcess(self)
        self.bridge.setWorkingDirectory(self.private_dir.name)
        self.bridge.setStandardErrorFile(os.devnull)
        self.bridge.setStandardOutputFile(os.devnull)
        self.bridge.start(str(RESOURCES / "bridge"), ["addon", "--config", "/dev/stdin",
                          "--bind", "127.0.0.1", "--talkback-mode", "on_demand"])
        self.bridge.write(json.dumps(config).encode())
        self.bridge.closeWriteChannel()
        self.started = time.monotonic()
        self.timer.start()

    def start_decoder(self, input_args):
        self.decoder = QProcess(self)
        self.decoder.setStandardErrorFile(os.devnull)
        self.decoder.readyReadStandardOutput.connect(self.frames)
        self.decoder.start(str(RESOURCES / "video-decoder"), [
            "-nostdin", "-loglevel", "error", *input_args, "-an", "-sn", "-dn",
            "-vf", f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2",
            "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"])

    def tick(self):
        now = time.monotonic()
        stopped = QProcess.ProcessState.NotRunning
        if self.bridge.state() == stopped:
            return self.disconnected("Camera connection closed.\nRight-click to reconnect.")
        if self.decoder is None:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.05):
                    pass
            except OSError:
                pass
            else:
                self.start_decoder(["-rtsp_transport", "tcp", "-timeout", "25000000", "-i",
                                    f"rtsp://127.0.0.1:{self.port}/monitor"])
        if self.decoder and self.decoder.state() == stopped:
            return self.disconnected("Video stopped.\nRight-click to reconnect.")
        if (self.last_frame and now - self.last_frame > 8) or (not self.last_frame and now - self.started > 55):
            return self.disconnected("No fresh video received.\nRight-click to reconnect.")

        if self.last_frame:
            self.poll_temperature(now)

    def frames(self):
        if self.sender() is not self.decoder:
            return
        self.buffer.extend(self.decoder.readAllStandardOutput().data())
        count = len(self.buffer) // FRAME_SIZE
        if count:
            end = count * FRAME_SIZE
            pixels = bytes(self.buffer[end - FRAME_SIZE:end])
            del self.buffer[:end]
            pixmap = QPixmap.fromImage(QImage(pixels, WIDTH, HEIGHT, WIDTH * 3, QImage.Format.Format_RGB888))
            self.last_frame = time.monotonic()
            self.canvas.set_frame(pixmap)

    def disconnected(self, message):
        self.stop_stream()
        self.canvas.clear_frame(message)

    def stop_stream(self):
        self.timer.stop()
        self.temperature = self.temperature_job = None
        self.next_temperature = 0
        self.update_temperature()
        decoder, bridge = self.decoder, self.bridge
        self.decoder = self.bridge = None
        for proc in (decoder, bridge):
            if proc:
                proc.kill()
                proc.waitForFinished(2000)
                proc.deleteLater()
        if self.private_dir:
            self.private_dir.cleanup()
            self.private_dir = None
        self.buffer.clear()
        self.last_frame = None
        self.canvas.clear_frame()

    def closeEvent(self, event):
        if self.work and self.work.isRunning():
            self.status.setText("Finishing the account request…")
            event.ignore()
            return
        self._save_watch_state()
        self.stop_stream()
        for job in self.findChildren(Work):
            job.wait()
        event.accept()


if __name__ == "__main__":
    os.umask(0o077)
    app = QApplication(sys.argv)
    app.setApplicationName("Nursery View")
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "assets" / "nursery-view.png")))
    viewer = Viewer()
    viewer.show()
    QTimer.singleShot(0, viewer.restore)
    sys.exit(app.exec())
