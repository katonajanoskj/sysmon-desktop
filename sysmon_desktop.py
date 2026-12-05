#!/usr/bin/env python3
"""
Asztali Rendszerfigyelő (Linux / Xfce / X11)
Folyamatosan mutatja a szálankénti CPU-terhelést, a memória állapotát
(felhasznált / szabad) és a CPU-hőmérsékletet az asztalon, tálcaikonnal.
"""

import argparse
import atexit
import fcntl
import json
import math
import os
import re
import signal
import struct
import subprocess
import sys
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gio", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402
import cairo  # noqa: E402
import psutil  # noqa: E402

# Tálcaikon (AyatanaAppIndicator3 -> AppIndicator3 -> Gtk.StatusIcon fallback)
APP_INDICATOR = None
for _mod_name in ("AyatanaAppIndicator3", "AppIndicator3"):
    try:
        gi.require_version(_mod_name, "0.1")
        APP_INDICATOR = getattr(__import__("gi.repository", fromlist=[_mod_name]), _mod_name)
        break
    except (ValueError, ImportError):
        continue

APP_ID = "sysmon-desktop"
APP_NAME = "Asztali Rendszerfigyelő"
APP_VERSION = "1.0.0"

SHM_DIR = "/dev/shm"
SHM_PREFIX = "sysmon_desktop_bg_"
CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
    APP_ID,
)
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
STATE_FILE = os.path.join(
    os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")),
    "sysmon-desktop-wallpaper-state.json",
)
RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
LOCK_FILE = os.path.join(RUNTIME_DIR, f"{APP_ID}-{os.getuid()}.lock")
USER_AUTOSTART_FILE = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
    "autostart",
    f"{APP_ID}.desktop",
)
SYSTEM_AUTOSTART_FILE = f"/etc/xdg/autostart/{APP_ID}.desktop"


def find_icon_path() -> str | None:
    """Megkeresi a telepített vagy helyi SVG ikont."""
    script_dir = os.path.dirname(os.path.realpath(__file__))
    candidates = [
        f"/usr/share/icons/hicolor/scalable/apps/{APP_ID}.svg",
        os.path.join(script_dir, "assets", f"{APP_ID}.svg"),
        os.path.join(script_dir, f"{APP_ID}.svg"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def load_user_config() -> dict:
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def save_user_config(cfg: dict):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def is_autostart_enabled() -> bool:
    if os.path.isfile(USER_AUTOSTART_FILE):
        try:
            with open(USER_AUTOSTART_FILE, "r", encoding="utf-8") as f:
                content = f.read()
            if re.search(r"^\s*Hidden\s*=\s*true\s*$", content, re.MULTILINE | re.IGNORECASE):
                return False
            if re.search(
                r"^\s*X-GNOME-Autostart-enabled\s*=\s*false\s*$",
                content,
                re.MULTILINE | re.IGNORECASE,
            ):
                return False
            return True
        except OSError:
            return False
    return os.path.isfile(SYSTEM_AUTOSTART_FILE)


def set_autostart_enabled(enabled: bool):
    os.makedirs(os.path.dirname(USER_AUTOSTART_FILE), exist_ok=True)
    exec_cmd = "/usr/bin/sysmon-desktop" if os.path.isfile("/usr/bin/sysmon-desktop") else os.path.realpath(__file__)
    icon_val = APP_ID if os.path.isfile(f"/usr/share/icons/hicolor/scalable/apps/{APP_ID}.svg") else (find_icon_path() or APP_ID)

    if enabled:
        entry = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={APP_NAME}\n"
            "Comment=CPU, RAM és hőmérséklet kijelzés az asztalon\n"
            f"Exec={exec_cmd}\n"
            f"Icon={icon_val}\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n"
            "Hidden=false\n"
        )
        with open(USER_AUTOSTART_FILE, "w", encoding="utf-8") as f:
            f.write(entry)
    else:
        if os.path.isfile(SYSTEM_AUTOSTART_FILE):
            # Felülírjuk a rendszerszintű autostartot XDG szabvány szerint
            entry = (
                "[Desktop Entry]\n"
                "Type=Application\n"
                f"Name={APP_NAME}\n"
                "Hidden=true\n"
                "X-GNOME-Autostart-enabled=false\n"
            )
            with open(USER_AUTOSTART_FILE, "w", encoding="utf-8") as f:
                f.write(entry)
        elif os.path.isfile(USER_AUTOSTART_FILE):
            try:
                os.remove(USER_AUTOSTART_FILE)
            except OSError:
                pass


def acquire_single_instance_lock():
    """Egy példány védelem. Ha már fut, SIGUSR1-gyel váltja a láthatóságot és kilép."""
    lock_fd = open(LOCK_FILE, "a+", encoding="utf-8")
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        try:
            lock_fd.seek(0)
            pid_str = lock_fd.read().strip()
            if pid_str.isdigit():
                os.kill(int(pid_str), signal.SIGUSR1)
        except OSError:
            pass
        lock_fd.close()
        return None

    lock_fd.seek(0)
    lock_fd.truncate()
    lock_fd.write(str(os.getpid()))
    lock_fd.flush()
    return lock_fd


def bytes_to_gib(num_bytes: int) -> str:
    return f"{num_bytes / (1024 ** 3):.2f} GiB"


def get_cpu_short_name() -> str:
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("model name"):
                    name = line.split(":", 1)[1].strip()
                    for token in ("Intel(R)", "Core(TM)", "CPU", "Processor", "(R)", "(TM)"):
                        name = name.replace(token, "")
                    name = " ".join(name.split())
                    return name.split("@")[0].strip()
    except OSError:
        pass
    return "CPU"


def get_cpu_temperatures():
    """Visszaadja a (fő_hőmérséklet, [(címke, érték), ...]) párt."""
    try:
        temps = psutil.sensors_temperatures()
    except Exception:
        return None, []

    if not temps:
        return None, []

    for sensor_key in ("coretemp", "k10temp", "zenpower", "thinkpad", "acpitz"):
        entries = temps.get(sensor_key)
        if not entries:
            continue

        package_temp = None
        cores = []
        for idx, entry in enumerate(entries):
            if entry.current is None or entry.current <= 0:
                continue
            label = (entry.label or "").strip()
            low = label.lower()
            if "package" in low or "tctl" in low or "tdie" in low or low == "cpu":
                package_temp = entry.current
            elif low.startswith("core"):
                core_num = label.split()[-1] if len(label.split()) > 1 else str(idx)
                cores.append((f"Mag {core_num}", entry.current))
            elif sensor_key == "acpitz" and package_temp is None:
                package_temp = entry.current

        if package_temp is None and cores:
            package_temp = max(val for _, val in cores)
        if package_temp is not None:
            return package_temp, cores

    for entries in temps.values():
        for entry in entries:
            if entry.current and entry.current > 0:
                return entry.current, []
    return None, []


def color_for_percent(pct: float, base_rgb=(0.22, 0.74, 0.97)):
    if pct >= 85.0:
        return (0.94, 0.27, 0.27)  # piros
    if pct >= 60.0:
        return (0.96, 0.62, 0.04)  # narancs
    return base_rgb


def color_for_temp(temp_c: float):
    if temp_c >= 82.0:
        return (0.94, 0.27, 0.27)  # piros
    if temp_c >= 68.0:
        return (0.96, 0.62, 0.04)  # narancs
    return (0.20, 0.83, 0.60)      # zöldes-türkiz


def rounded_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float):
    r = min(r, w / 2.0, h / 2.0)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


