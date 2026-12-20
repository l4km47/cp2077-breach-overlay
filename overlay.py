"""Cyberpunk 2077 Breach Protocol — Real-Time Click-Through Game Window Overlay.

Run normally for live overlay:
    python overlay.py

Optional flags:
    --buffer N        Override detected buffer size (4..8)
    --monitor N       Monitor index for mss fallback (default: 1 = primary monitor)
    --test IMAGE.jpg  Test detection & solver on a screenshot and save annotated PNG
"""

from __future__ import annotations

import argparse
import ctypes
import math
import os
import sys
import threading
import time
import traceback
from typing import Optional, Tuple

import cv2
import mss
import numpy as np
import win32api
import win32con
import win32gui
from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import QApplication, QWidget

from solver import BreachSolution, solve_breach
from vision import BreachState, BreachVision

# Win32 constants for click-through, topmost & hotkeys
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000

HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

VK_F6 = 0x75
VK_F7 = 0x76
VK_F8 = 0x77
VK_F9 = 0x78
VK_F10 = 0x79


def _click_at(screen_x: int, screen_y: int) -> None:
    """Move cursor to (screen_x, screen_y) and perform a crisp left click."""
    win32api.SetCursorPos((int(screen_x), int(screen_y)))
    time.sleep(0.055)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.04)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def _make_click_through(hwnd: int) -> None:
    try:
        style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        win32gui.SetWindowLong(
            hwnd,
            win32con.GWL_EXSTYLE,
            style
            | win32con.WS_EX_TOPMOST
            | win32con.WS_EX_LAYERED
            | win32con.WS_EX_TRANSPARENT
            | win32con.WS_EX_NOACTIVATE,
        )
        _raise_topmost(hwnd)
    except Exception:
        traceback.print_exc()
        sys.stderr.flush()


def _raise_topmost(hwnd: int) -> None:
    try:
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOPMOST,
            0,
            0,
            0,
            0,
            win32con.SWP_NOMOVE
            | win32con.SWP_NOSIZE
            | win32con.SWP_NOACTIVATE
            | win32con.SWP_SHOWWINDOW,
        )
    except Exception:
        pass


def _find_cyberpunk_window() -> Optional[Tuple[int, Tuple[int, int, int, int]]]:
    """Locate the Cyberpunk 2077 game window and return (hwnd, (left, top, right, bottom))."""
    found: list[Tuple[int, Tuple[int, int, int, int]]] = []

    def _enum_cb(hwnd: int, _extra) -> None:
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                return
            title = win32gui.GetWindowText(hwnd)
            if not title:
                return
            tl = title.lower()
            # Match the actual Cyberpunk 2077 game window (title: "Cyberpunk 2077 (C) 2020 by CD Projekt RED")
            if "cd projekt red" in tl or tl == "cyberpunk 2077":
                rect = win32gui.GetWindowRect(hwnd)
                left, top, right, bottom = rect
                w = right - left
                h = bottom - top
                if left > -10000 and top > -10000 and w >= 640 and h >= 480:
                    found.append((hwnd, rect))
        except Exception:
            pass

    win32gui.EnumWindows(_enum_cb, None)
    return found[0] if found else None


def _key_pressed(vk: int) -> bool:
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x0001)


