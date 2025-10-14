import sys
import time
import argparse
import numpy as np
import serial
import serial.tools.list_ports
import os
import re
import glob
import html
import json
import zipfile
import zlib
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QFrame, QSplitter, QGraphicsDropShadowEffect, QGraphicsOpacityEffect, QLineEdit, QComboBox, QCheckBox, QPushButton,
    QFileDialog, QScrollArea
)
from PyQt6.QtGui import QFont, QColor, QPalette, QPainter, QDoubleValidator, QIntValidator
from PyQt6.QtCore import (
    Qt, QThread, pyqtSignal, pyqtSlot, QPropertyAnimation, QEasingCurve,
    QSequentialAnimationGroup, QAbstractAnimation, QTimer, QMetaObject, Q_ARG,
    QVariantAnimation, QSettings
)
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas, NavigationToolbar2QT as NavigationToolbar
from matplotlib.figure import Figure
from matplotlib import rcParams

from pathlib import Path

from dataclasses import dataclass, field

from typing import Optional, Deque
from collections import deque

# --- Constants ---
APP_BG = "#1a1d23"
CONTENT_BG = "#21252b"
CARD_BG = "#282c34"
BORDER_COLOR = "#3e4451"
BORDER_LIGHT = "#4b5263"
PRIMARY_TEXT = "#abb2bf"
SECONDARY_TEXT = "#5c6370"
ACCENT_BLUE = "#61afef"
ACCENT_GREEN = "#98c379"
ACCENT_ORANGE = "#e5c07b"
ACCENT_RED = "#e06c75"
ACCENT_PURPLE = "#c678dd"
ACCENT_CYAN = "#56b6c2"

DESKTOP_DIR = Path(os.path.expanduser("~")) / "Desktop"
AUTOSAVE_ROOT = DESKTOP_DIR / "Breathalyzer"
AUTOSAVE_DIR = AUTOSAVE_ROOT / "AutoSave"
LOG_DIR = AUTOSAVE_ROOT / "Logs"
# Ensure matplotlib uses the same modern UI font
rcParams['font.family'] = 'Segoe UI'
rcParams['font.size'] = 9

@dataclass
class DeviceConfig:
    baudrate: int = 1_000_000
    read_timeout: float = 0.1
    expected_words: int = 1800 * 2
    data_chunk_width: int = 5
    scan_interval: float = 0.75
    trigger_interval: float = 1.0
    port_backoff_min: float = 0.3
    port_backoff_max: float = 3.0
    perf_log_interval: float = 10.0

@dataclass
class AutoSaveConfig:
    directory: Path = field(default_factory=lambda: AUTOSAVE_DIR)
    retention_seconds: int = 60 * 60 * 24
    max_files: int = 20
    filename_prefix: str = "breathalyzer_data_"

@dataclass
class PlotConfig:
    max_points: int = 2000
    min_y_pad: float = 0.05

@dataclass
class AppConfig:
    debug_metrics: bool = False
    toasts_enabled: bool = False
    device: DeviceConfig = field(default_factory=DeviceConfig)
    autosave: AutoSaveConfig = field(default_factory=AutoSaveConfig)
    plot: PlotConfig = field(default_factory=PlotConfig)

APP_CONFIG = AppConfig()

# --- Device Communication Thread ---




class DeviceWorker(QThread):
    status_update = pyqtSignal(str, str)
    data_received = pyqtSignal(np.ndarray)
    log_message = pyqtSignal(str, str)
    
    EXPECTED_WORDS = 1800 * 2
    DATA_CHUNK_WIDTH = 5
    READ_TIMEOUT = 2

    def __init__(self, parent=None):
        super().__init__(parent)
        self.running = True
        self.last_log_message = ""
        self.ser = None
        # Remove the old output_file since we'll handle saving in the UI
        self._waiting_logged = False
        self._last_trigger_ts = 0.0

    def run(self):
        last_connected_port = None
        while self.running:
            port = self._auto_detect_port()
            if not port:
                if last_connected_port is not None:
                    self.log_message.emit("Device disconnected", "red")
                    last_connected_port = None
                    if self.ser and self.ser.is_open:
                        self.ser.close()
                        self.ser = None
                self.status_update.emit("Scanning for device...", "orange")
                self.msleep(2000)
                continue

            if last_connected_port != port:
                self.log_message.emit(f"Device found at {port}", "green")
                self.status_update.emit("Initializing device...", "blue")
                last_connected_port = port
                if self.ser and self.ser.is_open:
                    self.ser.close()
                try:
                    self.ser = serial.Serial(
                        port=port,
                        baudrate=1000000,
                        parity=serial.PARITY_NONE,
                        stopbits=serial.STOPBITS_ONE,
                        bytesize=serial.EIGHTBITS,
                        timeout=self.READ_TIMEOUT
                    )
                    self.log_message.emit("Port opened successfully", "info")
                    try:
                        self.ser.reset_input_buffer()
                    except Exception:
                        pass
                    self._waiting_logged = False
                except Exception as e:
                    self.log_message.emit(f"Failed to open port: {e}", "red")
                    self.status_update.emit("Connection error", "red")
                    self.msleep(2000)
                    continue

            try:
                if not self.ser or not self.ser.is_open:
                    continue

                if not self._waiting_logged:
                    self.status_update.emit(" Waiting for button press...", "blue")
                    self.log_message.emit("Sending trigger character...", "info")
                    try:
                        self.ser.write(b',')
                        self.ser.flush()
                    except Exception:
                        pass
                    self._waiting_logged = True
                    self._last_trigger_ts = time.time()

                self.ser.timeout = self.READ_TIMEOUT
                line_bytes = self.ser.readline()
                if not line_bytes:
                    if time.time() - self._last_trigger_ts >= 1.0:
                        try:
                            self.ser.write(b',')
                            self.ser.flush()
                        except Exception:
                            pass
                        self._last_trigger_ts = time.time()
                    continue
                    
                line_str = line_bytes.decode('ascii', errors='ignore').strip()
                self.log_message.emit(f"Received data: {len(line_str)} characters", "info")
                
                if len(line_str) < 10:
                    self.log_message.emit("Data too short, ignoring", "orange")
                    self._waiting_logged = False
                    continue
                
                self.status_update.emit("Processing data...", "purple")
                data = self._parse_serial_data(line_str)
                
                if data is not None and len(data) > 0:
                    self.log_message.emit(f"Successfully parsed {len(data)} data points", "green")
                    self.data_received.emit(np.array(data))
                    self.status_update.emit("Data processed successfully", "green")
                    self._waiting_logged = False
                    self._last_trigger_ts = 0.0
                else:
                    self.log_message.emit("Failed to parse valid data", "red")
                    self.status_update.emit("Data format error", "red")
                    self._waiting_logged = False
                    self._last_trigger_ts = 0.0
                
            except serial.SerialException as e:
                self.log_message.emit(f"Serial error: {e}", "red")
                self.status_update.emit("Device error", "red")
                if self.ser and self.ser.is_open:
                    self.ser.close()
                    self.ser = None
                self.msleep(2000)
            except Exception as e:
                self.log_message.emit(f"Unexpected error: {e}", "red")
                self.status_update.emit("Processing error", "red")
                self.msleep(1000)

    def _parse_serial_data(self, line_str):
        try:
            try:
                first_comma_index = line_str.index(',')
                data_start_index = first_comma_index + 1
                self.log_message.emit(f"First comma at index {first_comma_index}, data starts at {data_start_index}", "debug")
            except ValueError:
                self.log_message.emit("Error: Comma not found in data", "red")
                return None
            
            values = []
            current_index = data_start_index
            str_length = len(line_str)
            
            for _ in range(self.EXPECTED_WORDS):
                end_idx = current_index + self.DATA_CHUNK_WIDTH
                if end_idx > str_length:
                    self.log_message.emit(
                        f"Warning: Ran out of data after {len(values)} values (needed up to index {end_idx-1}, got {str_length})", 
                        "orange"
                    )
                    break
                raw_chunk = line_str[current_index:end_idx]
                word_cleaned = raw_chunk.strip(', \t\n\r')
                try:
                    if word_cleaned:
                        value = float(word_cleaned)
                        values.append(value)
                except ValueError:
                    self.log_message.emit(f"Warning: Could not convert chunk '{raw_chunk}' (cleaned: '{word_cleaned}') to number", "orange")
                current_index = end_idx
                if current_index >= str_length:
                    break
            
            self.log_message.emit(f"Successfully parsed {len(values)} values", "info")
            return values
                
        except Exception as e:
            self.log_message.emit(f"Error parsing data: {str(e)}", "red")
            return None

    def _auto_detect_port(self):
        ports = serial.tools.list_ports.comports()
        for port in ports:
            if (port.vid == 0x1A86 and port.pid == 0x7523) or ("ch340" in port.description.lower()):
                return port.device
        return None

    def stop(self):
        self.running = False
        if hasattr(self, 'ser') and self.ser and self.ser.is_open:
            self.ser.close()
        self.wait()