class SysMonState:
    """Metrikák gyűjtése és a kártya Cairo-rajzolása."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.cpu_name = get_cpu_short_name()
        self.thread_count = psutil.cpu_count(logical=True) or 1

        psutil.cpu_percent(interval=None, percpu=True)
        self.per_cpu = [0.0] * self.thread_count
        self.total_cpu = 0.0
        self.mem_used = 0
        self.mem_avail = 0
        self.mem_total = 0
        self.mem_pct = 0.0
        self.temp_pkg = None
        self.temp_cores = []

        self.card_width = args.width
        self.card_height = self._compute_height()

    def _compute_height(self) -> int:
        header_h = 46
        cpu_h = 26 + self.thread_count * 22 + 12
        temp_h = 68
        mem_h = 92
        padding = 32
        return header_h + cpu_h + temp_h + mem_h + padding

    def refresh(self):
        self.per_cpu = psutil.cpu_percent(interval=None, percpu=True)
        self.total_cpu = sum(self.per_cpu) / len(self.per_cpu) if self.per_cpu else 0.0

        vm = psutil.virtual_memory()
        self.mem_total = vm.total
        self.mem_avail = vm.available
        self.mem_used = max(0, vm.total - vm.available)
        self.mem_pct = vm.percent

        self.temp_pkg, self.temp_cores = get_cpu_temperatures()

    def compute_card_origin(self, area_x: int, area_y: int, area_w: int, area_h: int):
        margin = self.args.margin
        if self.args.x is not None and self.args.y is not None:
            return self.args.x, self.args.y
        if self.args.position == "top-left":
            return area_x + margin, area_y + margin
        if self.args.position == "bottom-left":
            return area_x + margin, area_y + area_h - self.card_height - margin
        if self.args.position == "bottom-right":
            return (
                area_x + area_w - self.card_width - margin,
                area_y + area_h - self.card_height - margin,
            )
        # top-right (alapértelmezett)
        return area_x + area_w - self.card_width - margin, area_y + margin

    def _draw_text(
        self,
        cr: cairo.Context,
        text: str,
        x: float,
        y: float,
        size: float = 11.5,
        color=(0.93, 0.95, 0.98, 1.0),
        bold: bool = False,
        align: str = "left",
        mono: bool = False,
    ):
        family = "DejaVu Sans Mono" if mono else "Sans"
        weight = cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL
        cr.select_font_face(family, cairo.FONT_SLANT_NORMAL, weight)
        cr.set_font_size(size)
        ext = cr.text_extents(text)
        if align == "right":
            x -= ext.width + ext.x_bearing
        elif align == "center":
            x -= (ext.width / 2.0) + ext.x_bearing
        cr.set_source_rgba(*color)
        cr.move_to(x, y)
        cr.show_text(text)

    def _draw_bar(
        self,
        cr: cairo.Context,
        x: float,
        y: float,
        w: float,
        h: float,
        fraction: float,
        fill_rgb,
    ):
        fraction = max(0.0, min(1.0, fraction))
        rounded_rect(cr, x, y, w, h, h / 2.0)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.12)
        cr.fill()

        fill_w = max(h if fraction > 0.01 else 0.0, w * fraction)
        if fill_w > 0:
            rounded_rect(cr, x, y, fill_w, h, h / 2.0)
            cr.set_source_rgba(fill_rgb[0], fill_rgb[1], fill_rgb[2], 0.92)
            cr.fill()

    def _draw_divider(self, cr: cairo.Context, y: float, pad: float, width: float):
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.10)
        cr.set_line_width(1.0)
        cr.move_to(pad, y)
        cr.line_to(width - pad, y)
        cr.stroke()

    def draw_card(self, cr: cairo.Context, offset_x: float = 0.0, offset_y: float = 0.0):
        w = self.card_width
        h = self.card_height
        pad = 18.0
        inner_w = w - 2 * pad

        cr.save()
        cr.translate(offset_x, offset_y)
        cr.set_operator(cairo.OPERATOR_OVER)

        # Áttetsző sötét kártya háttér
        rounded_rect(cr, 1, 1, w - 2, h - 2, 14)
        cr.set_source_rgba(0.07, 0.09, 0.13, self.args.opacity)
        cr.fill_preserve()
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.14)
        cr.set_line_width(1.0)
        cr.stroke()

        # --- FEJLÉC ---
        y = 30.0
        self._draw_text(
            cr, "RENDSZERFIGYELŐ", pad, y, size=11.0, color=(0.58, 0.64, 0.72, 1.0), bold=True
        )
        self._draw_text(
            cr,
            self.cpu_name,
            w - pad,
            y,
            size=10.5,
            color=(0.75, 0.80, 0.88, 0.9),
            align="right",
        )
        y += 12.0
        self._draw_divider(cr, y, pad, w)

        # --- CPU SZÁLANKÉNT ---
        y += 22.0
        self._draw_text(
            cr, "CPU TERHELÉS", pad, y, size=10.5, color=(0.65, 0.72, 0.82, 1.0), bold=True
        )
        total_rgb = color_for_percent(self.total_cpu)
        self._draw_text(
            cr,
            f"Össz: {self.total_cpu:4.1f}%",
            w - pad,
            y,
            size=11.0,
            color=(*total_rgb, 1.0),
            bold=True,
            align="right",
            mono=True,
        )

        y += 16.0
        label_w = 50.0
        pct_w = 48.0
        bar_w = inner_w - label_w - pct_w - 10.0

        for idx, pct in enumerate(self.per_cpu):
            row_y = y + idx * 22.0
            self._draw_text(
                cr,
                f"Szál {idx}",
                pad,
                row_y + 9.0,
                size=10.5,
                color=(0.82, 0.86, 0.92, 0.95),
            )
            rgb = color_for_percent(pct)
            self._draw_bar(cr, pad + label_w, row_y + 1.5, bar_w, 8.0, pct / 100.0, rgb)
            self._draw_text(
                cr,
                f"{pct:5.1f}%",
                w - pad,
                row_y + 9.0,
                size=10.0,
                color=(0.90, 0.93, 0.98, 0.95),
                align="right",
                mono=True,
            )

        y += len(self.per_cpu) * 22.0 + 8.0
        self._draw_divider(cr, y, pad, w)

        # --- CPU HŐMÉRSÉKLET ---
        y += 22.0
        self._draw_text(
            cr, "CPU HŐMÉRSÉKLET", pad, y, size=10.5, color=(0.65, 0.72, 0.82, 1.0), bold=True
        )
        if self.temp_pkg is not None:
            t_rgb = color_for_temp(self.temp_pkg)
            self._draw_text(
                cr,
                f"{self.temp_pkg:.1f} °C",
                w - pad,
                y,
                size=12.5,
                color=(*t_rgb, 1.0),
                bold=True,
                align="right",
                mono=True,
            )
            y += 12.0
            norm_temp = (self.temp_pkg - 30.0) / 70.0
            self._draw_bar(cr, pad, y, inner_w, 7.0, norm_temp, t_rgb)
            y += 22.0
            if self.temp_cores:
                core_str = "   •   ".join(f"{lbl}: {val:.0f}°C" for lbl, val in self.temp_cores)
                self._draw_text(
                    cr,
                    core_str,
                    pad,
                    y,
                    size=10.0,
                    color=(0.72, 0.78, 0.86, 0.9),
                    mono=True,
                )
        else:
            self._draw_text(
                cr, "N/A", w - pad, y, size=11.0, color=(0.6, 0.6, 0.6, 1.0), align="right"
            )
            y += 34.0

        y += 12.0
        self._draw_divider(cr, y, pad, w)

        # --- MEMÓRIA ---
        y += 22.0
        self._draw_text(
            cr, "MEMÓRIA (RAM)", pad, y, size=10.5, color=(0.65, 0.72, 0.82, 1.0), bold=True
        )
        mem_rgb = color_for_percent(self.mem_pct, base_rgb=(0.65, 0.55, 0.98))
        self._draw_text(
            cr,
            f"{self.mem_pct:4.1f}%",
            w - pad,
            y,
            size=11.0,
            color=(*mem_rgb, 1.0),
            bold=True,
            align="right",
            mono=True,
        )

        y += 12.0
        self._draw_bar(cr, pad, y, inner_w, 9.0, self.mem_pct / 100.0, mem_rgb)

        y += 24.0
        self._draw_text(cr, "Felhasznált:", pad, y, size=10.5, color=(0.74, 0.79, 0.87, 0.95))
        self._draw_text(
            cr,
            bytes_to_gib(self.mem_used),
            w - pad,
            y,
            size=10.5,
            color=(0.95, 0.97, 1.0, 1.0),
            bold=True,
            align="right",
            mono=True,
        )

        y += 19.0
        self._draw_text(cr, "Szabad:", pad, y, size=10.5, color=(0.74, 0.79, 0.87, 0.95))
        self._draw_text(
            cr,
            bytes_to_gib(self.mem_avail),
            w - pad,
            y,
            size=10.5,
            color=(0.35, 0.88, 0.68, 1.0),
            bold=True,
            align="right",
            mono=True,
        )

        y += 19.0
        self._draw_text(cr, "Összes:", pad, y, size=10.0, color=(0.58, 0.64, 0.72, 0.9))
        self._draw_text(
            cr,
            bytes_to_gib(self.mem_total),
            w - pad,
            y,
            size=10.0,
            color=(0.68, 0.74, 0.82, 0.9),
            align="right",
            mono=True,
        )

        cr.restore()


# ---------------------------------------------------------------------------
# Tálcaikon és vezérlő menü
# ---------------------------------------------------------------------------

class TrayController:
    """Rendszertálca ikon (AyatanaAppIndicator3 / AppIndicator3 / Gtk.StatusIcon)."""

    POSITIONS = [
        ("top-right", "Jobb felső sarok"),
        ("top-left", "Bal felső sarok"),
        ("bottom-right", "Jobb alsó sarok"),
        ("bottom-left", "Bal alsó sarok"),
    ]
    OPACITIES = [
        (0.50, "50% (nagyon áttetsző)"),
        (0.65, "65%"),
        (0.72, "72% (alapértelmezett)"),
        (0.85, "85%"),
        (0.95, "95% (majdnem tömör)"),
    ]
    INTERVALS = [
        (0.5, "0,5 másodperc"),
        (1.0, "1 másodperc"),
        (2.0, "2 másodperc"),
        (3.0, "3 másodperc"),
        (5.0, "5 másodperc"),
    ]

    def __init__(self, app):
        self.app = app
        self.indicator = None
        self.status_icon = None
        self.toggle_item = None
        self.menu = self._build_menu()
        self._setup_tray()

    def _setup_tray(self):
        icon_path = find_icon_path()
        icon_name = icon_path if icon_path else APP_ID

        if APP_INDICATOR is not None:
            self.indicator = APP_INDICATOR.Indicator.new(
                APP_ID,
                icon_name,
                APP_INDICATOR.IndicatorCategory.SYSTEM_SERVICES,
            )
            if icon_path:
                self.indicator.set_icon_full(icon_path, APP_NAME)
            self.indicator.set_status(APP_INDICATOR.IndicatorStatus.ACTIVE)
            self.indicator.set_title(APP_NAME)
            self.indicator.set_menu(self.menu)
        else:
            # Fallback: klasszikus Gtk.StatusIcon
            if icon_path:
                self.status_icon = Gtk.StatusIcon.new_from_file(icon_path)
            else:
                self.status_icon = Gtk.StatusIcon.new_from_icon_name("utilities-system-monitor")
            self.status_icon.set_tooltip_text(APP_NAME)
            self.status_icon.connect("activate", lambda _si: self.app.toggle_visibility())
            self.status_icon.connect("popup-menu", self._on_status_icon_popup)

    def _on_status_icon_popup(self, _icon, button, activate_time):
        self.menu.popup(None, None, None, None, button, activate_time)

    def _build_menu(self) -> Gtk.Menu:
        menu = Gtk.Menu()

        self.toggle_item = Gtk.MenuItem(label="Elrejtés")
        self.toggle_item.connect("activate", lambda _w: self.app.toggle_visibility())
        menu.append(self.toggle_item)

        menu.append(Gtk.SeparatorMenuItem())

        # Pozíció almenü
        pos_root = Gtk.MenuItem(label="Pozíció")
        pos_sub = Gtk.Menu()
        pos_group = None
        for key, label in self.POSITIONS:
            item = Gtk.RadioMenuItem(group=pos_group, label=label)
            if pos_group is None:
                pos_group = item
            if self.app.args.position == key:
                item.set_active(True)
            item.connect("toggled", self._on_position_toggled, key)
            pos_sub.append(item)
        pos_root.set_submenu(pos_sub)
        menu.append(pos_root)

        # Áttetszőség almenü
        op_root = Gtk.MenuItem(label="Áttetszőség")
        op_sub = Gtk.Menu()
        op_group = None
        for val, label in self.OPACITIES:
            item = Gtk.RadioMenuItem(group=op_group, label=label)
            if op_group is None:
                op_group = item
            if abs(self.app.args.opacity - val) < 0.03:
                item.set_active(True)
            item.connect("toggled", self._on_opacity_toggled, val)
            op_sub.append(item)
        op_root.set_submenu(op_sub)
        menu.append(op_root)

        # Frissítési idő almenü
        int_root = Gtk.MenuItem(label="Frissítési időköz")
        int_sub = Gtk.Menu()
        int_group = None
        for val, label in self.INTERVALS:
            item = Gtk.RadioMenuItem(group=int_group, label=label)
            if int_group is None:
                int_group = item
            if abs(self.app.args.interval - val) < 0.05:
                item.set_active(True)
            item.connect("toggled", self._on_interval_toggled, val)
            int_sub.append(item)
        int_root.set_submenu(int_sub)
        menu.append(int_root)

        # Automatikus indítás kapcsoló
        auto_item = Gtk.CheckMenuItem(label="Automatikus indítás bejelentkezéskor")
        auto_item.set_active(is_autostart_enabled())
        auto_item.connect("toggled", lambda w: set_autostart_enabled(w.get_active()))
        menu.append(auto_item)

        menu.append(Gtk.SeparatorMenuItem())

        quit_item = Gtk.MenuItem(label="Kilépés")
        quit_item.connect("activate", lambda _w: self.app.quit_app())
        menu.append(quit_item)

        menu.show_all()
        return menu

    def update_visibility_label(self, visible: bool):
        if self.toggle_item is not None:
            self.toggle_item.set_label("Elrejtés" if visible else "Megjelenítés")

    def _on_position_toggled(self, widget, key: str):
        if widget.get_active():
            self.app.set_position(key)

    def _on_opacity_toggled(self, widget, val: float):
        if widget.get_active():
            self.app.set_opacity(val)

    def _on_interval_toggled(self, widget, val: float):
        if widget.get_active():
            self.app.set_interval(val)


# ---------------------------------------------------------------------------
# Xfce háttérkép-alapú mód (`--mode wallpaper`)
# ---------------------------------------------------------------------------

def _get_xrandr_monitors():
    monitors = []
    try:
        out = subprocess.check_output(["xrandr", "--listmonitors"], text=True, timeout=2)
    except Exception:
        return monitors

    pattern = re.compile(
        r"^\s*\d+:\s+(\+?)(\*?)(\S+)\s+(\d+)/\d+x(\d+)/\d+\+(-?\d+)\+(-?\d+)\s+(\S+)"
    )
    for line in out.splitlines():
        m = pattern.match(line)
        if m:
            monitors.append(
                {
                    "primary": m.group(2) == "*",
                    "name": m.group(8),
                    "w": int(m.group(4)),
                    "h": int(m.group(5)),
                    "x": int(m.group(6)),
                    "y": int(m.group(7)),
                }
            )
    return monitors


def _get_current_workspace() -> int:
    try:
        screen = Gdk.Screen.get_default()
        if screen is not None:
            root = screen.get_root_window()
            if root is not None:
                ok, _atype, _fmt, data = Gdk.property_get(
                    root,
                    Gdk.Atom.intern("_NET_CURRENT_DESKTOP", False),
                    Gdk.Atom.intern("CARDINAL", False),
                    0,
                    4,
                    False,
                )
                if ok and data and len(data) >= 4:
                    return struct.unpack("=I", data[:4])[0]
    except Exception:
        pass
    return 0


class XfconfClient:
    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.proxy = Gio.DBusProxy.new_sync(
            self.bus,
            Gio.DBusProxyFlags.NONE,
            None,
            "org.xfce.Xfconf",
            "/org/xfce/Xfconf",
            "org.xfce.Xfconf",
            None,
        )

    def get_property(self, channel: str, prop: str, default=None):
        try:
            res = self.proxy.call_sync(
                "GetProperty",
                GLib.Variant("(ss)", (channel, prop)),
                Gio.DBusCallFlags.NONE,
                1000,
                None,
            )
            return res.unpack()[0]
        except Exception:
            return default

    def set_property(self, channel: str, prop: str, value):
        if isinstance(value, str):
            var = GLib.Variant("s", value)
        elif isinstance(value, int):
            var = GLib.Variant("i", value)
        else:
            raise TypeError(f"Nem támogatott típus: {type(value)}")
        self.proxy.call_sync(
            "SetProperty",
            GLib.Variant("(ssv)", (channel, prop, var)),
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        )


def _is_our_shm_file(path: str) -> bool:
    return bool(path) and path.startswith(os.path.join(SHM_DIR, SHM_PREFIX))


def _load_saved_originals() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_originals(originals: dict):
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(originals, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _render_wallpaper_base(img_path: str, w: int, h: int, style: int) -> cairo.ImageSurface:
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    cr = cairo.Context(surface)
    cr.set_source_rgba(0.08, 0.10, 0.14, 1.0)
    cr.paint()

    if style == 0 or not img_path or not os.path.isfile(img_path):
        surface.flush()
        return surface

    try:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file(img_path)
    except Exception:
        surface.flush()
        return surface

    iw = pixbuf.get_width()
    ih = pixbuf.get_height()
    if iw <= 0 or ih <= 0:
        surface.flush()
        return surface

    cr.save()
    if style == 1:
        Gdk.cairo_set_source_pixbuf(cr, pixbuf, (w - iw) / 2.0, (h - ih) / 2.0)
        cr.paint()
    elif style == 2:
        Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
        cr.get_source().set_extend(cairo.EXTEND_REPEAT)
        cr.paint()
    elif style == 3:
        cr.scale(w / iw, h / ih)
        Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
        cr.paint()
    elif style == 4:
        scale = min(w / iw, h / ih)
        cr.translate((w - iw * scale) / 2.0, (h - ih * scale) / 2.0)
        cr.scale(scale, scale)
        Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
        cr.paint()
    else:
        scale = max(w / iw, h / ih)
        cr.translate((w - iw * scale) / 2.0, (h - ih * scale) / 2.0)
        cr.scale(scale, scale)
        Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
        cr.paint()
    cr.restore()

    surface.flush()
    return surface


def _write_surface_bmp(surface: cairo.ImageSurface, path: str):
    surface.flush()
    w = surface.get_width()
    h = surface.get_height()
    data = surface.get_data()
    img_size = len(data)
    header = struct.pack(
        "<2sIHHI IiiHHIIIIII",
        b"BM",
        54 + img_size,
        0,
        0,
        54,
        40,
        w,
        -h,
        1,
        32,
        0,
        img_size,
        2835,
        2835,
        0,
        0,
    )
    tmp_path = path + ".tmp"
    with open(tmp_path, "wb") as f:
        f.write(header)
        f.write(data)
    os.replace(tmp_path, path)


class WallpaperSysMon:
    """Az Xfce háttérképre rajzoló rendszerfigyelő."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.state = SysMonState(args)
        self.xfconf = XfconfClient()
        self.pid = os.getpid()
        self.toggle = 0
        self.visible = True
        self.cleaned_up = False
        self.timer_id = None
        self.tray = None

        self.monitor_name = ""
        self.mon_w = 1920
        self.mon_h = 1080
        self.rel_area = (0, 0, 1920, 1080)
        self.card_x = 0
        self.card_y = 0

        self.originals = _load_saved_originals()
        self.touched_props = set()
        self.base_cache = {}
        self.work_surface = None
        self.work_prop = None
        self.shm_files = set()

        self._detect_target_monitor()
        atexit.register(self.cleanup)

    def _detect_target_monitor(self):
        xrandr_mons = _get_xrandr_monitors()
        target = None
        if self.args.monitor and self.args.monitor != "primary":
            for m in xrandr_mons:
                if m["name"] == self.args.monitor:
                    target = m
                    break
        if target is None:
            for m in xrandr_mons:
                if m["primary"]:
                    target = m
                    break
        if target is None and xrandr_mons:
            target = xrandr_mons[0]
        if target is None:
            target = {"name": "0", "x": 0, "y": 0, "w": 1920, "h": 1080}

        self.monitor_name = target["name"]
        self.mon_w = target["w"]
        self.mon_h = target["h"]

        rel_x, rel_y, rel_w, rel_h = 0, 0, self.mon_w, self.mon_h
        display = Gdk.Display.get_default()
        if display is not None:
            gdk_mon = None
            for i in range(display.get_n_monitors()):
                m = display.get_monitor(i)
                g = m.get_geometry()
                if (
                    g.x == target["x"]
                    and g.y == target["y"]
                    and g.width == target["w"]
                    and g.height == target["h"]
                ):
                    gdk_mon = m
                    break
            if gdk_mon is None:
                gdk_mon = display.get_primary_monitor()
            if gdk_mon is not None:
                g = gdk_mon.get_geometry()
                wa = gdk_mon.get_workarea()
                rel_x, rel_y, rel_w, rel_h = wa.x - g.x, wa.y - g.y, wa.width, wa.height

        self.rel_area = (rel_x, rel_y, rel_w, rel_h)
        self.card_x, self.card_y = self.state.compute_card_origin(*self.rel_area)

    def _prop_for_workspace(self, ws: int) -> tuple[str, str]:
        base = f"/backdrop/screen0/monitor{self.monitor_name}/workspace{ws}"
        return f"{base}/last-image", f"{base}/image-style"

    def _ensure_surfaces(self, img_prop: str, style_prop: str):
        current_img = self.xfconf.get_property("xfce4-desktop", img_prop, "")
        style = self.xfconf.get_property("xfce4-desktop", style_prop, 5)
        if not isinstance(style, int):
            style = 5

        if current_img and not _is_our_shm_file(current_img):
            if self.originals.get(img_prop) != current_img:
                self.originals[img_prop] = current_img
                _save_originals(self.originals)

        orig_img = self.originals.get(img_prop, "")
        cached = self.base_cache.get(img_prop)
        cache_key = (orig_img, style, self.mon_w, self.mon_h)

        if cached is None or cached[:4] != cache_key:
            base_surf = _render_wallpaper_base(orig_img, self.mon_w, self.mon_h, style)
            self.base_cache[img_prop] = (*cache_key, base_surf)
            self.work_surface = None

        base_surf = self.base_cache[img_prop][4]

        if self.work_surface is None or self.work_prop != img_prop:
            self.work_surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, self.mon_w, self.mon_h)
            cr = cairo.Context(self.work_surface)
            cr.set_operator(cairo.OPERATOR_SOURCE)
            cr.set_source_surface(base_surf, 0, 0)
            cr.paint()
            self.work_prop = img_prop
        else:
            cr = cairo.Context(self.work_surface)
            cr.set_operator(cairo.OPERATOR_SOURCE)
            cr.rectangle(
                self.card_x - 2,
                self.card_y - 2,
                self.state.card_width + 4,
                self.state.card_height + 4,
            )
            cr.clip()
            cr.set_source_surface(base_surf, 0, 0)
            cr.paint()

    def _restore_wallpapers(self):
        for img_prop in list(self.touched_props):
            orig = self.originals.get(img_prop)
            if orig and not _is_our_shm_file(orig):
                try:
                    self.xfconf.set_property("xfce4-desktop", img_prop, orig)
                except Exception:
                    pass

    def update(self) -> bool:
        if not self.visible:
            return True
        self.state.refresh()
        ws = _get_current_workspace()
        img_prop, style_prop = self._prop_for_workspace(ws)
        self._ensure_surfaces(img_prop, style_prop)

        cr = cairo.Context(self.work_surface)
        self.state.draw_card(cr, self.card_x, self.card_y)

        self.toggle ^= 1
        safe_mon = re.sub(r"[^A-Za-z0-9_.-]", "_", self.monitor_name)
        out_path = os.path.join(
            SHM_DIR, f"{SHM_PREFIX}{safe_mon}_ws{ws}_{self.pid}_{self.toggle}.bmp"
        )
        _write_surface_bmp(self.work_surface, out_path)
        self.shm_files.add(out_path)

        self.touched_props.add(img_prop)
        self.xfconf.set_property("xfce4-desktop", img_prop, out_path)
        return True

    def toggle_visibility(self):
        self.visible = not self.visible
        if self.visible:
            self.work_surface = None
            self.update()
        else:
            self._restore_wallpapers()
        if self.tray:
            self.tray.update_visibility_label(self.visible)

    def set_position(self, pos: str):
        self.args.position = pos
        self.args.x = None
        self.args.y = None
        self.card_x, self.card_y = self.state.compute_card_origin(*self.rel_area)
        self.work_surface = None
        self._save_prefs()
        if self.visible:
            self.update()

    def set_opacity(self, val: float):
        self.args.opacity = val
        self._save_prefs()
        if self.visible:
            self.update()

    def set_interval(self, val: float):
        self.args.interval = val
        self._save_prefs()
        if self.timer_id is not None:
            GLib.source_remove(self.timer_id)
        self.timer_id = GLib.timeout_add(int(self.args.interval * 1000), self.update)

    def _save_prefs(self):
        cfg = load_user_config()
        cfg["position"] = self.args.position
        cfg["opacity"] = self.args.opacity
        cfg["interval"] = self.args.interval
        save_user_config(cfg)

    def cleanup(self):
        if self.cleaned_up:
            return
        self.cleaned_up = True
        self._restore_wallpapers()
        for path in list(self.shm_files):
            for p in (path, path + ".tmp"):
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except OSError:
                    pass

    def quit_app(self):
        self.cleanup()
        Gtk.main_quit()

    def run(self):
        if not self.args.no_tray:
            self.tray = TrayController(self)

        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (self.quit_app(), False)[1])
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (self.quit_app(), False)[1])
        GLib.unix_signal_add(
            GLib.PRIORITY_DEFAULT, signal.SIGUSR1, lambda: (self.toggle_visibility(), True)[1]
        )

        self.update()
        self.timer_id = GLib.timeout_add(int(self.args.interval * 1000), self.update)
        try:
            Gtk.main()
        finally:
            self.cleanup()


