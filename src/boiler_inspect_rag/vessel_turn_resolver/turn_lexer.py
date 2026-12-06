"""Character-to-UTF-8 byte offset mapper and domain lexer for special equipment turns."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .contracts import SpanAnchor

_EQUIPMENT_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("蒸汽锅炉", "boiler"),
    ("热水锅炉", "boiler"),
    ("电站锅炉", "boiler"),
    ("锅炉", "boiler"),
    ("锅筒", "steam_drum"),
    ("压力容器", "pressure_vessel"),
    ("液氨储罐", "pressure_vessel"),
    ("储罐", "pressure_vessel"),
    ("换热器", "heat_exchanger"),
    ("安全阀", "safety_valve"),
    ("对接接头", "weld_seam"),
    ("焊缝", "weld_seam"),
)

_MEDIUM_KEYWORDS: tuple[str, ...] = (
    "饱和蒸汽",
    "过热蒸汽",
    "蒸汽",
    "液氨",
    "湿硫化氢",
    "毒性流体",
    "压缩空气",
)

_ANAPHORA_MARKERS: tuple[str, ...] = (
    "这台设备",
    "这台锅炉",
    "这台容器",
    "这台",
    "该设备",
    "该锅炉",
    "该容器",
    "该阀",
    "上述锅筒",
    "上述设备",
    "它的",
    "它",
    "原参数",
)

_EQUIPMENT_TAG_RE = re.compile(r"(?<![A-Z0-9])([A-Z]{2,4}-\d{3,4}(?:-\d{2})?)(?![A-Z0-9])")
_PRESSURE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(mpa|kpa|bar|kgf/cm2|kgf/cm²)",
    re.IGNORECASE,
)
_STANDARD_HINT_RE = re.compile(
    r"(TSG\s*(?:ZF\s*001|G\s*0001|11|21)(?:-\d{4})?|NB/T\s*47013(?:\.\d+)?(?:-\d{4})?)",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"[a-z0-9./-]+|[\u4e00-\u9fff]+")


@dataclass(frozen=True)
class AlignedNormalization:
    """Holds NFKC-normalized text paired with exact raw char & UTF-8 byte maps."""

    raw_text: str
    norm_text: str
    orig_char_starts: tuple[int, ...]
    orig_char_ends: tuple[int, ...]
    orig_byte_starts: tuple[int, ...]
    orig_byte_ends: tuple[int, ...]

    def slice_anchor(self, norm_start: int, norm_end: int, entity_kind: str, normalized_val: str | None = None) -> SpanAnchor:
        """Map a normalized index range [norm_start, norm_end) back to raw char & UTF-8 byte offsets."""
        if norm_start < 0 or norm_end <= norm_start or norm_end > len(self.norm_text):
            raise ValueError(f"Invalid normalized span [{norm_start}, {norm_end}) for length {len(self.norm_text)}")
        c_start = self.orig_char_starts[norm_start]
        c_end = self.orig_char_ends[norm_end - 1]
        b_start = self.orig_byte_starts[norm_start]
        b_end = self.orig_byte_ends[norm_end - 1]
        surface = self.raw_text[c_start:c_end]
        norm_slice = self.norm_text[norm_start:norm_end] if normalized_val is None else normalized_val
        return SpanAnchor(
            surface=surface,
            normalized=norm_slice,
            entity_kind=entity_kind,
            char_start=c_start,
            char_end=c_end,
            byte_start=b_start,
            byte_end=b_end,
        )


def build_aligned_normalization(raw_text: str) -> AlignedNormalization:
    """Apply NFKC normalization while tracking every output char back to raw char & UTF-8 byte spans."""
    norm_chars: list[str] = []
    c_starts: list[int] = []
    c_ends: list[int] = []
    b_starts: list[int] = []
    b_ends: list[int] = []

    byte_cursor = 0
    for idx, ch in enumerate(raw_text):
        ch_bytes = len(ch.encode("utf-8"))
        # Group base character with any following non-spacing combining marks? No, map each code point
        # accurately; if a combining mark maps to empty or merges, keep exact span of that code point.
        expanded = unicodedata.normalize("NFKC", ch)
        if not expanded:
            byte_cursor += ch_bytes
            continue
        for out_ch in expanded:
            norm_chars.append(out_ch)
            c_starts.append(idx)
            c_ends.append(idx + 1)
            b_starts.append(byte_cursor)
            b_ends.append(byte_cursor + ch_bytes)
        byte_cursor += ch_bytes

    return AlignedNormalization(
        raw_text=raw_text,
        norm_text="".join(norm_chars),
        orig_char_starts=tuple(c_starts),
        orig_char_ends=tuple(c_ends),
        orig_byte_starts=tuple(b_starts),
        orig_byte_ends=tuple(b_ends),
    )


def _convert_pressure_to_mpa(raw_value: str, unit: str) -> float | None:
    try:
        val = Decimal(raw_value)
    except InvalidOperation:
        return None
    u = unit.lower()
    if u == "mpa":
        mpa = val
    elif u == "kpa":
        mpa = val / Decimal("1000")
    elif u == "bar":
        mpa = val / Decimal("10")
    elif u in {"kgf/cm2", "kgf/cm²"}:
        mpa = val * Decimal("0.0980665")
    else:
        return None
    return float(mpa.quantize(Decimal("0.0001")))


def extract_turn_anchors(aligned: AlignedNormalization) -> tuple[list[SpanAnchor], dict[str, object]]:
    """Extract equipment mentions, tags, pressures, standards, and anaphora with verified raw spans."""
    norm = aligned.norm_text
    norm_upper = norm.upper()
    anchors: list[SpanAnchor] = []
    extracted: dict[str, object] = {
        "equipment_type": None,
        "equipment_tag": None,
        "pressure_mpa": None,
        "medium": None,
        "standard_hints": [],
        "has_anaphora": False,
    }

    for kw, eq_type in _EQUIPMENT_KEYWORDS:
        pos = norm.find(kw)
        if pos != -1:
            anchors.append(aligned.slice_anchor(pos, pos + len(kw), "equipment_type", eq_type))
            if extracted["equipment_type"] is None:
                extracted["equipment_type"] = eq_type

    for m in _EQUIPMENT_TAG_RE.finditer(norm_upper):
        tag = m.group(1)
        anchors.append(aligned.slice_anchor(m.start(1), m.end(1), "equipment_tag", tag))
        if extracted["equipment_tag"] is None:
            extracted["equipment_tag"] = tag

    for m in _PRESSURE_RE.finditer(norm):
        mpa = _convert_pressure_to_mpa(m.group(1), m.group(2))
        if mpa is not None:
            anchors.append(aligned.slice_anchor(m.start(), m.end(), "pressure_mpa", f"{mpa:.4f}MPa"))
            if extracted["pressure_mpa"] is None:
                extracted["pressure_mpa"] = mpa

    for m in _STANDARD_HINT_RE.finditer(norm_upper):
        std_norm = re.sub(r"\s+", "-", m.group(1).strip())
        anchors.append(aligned.slice_anchor(m.start(1), m.end(1), "standard_hint", std_norm))
        hints = extracted["standard_hints"]
        assert isinstance(hints, list)
        if std_norm not in hints:
            hints.append(std_norm)

    for med in _MEDIUM_KEYWORDS:
        pos = norm.find(med)
        if pos != -1:
            anchors.append(aligned.slice_anchor(pos, pos + len(med), "medium", med))
            if extracted["medium"] is None:
                extracted["medium"] = med

    for marker in _ANAPHORA_MARKERS:
        pos = norm.find(marker)
        if pos != -1:
            anchors.append(aligned.slice_anchor(pos, pos + len(marker), "anaphora", marker))
            extracted["has_anaphora"] = True
            break

    return anchors, extracted


def tokenize_boiler_terms(text: str) -> tuple[str, ...]:
    """Tokenize normalized Chinese/ASCII special equipment query text into search terms."""
    norm = unicodedata.normalize("NFKC", text).lower()
    raw_parts = _TOKEN_RE.findall(norm)
    tokens: list[str] = []
    seen: set[str] = set()
    domain_terms = (
        "水压试验", "耐压试验", "液压试验", "气压试验", "整定压力", "密封试验", "回座压力",
        "锅炉", "锅筒", "压力容器", "液氨", "安全阀", "射线检测", "无损检测", "底片黑度",
        "透照厚度比", "像质计", "焊缝", "咬边", "测厚", "铅封", "保压", "设计压力", "工作压力",
        "饱和蒸汽", "湿硫化氢", "应力腐蚀", "tsg", "nb/t", "47013", "zf001", "mpa",
    )
    for term in domain_terms:
        if term in norm and term not in seen:
            seen.add(term)
            tokens.append(term)
    for part in raw_parts:
        if len(part) >= 2 and part not in seen:
            seen.add(part)
            tokens.append(part)
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", part):
            for idx in range(len(part) - 1):
                bg = part[idx : idx + 2]
                if bg not in seen:
                    seen.add(bg)
                    tokens.append(bg)
    return tuple(tokens)