# --- UI Components ---
class StatusIndicator(QWidget):
    """Perfectly centered, painted circle with glow."""
    def __init__(self):
        super().__init__()
        self._colors = {
            "orange": ACCENT_ORANGE,
            "green":  ACCENT_GREEN,
            "red":    ACCENT_RED,
            "blue":   ACCENT_BLUE,
            "purple": ACCENT_PURPLE,
            "default": SECONDARY_TEXT,
        }
        self._qcolor = QColor(self._colors["default"])  # default
        self.setFixedSize(32, 32)
        self.setMinimumSize(32, 32)
        # transparent background so no weird square behind the dot
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        self._shadow = QGraphicsDropShadowEffect(self)
        self._shadow.setOffset(0, 0)
        self._shadow.setBlurRadius(24)
        self._shadow.setColor(self._qcolor)
        self.setGraphicsEffect(self._shadow)

        self._pulse_up = QPropertyAnimation(self._shadow, b"blurRadius", self)
        self._pulse_up.setStartValue(16)
        self._pulse_up.setEndValue(36)
        self._pulse_up.setDuration(140)
        self._pulse_up.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pulse_down = QPropertyAnimation(self._shadow, b"blurRadius", self)
        self._pulse_down.setStartValue(36)
        self._pulse_down.setEndValue(24)
        self._pulse_down.setDuration(240)
        self._pulse_down.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pulse_group = QSequentialAnimationGroup(self)
        self._pulse_group.addAnimation(self._pulse_up)
        self._pulse_group.addAnimation(self._pulse_down)
        self._pulse_group.setLoopCount(1)

    def set_status(self, color_name: str):
        hex_color = self._colors.get(color_name, self._colors["default"])
        self._qcolor = QColor(hex_color)
        self._shadow.setColor(self._qcolor)
        self.update()
        self._pulse()

    def _pulse(self):
        if self._pulse_group.state() == QAbstractAnimation.State.Running:
            self._pulse_group.stop()
        self._pulse_group.start()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._qcolor)
        d = min(self.width(), self.height()) - 4  # padding so glow isn't clipped
        x = (self.width() - d) // 2
        y = (self.height() - d) // 2
        painter.drawEllipse(x, y, d, d)