# ---------------------------------------------------------------------------
# Ablak-alapú mód (`--mode window`, alapértelmezett, takarékos, átkattintható)
# ---------------------------------------------------------------------------

class DesktopSysMonWindow(Gtk.Window):
    def __init__(self, args: argparse.Namespace):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.args = args
        self.state = SysMonState(args)
        self.visible_flag = True
        self.timer_id = None
        self.tray = None

        self._setup_window()
        self.update_metrics()
        self.timer_id = GLib.timeout_add(int(args.interval * 1000), self.update_metrics)

    def _setup_window(self):
        self.set_title(APP_NAME)
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)
        self.set_keep_below(True)
        self.stick()

        icon_path = find_icon_path()
        if icon_path:
            try:
                self.set_icon_from_file(icon_path)
            except Exception:
                pass

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.set_visual(visual)

        self.set_default_size(self.state.card_width, self.state.card_height)
        self.set_size_request(self.state.card_width, self.state.card_height)

        self.drawing_area = Gtk.DrawingArea()
        self.drawing_area.connect("draw", self.on_draw)
        self.add(self.drawing_area)

        self.connect("realize", self._apply_click_through)
        self.connect("map", self._apply_click_through)
        self.connect("size-allocate", self._apply_click_through)
        self.connect("destroy", Gtk.main_quit)

        self._position_window()

    def _position_window(self):
        display = Gdk.Display.get_default()
        monitor = display.get_primary_monitor() if display else None
        if monitor is None and display and display.get_n_monitors() > 0:
            monitor = display.get_monitor(0)

        if monitor is not None:
            geom = monitor.get_workarea()
        else:
            geom = Gdk.Rectangle()
            geom.x, geom.y, geom.width, geom.height = 0, 0, 1920, 1080

        x, y = self.state.compute_card_origin(geom.x, geom.y, geom.width, geom.height)
        self.move(x, y)

    def _apply_click_through(self, *_args):
        empty = cairo.Region()
        self.input_shape_combine_region(empty)
        self.drawing_area.input_shape_combine_region(empty)
        gdk_win = self.get_window()
        if gdk_win is not None:
            gdk_win.input_shape_combine_region(empty, 0, 0)
            gdk_win.set_pass_through(True)
        da_win = self.drawing_area.get_window()
        if da_win is not None:
            da_win.input_shape_combine_region(empty, 0, 0)
            da_win.set_pass_through(True)
        self.set_keep_below(True)
        self.stick()

    def update_metrics(self) -> bool:
        if not self.visible_flag:
            return True
        self.state.refresh()
        self.drawing_area.queue_draw()
        return True

    def on_draw(self, _widget, cr: cairo.Context):
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        self.state.draw_card(cr, 0.0, 0.0)
        return False

    def toggle_visibility(self):
        self.visible_flag = not self.visible_flag
        if self.visible_flag:
            self.show_all()
            self._position_window()
            GLib.idle_add(self._apply_click_through)
            self.update_metrics()
        else:
            self.hide()
        if self.tray:
            self.tray.update_visibility_label(self.visible_flag)

    def set_position(self, pos: str):
        self.args.position = pos
        self.args.x = None
        self.args.y = None
        self._save_prefs()
        self._position_window()

    def set_opacity(self, val: float):
        self.args.opacity = val
        self._save_prefs()
        self.drawing_area.queue_draw()

    def set_interval(self, val: float):
        self.args.interval = val
        self._save_prefs()
        if self.timer_id is not None:
            GLib.source_remove(self.timer_id)
        self.timer_id = GLib.timeout_add(int(self.args.interval * 1000), self.update_metrics)

    def _save_prefs(self):
        cfg = load_user_config()
        cfg["position"] = self.args.position
        cfg["opacity"] = self.args.opacity
        cfg["interval"] = self.args.interval
        save_user_config(cfg)

    def quit_app(self):
        Gtk.main_quit()

    def run(self):
        if not self.args.no_tray:
            self.tray = TrayController(self)

        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (self.quit_app(), False)[1])
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (self.quit_app(), False)[1])
        GLib.unix_signal_add(
            GLib.PRIORITY_DEFAULT, signal.SIGUSR1, lambda: (self.toggle_visibility(), True)[1]
        )

        self.show_all()
        GLib.idle_add(self._apply_click_through)
        Gtk.main()