class BreachOverlayWindow(QWidget):
    def __init__(
        self,
        monitor_idx: int = 1,
        buffer_override: Optional[int] = None,
    ) -> None:
        super().__init__()
        self.vision = BreachVision()
        self.buffer_override = buffer_override
        self.sct = mss.MSS()
        monitors = self.sct.monitors
        self.fallback_monitor = (
            monitors[monitor_idx] if monitor_idx < len(monitors) else monitors[1]
        )

        self.game_hwnd: Optional[int] = None
        self.capture_region: dict = dict(self.fallback_monitor)
        self.state: Optional[BreachState] = None
        self.solution: Optional[BreachSolution] = None
        self.last_debug: str = ""
        self.locked = False
        self.miss_count = 0
        self.hidden_by_user = False
        self.auto_mode = False
        self._auto_solving = False
        self._auto_done_for_lock = False

        # Frameless, always-on-top, transparent, click-through overlay
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        screen = QApplication.primaryScreen()
        self.dpr = screen.devicePixelRatio() if screen else 1.0
        self._sync_to_target_window(force=True)

        # Scan + topmost assertion timer (~4 FPS)
        self.scan_timer = QTimer(self)
        self.scan_timer.timeout.connect(self._scan_screen)
        self.scan_timer.start(250)

        # Hotkey polling timer (~15 Hz)
        self.key_timer = QTimer(self)
        self.key_timer.timeout.connect(self._poll_hotkeys)
        self.key_timer.start(65)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        _make_click_through(int(self.winId()))

    def _sync_to_target_window(self, force: bool = False) -> None:
        """Align overlay geometry and capture region to Cyberpunk 2077's window."""
        game = _find_cyberpunk_window()
        if game is not None:
            hwnd, (left, top, right, bottom) = game
            self.game_hwnd = hwnd
            new_region = {
                "left": left,
                "top": top,
                "width": right - left,
                "height": bottom - top,
            }
        else:
            self.game_hwnd = None
            new_region = dict(self.fallback_monitor)

        if force or new_region != self.capture_region:
            self.capture_region = new_region
            dpr = self.dpr
            # Subtract 1px from height to prevent DWM fullscreen-surface Z-order conflicts
            self.setGeometry(
                int(new_region["left"] / dpr),
                int(new_region["top"] / dpr),
                int(new_region["width"] / dpr),
                max(100, int(new_region["height"] / dpr) - 1),
            )
            self.update()

    def _poll_hotkeys(self) -> None:
        if _key_pressed(VK_F10):
            print("[Overlay] F10 pressed — exiting.", flush=True)
            QApplication.quit()
            return
        if _key_pressed(VK_F9):
            self.hidden_by_user = not self.hidden_by_user
            print(f"[Overlay] Visibility: {'HIDDEN' if self.hidden_by_user else 'SHOWN'}", flush=True)
            self.update()
        if _key_pressed(VK_F8):
            print(f"[Overlay] F8 pressed — forcing rescan. Last status: {self.last_debug}", flush=True)
            self.locked = False
            self._auto_done_for_lock = False
            self.state = None
            self.solution = None
            self._scan_screen()
            print(f"[Overlay] After rescan: {self.last_debug}", flush=True)
        if _key_pressed(VK_F7):
            self.auto_mode = not self.auto_mode
            print(f"[Overlay] Auto-Resolve mode: {'ON' if self.auto_mode else 'OFF'}", flush=True)
            if self.auto_mode and self.state is not None and self.solution is not None and not self._auto_done_for_lock:
                self._trigger_auto_solve()
            self.update()
        if _key_pressed(VK_F6):
            if self.state is not None and self.solution is not None:
                self._trigger_auto_solve()
            else:
                print("[Overlay] F6 pressed — no active Breach solution to auto-solve.", flush=True)

    def _trigger_auto_solve(self, initial_delay: float = 0.0) -> None:
        if self._auto_solving or self.state is None or self.solution is None:
            return
        # Safety: only auto-click when Cyberpunk 2077 is the foreground window
        if self.game_hwnd is not None and win32gui.GetForegroundWindow() != self.game_hwnd:
            print("[Auto-Solve] Skipped — Cyberpunk 2077 is not the focused window.", flush=True)
            return

        coords = [
            (
                self.capture_region["left"] + self.state.cells[r][c].cx,
                self.capture_region["top"] + self.state.cells[r][c].cy,
                self.state.cells[r][c].token,
            )
            for r, c in self.solution.path
        ]
        self._auto_solving = True
        self._auto_done_for_lock = True

        def _worker() -> None:
            try:
                if initial_delay > 0:
                    time.sleep(initial_delay)
                print(f"[Auto-Solve] Clicking {len(coords)} steps: {[t for _, _, t in coords]}", flush=True)
                for idx, (sx, sy, tok) in enumerate(coords):
                    if self.game_hwnd is not None and win32gui.GetForegroundWindow() != self.game_hwnd:
                        print("[Auto-Solve] Aborted — game lost focus.", flush=True)
                        break
                    _click_at(sx, sy)
                    if idx < len(coords) - 1:
                        time.sleep(0.11)
                print("[Auto-Solve] Done!", flush=True)
            except Exception:
                traceback.print_exc()
                sys.stderr.flush()
            finally:
                self._auto_solving = False

        threading.Thread(target=_worker, daemon=True).start()

    def _scan_screen(self) -> None:
        try:
            self._scan_screen_impl()
        except Exception:
            traceback.print_exc()
            sys.stderr.flush()

    def _scan_screen_impl(self) -> None:
        self._sync_to_target_window()

        # Keep overlay topmost over the game window continuously
        if not self.hidden_by_user:
            _raise_topmost(int(self.winId()))

        raw = self.sct.grab(self.capture_region)
        bgr = np.asarray(raw)[:, :, :3]

        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        header = self.vision.find_code_matrix_header(hsv)

        if header is None:
            mean_v = float(bgr.mean())
            self.last_debug = f"NO HEADER (mean={mean_v:.0f})"
            self.miss_count += 1
            if self.miss_count >= 2 and (self.state is not None or self.locked):
                self.state = None
                self.solution = None
                self.locked = False
                self._auto_done_for_lock = False
            self.update()
            return

        self.miss_count = 0

        if self.locked and self.state is not None and self.solution is not None:
            return

        state = self.vision.detect(bgr, buffer_override=self.buffer_override)
        if state is None:
            self.last_debug = self.vision.last_reason or "DETECT FAILED"
            print(f"[Breach Debug] Header={header} -> {self.last_debug}", flush=True)
            self.update()
            return

        sol = solve_breach(state.matrix, state.daemons, state.buffer_size)
        if not sol.path:
            self.last_debug = "NO PATH"
            self.update()
            return

        self.state = state
        self.solution = sol
        self.last_debug = f"SOLVED {len(sol.solved_indices)}/{sol.total_daemons}"
        self.locked = True
        self._auto_done_for_lock = False
        _raise_topmost(int(self.winId()))
        print(
            f"[Breach Detected] {len(state.matrix)}x{len(state.matrix[0])} | "
            f"Buffer={state.buffer_size} | "
            f"Solved {len(sol.solved_indices)}/{sol.total_daemons} | "
            f"Path: {' -> '.join(sol.tokens)} "
            f"{[(r + 1, c + 1) for r, c in sol.path]}",
            flush=True,
        )
        self.update()
        if self.auto_mode:
            self._trigger_auto_solve(initial_delay=0.25)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        if self.hidden_by_user:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # Always draw compact running watermark in top-right corner of the game window
        self._draw_watermark(painter)

        if self.state is None or self.solution is None:
            painter.end()
            return

        inv_dpr = 1.0 / self.dpr
        state = self.state
        sol = self.solution
        s = state.scale * inv_dpr

        points = []
        for r, c in sol.path:
            cell = state.cells[r][c]
            points.append(QPointF(cell.cx * inv_dpr, cell.cy * inv_dpr))

        # 1. Draw connecting path lines + directional arrowheads
        if len(points) >= 2:
            glow_pen = QPen(QColor(0, 240, 255, 85), max(4.0, 8.0 * s))
            glow_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(glow_pen)
            for i in range(len(points) - 1):
                painter.drawLine(points[i], points[i + 1])

            line_pen = QPen(QColor(0, 245, 255, 230), max(2.0, 2.8 * s))
            line_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(line_pen)
            for i in range(len(points) - 1):
                p1, p2 = points[i], points[i + 1]
                painter.drawLine(p1, p2)
                self._draw_arrowhead(painter, p1, p2, 11.0 * s)

        # 2. Draw glowing target boxes + numbered step badges on each cell
        badge_font = QFont("Segoe UI", max(9, int(round(11 * s))), QFont.Weight.Bold)
        for idx, (r, c) in enumerate(sol.path):
            cell = state.cells[r][c]
            cx = cell.cx * inv_dpr
            cy = cell.cy * inv_dpr
            bw = max(cell.w * inv_dpr + 18 * s, 48 * s)
            bh = max(cell.h * inv_dpr + 16 * s, 38 * s)
            rect = QRectF(cx - bw / 2, cy - bh / 2, bw, bh)

            color = QColor(255, 45, 110, 240) if idx == 0 else QColor(0, 245, 255, 235)
            fill = QColor(255, 45, 110, 38) if idx == 0 else QColor(0, 245, 255, 30)

            painter.setPen(QPen(color, max(2.0, 2.6 * s)))
            painter.setBrush(QBrush(fill))
            painter.drawRoundedRect(rect, 5 * s, 5 * s)

            rad = 11.5 * s
            bx = rect.right() - 2 * s
            by = rect.top() + 2 * s
            painter.setPen(QPen(QColor(15, 15, 25, 255), max(1.5, 2.0 * s)))
            painter.setBrush(QBrush(color))
            painter.drawEllipse(QPointF(bx, by), rad, rad)

            painter.setFont(badge_font)
            painter.setPen(QColor(10, 12, 18, 255))
            painter.drawText(
                QRectF(bx - rad, by - rad, rad * 2, rad * 2),
                Qt.AlignmentFlag.AlignCenter,
                str(idx + 1),
            )

        # 3. Draw check / cross markers next to each Daemon row
        mark_font = QFont("Segoe UI", max(10, int(round(12 * s))), QFont.Weight.Bold)
        painter.setFont(mark_font)
        for d_idx, (dx, dy) in enumerate(state.daemon_positions):
            lx = dx * inv_dpr - 28 * s
            ly = dy * inv_dpr - 2 * s
            if d_idx in sol.solved_indices:
                painter.setPen(QColor(70, 255, 140, 245))
                painter.drawText(QRectF(lx, ly, 24 * s, 24 * s), Qt.AlignmentFlag.AlignCenter, "✓")
            else:
                painter.setPen(QColor(255, 90, 90, 220))
                painter.drawText(QRectF(lx, ly, 24 * s, 24 * s), Qt.AlignmentFlag.AlignCenter, "✕")

        # 4. Compact HUD status bar above the CODE MATRIX header
        hx, hy, hw, _ = state.header_rect
        bar_x = hx * inv_dpr
        bar_h = 34 * s
        bar_y = max(6.0, hy * inv_dpr - bar_h - 8 * s)
        bar_w = max(hw * inv_dpr, 460 * s)
        bar_rect = QRectF(bar_x, bar_y, bar_w, bar_h)

        painter.setPen(QPen(QColor(0, 245, 255, 210), max(1.5, 1.8 * s)))
        painter.setBrush(QBrush(QColor(12, 16, 26, 220)))
        painter.drawRoundedRect(bar_rect, 4 * s, 4 * s)

        status_tag = (
            f"{len(sol.solved_indices)}/{sol.total_daemons} DAEMONS"
            + ("" if sol.all_possible else f" (MAX FOR {state.buffer_size}-BUF)")
        )
        seq_str = " → ".join(sol.tokens)
        hud_text = f"  BREACH SOLVER  |  {status_tag}  |  {seq_str}   [F6:AutoSolve]"
        hud_font = QFont("Consolas", max(8, int(round(10 * s))), QFont.Weight.Bold)
        painter.setFont(hud_font)
        painter.setPen(QColor(235, 250, 255, 250))
        painter.drawText(
            bar_rect.adjusted(4, 0, -4, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            hud_text,
        )

        painter.end()

    def _draw_watermark(self, painter: QPainter) -> None:
        if self.solution is not None:
            dot_color = QColor(70, 255, 140, 245)
            status = f"SOLVED {len(self.solution.solved_indices)}/{self.solution.total_daemons}"
        elif self.game_hwnd is not None:
            dot_color = QColor(0, 245, 255, 235)
            extra = f" ({self.last_debug})" if self.last_debug and not self.last_debug.startswith("NO HEADER") else ""
            status = f"GAME ATTACHED{extra}"
        else:
            dot_color = QColor(255, 200, 60, 235)
            status = "SCANNING"

        auto_tag = "AUTO:ON" if self.auto_mode else "AUTO:OFF"
        text = f"CP2077 BREACH  |  {status}  |  {auto_tag}  [F6:Solve F7:Auto F9:Hide F10:Quit]"
        font = QFont("Consolas", 9, QFont.Weight.Bold)
        painter.setFont(font)
        fm = painter.fontMetrics()
        tw = fm.horizontalAdvance(text)

        pad_x = 12
        dot_space = 18
        box_w = tw + pad_x * 2 + dot_space
        box_h = 26
        margin = 14
        x = self.width() - box_w - margin
        y = margin
        rect = QRectF(x, y, box_w, box_h)

        painter.setPen(QPen(QColor(0, 245, 255, 180), 1.4))
        painter.setBrush(QBrush(QColor(10, 14, 22, 185)))
        painter.drawRoundedRect(rect, 5, 5)

        # Status indicator dot
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(dot_color))
        painter.drawEllipse(QPointF(x + pad_x + 4, y + box_h / 2), 4.5, 4.5)

        painter.setPen(QColor(225, 245, 255, 235))
        painter.drawText(
            QRectF(x + pad_x + dot_space, y, tw + 4, box_h),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            text,
        )

    @staticmethod
    def _draw_arrowhead(
        painter: QPainter, p1: QPointF, p2: QPointF, size: float
    ) -> None:
        dx = p2.x() - p1.x()
        dy = p2.y() - p1.y()
        dist = math.hypot(dx, dy)
        if dist < 24.0:
            return
        angle = math.atan2(dy, dx)
        mid = QPointF(p1.x() + dx * 0.58, p1.y() + dy * 0.58)
        a1 = angle + math.pi * 0.82
        a2 = angle - math.pi * 0.82
        poly = QPolygonF(
            [
                mid,
                QPointF(mid.x() + size * math.cos(a1), mid.y() + size * math.sin(a1)),
                QPointF(mid.x() + size * math.cos(a2), mid.y() + size * math.sin(a2)),
            ]
        )
        painter.save()
        painter.setBrush(QBrush(QColor(0, 245, 255, 245)))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(poly)
        painter.restore()