class PlotWidget(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.figure = Figure(dpi=100)
        self.canvas = FigureCanvas(self.figure)
        self.toolbar = NavigationToolbar(self.canvas, self)
        self.toolbar.setMovable(False)
        self.toolbar.setStyleSheet(f"""
            QToolBar {{
                background-color: {CARD_BG};
                border: none;
                border-bottom: 1px solid {BORDER_COLOR};
                spacing: 4px;
                padding: 4px;
            }}
            QToolButton {{
                background-color: transparent;
                border: 1px solid transparent;
                border-radius: 4px;
                padding: 4px;
                margin: 2px;
                color: {PRIMARY_TEXT};
            }}
            QToolButton:hover {{
                background-color: {CONTENT_BG};
                border-color: {BORDER_LIGHT};
            }}
            QToolButton:pressed {{
                background-color: {APP_BG};
            }}
        """)
        layout.addWidget(self.toolbar)

        self.ax = self.figure.add_subplot(111)
        self.stylize_ax()
        layout.addWidget(self.canvas)

        self._line = None
        self._smooth_line = None
        self._placeholder = None
        self._plot_config = APP_CONFIG.plot
        self._smooth_window = 25
        self._show_smoothing = False
        self._full_x: Optional[np.ndarray] = None
        self._full_y: Optional[np.ndarray] = None

        self._cursor_label = QLabel("")
        self._cursor_label.setStyleSheet(f"""
            color: {SECONDARY_TEXT};
            font-size: 9pt;
            font-family: 'Consolas', 'Courier New', monospace;
            padding: 4px 8px;
            background-color: {CONTENT_BG};
            border-top: 1px solid {BORDER_COLOR};
        """)
        self._cursor_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._cursor_label.setMinimumHeight(24)
        layout.addWidget(self._cursor_label)

        self.setup_placeholder()
        self._cid_click = self.canvas.mpl_connect('button_press_event', self._on_canvas_click)
        self._cid_move = self.canvas.mpl_connect('motion_notify_event', self._on_canvas_move)

    def stylize_ax(self):
        self.figure.patch.set_facecolor(CARD_BG)
        self.ax.set_facecolor(CONTENT_BG)
        self.ax.spines['top'].set_visible(False)
        self.ax.spines['right'].set_visible(False)
        self.ax.spines['bottom'].set_color(BORDER_LIGHT)
        self.ax.spines['left'].set_color(BORDER_LIGHT)
        self.ax.spines['bottom'].set_linewidth(1.5)
        self.ax.spines['left'].set_linewidth(1.5)
        self.ax.tick_params(axis='x', colors=SECONDARY_TEXT, labelsize=9)
        self.ax.tick_params(axis='y', colors=SECONDARY_TEXT, labelsize=9)
        self.ax.title.set_color(PRIMARY_TEXT)
        self.ax.title.set_fontsize(12)
        self.ax.title.set_fontweight('semibold')
        self.ax.xaxis.label.set_color(SECONDARY_TEXT)
        self.ax.yaxis.label.set_color(SECONDARY_TEXT)
        self.ax.xaxis.label.set_fontsize(10)
        self.ax.yaxis.label.set_fontsize(10)

    def set_smoothing_enabled(self, enabled: bool) -> None:
        self._show_smoothing = enabled
        if not enabled and self._smooth_line is not None:
            self._smooth_line.remove()
            self._smooth_line = None
            self.canvas.draw_idle()

    def _downsample_lttb(self, x: np.ndarray, y: np.ndarray, threshold: int) -> tuple[np.ndarray, np.ndarray]:
        data_len = x.size
        if threshold >= data_len or threshold <= 3:
            return x, y

        sampled_x = np.empty(threshold)
        sampled_y = np.empty(threshold)
        sampled_x[0] = x[0]
        sampled_y[0] = y[0]
        sampled_x[-1] = x[-1]
        sampled_y[-1] = y[-1]

        bucket_size = (data_len - 2) / (threshold - 2)
        a = 0
        for i in range(threshold - 2):
            start = int(np.floor((i + 1) * bucket_size)) + 1
            end = int(np.floor((i + 2) * bucket_size)) + 1
            if end >= data_len:
                end = data_len
            if start >= end:
                start = end - 1
            bucket_slice = slice(start, end)
            bucket_x = x[bucket_slice]
            bucket_y = y[bucket_slice]
            if bucket_x.size == 0:
                bucket_x = np.array([x[start]])
                bucket_y = np.array([y[start]])

            avg_x = float(np.mean(bucket_x))
            avg_y = float(np.mean(bucket_y))

            range_start = int(np.floor(i * bucket_size)) + 1
            range_end = int(np.floor((i + 1) * bucket_size)) + 1
            range_end = min(range_end, data_len - 1)
            if range_start >= range_end:
                range_end = range_start + 1
            range_slice = slice(range_start, range_end)

            ax = x[a]
            ay = y[a]
            vx = x[range_slice]
            vy = y[range_slice]
            area = np.abs((ax - avg_x) * (vy - ay) - (ay - avg_y) * (vx - ax))
            idx = int(np.argmax(area)) + range_start
            sampled_x[i + 1] = x[idx]
            sampled_y[i + 1] = y[idx]
            a = idx

        return sampled_x, sampled_y

    def _on_canvas_click(self, event):
        if event is not None and event.dblclick and event.button == 1:
            if self._full_x is not None and self._full_y is not None and self._full_x.size > 0:
                self.ax.set_xlim(float(self._full_x[0]), float(self._full_x[-1]))
                y_min = float(self._full_y.min())
                y_max = float(self._full_y.max())
                if y_min == y_max:
                    pad = max(abs(y_min) * self._plot_config.min_y_pad, 1.0)
                    y_min -= pad
                    y_max += pad
                else:
                    pad = (y_max - y_min) * self._plot_config.min_y_pad
                    y_min -= pad
                    y_max += pad
                self.ax.set_ylim(y_min, y_max)
                self.canvas.draw_idle()

    def _on_canvas_move(self, event):
        if event is None or event.xdata is None or event.ydata is None:
            self._cursor_label.setText("")
            return
        self._cursor_label.setText(f"x={event.xdata:.1f}  y={event.ydata:.3f}")

    def setup_placeholder(self):
        self.ax.clear()
        self.stylize_ax()
        if self._placeholder is not None:
            self._placeholder.remove()
        self._line = None
        if self._smooth_line is not None:
            self._smooth_line.remove()
            self._smooth_line = None
        self._placeholder = self.ax.text(
            0.5,
            0.5,
            "WAITING FOR DATA",
            ha='center',
            va='center',
            fontsize=16,
            color=SECONDARY_TEXT,
            weight='bold',
        )
        self.canvas.draw_idle()

    def update_plot(self, data):
        arr = np.asarray(data, dtype=float).ravel()
        if arr.size == 0:
            self.setup_placeholder()
            return

        plot_end_index = min(arr.size, 1799 * 2)
        full_y = arr[:plot_end_index]
        full_x = np.arange(plot_end_index, dtype=float)
        self._full_x = full_x
        self._full_y = full_y

        plot_cfg = self._plot_config
        if full_y.size > plot_cfg.max_points:
            x_values, plot_data = self._downsample_lttb(full_x, full_y, plot_cfg.max_points)
        else:
            x_values = full_x
            plot_data = full_y

        if self._placeholder is not None:
            self._placeholder.remove()
            self._placeholder = None

        if self._line is None:
            self.ax.clear()
            self.stylize_ax()
            (self._line,) = self.ax.plot([], [], color=ACCENT_CYAN, linewidth=2.0, alpha=0.9)
            self.ax.set_title("Breathalyzer Signal Output", fontsize=13, pad=12)
            self.ax.set_xlabel("Sample Index", fontsize=10, labelpad=8)
            self.ax.set_ylabel("Signal Value", fontsize=10, labelpad=8)
            self.ax.grid(True, linestyle=':', linewidth=1.0, color=BORDER_COLOR, alpha=0.3)

        self._line.set_data(x_values, plot_data)

        if self._show_smoothing and full_y.size >= self._smooth_window:
            smooth_kernel = np.ones(self._smooth_window, dtype=float) / self._smooth_window
            smooth_full = np.convolve(full_y, smooth_kernel, mode='same')
            if smooth_full.size > plot_cfg.max_points:
                smooth_x, smooth_y = self._downsample_lttb(full_x, smooth_full, plot_cfg.max_points)
            else:
                smooth_x, smooth_y = full_x, smooth_full
            if self._smooth_line is None:
                (self._smooth_line,) = self.ax.plot([], [], color=ACCENT_ORANGE, linewidth=2.5, alpha=0.75)
            self._smooth_line.set_data(smooth_x, smooth_y)
        elif self._smooth_line is not None:
            self._smooth_line.remove()
            self._smooth_line = None

        if full_x.size <= 1:
            self.ax.set_xlim(0, 1)
        else:
            self.ax.set_xlim(float(full_x[0]), float(full_x[-1]))

        y_min = float(full_y.min())
        y_max = float(full_y.max())
        if y_min == y_max:
            pad = max(abs(y_min) * plot_cfg.min_y_pad, 1.0)
            y_min -= pad
            y_max += pad
        else:
            pad = (y_max - y_min) * plot_cfg.min_y_pad
            y_min -= pad
            y_max += pad
        self.ax.set_ylim(y_min, y_max)

        self.canvas.draw_idle()

# --- Main Window ---
class MainWindow(QMainWindow):
    MAX_NOTIFICATIONS = 4
    NON_STACKABLE_LOG_TOKENS = (
        "Logs copied",
        "Logs exported",
        "Diagnostics bundle",
        "File saved:",
        "Smoothing overlay"
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.last_log_message = ""
        self.notifications = []
        self._log_stacks: dict[str, tuple[int, QLabel]] = {}
        self._log_order: list[str] = []
        self._log_history: dict[str, str] = {}
        self._log_count_total = 0
        self._log_window_count = 0
        self._log_window_start = time.time()
        self.settings = QSettings("SEVENSHOP", "BreathalyzerCalibration")
        self._restoring_state = False
        self._toast_label: Optional[QLabel] = None
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._hide_toast)
        self._ui_durations: Deque[float] = deque(maxlen=60)
        self.latest_data: Optional[np.ndarray] = None
        self.auto_saved_file: Optional[Path] = None
        self.auto_save_dir: Path = APP_CONFIG.autosave.directory
        self.save_controls_visible = False
        self._save_panel_anim: Optional[QPropertyAnimation] = None

        # Remember last entered values
        self.last_bac = "0"
        self.last_device_number = "1"
        self.last_save_directory = os.path.join(os.path.expanduser("~"), "Desktop")
        
        self.setWindowTitle("Breathalyzer Calibration Utility")

        # Start compact; expand later when the plot appears
        self.setMinimumHeight(600)
        self.resize(380, 700)

        # --- Main Widget and Layout ---
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QHBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # --- Styling ---
        self.setStyleSheet(f"""
            QMainWindow, QWidget {{ 
                background-color: {APP_BG}; 
                color: {PRIMARY_TEXT}; 
                font-family: 'Segoe UI', sans-serif;
            }}
            QFrame {{ 
                background-color: {CONTENT_BG}; 
                border-radius: 8px; 
            }}
            QLabel {{ 
                color: {PRIMARY_TEXT}; 
            }}
            QSplitter::handle {{ 
                background-color: {BORDER_COLOR};
                width: 1px;
            }}
            QSplitter::handle:hover {{
                background-color: {BORDER_LIGHT};
            }}
            QScrollBar:vertical {{
                background-color: {CONTENT_BG};
                width: 10px;
                border: none;
            }}
            QScrollBar::handle:vertical {{
                background-color: {BORDER_LIGHT};
                border-radius: 5px;
                min-height: 20px;
            }}
            QScrollBar::handle:vertical:hover {{
                background-color: {SECONDARY_TEXT};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            QFrame#statusRow {{
                background-color: {CARD_BG};
                border: 2px solid {BORDER_LIGHT};
                border-radius: 12px;
            }}
        """)

        # --- Left Panel (Status & Logs) ---
        self.left_panel = QFrame()
        self.left_panel.setFixedWidth(380)
        self.left_panel.setStyleSheet(f"background-color: {CONTENT_BG}; border-radius: 0;")
        left_layout = QVBoxLayout(self.left_panel)
        left_layout.setContentsMargins(20, 20, 20, 20)
        left_layout.setSpacing(20)

        title_label = QLabel("System Status")
        title_label.setFont(QFont("Segoe UI", 16, QFont.Weight.Bold))
        title_label.setStyleSheet(f"color: {PRIMARY_TEXT}; letter-spacing: 0.5px;")
        left_layout.addWidget(title_label)

        # status row (badge)
        self.status_frame = QFrame()
        self.status_frame.setObjectName("statusRow")
        status_layout = QHBoxLayout(self.status_frame)
        status_layout.setContentsMargins(20, 16, 20, 16)
        status_layout.setSpacing(16)
        status_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.status_indicator = StatusIndicator()
        self.status_indicator.setFixedSize(40, 40)
        status_layout.addWidget(self.status_indicator, 0, Qt.AlignmentFlag.AlignVCenter)

        status_text_layout = QVBoxLayout()
        status_text_layout.setContentsMargins(0, 0, 0, 0)
        status_text_layout.setSpacing(4)
        status_text_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.status_text = QLabel("Initializing...")
        self.status_text.setFont(QFont("Segoe UI", 13, QFont.Weight.DemiBold))
        self.status_text.setStyleSheet(f"color: {PRIMARY_TEXT}; background-color: transparent;")
        self.status_text.setWordWrap(True)
        self.status_text.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.status_text.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)

        self.status_detail = QLabel("")
        self.status_detail.setFont(QFont("Segoe UI", 10, QFont.Weight.Normal))
        self.status_detail.setStyleSheet(f"color: {SECONDARY_TEXT}; background-color: transparent;")
        self.status_detail.setWordWrap(True)
        self.status_detail.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.status_detail.setVisible(False)

        status_text_layout.addWidget(self.status_text)
        status_text_layout.addWidget(self.status_detail)
        status_layout.addLayout(status_text_layout, 1)
        left_layout.addWidget(self.status_frame)

        left_layout.addStretch(1)

        self.notification_container = QWidget()
        self.notification_layout = QVBoxLayout(self.notification_container)
        self.notification_layout.setContentsMargins(0, 0, 0, 0)
        self.notification_layout.setSpacing(6)
        self.notification_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.notification_container.setMaximumHeight(4 * 42)
        
        # --- Save Controls Panel (initially hidden) ---
        self.save_panel = QFrame()
        self.save_panel.setObjectName("savePanel")
        self.save_panel_effect = QGraphicsOpacityEffect(self.save_panel)
        self.save_panel.setGraphicsEffect(self.save_panel_effect)
        self.save_panel_effect.setOpacity(0.0)
        self._save_panel_anim = None
        self._save_panel_opacity_anim = None
        self.save_panel.setStyleSheet(f"""
            #savePanel {{
                background-color: {CARD_BG};
                border: 1px solid {BORDER_LIGHT};
                border-radius: 10px;
                padding: 18px;
            }}
        """)
        save_layout = QVBoxLayout(self.save_panel)
        save_layout.setContentsMargins(15, 15, 15, 15)
        save_layout.setSpacing(10)
        
        # Remove the SAVE DATA title as requested
        
        # BAC input
        bac_layout = QHBoxLayout()
        bac_label = QLabel("BAC Level:")
        bac_label.setFont(QFont("Segoe UI", 10, QFont.Weight.Medium))
        bac_label.setStyleSheet(f"color: {PRIMARY_TEXT};")
        bac_label.setFixedWidth(90)
        self.bac_input = QLineEdit(self.last_bac)
        self.bac_input.setFont(QFont("Segoe UI", 10))
        self.bac_input.setPlaceholderText("Enter BAC value")
        self.bac_input.setValidator(QIntValidator(1, 9999, self.bac_input))
        self.bac_input.setStyleSheet(f"""
            QLineEdit {{
                background-color: {CONTENT_BG};
                border: 1.5px solid {BORDER_COLOR};
                border-radius: 6px;
                padding: 10px 12px;
                color: {PRIMARY_TEXT};
                min-height: 18px;
            }}
            QLineEdit:focus {{
                border-color: {ACCENT_BLUE};
                background-color: {APP_BG};
            }}
            QLineEdit:hover {{
                border-color: {BORDER_LIGHT};
            }}
        """)
        bac_layout.addWidget(bac_label)
        bac_layout.addWidget(self.bac_input)
        save_layout.addLayout(bac_layout)
        
        # Device number input
        device_layout = QHBoxLayout()
        device_label = QLabel("Device #:")
        device_label.setFont(QFont("Segoe UI", 10, QFont.Weight.Medium))
        device_label.setStyleSheet(f"color: {PRIMARY_TEXT};")
        device_label.setFixedWidth(90)
        self.device_input = QLineEdit(self.last_device_number)
        self.device_input.setFont(QFont("Segoe UI", 10))
        self.device_input.setPlaceholderText("Device number")
        self.device_input.setValidator(QIntValidator(1, 9999, self.device_input))
        self.device_input.setStyleSheet(f"""
            QLineEdit {{
                background-color: {CONTENT_BG};
                border: 1.5px solid {BORDER_COLOR};
                border-radius: 6px;
                padding: 10px 12px;
                color: {PRIMARY_TEXT};
                min-height: 18px;
            }}
            QLineEdit:focus {{
                border-color: {ACCENT_BLUE};
                background-color: {APP_BG};
            }}
            QLineEdit:hover {{
                border-color: {BORDER_LIGHT};
            }}
        """)
        device_layout.addWidget(device_label)
        device_layout.addWidget(self.device_input)
        save_layout.addLayout(device_layout)
        
        # Directory selection
        dir_label = QLabel("Save Directory:")
        dir_label.setFont(QFont("Segoe UI", 10, QFont.Weight.Medium))
        dir_label.setStyleSheet(f"color: {PRIMARY_TEXT};")
        save_layout.addWidget(dir_label)
        
        self.dir_input = QLineEdit(self.last_save_directory)
        self.dir_input.setFont(QFont("Segoe UI", 9))
        self.dir_input.setStyleSheet(f"""
            QLineEdit {{
                background-color: {CONTENT_BG};
                border: 1.5px solid {BORDER_COLOR};
                border-radius: 6px;
                padding: 10px 12px;
                color: {PRIMARY_TEXT};
                min-height: 18px;
                margin-bottom: 8px;
            }}
            QLineEdit:focus {{
                border-color: {ACCENT_BLUE};
                background-color: {APP_BG};
            }}
            QLineEdit:hover {{
                border-color: {BORDER_LIGHT};
            }}
        """)
        save_layout.addWidget(self.dir_input)
        format_layout = QHBoxLayout()
        format_layout.setContentsMargins(0, 0, 0, 0)
        format_layout.setSpacing(12)
        format_label = QLabel("File Format:")
        format_label.setFont(QFont("Segoe UI", 10, QFont.Weight.Medium))
        format_label.setStyleSheet(f"color: {PRIMARY_TEXT};")
        self.format_combo = QComboBox()
        self.format_combo.setFont(QFont("Segoe UI", 10))
        self.format_combo.addItems(["TXT", "CSV", "JSON", "NPY"])
        self.format_combo.setCurrentText("TXT")
        self.format_combo.setStyleSheet(f"""
            QComboBox {{
                background-color: {CONTENT_BG};
                border: 1.5px solid {BORDER_COLOR};
                border-radius: 6px;
                padding: 9px 12px;
                color: {PRIMARY_TEXT};
                min-height: 18px;
            }}
            QComboBox:hover {{
                border-color: {BORDER_LIGHT};
            }}
            QComboBox:focus {{
                border-color: {ACCENT_BLUE};
                background-color: {APP_BG};
            }}
            QComboBox::drop-down {{
                border: none;
                width: 20px;
            }}
            QComboBox::down-arrow {{
                image: none;
                border-left: 4px solid transparent;
                border-right: 4px solid transparent;
                border-top: 6px solid {PRIMARY_TEXT};
                margin-right: 6px;
            }}
            QComboBox QAbstractItemView {{
                background-color: {CARD_BG};
                border: 1px solid {BORDER_LIGHT};
                border-radius: 4px;
                color: {PRIMARY_TEXT};
                selection-background-color: {ACCENT_BLUE};
                padding: 4px;
            }}
        """)
        format_layout.addWidget(format_label)
        format_layout.addWidget(self.format_combo, 1)
        save_layout.addLayout(format_layout)

        smoothing_layout = QHBoxLayout()
        smoothing_layout.setContentsMargins(0, 0, 0, 0)
        smoothing_layout.setSpacing(8)
        self.smoothing_checkbox = QCheckBox("Show smoothing overlay")
        self.smoothing_checkbox.setFont(QFont("Segoe UI", 10))
        self.smoothing_checkbox.setStyleSheet(f"""
            QCheckBox {{
                color: {PRIMARY_TEXT};
                spacing: 8px;
            }}
            QCheckBox::indicator {{
                width: 18px;
                height: 18px;
                border: 1.5px solid {BORDER_COLOR};
                border-radius: 4px;
                background-color: {CONTENT_BG};
            }}
            QCheckBox::indicator:hover {{
                border-color: {BORDER_LIGHT};
            }}
            QCheckBox::indicator:checked {{
                background-color: {ACCENT_BLUE};
                border-color: {ACCENT_BLUE};
            }}
            QCheckBox::indicator:checked:hover {{
                background-color: {ACCENT_CYAN};
                border-color: {ACCENT_CYAN};
            }}
        """)
        self.smoothing_checkbox.stateChanged.connect(self.on_smoothing_toggled)
        smoothing_layout.addWidget(self.smoothing_checkbox)
        smoothing_layout.addStretch(1)
        save_layout.addLayout(smoothing_layout)
        
        # Browse button aligned to the right
        browse_layout = QHBoxLayout()
        browse_layout.addStretch(1)
        self.browse_btn = QPushButton("Browse...")
        self.browse_btn.setFont(QFont("Segoe UI", 10, QFont.Weight.Medium))
        self.browse_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {CONTENT_BG};
                border: 1.5px solid {BORDER_LIGHT};
                border-radius: 6px;
                padding: 8px 16px;
                color: {PRIMARY_TEXT};
            }}
            QPushButton:hover {{
                background-color: {CARD_BG};
                border-color: {ACCENT_BLUE};
                color: {ACCENT_BLUE};
            }}
            QPushButton:pressed {{
                background-color: {APP_BG};
            }}
        """)
        self.browse_btn.clicked.connect(self.browse_directory)
        browse_layout.addWidget(self.browse_btn)
        save_layout.addLayout(browse_layout)
        
        # Save button
        self.save_btn = QPushButton("Save File")
        self.save_btn.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        self.save_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {ACCENT_GREEN};
                border: none;
                border-radius: 8px;
                padding: 14px 20px;
                color: #1a1d23;
                margin-top: 6px;
                min-height: 22px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: {ACCENT_CYAN};
            }}
            QPushButton:pressed {{
                background-color: {ACCENT_BLUE};
            }}
            QPushButton:disabled {{
                background-color: {BORDER_COLOR};
                color: {SECONDARY_TEXT};
            }}
        """)
        self.save_btn.clicked.connect(self.save_user_file)
        self.save_btn.setEnabled(False)
        save_layout.addWidget(self.save_btn)
        
        # Initially hidden and collapsed
        self.save_panel.setVisible(False)
        self.save_panel.setMaximumHeight(0)
        left_layout.addWidget(self.save_panel)
        
        # Add Recent Events header and container at the bottom
        notification_label = QLabel("Recent Events")
        notification_label.setFont(QFont("Segoe UI", 13, QFont.Weight.DemiBold))
        notification_label.setStyleSheet(f"color: {PRIMARY_TEXT}; letter-spacing: 0.3px; margin-top: 10px;")
        left_layout.addWidget(notification_label)
        self.notification_scroll = QScrollArea()
        self.notification_scroll.setWidgetResizable(True)
        self.notification_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.notification_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.notification_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.notification_scroll.setMaximumHeight(4 * 46)
        self.notification_scroll.setWidget(self.notification_container)
        left_layout.addWidget(self.notification_scroll)
        log_btn_layout = QHBoxLayout()
        log_btn_layout.setContentsMargins(0, 0, 0, 0)
        log_btn_layout.setSpacing(10)
        
        button_style = f"""
            QPushButton {{
                background-color: {CONTENT_BG};
                border: 1.5px solid {BORDER_COLOR};
                border-radius: 6px;
                padding: 8px 12px;
                color: {PRIMARY_TEXT};
            }}
            QPushButton:hover {{
                background-color: {CARD_BG};
                border-color: {BORDER_LIGHT};
            }}
            QPushButton:pressed {{
                background-color: {APP_BG};
            }}
        """
        
        self.copy_logs_btn = QPushButton("Copy Logs")
        self.copy_logs_btn.setFont(QFont("Segoe UI", 9, QFont.Weight.Medium))
        self.copy_logs_btn.setStyleSheet(button_style)
        self.copy_logs_btn.clicked.connect(self.copy_logs_to_clipboard)
        
        self.export_logs_btn = QPushButton("Export Logs")
        self.export_logs_btn.setFont(QFont("Segoe UI", 9, QFont.Weight.Medium))
        self.export_logs_btn.setStyleSheet(button_style)
        self.export_logs_btn.clicked.connect(self.export_logs_to_file)
        
        log_btn_layout.addWidget(self.copy_logs_btn)
        log_btn_layout.addWidget(self.export_logs_btn)
        log_btn_layout.addStretch(1)
        left_layout.addLayout(log_btn_layout)

        # --- Right Panel (Plot) ---
        self.right_panel = QFrame()
        self.right_panel.setStyleSheet(f"background-color: {CARD_BG}; border-radius: 0;")
        self.right_panel_effect = QGraphicsOpacityEffect(self.right_panel)
        self.right_panel.setGraphicsEffect(self.right_panel_effect)
        self.right_panel_effect.setOpacity(0.0)
        right_layout = QVBoxLayout(self.right_panel)
        right_layout.setContentsMargins(24, 24, 24, 24)
        self.plot_widget = PlotWidget()
        self.plot_widget.set_smoothing_enabled(False)
        right_layout.addWidget(self.plot_widget)
        # collapsed until data arrives
        self.right_panel.setVisible(False)
        self.right_panel.setMinimumWidth(0)
        self.right_panel.setMaximumWidth(0)
        self.plot_visible = False
        self._plot_anim = None
        self._plot_opacity_anim = None

        # --- Splitter to manage panels ---
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self.left_panel)
        self.splitter.addWidget(self.right_panel)
        # Make the plot side absorb extra width when visible
        self.splitter.setChildrenCollapsible(True)
        self.splitter.setCollapsible(0, False)
        self.splitter.setCollapsible(1, True)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([300, 0])

        # Keep content hugged to the left when plot is hidden
        main_layout.addWidget(self.splitter)
        main_layout.addStretch(1)

        # --- Auto-save preparation ---
        self._prepare_autosave_dir()

        # --- Worker Thread Setup ---
        self.worker = DeviceWorker(self)
        self.worker.status_update.connect(self.update_status)
        self.worker.data_received.connect(self.on_data_received)
        self.worker.log_message.connect(self.add_log)
        self.worker.start()

        self.restore_user_settings()

    def _prepare_autosave_dir(self):
        try:
            self.auto_save_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            self.add_log(f"Auto-save folder unavailable, using Desktop: {exc}", "orange")
            self.auto_save_dir = DESKTOP_DIR
            return
        self._prune_autosave_dir()

    def _prune_autosave_dir(self):
        if self.auto_save_dir == DESKTOP_DIR:
            return

        autosave_cfg = APP_CONFIG.autosave
        try:
            files = sorted(
                self.auto_save_dir.glob(f"{autosave_cfg.filename_prefix}*.txt"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        except Exception as exc:
            self.add_log(f"Auto-save cleanup skipped: {exc}", "orange")
            return

        now = time.time()
        for index, file_path in enumerate(files):
            file_age = now - file_path.stat().st_mtime
            if index < autosave_cfg.max_files and file_age <= autosave_cfg.retention_seconds:
                continue
            try:
                file_path.unlink()
            except Exception:
                self.add_log(f"Could not remove temp file {file_path.name}", "orange")

    
    def browse_directory(self):
        directory = QFileDialog.getExistingDirectory(
            self, "Select Save Directory", self.last_save_directory
        )
        if directory:
            self.dir_input.setText(directory)
            self.last_save_directory = directory
    
    def get_next_test_number(self, bac, device_num, save_dir):
        """Find the next test number for the given BAC and device in the specified directory."""
        try:
            # Pattern to match files: BAC_value-test_number-device_number.txt
            pattern = f"BAC_{bac}-*-{device_num}.txt"
            search_pattern = os.path.join(save_dir, pattern)
            existing_files = glob.glob(search_pattern)
            
            if not existing_files:
                # No existing files, start with test number 1
                return 1
            
            # Extract test numbers from existing files
            test_numbers = []
            filename_pattern = re.compile(rf"BAC_{re.escape(bac)}-(\d+)-{re.escape(device_num)}\.txt$")
            
            for filepath in existing_files:
                filename = os.path.basename(filepath)
                match = filename_pattern.match(filename)
                if match:
                    test_num = int(match.group(1))
                    test_numbers.append(test_num)
            
            if test_numbers:
                # Return the next test number
                return max(test_numbers) + 1
            else:
                # No valid test numbers found, start with 1
                return 1
                
        except Exception as e:
            self.add_log(f"Error finding test number: {e}", "red")
            return 1  # Default to 1 if there's an error
    
    def save_user_file(self):
        bac = self.bac_input.text().strip()
        device_num = self.device_input.text().strip()
        save_dir = self.dir_input.text().strip()
        selected_format = self.format_combo.currentText().upper() if hasattr(self, "format_combo") else "TXT"

        if not bac or not device_num or not save_dir:
            self.add_log("Please fill in all fields before saving", "red")
            return

        if self.latest_data is None or getattr(self.latest_data, "size", 0) == 0:
            self.add_log("No data to save", "red")
            return

        try:
            bac_int = int(bac)
            device_int = int(device_num)
        except ValueError:
            self.add_log("BAC and Device must be integers", "red")
            return

        save_path = Path(save_dir).expanduser()
        try:
            save_path.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            self.add_log(f"Cannot access directory: {exc}", "red")
            return

        self.last_bac = str(bac_int)
        self.last_device_number = str(device_int)
        self.last_save_directory = str(save_path)

        test_number = self.get_next_test_number(self.last_bac, self.last_device_number, str(save_path))
        base_filename = f"BAC_{self.last_bac}-{test_number}-{self.last_device_number}"

        data_array = np.asarray(self.latest_data, dtype=float).ravel()
        timestamp = time.strftime("%Y-%m-%dT%H-%M-%S")

        try:
            if selected_format == "CSV":
                target_path = save_path / f"{base_filename}.csv"
                header = "timestamp,bac,device,index,value"
                lines = [header] + [f"{timestamp},{self.last_bac},{self.last_device_number},{idx},{value}" for idx, value in enumerate(data_array)]
                self._atomic_write_text(target_path, "\n".join(lines) + "\n")
            elif selected_format == "JSON":
                target_path = save_path / f"{base_filename}.json"
                payload = {
                    "timestamp": timestamp,
                    "bac": self.last_bac,
                    "device": self.last_device_number,
                    "sample_count": int(data_array.size),
                    "data": data_array.tolist(),
                }
                self._atomic_write_text(target_path, json.dumps(payload, indent=2))
            elif selected_format == "NPY":
                target_path = save_path / f"{base_filename}.npy"
                temp_path = target_path.with_suffix(target_path.suffix + ".tmp")
                with temp_path.open('wb') as handle:
                    np.save(handle, data_array)
                temp_path.replace(target_path)
            else:
                target_path = save_path / f"{base_filename}.txt"
                content = "\n".join(f"{value}" for value in data_array) + "\n"
                self._atomic_write_text(target_path, content)

            self.add_log(f"File saved: {target_path.name}", "green")
            self.add_log(f"Test #{test_number} for BAC {self.last_bac}, Device {self.last_device_number}", "info")
            self.add_log(f"Location: {target_path.parent}", "info")

            if self.auto_saved_file and self.auto_saved_file.exists():
                try:
                    self.auto_saved_file.unlink()
                except Exception:
                    self.add_log(f"Could not remove temp file {self.auto_saved_file.name}", "orange")
                self.auto_saved_file = None

            if self.auto_save_dir != DESKTOP_DIR:
                self._prune_autosave_dir()
        except Exception as exc:
            self.add_log(f"Error saving file: {exc}", "red")


    def reveal_save_controls(self):
        if self.save_controls_visible:
            return

        self.save_panel.setVisible(True)
        target_height = max(260, self.save_panel.sizeHint().height())
        self.save_panel.setMaximumHeight(0)
        self.save_panel_effect.setOpacity(0.0)

        if not hasattr(self, '_save_panel_anim') or self._save_panel_anim is None:
            anim = QVariantAnimation(self)
            anim.setDuration(420)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(lambda value: self.save_panel.setMaximumHeight(int(value)))
            self._save_panel_anim = anim
        if not hasattr(self, '_save_panel_opacity_anim') or self._save_panel_opacity_anim is None:
            opacity_anim = QPropertyAnimation(self.save_panel_effect, b"opacity", self)
            opacity_anim.setDuration(350)
            opacity_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._save_panel_opacity_anim = opacity_anim

        self._save_panel_anim.stop()
        self._save_panel_anim.setStartValue(0)
        self._save_panel_anim.setEndValue(target_height)
        self._save_panel_anim.start()

        self._save_panel_opacity_anim.stop()
        self._save_panel_opacity_anim.setStartValue(0.0)
        self._save_panel_opacity_anim.setEndValue(1.0)
        self._save_panel_opacity_anim.start()

        self.save_controls_visible = True

    def update_status(self, message, color):
        self.status_indicator.set_status(color)

        primary_text = message
        detail_text = ""
        if "\n" in message:
            primary_text, detail_text = [part.strip() for part in message.split("\n", 1)]
        elif len(message) > 64:
            words = message.split()
            primary_parts = []
            total = 0
            for word in words:
                if total + len(word) + 1 > 48:
                    break
                primary_parts.append(word)
                total += len(word) + 1
            primary_text = " ".join(primary_parts).strip()
            detail_text = message[len(primary_text):].strip()

        self.status_text.setText(primary_text)
        if detail_text:
            self.status_detail.setText(detail_text)
            self.status_detail.setVisible(True)
        else:
            self.status_detail.clear()
            self.status_detail.setVisible(False)

        color_map = {
            "orange": ACCENT_ORANGE, "green": ACCENT_GREEN, "red": ACCENT_RED,
            "blue": ACCENT_BLUE, "purple": ACCENT_PURPLE
        }
        hex_color = color_map.get(color, SECONDARY_TEXT)
        q = QColor(hex_color)

        # soft tinted background + solid border in the status color
        bg_rgba = f"rgba({q.red()},{q.green()},{q.blue()},40)"  # 40/255 alpha
        self.status_frame.setStyleSheet(
            f"#statusRow {{"
            f"background-color: {bg_rgba}; "
            f"border: 1px solid {hex_color}; "
            f"border-radius: 10px; "
            f"}}"
        )
        self._reposition_toast()


    def add_log(self, message, color_name):
        key = f"{color_name}:{message}"
        self._log_count_total += 1
        self.last_log_message = message
        self._log_window_count += 1

        color_map = {
            'orange': ACCENT_ORANGE, 'green': ACCENT_GREEN, 'red': ACCENT_RED,
            'blue': ACCENT_BLUE, 'purple': ACCENT_PURPLE, 'info': SECONDARY_TEXT
        }
        icon_map = {
            'orange': 'WARN',
            'green': 'OK',
            'red': 'ERR',
            'blue': 'INFO',
            'purple': 'INFO',
            'info': 'INFO',
        }
        color = color_map.get(color_name, SECONDARY_TEXT)
        badge = icon_map.get(color_name, 'INFO')
        timestamp = time.strftime('%H:%M:%S')
        escaped_message = html.escape(message)

        stackable = not any(token in message for token in self.NON_STACKABLE_LOG_TOKENS)
        original_key = key
        if key in self._log_stacks and stackable:
            count, label = self._log_stacks[key]
            count += 1
            label.setText(
                f'<span style="color:{SECONDARY_TEXT}; font-size: 9pt;">{timestamp}</span> ' +
                f'<span style="color:{color}; font-weight: 500;">[{badge}]</span> ' +
                f'<span style="color:{PRIMARY_TEXT};">{escaped_message}</span> ' +
                f'<span style="color:{SECONDARY_TEXT}; font-style: italic;">(x{count})</span>'
            )
            self._log_stacks[key] = (count, label)
            self._log_history[key] = f"{timestamp} [{badge}] {message} (x{count})"
        else:
            if not stackable:
                key = f"{original_key}:{time.time()}"
            label = QLabel(
                f'<span style="color:{SECONDARY_TEXT}; font-size: 9pt;">{timestamp}</span> ' +
                f'<span style="color:{color}; font-weight: 500;">[{badge}]</span> ' +
                f'<span style="color:{PRIMARY_TEXT};">{escaped_message}</span>'
            )
            label.setFont(QFont('Segoe UI', 10, QFont.Weight.Normal))
            label.setWordWrap(True)
            label.setStyleSheet(f"""
                padding: 6px 8px;
                background-color: {CONTENT_BG};
                border-radius: 6px;
                border-left: 3px solid {color};
            """)
            self.notification_layout.addWidget(label)
            self.notifications.append(label)
            self._log_stacks[key] = (1, label)
            self._log_order.append(key)
            self._log_history[key] = f"{timestamp} [{badge}] {message}"

            if len(self.notifications) > self.MAX_NOTIFICATIONS:
                oldest = self.notifications.pop(0)
                self.notification_layout.removeWidget(oldest)
                oldest.deleteLater()
                for existing_key, (_, lbl) in list(self._log_stacks.items()):
                    if lbl is oldest:
                        del self._log_stacks[existing_key]
                        if existing_key in self._log_order:
                            self._log_order.remove(existing_key)
                            self._log_history.pop(existing_key, None)
                        break

        now = time.time()
        window_elapsed = now - self._log_window_start
        if APP_CONFIG.debug_metrics and window_elapsed >= 15:
            rate = self._log_window_count / window_elapsed
            self._log_window_start = now
            self._log_window_count = 0
            if APP_CONFIG.toasts_enabled:
                self.show_toast(f"Log rate {rate:.2f}/s (total {self._log_count_total})", ACCENT_BLUE)

        if APP_CONFIG.toasts_enabled and color_name in {'red', 'orange'}:
            self.show_toast(message, color)

    def show_toast(self, message: str, color_hex: str | None) -> None:
        if not message:
            return
        if self._toast_label is None:
            self._toast_label = QLabel(self)
            self._toast_label.setObjectName("toastLabel")
            self._toast_label.setWordWrap(True)
            self._toast_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._toast_label.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self._toast_label.setTextFormat(Qt.TextFormat.RichText)
        style = (
            "background-color: rgba(30, 30, 30, 185);"
            "color: white;"
            "border-radius: 6px;"
            "padding: 8px 16px;"
            "font-size: 10pt;"
            "letter-spacing: 0.4px;"
        )
        self._toast_label.setStyleSheet(style)
        text_html = (
            f'<span style="font-weight:bold;color:{color_hex}">{html.escape(message)}</span>'
            if color_hex
            else html.escape(message)
        )
        self._toast_label.setText(text_html)
        parent = getattr(self, "left_panel", self)
        if self._toast_label.parent() is not parent:
            self._toast_label.setParent(parent)
        max_w = max(160, parent.width() - 32)
        self._toast_label.setMaximumWidth(max_w)
        self._toast_label.adjustSize()
        status_bottom = 0
        if hasattr(self, "status_frame") and self.status_frame is not None:
            status_bottom = self.status_frame.geometry().bottom()
        x_pos = 16
        y_candidate = status_bottom + 16
        y_pos = max(16, min(y_candidate, parent.height() - self._toast_label.height() - 16))
        self._toast_label.move(x_pos, y_pos)
        self._toast_label.raise_()
        self._toast_label.show()
        self._toast_timer.start(2200)

    def _hide_toast(self) -> None:
        if self._toast_label:
            self._toast_label.hide()

    def _reposition_toast(self) -> None:
        if self._toast_label and self._toast_label.isVisible():
            parent = getattr(self, "left_panel", self)
            max_w = max(160, parent.width() - 32)
            self._toast_label.setMaximumWidth(max_w)
            self._toast_label.adjustSize()
            status_bottom = 0
            if hasattr(self, "status_frame") and self.status_frame is not None:
                status_bottom = self.status_frame.geometry().bottom()
            x_pos = 16
            y_candidate = status_bottom + 16
            y_pos = max(16, min(y_candidate, parent.height() - self._toast_label.height() - 16))
            self._toast_label.move(x_pos, y_pos)


    def _atomic_write_text(self, path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_suffix(path.suffix + ".tmp")
        temp_path.write_text(content, encoding="utf-8")
        temp_path.replace(path)

    def _atomic_write_bytes(self, path: Path, payload: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_suffix(path.suffix + ".tmp")
        temp_path.write_bytes(payload)
        temp_path.replace(path)
    def on_smoothing_toggled(self, state: int) -> None:
        enabled = state == Qt.CheckState.Checked
        self.plot_widget.set_smoothing_enabled(enabled)
        if self._restoring_state:
            return
        self.add_log(f"Smoothing overlay {'enabled' if enabled else 'disabled'}", 'info')

    def restore_user_settings(self) -> None:
        self._restoring_state = True
        geometry = self.settings.value('window/geometry', None, type=bytes)
        if geometry:
            self.restoreGeometry(geometry)
        state = self.settings.value('window/state', None, type=bytes)
        if state:
            self.restoreState(state)

        saved_bac = self.settings.value('inputs/bac', self.last_bac)
        saved_device = self.settings.value('inputs/device', self.last_device_number)
        saved_dir = self.settings.value('inputs/directory', self.last_save_directory)
        saved_format = self.settings.value('inputs/format', 'TXT')
        smoothing = bool(int(self.settings.value('plot/smoothing', 0)))

        self.last_bac = str(saved_bac)
        self.last_device_number = str(saved_device)
        self.last_save_directory = str(saved_dir)
        self.bac_input.setText(self.last_bac)
        self.device_input.setText(self.last_device_number)
        self.dir_input.setText(self.last_save_directory)
        if hasattr(self, 'format_combo') and saved_format in ["TXT", "CSV", "JSON", "NPY"]:
            self.format_combo.setCurrentText(saved_format)
        if hasattr(self, 'smoothing_checkbox'):
            self.smoothing_checkbox.setChecked(smoothing)
        self._restoring_state = False

    def save_user_settings(self) -> None:
        self.settings.setValue('window/geometry', self.saveGeometry())
        self.settings.setValue('window/state', self.saveState())
        self.settings.setValue('inputs/bac', self.last_bac)
        self.settings.setValue('inputs/device', self.last_device_number)
        self.settings.setValue('inputs/directory', self.last_save_directory)
        if hasattr(self, 'format_combo'):
            self.settings.setValue('inputs/format', self.format_combo.currentText())
        if hasattr(self, 'smoothing_checkbox'):
            self.settings.setValue('plot/smoothing', int(self.smoothing_checkbox.isChecked()))
        self.settings.sync()

    def copy_logs_to_clipboard(self) -> None:
        if not self._log_order:
            self.add_log('No logs to copy', 'orange')
            return
        clipboard = QApplication.clipboard()
        text = "\n".join(self._log_history[key] for key in self._log_order)
        clipboard.setText(text)
        self.add_log('Logs copied to clipboard', 'blue')

    def export_logs_to_file(self) -> None:
        if not self._log_order:
            self.add_log('No logs to export', 'orange')
            return
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        timestamp = time.strftime('%Y%m%d_%H%M%S')
        target_path = LOG_DIR / f'logs_{timestamp}.txt'
        try:
            content = "\n".join(self._log_history[key] for key in self._log_order) + "\n"
            target_path.write_text(content, encoding='utf-8')
            self.add_log(f'Logs exported: {target_path.name}', 'info')
        except Exception as exc:
            self.add_log(f'Failed to export logs: {exc}', 'red')

    def export_diagnostics_bundle(self) -> None:
        if not self._log_order and (not self.auto_save_dir.exists() or not any(self.auto_save_dir.glob('*'))):
            self.add_log('Nothing to include in diagnostics', 'orange')
            return
        diag_dir = AUTOSAVE_ROOT / 'Diagnostics'
        diag_dir.mkdir(parents=True, exist_ok=True)
        timestamp = time.strftime('%Y%m%d_%H%M%S')
        zip_path = diag_dir / f'diagnostics_{timestamp}.zip'
        try:
            with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                log_content = "\n".join(self._log_history[key] for key in self._log_order) + "\n"
                archive.writestr('logs.txt', log_content)

                prefs = {
                    'last_bac': self.last_bac,
                    'last_device': self.last_device_number,
                    'last_directory': self.last_save_directory,
                    'format': self.format_combo.currentText() if hasattr(self, 'format_combo') else 'TXT',
                    'smoothing': bool(self.smoothing_checkbox.isChecked()) if hasattr(self, 'smoothing_checkbox') else False
                }
                archive.writestr('preferences.json', json.dumps(prefs, indent=2))

                if self.auto_save_dir.exists():
                    autosave_files = sorted(self.auto_save_dir.glob('*'), key=lambda p: p.stat().st_mtime, reverse=True)[:3]
                    for file_path in autosave_files:
                        archive.write(file_path, arcname=f'autosave/{file_path.name}')

                if self.latest_data is not None and getattr(self.latest_data, 'size', 0) > 0:
                    data_array = np.asarray(self.latest_data, dtype=float).ravel()
                    data_lines = ['index,value'] + [f"{idx},{val}" for idx, val in enumerate(data_array)]
                    archive.writestr('latest_data.csv', "\n".join(data_lines) + "\n")

            self.add_log(f'Diagnostics bundle created: {zip_path.name}', 'info')
        except Exception as exc:
            self.add_log(f'Failed to create diagnostics bundle: {exc}', 'red')

    def closeEvent(self, event):
        self.worker.stop()
        super().closeEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reposition_toast()

    def on_data_received(self, data: np.ndarray):
        normalized = np.asarray(data, dtype=float).ravel()
        if normalized.size == 0:
            self.add_log("No data to process", "orange")
            return

        QMetaObject.invokeMethod(
            self,
            "_process_incoming_data",
            Qt.ConnectionType.QueuedConnection,
            Q_ARG(object, normalized),
        )

    @pyqtSlot(object)
    def _process_incoming_data(self, normalized: np.ndarray) -> None:
        start = time.perf_counter()
        self.latest_data = normalized
        self.auto_save_data(normalized)

        if not self.plot_visible:
            self.reveal_plot_panel()
            self.plot_visible = True
        self.plot_widget.update_plot(normalized)

        if not self.save_controls_visible:
            self.reveal_save_controls()

        self.save_btn.setEnabled(True)

        if APP_CONFIG.debug_metrics:
            duration = time.perf_counter() - start
            self._ui_durations.append(duration)
            if APP_CONFIG.toasts_enabled and len(self._ui_durations) == self._ui_durations.maxlen:
                avg = sum(self._ui_durations) / len(self._ui_durations)
                self.show_toast(f"UI refresh {avg * 1000:.1f} ms", ACCENT_GREEN)

    def auto_save_data(self, data: np.ndarray):
        array = np.asarray(data, dtype=float).ravel()
        if array.size == 0:
            return

        autosave_cfg = APP_CONFIG.autosave

        try:
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            suffix = f"{int(time.time() * 1000) % 1000:03d}"
            filename = f"{autosave_cfg.filename_prefix}{timestamp}_{suffix}.txt"

            target_dir = self.auto_save_dir
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
            except Exception:
                target_dir = DESKTOP_DIR

            target_path = target_dir / filename
            content = "\n".join(f"{value}" for value in array) + "\n"
            self._atomic_write_text(target_path, content)

            self.auto_saved_file = target_path
            if target_dir != self.auto_save_dir:
                self.add_log("Auto-save directory unavailable; saved to Desktop instead", "orange")
            self.add_log(f"Data auto-saved: {target_path.name}", "info")

            if target_dir == self.auto_save_dir:
                self._prune_autosave_dir()
        except Exception as exc:
            self.add_log(f"Auto-save failed: {exc}", "red")


    def reveal_plot_panel(self):
        self.right_panel.setVisible(True)

        if self.width() < 900:
            self.resize(900, self.height())

        target_width = max(600, int(self.width() * 0.55))
        total_width = self.left_panel.width() + target_width
        self.right_panel.setMaximumWidth(target_width)
        self.right_panel_effect.setOpacity(0.0)

        if not hasattr(self, '_plot_anim') or self._plot_anim is None:
            anim = QVariantAnimation(self)
            anim.setDuration(480)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            def on_value(value):
                width = int(value)
                self.right_panel.setMaximumWidth(width)
                self.splitter.setSizes([max(300, total_width - width), width])
            anim.valueChanged.connect(on_value)
            self._plot_anim = anim
        if not hasattr(self, '_plot_opacity_anim') or self._plot_opacity_anim is None:
            opacity_anim = QPropertyAnimation(self.right_panel_effect, b"opacity", self)
            opacity_anim.setDuration(400)
            opacity_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._plot_opacity_anim = opacity_anim

        self._plot_anim.stop()
        self._plot_anim.setStartValue(0)
        self._plot_anim.setEndValue(target_width)
        self._plot_anim.start()

        self._plot_opacity_anim.stop()
        self._plot_opacity_anim.setStartValue(0.0)
        self._plot_opacity_anim.setEndValue(1.0)
        self._plot_opacity_anim.start()

# --- Command-line Utilities ---
def parse_args(argv):
    parser = argparse.ArgumentParser(description="Breathalyzer Calibration Utility")
    parser.add_argument("--debug", action="store_true", help="Enable verbose debug metrics")
    parser.add_argument("--autosave-retention", type=int, metavar="SECONDS", help="Keep auto-save files for this many seconds")
    parser.add_argument("--autosave-max-files", type=int, metavar="COUNT", help="Maximum number of auto-save files to retain")
    parser.add_argument("--plot-max-points", type=int, metavar="COUNT", help="Maximum number of data points to render")
    parser.add_argument("--enable-toasts", action="store_true", help="Enable popup toasts")
    return parser.parse_known_args(argv)


def apply_cli_overrides(args):
    if args.debug:
        APP_CONFIG.debug_metrics = True

    if args.enable_toasts:
        APP_CONFIG.toasts_enabled = True

    if args.autosave_retention and args.autosave_retention > 0:
        APP_CONFIG.autosave.retention_seconds = args.autosave_retention
    if args.autosave_max_files and args.autosave_max_files > 0:
        APP_CONFIG.autosave.max_files = args.autosave_max_files
    if args.plot_max_points and args.plot_max_points > 0:
        APP_CONFIG.plot.max_points = args.plot_max_points


# --- Entry Point ---
def main():
    args, qt_args = parse_args(sys.argv[1:])
    apply_cli_overrides(args)

    qt_arguments = [sys.argv[0], *qt_args]
    app = QApplication(qt_arguments)
    app.setStyle("Fusion")
    # Set a modern global font for the entire app
    app.setFont(QFont("Segoe UI", 10))
    window = MainWindow()
    window.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