def parse_args():
    saved = load_user_config()

    parser = argparse.ArgumentParser(
        description="Asztali háttér-rendszerfigyelő (CPU szálanként, RAM, hőmérséklet)"
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {APP_VERSION}"
    )
    parser.add_argument(
        "--mode",
        choices=("window", "wallpaper"),
        default=saved.get("mode", "window"),
        help="Megjelenítési mód: 'window' = takarékos, átkattintható ablak (alapértelmezett), "
        "'wallpaper' = közvetlenül a háttérképre rajzolva (ikonok alatt)",
    )
    parser.add_argument(
        "--monitor",
        default="primary",
        help="Monitor neve wallpaper módban (pl. eDP-1, DP-2-3, vagy 'primary')",
    )
    parser.add_argument(
        "--position",
        choices=("top-right", "top-left", "bottom-right", "bottom-left"),
        default=saved.get("position", "top-right"),
        help="Kártya pozíciója a képernyőn (alapértelmezett: top-right)",
    )
    parser.add_argument("--x", type=int, default=None, help="Egyéni X koordináta")
    parser.add_argument("--y", type=int, default=None, help="Egyéni Y koordináta")
    parser.add_argument("--margin", type=int, default=20, help="Margó a képernyő szélétől (px)")
    parser.add_argument("--width", type=int, default=300, help="Kártya szélessége (px)")
    parser.add_argument(
        "--opacity",
        type=float,
        default=float(saved.get("opacity", 0.72)),
        help="Háttér átlátszatlansága 0.0–1.0 között",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=float(saved.get("interval", 1.0)),
        help="Frissítési időköz másodpercben",
    )
    parser.add_argument(
        "--no-tray",
        action="store_true",
        help="Tálcaikon elrejtése",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    lock_fd = acquire_single_instance_lock()
    if lock_fd is None:
        # Már fut egy példány — SIGUSR1 elküldve (láthatóság váltása)
        return

    try:
        if args.mode == "wallpaper":
            app = WallpaperSysMon(args)
        else:
            app = DesktopSysMonWindow(args)
        app.run()
    finally:
        try:
            lock_fd.close()
        except OSError:
            pass


if __name__ == "__main__":
    main()
