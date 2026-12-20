"""OpenCV-based Cyberpunk 2077 Breach Protocol screen detector."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np


@dataclass
class CellBox:
    row: int
    col: int
    token: str
    cx: int
    cy: int
    x: int
    y: int
    w: int
    h: int
    score: float


@dataclass
class BreachState:
    header_rect: Tuple[int, int, int, int]  # (x, y, w, h)
    scale: float
    buffer_size: int
    matrix: List[List[str]]
    cells: List[List[CellBox]]
    daemons: List[List[str]]
    daemon_positions: List[Tuple[int, int]]  # (x, y) of each daemon row


class BreachVision:
    def __init__(self, template_path: Optional[str] = None) -> None:
        if template_path is None:
            template_path = os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "glyph_templates.npz"
            )
        data = np.load(template_path)
        self.last_reason: str = ""
        self.templates: Dict[str, np.ndarray] = {}
        for k in data.files:
            t = data[k].astype(np.float32)
            t = t - t.mean()
            norm = float(np.linalg.norm(t))
            self.templates[k] = t / norm if norm > 1e-6 else t

    def classify_patch(self, binary_mask: np.ndarray) -> Tuple[str, float]:
        ys, xs = np.where(binary_mask > 0)
        if len(xs) < 10 or len(ys) < 10:
            return "??", 0.0
        tight = binary_mask[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
        norm = cv2.resize(tight, (36, 24), interpolation=cv2.INTER_AREA).astype(
            np.float32
        ) / 255.0
        centered = norm - norm.mean()
        denom = float(np.linalg.norm(centered))
        if denom < 1e-6:
            return "??", 0.0
        vec = centered / denom

        best_tok = "??"
        best_score = -1.0
        scores: Dict[str, float] = {}
        for tok, tmpl in self.templates.items():
            s = float(np.sum(vec * tmpl))
            scores[tok] = s
            if s > best_score:
                best_score = s
                best_tok = tok

        # Structural safeguard for FF (two identical halves) vs 55/7A
        if best_score < 0.72:
            left = norm[:, :16]
            right = norm[:, 20:]
            l_c = left - left.mean()
            r_c = right - right.mean()
            ln, rn = float(np.linalg.norm(l_c)), float(np.linalg.norm(r_c))
            if ln > 1e-5 and rn > 1e-5:
                lr_sim = float(np.sum((l_c / ln) * (r_c / rn)))
                if lr_sim > 0.82 and scores.get("FF", 0.0) > scores.get("55", 0.0):
                    return "FF", scores.get("FF", best_score)

        return best_tok, best_score

    @staticmethod
    def find_code_matrix_header(hsv: np.ndarray) -> Optional[Tuple[int, int, int, int]]:
        mask = cv2.inRange(hsv, (25, 100, 150), (48, 255, 255))
        # Morphological open removes thin 1-3px box borders that connect to the solid header bar
        open_k = cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, open_k)
        num_labels, _, stats, _ = cv2.connectedComponentsWithStats(mask)
        best: Optional[Tuple[int, int, int, int]] = None
        best_area = 0
        for i in range(1, num_labels):
            x, y, w, h, area = (
                int(stats[i][0]),
                int(stats[i][1]),
                int(stats[i][2]),
                int(stats[i][3]),
                int(stats[i][4]),
            )
            if w < 180 or h < 16 or h > 140:
                continue
            aspect = w / float(h)
            fill = area / float(w * h)
            if 6.0 <= aspect <= 18.0 and fill >= 0.55 and area > best_area:
                best = (x, y, w, h)
                best_area = area
        return best

    @staticmethod
    def _cluster_rows(
        boxes: List[Tuple[int, int, int, int]], y_tol: float
    ) -> List[List[Tuple[int, int, int, int]]]:
        if not boxes:
            return []
        sorted_boxes = sorted(boxes, key=lambda b: b[1] + b[3] * 0.5)
        rows: List[List[Tuple[int, int, int, int]]] = [[sorted_boxes[0]]]
        for b in sorted_boxes[1:]:
            cy = b[1] + b[3] * 0.5
            prev_cy = float(np.mean([p[1] + p[3] * 0.5 for p in rows[-1]]))
            if abs(cy - prev_cy) <= y_tol:
                rows[-1].append(b)
            else:
                rows.append([b])
        for r in rows:
            r.sort(key=lambda b: b[0])
        return rows

    def detect(
        self, bgr: np.ndarray, buffer_override: Optional[int] = None
    ) -> Optional[BreachState]:
        self.last_reason = ""
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        header = self.find_code_matrix_header(hsv)
        if header is None:
            mean_v = float(bgr.mean())
            self.last_reason = f"NO HEADER (mean={mean_v:.1f})"
            return None

        hx, hy, hw, hh = header
        s = hw / 570.0
        img_h, img_w = bgr.shape[:2]

        # 1. Extract Code Matrix tokens
        mx1 = hx
        my1 = hy + hh
        mx2 = min(img_w, hx + hw)
        my2 = min(img_h, int(hy + hh + 420 * s))
        if my2 <= my1 or mx2 <= mx1:
            return None

        m_hsv = hsv[my1:my2, mx1:mx2]
        ymask = cv2.inRange(m_hsv, (20, 75, 130), (52, 255, 255))
        kernel = cv2.getStructuringElement(
            cv2.MORPH_RECT, (max(3, int(round(14 * s))), max(2, int(round(3 * s))))
        )
        ydil = cv2.dilate(ymask, kernel)
        n, _, st, _ = cv2.connectedComponentsWithStats(ydil)

        raw_boxes: List[Tuple[int, int, int, int]] = []
        for i in range(1, n):
            x, y, w, h = int(st[i][0]), int(st[i][1]), int(st[i][2]), int(st[i][3])
            if 15 * s <= w <= 95 * s and 10 * s <= h <= 50 * s:
                raw_boxes.append((x, y, w, h))

        rows = self._cluster_rows(raw_boxes, y_tol=22 * s)
        # Keep only rows that have >= 4 tokens and consistent column count
        rows = [r for r in rows if len(r) >= 4]
        if len(rows) < 4:
            self.last_reason = f"MATRIX ROWS={len(rows)} (raw={len(raw_boxes)})"
            return None
        col_counts = [len(r) for r in rows]
        ncols = max(set(col_counts), key=col_counts.count)
        rows = [r for r in rows if len(r) == ncols]
        if len(rows) < 4:
            self.last_reason = f"MATRIX UNEVEN ({col_counts})"
            return None

        matrix: List[List[str]] = []
        cells: List[List[CellBox]] = []
        for r_idx, row in enumerate(rows):
            m_row: List[str] = []
            c_row: List[CellBox] = []
            for c_idx, (x, y, w, h) in enumerate(row):
                crop = ymask[y : y + h, x : x + w]
                tok, score = self.classify_patch(crop)
                m_row.append(tok)
                c_row.append(
                    CellBox(
                        row=r_idx,
                        col=c_idx,
                        token=tok,
                        cx=mx1 + x + w // 2,
                        cy=my1 + y + h // 2,
                        x=mx1 + x,
                        y=my1 + y,
                        w=w,
                        h=h,
                        score=score,
                    )
                )
            matrix.append(m_row)
            cells.append(c_row)

        # 2. Extract Daemon sequences (blue hex tokens on the right)
        dx1 = min(img_w - 1, int(hx + hw + 130 * s))
        dy1 = min(img_h - 1, int(hy + 15 * s))
        dx2 = min(img_w, int(hx + hw + 580 * s))
        dy2 = min(img_h, int(hy + 380 * s))

        daemons: List[List[str]] = []
        daemon_positions: List[Tuple[int, int]] = []
        if dx2 > dx1 and dy2 > dy1:
            d_hsv = hsv[dy1:dy2, dx1:dx2]
            bmask = cv2.inRange(d_hsv, (92, 65, 110), (132, 255, 255))
            bdil = cv2.dilate(bmask, kernel)
            n2, _, st2, _ = cv2.connectedComponentsWithStats(bdil)
            d_boxes: List[Tuple[int, int, int, int]] = []
            for i in range(1, n2):
                x, y, w, h = (
                    int(st2[i][0]),
                    int(st2[i][1]),
                    int(st2[i][2]),
                    int(st2[i][3]),
                )
                if 15 * s <= w <= 85 * s and 10 * s <= h <= 45 * s:
                    d_boxes.append((x, y, w, h))

            d_rows = self._cluster_rows(d_boxes, y_tol=22 * s)
            for d_row in d_rows:
                if len(d_row) < 2:
                    continue
                seq: List[str] = []
                for x, y, w, h in d_row:
                    crop = bmask[y : y + h, x : x + w]
                    tok, _ = self.classify_patch(crop)
                    seq.append(tok)
                daemons.append(seq)
                daemon_positions.append((dx1 + d_row[0][0], dy1 + d_row[0][1]))

        if not daemons:
            self.last_reason = "NO DAEMONS"
            return None

        # 3. Detect Buffer size from the BUFFER box above the daemon panel
        if buffer_override is not None:
            buffer_size = buffer_override
        else:
            buffer_size = self._detect_buffer_size(hsv, hx, hy, hw, s)

        return BreachState(
            header_rect=header,
            scale=s,
            buffer_size=buffer_size,
            matrix=matrix,
            cells=cells,
            daemons=daemons,
            daemon_positions=daemon_positions,
        )

    @staticmethod
    def _detect_buffer_size(
        hsv: np.ndarray, hx: int, hy: int, hw: int, s: float
    ) -> int:
        img_h, img_w = hsv.shape[:2]
        bx1 = min(img_w - 1, int(hx + hw + 130 * s))
        by1 = max(0, int(hy - 145 * s))
        bx2 = min(img_w, int(hx + hw + 700 * s))
        by2 = max(1, int(hy - 15 * s))
        if bx2 <= bx1 or by2 <= by1:
            return 4

        b_hsv = hsv[by1:by2, bx1:bx2]
        bgmask = cv2.inRange(b_hsv, (22, 80, 120), (50, 255, 255))
        cnts, _ = cv2.findContours(bgmask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        best_w = 0
        for cnt in cnts:
            _, _, w, h = cv2.boundingRect(cnt)
            if w > 120 * s and 40 * s <= h <= 110 * s and w > best_w:
                best_w = w

        if best_w > 0:
            est = int(round((best_w - 26.0 * s) / (43.0 * s)))
            return max(4, min(8, est))
        return 4
