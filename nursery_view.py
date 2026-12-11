import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time

from keyring.backends.macOS import Keyring
from PySide6.QtCore import QLocale, QProcess, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QStackedWidget, QVBoxLayout, QWidget)

from avent_account import request_code, verify
from region import COUNTRY_ROUTING

RESOURCES = Path(getattr(sys, "_MEIPASS", Path(__file__).parent / ".build"))
WIDTH, HEIGHT = 640, 360
FRAME_SIZE = WIDTH * HEIGHT * 3
SERVICE = "Nursery View"
ACCOUNT = "Baby Monitor+ session"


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


class Viewer(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Nursery View")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.resize(540, 340)
        self.work = self.config = self.challenge = None
        self.bridge = self.decoder = self.private_dir = None
        self.last_frame = self.frame = None
        self.buffer = bytearray()
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setAccessibleName("Connection status")
        layout = QVBoxLayout(self)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        layout.addWidget(self.status)
        login = QWidget()
        form = QFormLayout(login)
        title = QLabel("<h2>Connect your monitor</h2>")
        form.addRow(title)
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
        watch = QWidget()
        box = QVBoxLayout(watch)
        box.setContentsMargins(0, 0, 0, 0)
        self.picture = QLabel()
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setMinimumSize(180, 100)
        self.picture.setStyleSheet("background: #101316; color: white;")
        from PySide6.QtWidgets import QSizePolicy
        self.picture.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        box.addWidget(self.picture, 1)
        controls = QHBoxLayout()
        self.cameras = QComboBox()
        self.cameras.setAccessibleName("Camera")
        self.cameras.activated.connect(self.connect_camera)
        controls.addWidget(self.cameras, 1)
        for label, fn in [("Reconnect", self.connect_camera), ("Sign out", self.sign_out)]:
            button = QPushButton(label)
            button.clicked.connect(fn)
            controls.addWidget(button)
        box.addLayout(controls)
        self.pages.addWidget(watch)
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.tick)
        self.reset_login()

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
                    self.status.setText("Connected for this session. Keychain could not save it.")

    def load_cameras(self, config):
        self.config = config
        self.cameras.clear()
        for camera in config["cameras"]:
            self.cameras.addItem(camera["camera_name"], camera)
        self.pages.setCurrentIndex(1)
        self.connect_camera()

    def sign_out(self):
        self.stop_stream()
        try:
            vault = Keyring()
            if vault.get_password(SERVICE, ACCOUNT):
                vault.delete_password(SERVICE, ACCOUNT)
        except Exception:
            self.status.setText("Could not remove the saved session from Keychain. Retry Sign out.")
            return
        self.config = None
        self.cameras.clear()
        self.pages.setCurrentIndex(0)
        self.reset_login()

    def connect_camera(self, *_):
        self.stop_stream()
        self.status.setText("Connecting to the camera…")
        self.picture.setText("Waiting for live video")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        camera = dict(self.cameras.currentData(), camera_name="monitor")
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
            return self.disconnected("Camera connection closed. Reconnect or sign in again.")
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
            return self.disconnected("Video stopped. Check the camera and reconnect.")
        if (self.last_frame and now - self.last_frame > 8) or (not self.last_frame and now - self.started > 55):
            self.disconnected("No fresh video received. Check the camera and reconnect.")

    def frames(self):
        if self.sender() is not self.decoder:
            return
        self.buffer.extend(self.decoder.readAllStandardOutput().data())
        count = len(self.buffer) // FRAME_SIZE
        if count:
            end = count * FRAME_SIZE
            pixels = bytes(self.buffer[end - FRAME_SIZE:end])
            del self.buffer[:end]
            self.frame = QPixmap.fromImage(QImage(pixels, WIDTH, HEIGHT, WIDTH * 3, QImage.Format.Format_RGB888))
            self.last_frame = time.monotonic()
            self.status.setText("Live")
            self.paint_frame()

    def paint_frame(self):
        if self.frame:
            self.picture.setPixmap(self.frame.scaled(self.picture.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                     Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.paint_frame()

    def disconnected(self, message):
        self.stop_stream()
        self.picture.setText("Disconnected")
        self.status.setText(message)

    def stop_stream(self):
        self.timer.stop()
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
        self.frame = self.last_frame = None
        self.picture.clear()

    def closeEvent(self, event):
        if self.work and self.work.isRunning():
            self.status.setText("Finishing the account request…")
            event.ignore()
            return
        self.stop_stream()
        event.accept()


if __name__ == "__main__":
    os.umask(0o077)
    app = QApplication(sys.argv)
    app.setApplicationName("Nursery View")
    viewer = Viewer()
    viewer.show()
    QTimer.singleShot(0, viewer.restore)
    sys.exit(app.exec())
