from __future__ import annotations

import re
from dataclasses import dataclass
import numpy as np
from rapidocr_onnxruntime import RapidOCR

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


@dataclass
class OcrLine:
    x1: int
    y1: int
    x2: int
    y2: int
    text: str
    score: float

    @property
    def width(self) -> int:
        return max(1, self.x2 - self.x1)

    @property
    def height(self) -> int:
        return max(1, self.y2 - self.y1)

    @property
    def cx(self) -> float:
        return (self.x1 + self.x2) / 2.0


@dataclass
class TextBlock:
    x1: int
    y1: int
    x2: int
    y2: int
    text: str
    avg_line_height: float
    is_paragraph: bool
    bg_rgb: tuple[int, int, int] = (25, 35, 42)

    @property
    def width(self) -> int:
        return max(1, self.x2 - self.x1)

    @property
    def height(self) -> int:
        return max(1, self.y2 - self.y1)


def sample_bg_rgb(frame_bgr: np.ndarray, x1: int, y1: int, x2: int, y2: int) -> tuple[int, int, int]:
    """Sample median background color from a 3px strip just above and below the text box."""
    h, w, _ = frame_bgr.shape
    cx1 = max(0, x1)
    cx2 = min(w, x2)
    if cx2 <= cx1:
        return (25, 35, 42)

    strips = []
    if y1 - 4 >= 0:
        top = frame_bgr[max(0, y1 - 4):max(0, y1 - 1), cx1:cx2]
        if top.size > 0:
            strips.append(top.reshape(-1, 3))
    if y2 + 2 < h:
        bot = frame_bgr[min(h, y2 + 1):min(h, y2 + 4), cx1:cx2]
        if bot.size > 0:
            strips.append(bot.reshape(-1, 3))

    if not strips:
        return (25, 35, 42)
    samples = np.concatenate(strips, axis=0)
    b, g, r = np.median(samples, axis=0).astype(int)
    return (int(r), int(g), int(b))


def _horiz_overlap_ratio(a: OcrLine, b: OcrLine) -> float:
    inter = max(0, min(a.x2, b.x2) - max(a.x1, b.x1))
    min_w = min(a.width, b.width)
    return inter / max(1, min_w)


def merge_ocr_lines(lines: list[OcrLine], frame_bgr: np.ndarray) -> list[TextBlock]:
    """Merge multi-line paragraphs (e.g. description blocks) while keeping separate UI buttons apart."""
    if not lines:
        return []

    sorted_lines = sorted(lines, key=lambda ln: (ln.y1, ln.x1))
    groups: list[list[OcrLine]] = []

    for ln in sorted_lines:
        placed = False
        for grp in groups:
            last = grp[-1]
            avg_h = sum(item.height for item in grp) / len(grp)
            h_ratio = ln.height / max(1.0, avg_h)
            v_gap = ln.y1 - last.y2

            same_font_size = 0.72 <= h_ratio <= 1.38
            close_vertically = -0.25 * avg_h <= v_gap <= 0.58 * avg_h
            left_aligned = abs(ln.x1 - grp[0].x1) <= avg_h * 1.2
            similar_width = 0.45 <= (ln.width / max(1, grp[0].width)) <= 1.8
            center_aligned = (
                abs(ln.cx - grp[0].cx) <= avg_h * 1.2
                and similar_width
                and v_gap <= 0.45 * avg_h
            )
            # Only merge stacked lines when at least one looks like running text or gap is tight
            likely_wrapped = len(grp[0].text) >= 8 or len(ln.text) >= 8 or v_gap <= 0.35 * avg_h
            overlapping = _horiz_overlap_ratio(grp[0], ln) >= 0.35

            if same_font_size and close_vertically and likely_wrapped and (left_aligned or center_aligned) and overlapping:
                grp.append(ln)
                placed = True
                break
        if not placed:
            groups.append([ln])

    blocks: list[TextBlock] = []
    for grp in groups:
        x1 = min(item.x1 for item in grp)
        y1 = min(item.y1 for item in grp)
        x2 = max(item.x2 for item in grp)
        y2 = max(item.y2 for item in grp)
        merged_text = "".join(item.text.strip() for item in grp)
        avg_h = sum(item.height for item in grp) / len(grp)
        bg = sample_bg_rgb(frame_bgr, x1, y1, x2, y2)
        blocks.append(
            TextBlock(
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                text=merged_text,
                avg_line_height=avg_h,
                is_paragraph=len(grp) > 1,
                bg_rgb=bg,
            )
        )
    return blocks


class ChineseOcrEngine:
    def __init__(self, min_confidence: float = 0.60) -> None:
        self.min_confidence = min_confidence
        # Skip 180-degree angle classifier for standard upright game/app UI (~40% faster OCR)
        self._ocr = RapidOCR(use_cls=False)

    def detect_blocks(self, frame_bgr: np.ndarray) -> list[TextBlock]:
        result, _ = self._ocr(frame_bgr)
        if not result:
            return []

        lines: list[OcrLine] = []
        for item in result:
            box, text, score = item[0], str(item[1]).strip(), float(item[2])
            if score < self.min_confidence:
                continue
            if not CJK_RE.search(text):
                continue

            xs = [int(pt[0]) for pt in box]
            ys = [int(pt[1]) for pt in box]
            x1, x2 = min(xs), max(xs)
            y1, y2 = min(ys), max(ys)
            if (y2 - y1) < 10 or (x2 - x1) < 10:
                continue

            lines.append(OcrLine(x1=x1, y1=y1, x2=x2, y2=y2, text=text, score=score))

        return merge_ocr_lines(lines, frame_bgr)