def run_test_on_image(
    image_path: str, buffer_override: Optional[int] = None, save_preview: bool = True
) -> int:
    img = cv2.imread(image_path)
    if img is None:
        print(f"ERROR: Could not read image: {image_path}")
        return 1

    vision = BreachVision()
    t0 = time.perf_counter()
    state = vision.detect(img, buffer_override=buffer_override)
    t1 = time.perf_counter()
    if state is None:
        print(f"No Breach Protocol screen detected in {image_path}")
        return 1

    sol = solve_breach(state.matrix, state.daemons, state.buffer_size)
    t2 = time.perf_counter()

    print(f"=== {os.path.basename(image_path)} ===")
    print(f"Detection: {(t1 - t0) * 1000:.1f} ms | Solver: {(t2 - t1) * 1000:.1f} ms")
    print(f"Buffer size: {state.buffer_size}")
    print("Matrix:")
    for r in state.matrix:
        print("  ", " ".join(r))
    print("Daemons:")
    for i, d in enumerate(state.daemons):
        mark = "OK" if i in sol.solved_indices else "NO"
        print(f"  [{mark}] {' '.join(d)}")
    print(
        f"Best Solution ({len(sol.solved_indices)}/{sol.total_daemons} daemons): "
        f"{' -> '.join(sol.tokens)}  |  Steps (row, col): {[(r + 1, c + 1) for r, c in sol.path]}"
    )

    if save_preview:
        vis = img.copy()
        s = state.scale
        pts = [(state.cells[r][c].cx, state.cells[r][c].cy) for r, c in sol.path]
        for i in range(len(pts) - 1):
            cv2.arrowedLine(
                vis, pts[i], pts[i + 1], (255, 240, 0), max(2, int(3 * s)), tipLength=0.14
            )
        for idx, (r, c) in enumerate(sol.path):
            cell = state.cells[r][c]
            col = (110, 45, 255) if idx == 0 else (255, 245, 0)
            cv2.rectangle(
                vis,
                (cell.x - 10, cell.y - 8),
                (cell.x + cell.w + 10, cell.y + cell.h + 8),
                col,
                2,
            )
            cv2.circle(vis, (cell.x + cell.w + 10, cell.y - 8), 12, col, -1)
            cv2.putText(
                vis,
                str(idx + 1),
                (cell.x + cell.w + 5, cell.y - 3),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (15, 15, 20),
                2,
                cv2.LINE_AA,
            )
        out_path = os.path.splitext(image_path)[0] + "_solved.png"
        cv2.imwrite(out_path, vis)
        print(f"Saved preview: {out_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Cyberpunk 2077 Breach Protocol Real-Time Overlay"
    )
    parser.add_argument(
        "--buffer", type=int, default=None, help="Override detected buffer size (4..8)"
    )
    parser.add_argument(
        "--monitor", type=int, default=1, help="Monitor index (default: 1 = primary)"
    )
    parser.add_argument(
        "--test", type=str, default=None, help="Test on a screenshot image instead of live overlay"
    )
    args = parser.parse_args()

    if args.test:
        return run_test_on_image(args.test, buffer_override=args.buffer)

    app = QApplication(sys.argv)
    overlay = BreachOverlayWindow(
        monitor_idx=args.monitor, buffer_override=args.buffer
    )
    overlay.show()
    print("============================================================")
    print(" Cyberpunk 2077 Breach Protocol Overlay — RUNNING")
    print(" - Attaches directly to: Cyberpunk 2077 (C) 2020 by CD Projekt RED")
    print(" - Set game to Windowed Borderless for overlay visibility")
    print(" - Hotkeys: [F6] Auto-Solve Now | [F7] Toggle Hands-Free Auto | [F8] Rescan | [F9] Hide/Show | [F10] Quit")
    print("============================================================")
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
