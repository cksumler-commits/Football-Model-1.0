from __future__ import annotations

import io
import importlib
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import pymupdf as fitz  # PyMuPDF

try:
    Image = importlib.import_module("PIL.Image")
    pytesseract = importlib.import_module("pytesseract")

    _OCR_AVAILABLE = True
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    pytesseract = None  # type: ignore[assignment]
    _OCR_AVAILABLE = False


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass
class TextElement:
    """A positioned text fragment from native PDF text or OCR."""
    page: int
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    font_size: float = 0.0
    is_bold: bool = False
    column_idx: int = 0
    source: str = "pdf_text"  # "pdf_text" | "ocr"
    ocr_confidence: float | None = None

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2.0

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2.0

    @property
    def height_px(self) -> float:
        return max(0.0, self.y1 - self.y0)


@dataclass
class FieldExtraction:
    """Extracted value for a single roster field with traceability."""
    value: Any = None
    confidence: float = 0.0
    status: str = "unidentified"  # confident | needs_review | unidentified | possible_misassociation
    raw_text: str = ""
    evidence: list[str] = field(default_factory=list)
    bbox: tuple[float, float, float, float] | None = None


@dataclass
class ReconstructedPlayer:
    """Reconstructed player record with provenance, confidence, and flags."""
    record_id: str
    page: int
    column_idx: int
    bbox: tuple[float, float, float, float]
    jersey_number: FieldExtraction = field(default_factory=FieldExtraction)
    first_name: FieldExtraction = field(default_factory=FieldExtraction)
    last_name: FieldExtraction = field(default_factory=FieldExtraction)
    full_name: FieldExtraction = field(default_factory=FieldExtraction)
    position: FieldExtraction = field(default_factory=FieldExtraction)
    height: FieldExtraction = field(default_factory=FieldExtraction)
    weight: FieldExtraction = field(default_factory=FieldExtraction)
    class_year: FieldExtraction = field(default_factory=FieldExtraction)
    hometown: FieldExtraction = field(default_factory=FieldExtraction)
    state: FieldExtraction = field(default_factory=FieldExtraction)
    high_school: FieldExtraction = field(default_factory=FieldExtraction)
    previous_college: FieldExtraction = field(default_factory=FieldExtraction)
    transfer_info: FieldExtraction = field(default_factory=FieldExtraction)
    extra_fields: dict[str, str] = field(default_factory=dict)
    unassigned_tokens: list[str] = field(default_factory=list)
    raw_lines: list[str] = field(default_factory=list)
    overall_confidence: float = 0.0
    needs_review: bool = False
    warnings: list[str] = field(default_factory=list)
    association_evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RosterExtractionResult:
    """Full output of a roster PDF extraction run."""
    source_path: str
    pages_processed: int
    records_per_page: dict[int, int]
    players: list[ReconstructedPlayer]
    potential_duplicates: list[dict[str, Any]]
    unassigned_page_elements: list[dict[str, Any]]
    discovered_columns: list[str]
    diagnostics: dict[str, Any]

    def to_rows(self) -> list[dict[str, Any]]:
        """Return flat tabular-friendly dicts suitable for UI tables or DataFrames."""
        rows: list[dict[str, Any]] = []
        for p in self.players:
            rows.append({
                "record_id": p.record_id,
                "page": p.page,
                "column": p.column_idx,
                "jersey_number": p.jersey_number.value,
                "full_name": p.full_name.value,
                "first_name": p.first_name.value,
                "last_name": p.last_name.value,
                "position": p.position.value,
                "height": p.height.value,
                "weight": p.weight.value,
                "class_year": p.class_year.value,
                "hometown": p.hometown.value,
                "state": p.state.value,
                "high_school": p.high_school.value,
                "previous_college": p.previous_college.value,
                "transfer_info": p.transfer_info.value,
                "extra_info": " | ".join(f"{k}: {v}" for k, v in p.extra_fields.items()) if p.extra_fields else "",
                "confidence": round(p.overall_confidence, 3),
                "needs_review": p.needs_review,
                "warnings": "; ".join(p.warnings),
            })
        return rows

    def map_records(
        self,
        field_mapping: dict[str, str],
        custom_transforms: dict[str, Callable[[dict[str, Any]], Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Map extracted player rows to target application/database field names."""
        custom_transforms = custom_transforms or {}
        mapped_rows: list[dict[str, Any]] = []
        for row in self.to_rows():
            out: dict[str, Any] = {}
            for src_col, target_field in field_mapping.items():
                if not target_field or src_col not in row:
                    continue
                out[target_field] = row[src_col]
            for target_field, fn in custom_transforms.items():
                out[target_field] = fn(row)
            out["_provenance"] = {
                "record_id": row["record_id"],
                "page": row["page"],
                "confidence": row["confidence"],
                "needs_review": row["needs_review"],
                "warnings": row["warnings"],
            }
            mapped_rows.append(out)
        return mapped_rows


# ---------------------------------------------------------------------------
# Football Domain Patterns & Lookup Sets
# ---------------------------------------------------------------------------

FOOTBALL_POSITIONS = {
    "QB", "RB", "FB", "TB", "HB", "WR", "TE",
    "OL", "OT", "OG", "C", "LT", "RT", "LG", "RG",
    "DL", "DE", "DT", "NT",
    "LB", "ILB", "OLB", "MLB", "EDGE", "JACK", "STAR", "NICKEL", "NB",
    "DB", "CB", "S", "FS", "SS", "SAF",
    "K", "PK", "P", "LS", "KR", "PR", "ATH", "SPEC",
}

NAME_SUFFIXES = {"JR", "JR.", "SR", "SR.", "II", "III", "IV", "V"}

PRIME_CHARS = {"'", "′", "’", '"', "″", "”"}

CLASS_YEAR_MAP = {
    "FR": "Freshman", "FRESHMAN": "Freshman",
    "R-FR": "Redshirt Freshman", "RS FR": "Redshirt Freshman", "FR (RS)": "Redshirt Freshman",
    "SO": "Sophomore", "SOPHOMORE": "Sophomore",
    "R-SO": "Redshirt Sophomore", "RS SO": "Redshirt Sophomore", "SO (RS)": "Redshirt Sophomore",
    "JR": "Junior", "JUNIOR": "Junior",
    "R-JR": "Redshirt Junior", "RS JR": "Redshirt Junior", "JR (RS)": "Redshirt Junior",
    "SR": "Senior", "SENIOR": "Senior",
    "R-SR": "Redshirt Senior", "RS SR": "Redshirt Senior", "SR (RS)": "Redshirt Senior",
    "GR": "Graduate", "GRAD": "Graduate", "GRADUATE": "Graduate",
    "5TH": "5th Year", "FIFTH YEAR": "5th Year", "5TH YEAR": "5th Year",
}

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN",
    "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV",
    "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN",
    "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
}

SECTION_HEADER_PATTERNS = re.compile(
    r"^(OFFENSE|DEFENSE|SPECIAL\s+TEAMS?|SPECIALISTS?|QUARTERBACKS?|RUNNING\s+BACKS?|"
    r"WIDE\s+RECEIVERS?|TIGHT\s+ENDS?|OFFENSIVE\s+LINE|DEFENSIVE\s+LINE|LINEBACKERS?|"
    r"DEFENSIVE\s+BACKS?|CORNERBACKS?|SAFETIES|ALPHABETICAL\s+ROSTER|NUMERICAL\s+ROSTER|"
    r"ROSTER(\s+BY\s+\w+)?|COACHING\s+STAFF|STAFF|\d{4}\s+FOOTBALL\s+ROSTER)$",
    re.IGNORECASE,
)

TABLE_HEADER_WORDS = {
    "NO", "NO.", "#", "NUM", "NUMBER", "NAME", "PLAYER", "POS", "POS.", "POSITION",
    "HT", "HT.", "HEIGHT", "WT", "WT.", "WEIGHT", "YR", "YR.", "CL", "CL.", "CLASS",
    "HOMETOWN", "HIGH SCHOOL", "PREVIOUS SCHOOL", "LAST SCHOOL", "MAJOR",
}

HEIGHT_RE = re.compile(r"\b([567])\s*[-'′’]\s*(\d{1,2})\s*(?:''|\"|″|”|ft|in)?")
WEIGHT_RE = re.compile(r"\b(1[5-9]\d|2\d\d|3[0-9]\d|4[0-4]\d)\s*(?:lbs?|#|pounds?)?\b", re.IGNORECASE)
JERSEY_RE = re.compile(r"^#?\s*(\d{1,2})(?:\b|\s)")
STANDALONE_JERSEY_RE = re.compile(r"^#?\s*(\d{1,2})$")
CLASS_RE = re.compile(
    r"\b(FIFTH\s+YEAR|5TH\s+YEAR|R-?FR|RS\s*FR|R-?SO|RS\s*SO|R-?JR|RS\s*JR|R-?SR|RS\s*SR|"
    r"FRESHMAN|SOPHOMORE|JUNIOR|SENIOR|GRADUATE|GRAD|FR|SO|JR|SR|GR|5TH)(?:\.)?\b",
    re.IGNORECASE,
)
CITY_STATE_RE = re.compile(r"\b([A-Za-z .'-]+),\s*([A-Z]{2})\b")
HIGH_SCHOOL_RE = re.compile(
    r"\b([A-Za-z0-9 .'-]+(?:\s+(?:HS|High\s+School|Prep|Academy|School|Catholic|Christian|Central|North|South|East|West)))\b",
    re.IGNORECASE,
)
COLLEGE_TRANSFER_RE = re.compile(
    r"\b(TRANSFER|TRANSFERRED|FORMERLY\s+(?:AT|OF)|PREVIOUSLY\s+(?:AT|OF)|JUCO|[A-Za-z .'-]+\s+"
    r"(?:University|College|State|Tech|CC|JC|Oregon|Ohio\s+State|Alabama|Georgia|LSU|Texas|Oklahoma|Michigan))\b",
    re.IGNORECASE,
)
URL_OR_TIMESTAMP_RE = re.compile(
    r"(https?://|www\.|\b\d{1,2}/\d{1,2}/\d{2,4},?\s+\d{1,2}:\d{2}\s*(?:AM|PM)?\b|^\d+/\d+$)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Extraction Engine
# ---------------------------------------------------------------------------

class PDFRosterExtractor:
    """Layout-aware football roster PDF extractor and reconstructor."""

    def __init__(
        self,
        enable_ocr: bool = True,
        ocr_min_chars_threshold: int = 35,
        ocr_dpi: int = 300,
        ocr_lang: str = "eng",
    ) -> None:
        self.enable_ocr = enable_ocr and _OCR_AVAILABLE
        self.ocr_min_chars_threshold = ocr_min_chars_threshold
        self.ocr_dpi = ocr_dpi
        self.ocr_lang = ocr_lang

    def extract_from_pdf(self, pdf_path: str | Path) -> RosterExtractionResult:
        path = Path(pdf_path)
        doc = fitz.open(str(path))
        players: list[ReconstructedPlayer] = []
        unassigned_page_elements: list[dict[str, Any]] = []
        records_per_page: dict[int, int] = {}

        try:
            for page_idx in range(len(doc)):
                page_num = page_idx + 1
                page = doc[page_idx]
                elements = self._extract_page_elements(page, page_num)
                if not elements:
                    records_per_page[page_num] = 0
                    continue

                content_elements, chrome_elements = self._separate_page_chrome(elements, page.rect.height)
                for u in chrome_elements:
                    unassigned_page_elements.append({
                        "page": page_num,
                        "column": 0,
                        "text": u.text,
                        "bbox": (u.x0, u.y0, u.x1, u.y1),
                        "source": u.source,
                        "reason": "page_chrome_or_header",
                    })

                panels = self._detect_roster_panels(content_elements, page.rect.width)
                for el in content_elements:
                    el.column_idx = self._assign_panel(el.cx, panels)

                page_players: list[ReconstructedPlayer] = []
                for panel_idx in range(len(panels)):
                    panel_elements = [e for e in content_elements if e.column_idx == panel_idx]
                    if not panel_elements:
                        continue
                    panel_players, panel_unassigned = self._reconstruct_panel_players(
                        panel_elements, page_num, panel_idx, len(players) + len(page_players) + 1
                    )
                    page_players.extend(panel_players)
                    for u in panel_unassigned:
                        unassigned_page_elements.append({
                            "page": page_num,
                            "column": panel_idx,
                            "text": u.text,
                            "bbox": (u.x0, u.y0, u.x1, u.y1),
                            "source": u.source,
                            "reason": "unassociated_token",
                        })

                players.extend(page_players)
                records_per_page[page_num] = len(page_players)
        finally:
            doc.close()

        duplicates = self._detect_potential_duplicates(players)
        discovered_columns = self._discover_columns(players)
        diagnostics = self._build_diagnostics(
            pages_processed=len(records_per_page),
            records_per_page=records_per_page,
            players=players,
            duplicates=duplicates,
            unassigned_page_elements=unassigned_page_elements,
        )

        return RosterExtractionResult(
            source_path=str(path),
            pages_processed=len(records_per_page),
            records_per_page=records_per_page,
            players=players,
            potential_duplicates=duplicates,
            unassigned_page_elements=unassigned_page_elements,
            discovered_columns=discovered_columns,
            diagnostics=diagnostics,
        )

    def _extract_page_elements(self, page: fitz.Page, page_num: int) -> list[TextElement]:
        native_text = page.get_text("text").strip()
        if len(native_text) >= self.ocr_min_chars_threshold or not self.enable_ocr:
            return self._extract_native_spans(page, page_num)
        return self._extract_ocr_elements(page, page_num)

    def _extract_native_spans(self, page: fitz.Page, page_num: int) -> list[TextElement]:
        data = page.get_text("dict")
        elements: list[TextElement] = []
        for block in data.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    txt = " ".join(span.get("text", "").split())
                    if not txt:
                        continue
                    x0, y0, x1, y1 = span["bbox"]
                    font_name = span.get("font", "")
                    flags = span.get("flags", 0)
                    is_bold = bool(flags & 16) or any(k in font_name.lower() for k in ("bold", "black", "heavy"))
                    elements.append(
                        TextElement(
                            page=page_num,
                            text=txt,
                            x0=float(x0),
                            y0=float(y0),
                            x1=float(x1),
                            y1=float(y1),
                            font_size=float(span.get("size", 0.0)),
                            is_bold=is_bold,
                            source="pdf_text",
                        )
                    )
        return elements

    def _extract_ocr_elements(self, page: fitz.Page, page_num: int) -> list[TextElement]:
        if not _OCR_AVAILABLE:
            return []
        pix = page.get_pixmap(dpi=self.ocr_dpi)
        scale_x = page.rect.width / max(1.0, float(pix.width))
        scale_y = page.rect.height / max(1.0, float(pix.height))
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        ocr_data = pytesseract.image_to_data(img, lang=self.ocr_lang, output_type=pytesseract.Output.DICT)

        elements: list[TextElement] = []
        count = len(ocr_data.get("text", []))
        for i in range(count):
            txt = " ".join(str(ocr_data["text"][i]).split())
            if not txt:
                continue
            conf_raw = ocr_data["conf"][i]
            try:
                conf_val = float(conf_raw)
            except (TypeError, ValueError):
                conf_val = -1.0
            if conf_val < 0:
                continue
            x0 = float(ocr_data["left"][i]) * scale_x
            y0 = float(ocr_data["top"][i]) * scale_y
            x1 = x0 + float(ocr_data["width"][i]) * scale_x
            y1 = y0 + float(ocr_data["height"][i]) * scale_y
            elements.append(
                TextElement(
                    page=page_num,
                    text=txt,
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                    font_size=max(1.0, y1 - y0),
                    source="ocr",
                    ocr_confidence=conf_val / 100.0,
                )
            )
        return elements

    @staticmethod
    def _separate_page_chrome(
        elements: list[TextElement], page_height: float
    ) -> tuple[list[TextElement], list[TextElement]]:
        content: list[TextElement] = []
        chrome: list[TextElement] = []
        top_margin = min(36.0, page_height * 0.045)
        bottom_margin = page_height - min(32.0, page_height * 0.04)

        for el in elements:
            txt = el.text.strip()
            if URL_OR_TIMESTAMP_RE.search(txt):
                chrome.append(el)
            elif (el.y1 <= top_margin or el.y0 >= bottom_margin) and not JERSEY_RE.match(txt):
                chrome.append(el)
            else:
                content.append(el)
        return content, chrome

    def _detect_roster_panels(
        self, elements: list[TextElement], page_width: float
    ) -> list[tuple[float, float]]:
        if len(elements) < 8:
            return [(0.0, page_width)]

        rows = self._group_into_visual_lines(elements)
        anchor_x_pairs: list[tuple[float, float]] = []
        for row in rows:
            row_anchors: list[float] = []
            for idx, el in enumerate(row):
                txt = el.text.strip()
                if STANDALONE_JERSEY_RE.match(txt) or (
                    JERSEY_RE.match(txt)
                    and len(txt.split()) >= 2
                    and any(self._looks_like_name_token(p) for p in txt.split()[1:])
                ):
                    if idx == 0 or el.x0 > page_width * 0.42:
                        row_anchors.append(el.x0)
            if len(row_anchors) >= 2 and (max(row_anchors) - min(row_anchors)) > page_width * 0.32:
                anchor_x_pairs.append((min(row_anchors), max(row_anchors)))

        if len(anchor_x_pairs) < 3:
            return [(0.0, page_width)]

        split_x = sum((a + b) / 2.0 for a, b in anchor_x_pairs) / len(anchor_x_pairs)
        return [(0.0, split_x), (split_x, page_width)]

    @staticmethod
    def _assign_panel(cx: float, panels: list[tuple[float, float]]) -> int:
        for idx, (left, right) in enumerate(panels):
            if left <= cx <= right:
                return idx
        return 0

    def _group_into_visual_lines(self, elements: list[TextElement]) -> list[list[TextElement]]:
        ordered = sorted(elements, key=lambda e: (e.cy, e.x0))
        lines: list[list[TextElement]] = []
        for el in ordered:
            placed = False
            for line in lines:
                line_cy = sum(item.cy for item in line) / len(line)
                line_h = max((item.height_px for item in line), default=10.0)
                y_tol = max(5.0, min(11.0, line_h * 0.6))
                if abs(el.cy - line_cy) <= y_tol:
                    line.append(el)
                    line.sort(key=lambda item: item.x0)
                    placed = True
                    break
            if not placed:
                lines.append([el])
        lines.sort(key=lambda l: sum(item.cy for item in l) / len(l))
        return lines

    def _merge_split_height_spans(self, elements: list[TextElement]) -> list[TextElement]:
        """
        Combine adjacent/nearby height spans like '6', '′', '4″' on the same horizontal row
        into a single '6\'4"' TextElement, and consume adjacent stray prime/quote spans.
        """
        if len(elements) < 2:
            return elements

        ordered = sorted(elements, key=lambda e: (e.cy, e.x0))
        used: set[int] = set()
        merged: list[TextElement] = []

        for i, el in enumerate(ordered):
            if i in used:
                continue
            ft_match = re.fullmatch(r"([567])", el.text.strip())
            if ft_match:
                ft = ft_match.group(1)
                chain_indices = [i]
                inch_val: str | None = None
                saw_prime = False
                for j in range(i + 1, len(ordered)):
                    if j in used:
                        continue
                    nxt = ordered[j]
                    if abs(nxt.cy - el.cy) > 7.5:
                        break
                    if nxt.x0 - ordered[chain_indices[-1]].x1 > 45.0:
                        break
                    ntxt = nxt.text.strip()
                    if ntxt in PRIME_CHARS:
                        saw_prime = True
                        chain_indices.append(j)
                    elif re.fullmatch(r"(\d{1,2})(?:''|\"|″|”)?", ntxt):
                        im = re.match(r"(\d{1,2})(?:''|\"|″|”)?", ntxt)
                        if im and 0 <= int(im.group(1)) <= 11:
                            inch_val = str(int(im.group(1)))
                            chain_indices.append(j)
                            break
                    elif re.fullmatch(r"['′’]\s*(\d{1,2})(?:''|\"|″|”)?", ntxt):
                        im = re.match(r"['′’]\s*(\d{1,2})(?:''|\"|″|”)?", ntxt)
                        if im and 0 <= int(im.group(1)) <= 11:
                            saw_prime = True
                            inch_val = str(int(im.group(1)))
                            chain_indices.append(j)
                            break
                    else:
                        break

                if inch_val is not None and (saw_prime or len(chain_indices) >= 2):
                    # Also absorb any immediately adjacent stray prime/quote mark after the inch span
                    last_idx = chain_indices[-1]
                    for k in range(last_idx + 1, len(ordered)):
                        if k in used:
                            continue
                        tail = ordered[k]
                        if abs(tail.cy - el.cy) <= 7.5 and (tail.x0 - ordered[last_idx].x1) <= 22.0 and tail.text.strip() in PRIME_CHARS:
                            chain_indices.append(k)
                            last_idx = k
                        else:
                            break

                    for idx_c in chain_indices:
                        used.add(idx_c)
                    group_els = [ordered[idx_c] for idx_c in chain_indices]
                    merged.append(
                        TextElement(
                            page=el.page,
                            text=f"{ft}'{inch_val}\"",
                            x0=min(g.x0 for g in group_els),
                            y0=min(g.y0 for g in group_els),
                            x1=max(g.x1 for g in group_els),
                            y1=max(g.y1 for g in group_els),
                            font_size=el.font_size,
                            is_bold=el.is_bold,
                            column_idx=el.column_idx,
                            source=el.source,
                            ocr_confidence=el.ocr_confidence,
                        )
                    )
                    continue

            used.add(i)
            merged.append(el)

        # Clean up any leftover standalone prime/quote spans sitting right next to a merged height
        height_els = [m for m in merged if re.fullmatch(r"[567]'\d{1,2}\"", m.text.strip())]
        cleaned: list[TextElement] = []
        for m in merged:
            if m.text.strip() in PRIME_CHARS and any(
                abs(m.cy - h.cy) <= 7.5 and abs(m.x0 - h.x1) <= 25.0 for h in height_els
            ):
                continue
            cleaned.append(m)

        return cleaned

    def _is_section_or_table_header(self, line_text: str, line: list[TextElement]) -> bool:
        cleaned = line_text.strip()
        if not cleaned or len(cleaned) > 85:
            return False
        if SECTION_HEADER_PATTERNS.match(cleaned):
            return True
        upper_tokens = [t.strip(":,") for t in cleaned.upper().split()]
        if upper_tokens and all(t in TABLE_HEADER_WORDS for t in upper_tokens):
            return True
        if cleaned.isupper() and len(cleaned.split()) <= 4 and not re.search(r"\d", cleaned):
            return True
        avg_font = sum(e.font_size for e in line) / max(1, len(line))
        if all(e.is_bold for e in line) and avg_font >= 12.0 and not re.search(r"\d", cleaned):
            return True
        return False

    @staticmethod
    def _line_has_jersey_anchor(line: list[TextElement]) -> tuple[bool, str | None]:
        if not line:
            return False, None
        first_txt = line[0].text.strip()
        m = JERSEY_RE.match(first_txt)
        if m:
            num = int(m.group(1))
            if 0 <= num <= 99:
                rest_first = JERSEY_RE.sub("", first_txt).strip()
                second_txt = line[1].text.strip() if len(line) > 1 else ""
                candidate = rest_first or second_txt
                if candidate and any(re.match(r"^[A-Za-z]{2,}", tok) for tok in candidate.split()):
                    return True, str(num)
        return False, None

    @staticmethod
    def _looks_like_name_token(tok: str) -> bool:
        t = tok.strip(",")
        if not t or len(t) < 2:
            return False
        upper = t.upper()
        if upper in NAME_SUFFIXES:
            return True
        clean_upper = t.strip(".").upper()
        if clean_upper in FOOTBALL_POSITIONS or clean_upper in US_STATES or clean_upper in CLASS_YEAR_MAP:
            return False
        if clean_upper in {"FIFTH", "YEAR", "5TH", "SCHOOL", "HIGH", "PREP", "ACADEMY", "UNIVERSITY", "COLLEGE"}:
            return False
        if re.match(r"^[A-Za-z][A-Za-z'.-]*$", t):
            return True
        return False

    @staticmethod
    def _looks_like_school_or_college_span(txt: str) -> bool:
        t = txt.strip()
        if HIGH_SCHOOL_RE.search(t) or COLLEGE_TRANSFER_RE.search(t):
            return True
        if "/" in t and any(
            w in t.lower()
            for w in ("school", "hs", "prep", "academy", "catholic", "university", "college", "state", "oregon", "ohio")
        ):
            return True
        return False

    @classmethod
    def _clean_player_name_string(cls, raw_name: str, detected_position: str | None) -> str:
        """Trim trailing position tokens or extra words after suffixes like Jr./Sr./III."""
        tokens = raw_name.strip().split()
        # Strip trailing position token if attached to the same line (e.g., "Nolan James Jr. RB")
        while len(tokens) >= 2:
            last_clean = tokens[-1].strip(",").upper()
            if last_clean in FOOTBALL_POSITIONS or (detected_position and last_clean == detected_position.upper()):
                tokens.pop()
            else:
                break

        # If a name suffix (Jr., Sr., II, III, IV, V) appears, keep through the suffix and stop
        trimmed: list[str] = []
        for tok in tokens:
            trimmed.append(tok)
            if tok.strip(",").upper() in NAME_SUFFIXES and len(trimmed) >= 2:
                break

        cleaned = " ".join(trimmed).strip().rstrip(",")
        if "," in cleaned:
            parts = [p.strip() for p in cleaned.split(",", 1)]
            if len(parts) == 2 and parts[0] and parts[1]:
                cleaned = f"{parts[1]} {parts[0]}"
        return cleaned

    def _reconstruct_panel_players(
        self,
        panel_elements: list[TextElement],
        page_num: int,
        panel_idx: int,
        start_seq: int,
    ) -> tuple[list[ReconstructedPlayer], list[TextElement]]:
        prepared_elements = self._merge_split_height_spans(panel_elements)
        lines = self._group_into_visual_lines(prepared_elements)
        unassigned: list[TextElement] = []
        blocks: list[list[list[TextElement]]] = []
        current_block: list[list[TextElement]] = []
        current_section: str | None = None

        for line in lines:
            line_text = " ".join(e.text.strip() for e in line if e.text.strip()).strip()
            if not line_text:
                continue

            if self._is_section_or_table_header(line_text, line):
                if current_block:
                    blocks.append(current_block)
                    current_block = []
                current_section = line_text
                unassigned.extend(line)
                continue

            has_jersey, _ = self._line_has_jersey_anchor(line)
            if has_jersey:
                if current_block:
                    blocks.append(current_block)
                current_block = [line]
            elif current_block:
                if len(current_block) >= 2 and self._looks_like_new_player_line(line):
                    blocks.append(current_block)
                    current_block = [line]
                else:
                    current_block.append(line)
            else:
                unassigned.extend(line)

        if current_block:
            blocks.append(current_block)

        players: list[ReconstructedPlayer] = []
        for idx, block_lines in enumerate(blocks):
            rec_id = f"P{page_num:02d}-C{panel_idx + 1}-{start_seq + idx:03d}"
            player = self._build_player_from_block(
                record_id=rec_id,
                page_num=page_num,
                col_idx=panel_idx,
                block_lines=block_lines,
                section_context=current_section,
            )
            players.append(player)

        return players, unassigned

    def _looks_like_new_player_line(self, line: list[TextElement]) -> bool:
        tokens = [e.text.strip() for e in line if e.text.strip()]
        if len(tokens) < 2:
            return False
        has_name_pair = (
            self._looks_like_name_token(tokens[0])
            and len(tokens) > 1
            and self._looks_like_name_token(tokens[1])
        )
        has_pos = any(t.upper().strip(",") in FOOTBALL_POSITIONS for t in tokens)
        has_ht_wt = bool(HEIGHT_RE.search(" ".join(tokens)) or WEIGHT_RE.search(" ".join(tokens)))
        return has_name_pair and (has_pos or has_ht_wt)

    def _build_player_from_block(
        self,
        record_id: str,
        page_num: int,
        col_idx: int,
        block_lines: list[list[TextElement]],
        section_context: str | None,
    ) -> ReconstructedPlayer:
        all_els = [e for line in block_lines for e in line]
        x0 = min(e.x0 for e in all_els)
        y0 = min(e.y0 for e in all_els)
        x1 = max(e.x1 for e in all_els)
        y1 = max(e.y1 for e in all_els)
        raw_lines = [" ".join(e.text.strip() for e in line if e.text.strip()) for line in block_lines]
        joined_text = " | ".join(raw_lines)

        player = ReconstructedPlayer(
            record_id=record_id,
            page=page_num,
            column_idx=col_idx,
            bbox=(x0, y0, x1, y1),
            raw_lines=raw_lines,
        )
        if section_context:
            player.association_evidence.append(f"section_header:{section_context}")

        consumed_indices: set[int] = set()
        name_override_from_leading_span: str | None = None
        leading_name_bbox: tuple[float, float, float, float] | None = None

        # 1. Jersey number
        for idx, el in enumerate(all_els):
            if idx > 2:
                break
            txt = el.text.strip()
            m_standalone = STANDALONE_JERSEY_RE.match(txt)
            m_leading = JERSEY_RE.match(txt)
            if m_standalone and 0 <= int(m_standalone.group(1)) <= 99:
                val = str(int(m_standalone.group(1)))
                conf = 0.95 if el.source == "pdf_text" else max(0.55, (el.ocr_confidence or 0.75) * 0.9)
                player.jersey_number = FieldExtraction(
                    value=val,
                    confidence=conf,
                    status="confident" if conf >= 0.8 else "needs_review",
                    raw_text=txt,
                    evidence=["leading_jersey_token", f"source:{el.source}"],
                    bbox=(el.x0, el.y0, el.x1, el.y1),
                )
                consumed_indices.add(idx)
                break
            if m_leading and 0 <= int(m_leading.group(1)) <= 99:
                val = str(int(m_leading.group(1)))
                remainder = JERSEY_RE.sub("", txt, count=1).strip()
                conf = 0.94 if el.source == "pdf_text" else 0.75
                player.jersey_number = FieldExtraction(
                    value=val,
                    confidence=conf,
                    status="confident" if conf >= 0.8 else "needs_review",
                    raw_text=m_leading.group(1),
                    evidence=["combined_jersey_name_span", f"source:{el.source}"],
                    bbox=(el.x0, el.y0, el.x1, el.y1),
                )
                if remainder:
                    name_override_from_leading_span = remainder
                    leading_name_bbox = (el.x0, el.y0, el.x1, el.y1)
                consumed_indices.add(idx)
                break

        if player.jersey_number.value is None:
            player.jersey_number.status = "unidentified"
            player.warnings.append("Missing or unanchored jersey number")

        # 2. Height
        for idx, el in enumerate(all_els):
            if idx in consumed_indices:
                continue
            hm = HEIGHT_RE.search(el.text)
            if hm:
                ft, inch = int(hm.group(1)), int(hm.group(2))
                if 0 <= inch <= 11:
                    norm_ht = f"{ft}'{inch}\""
                    conf = 0.93 if el.source == "pdf_text" else 0.72
                    player.height = FieldExtraction(
                        value=norm_ht,
                        confidence=conf,
                        status="confident" if conf >= 0.8 else "needs_review",
                        raw_text=hm.group(0),
                        evidence=["height_pattern"],
                        bbox=(el.x0, el.y0, el.x1, el.y1),
                    )
                    consumed_indices.add(idx)
                    break

        # 3. Class year (including "Fifth Year")
        for idx, el in enumerate(all_els):
            if idx in consumed_indices:
                continue
            cm = CLASS_RE.search(el.text.strip())
            if cm:
                key = re.sub(r"\s+", " ", cm.group(1).upper())
                norm_cls = CLASS_YEAR_MAP.get(key, cm.group(1).title())
                conf = 0.92 if el.source == "pdf_text" else 0.72
                player.class_year = FieldExtraction(
                    value=norm_cls,
                    confidence=conf,
                    status="confident" if conf >= 0.8 else "needs_review",
                    raw_text=cm.group(0),
                    evidence=["class_year_pattern"],
                    bbox=(el.x0, el.y0, el.x1, el.y1),
                )
                # Only consume full element if short/standalone; otherwise strip matched class text
                if len(el.text.strip()) <= 20:
                    consumed_indices.add(idx)
                else:
                    el.text = CLASS_RE.sub("", el.text).strip()
                break

        # 4. Position
        for idx, el in enumerate(all_els):
            if idx in consumed_indices:
                continue
            tok = el.text.strip().upper().strip(",")
            parts = [p.strip() for p in tok.split("/") if p.strip()]
            if parts and all(p in FOOTBALL_POSITIONS for p in parts):
                conf = 0.93 if el.source == "pdf_text" else 0.75
                player.position = FieldExtraction(
                    value=tok,
                    confidence=conf,
                    status="confident" if conf >= 0.8 else "needs_review",
                    raw_text=el.text.strip(),
                    evidence=["football_position_match"],
                    bbox=(el.x0, el.y0, el.x1, el.y1),
                )
                consumed_indices.add(idx)
                break

        # 5. Weight
        for idx, el in enumerate(all_els):
            if idx in consumed_indices:
                continue
            wm = WEIGHT_RE.search(el.text.strip())
            if wm and len(el.text.strip()) <= 12:
                wt_val = int(wm.group(1))
                has_unit = bool(re.search(r"(?:lbs?|#|pounds?)", wm.group(0), re.IGNORECASE))
                if wt_val >= 145:
                    conf = 0.92 if (has_unit or el.text.strip().isdigit()) else 0.78
                    player.weight = FieldExtraction(
                        value=wt_val,
                        confidence=conf,
                        status="confident" if conf >= 0.8 else "needs_review",
                        raw_text=wm.group(0),
                        evidence=["weight_pattern"],
                        bbox=(el.x0, el.y0, el.x1, el.y1),
                    )
                    consumed_indices.add(idx)
                    break

        # 6. Hometown & State ("City, ST")
        for idx, el in enumerate(all_els):
            if idx in consumed_indices:
                continue
            csm = CITY_STATE_RE.search(el.text)
            if csm and csm.group(2).upper() in US_STATES:
                city = csm.group(1).strip()
                st = csm.group(2).upper()
                conf = 0.89 if el.source == "pdf_text" else 0.7
                player.hometown = FieldExtraction(
                    value=f"{city}, {st}",
                    confidence=conf,
                    status="confident" if conf >= 0.8 else "needs_review",
                    raw_text=csm.group(0),
                    evidence=["city_state_pattern"],
                    bbox=(el.x0, el.y0, el.x1, el.y1),
                )
                player.state = FieldExtraction(
                    value=st,
                    confidence=conf,
                    status="confident" if conf >= 0.8 else "needs_review",
                    raw_text=st,
                    evidence=["us_state_code"],
                    bbox=(el.x0, el.y0, el.x1, el.y1),
                )
                if "/" in el.text:
                    after_slash = el.text.split("/", 1)[1].strip()
                    if after_slash and player.high_school.value is None:
                        player.high_school = FieldExtraction(
                            value=after_slash,
                            confidence=0.84,
                            status="confident",
                            raw_text=after_slash,
                            evidence=["slash_separated_school"],
                            bbox=(el.x0, el.y0, el.x1, el.y1),
                        )
                consumed_indices.add(idx)
                break

        # 7. High school & previous college / transfer info (including slash pairs)
        for idx, el in enumerate(all_els):
            if idx in consumed_indices:
                continue
            txt = el.text.strip()
            if "/" in txt and len(txt.split("/")) == 2:
                left_part, right_part = [p.strip() for p in txt.split("/", 1)]
                left_is_college = bool(COLLEGE_TRANSFER_RE.search(left_part) and not HIGH_SCHOOL_RE.search(left_part))
                right_is_college = bool(COLLEGE_TRANSFER_RE.search(right_part) and not HIGH_SCHOOL_RE.search(right_part))
                left_is_hs = bool(HIGH_SCHOOL_RE.search(left_part))
                right_is_hs = bool(HIGH_SCHOOL_RE.search(right_part))

                if left_part and right_part and (left_is_college or right_is_college or (left_is_hs and not right_is_hs)):
                    if (right_is_college or left_is_hs) and not left_is_college:
                        if player.high_school.value is None:
                            player.high_school = FieldExtraction(
                                value=left_part,
                                confidence=0.85,
                                status="confident",
                                raw_text=left_part,
                                evidence=["slash_pair_high_school"],
                                bbox=(el.x0, el.y0, el.x1, el.y1),
                            )
                        if player.previous_college.value is None:
                            player.previous_college = FieldExtraction(
                                value=right_part,
                                confidence=0.84,
                                status="confident",
                                raw_text=right_part,
                                evidence=["slash_pair_college"],
                                bbox=(el.x0, el.y0, el.x1, el.y1),
                            )
                        consumed_indices.add(idx)
                        continue
                    if left_is_college and not right_is_college:
                        if player.previous_college.value is None:
                            player.previous_college = FieldExtraction(
                                value=left_part,
                                confidence=0.85,
                                status="confident",
                                raw_text=left_part,
                                evidence=["slash_pair_college"],
                                bbox=(el.x0, el.y0, el.x1, el.y1),
                            )
                        if player.high_school.value is None:
                            player.high_school = FieldExtraction(
                                value=right_part,
                                confidence=0.85,
                                status="confident",
                                raw_text=right_part,
                                evidence=["slash_pair_high_school"],
                                bbox=(el.x0, el.y0, el.x1, el.y1),
                            )
                        consumed_indices.add(idx)
                        continue

            hsm = HIGH_SCHOOL_RE.search(txt)
            if hsm and player.high_school.value is None:
                hs_val = hsm.group(1).strip()
                player.high_school = FieldExtraction(
                    value=hs_val,
                    confidence=0.84 if el.source == "pdf_text" else 0.65,
                    status="confident" if el.source == "pdf_text" else "needs_review",
                    raw_text=txt,
                    evidence=["high_school_pattern"],
                    bbox=(el.x0, el.y0, el.x1, el.y1),
                )
                consumed_indices.add(idx)
                continue

            if COLLEGE_TRANSFER_RE.search(txt):
                if re.search(r"\b(TRANSFER|TRANSFERRED|JUCO|FORMERLY|PREVIOUSLY)\b", txt, re.IGNORECASE):
                    if player.transfer_info.value is None:
                        player.transfer_info = FieldExtraction(
                            value=txt,
                            confidence=0.8,
                            status="confident",
                            raw_text=txt,
                            evidence=["transfer_indicator"],
                            bbox=(el.x0, el.y0, el.x1, el.y1),
                        )
                        consumed_indices.add(idx)
                elif player.previous_college.value is None:
                    player.previous_college = FieldExtraction(
                        value=txt,
                        confidence=0.82,
                        status="confident",
                        raw_text=txt,
                        evidence=["college_mention"],
                        bbox=(el.x0, el.y0, el.x1, el.y1),
                    )
                    consumed_indices.add(idx)

        # 8. Name extraction
        name_els: list[TextElement] = []
        if not name_override_from_leading_span:
            for idx, el in enumerate(all_els):
                if idx in consumed_indices:
                    continue
                if self._looks_like_school_or_college_span(el.text):
                    continue
                parts = el.text.replace(",", " ").split()
                candidate_parts = [p for p in parts if self._looks_like_name_token(p)]
                if candidate_parts and len(candidate_parts) == len(parts):
                    name_els.append(el)
                    consumed_indices.add(idx)
                    if len(" ".join(n.text for n in name_els).split()) >= 2:
                        break

        if name_override_from_leading_span or name_els:
            raw_name = (
                name_override_from_leading_span
                if name_override_from_leading_span
                else " ".join(n.text.strip().rstrip(",") for n in name_els).strip()
            )
            full_nm = self._clean_player_name_string(raw_name, player.position.value)
            name_parts = full_nm.split()
            first_nm = name_parts[0] if name_parts else None
            last_nm = " ".join(name_parts[1:]) if len(name_parts) > 1 else None

            conf = 0.9 if (name_override_from_leading_span or all(n.source == "pdf_text" for n in name_els)) else 0.72
            if name_els:
                nbbox = (
                    min(n.x0 for n in name_els),
                    min(n.y0 for n in name_els),
                    max(n.x1 for n in name_els),
                    max(n.y1 for n in name_els),
                )
            else:
                nbbox = leading_name_bbox or player.jersey_number.bbox

            player.full_name = FieldExtraction(
                value=full_nm,
                confidence=conf,
                status="confident" if conf >= 0.8 else "needs_review",
                raw_text=raw_name,
                evidence=["player_name_cluster"],
                bbox=nbbox,
            )
            if first_nm:
                player.first_name = FieldExtraction(
                    value=first_nm,
                    confidence=conf,
                    status="confident" if conf >= 0.8 else "needs_review",
                    raw_text=first_nm,
                    evidence=["name_split_first"],
                    bbox=nbbox,
                )
            if last_nm:
                player.last_name = FieldExtraction(
                    value=last_nm,
                    confidence=conf,
                    status="confident" if conf >= 0.8 else "needs_review",
                    raw_text=last_nm,
                    evidence=["name_split_last"],
                    bbox=nbbox,
                )
        else:
            player.full_name.status = "unidentified"
            player.warnings.append("Could not confidently identify player name")

        # 9. Preserve leftover tokens so nothing is lost
        for idx, el in enumerate(all_els):
            if idx in consumed_indices:
                continue
            txt = el.text.strip()
            if not txt:
                continue
            player.unassigned_tokens.append(txt)
            player.extra_fields[f"extra_{idx + 1}"] = txt

        tracked_fields = [
            player.jersey_number,
            player.full_name,
            player.position,
            player.height,
            player.weight,
            player.class_year,
            player.hometown,
            player.high_school,
            player.previous_college,
            player.transfer_info,
        ]
        present_confs = [f.confidence for f in tracked_fields if f.value is not None and f.confidence > 0]
        player.overall_confidence = (sum(present_confs) / len(present_confs)) if present_confs else 0.0

        if (
            player.full_name.value is None
            or player.overall_confidence < 0.78
            or any(f.status == "needs_review" for f in tracked_fields)
        ):
            player.needs_review = True

        player.association_evidence.append(f"raw_summary:{joined_text}")
        return player

    @staticmethod
    def _detect_potential_duplicates(players: list[ReconstructedPlayer]) -> list[dict[str, Any]]:
        duplicates: list[dict[str, Any]] = []
        seen_pairs: set[tuple[str, str]] = set()

        for i, a in enumerate(players):
            name_a = (a.full_name.value or "").strip().lower()
            pos_a = (a.position.value or "").strip().upper()
            if not name_a:
                continue
            for j in range(i + 1, len(players)):
                b = players[j]
                name_b = (b.full_name.value or "").strip().lower()
                pos_b = (b.position.value or "").strip().upper()
                if not name_b:
                    continue

                same_name = name_a == name_b
                same_last_and_pos = (
                    (a.last_name.value or "").strip().lower() == (b.last_name.value or "").strip().lower()
                    and bool(a.last_name.value)
                    and pos_a
                    and pos_a == pos_b
                )
                if same_name or same_last_and_pos:
                    pair_key = tuple(sorted([a.record_id, b.record_id]))
                    if pair_key in seen_pairs:
                        continue
                    seen_pairs.add(pair_key)
                    duplicates.append({
                        "record_a": a.record_id,
                        "record_b": b.record_id,
                        "name_a": a.full_name.value,
                        "name_b": b.full_name.value,
                        "jersey_a": a.jersey_number.value,
                        "jersey_b": b.jersey_number.value,
                        "position_a": pos_a or None,
                        "position_b": pos_b or None,
                        "pages": [a.page, b.page],
                        "reason": "exact_name_match" if same_name else "same_last_name_and_position",
                    })
        return duplicates

    @staticmethod
    def _discover_columns(players: list[ReconstructedPlayer]) -> list[str]:
        ordered_cols: list[str] = []
        candidates = [
            "jersey_number", "full_name", "first_name", "last_name",
            "position", "height", "weight", "class_year",
            "hometown", "state", "high_school", "previous_college", "transfer_info",
        ]
        for col in candidates:
            if any(getattr(p, col).value is not None for p in players):
                ordered_cols.append(col)
        if any(p.extra_fields for p in players):
            ordered_cols.append("extra_info")
        return ordered_cols

    @staticmethod
    def _build_diagnostics(
        pages_processed: int,
        records_per_page: dict[int, int],
        players: list[ReconstructedPlayer],
        duplicates: list[dict[str, Any]],
        unassigned_page_elements: list[dict[str, Any]],
    ) -> dict[str, Any]:
        field_names = [
            "jersey_number", "first_name", "last_name", "full_name",
            "position", "height", "weight", "class_year",
            "hometown", "state", "high_school", "previous_college", "transfer_info",
        ]
        extracted_fields = [
            f for f in field_names if any(getattr(p, f).value is not None for p in players)
        ]
        unidentified_fields = [f for f in field_names if f not in extracted_fields]

        return {
            "total_records": len(players),
            "records_with_complete_names": sum(
                1 for p in players if p.first_name.value and p.last_name.value
            ),
            "records_missing_jersey_numbers": sum(
                1 for p in players if p.jersey_number.value is None
            ),
            "records_requiring_review": sum(1 for p in players if p.needs_review),
            "potential_duplicates_count": len(duplicates),
            "unassigned_text_elements": len(unassigned_page_elements)
            + sum(len(p.unassigned_tokens) for p in players),
            "pages_processed": pages_processed,
            "records_per_page": records_per_page,
            "fields_extracted": extracted_fields,
            "fields_unidentified": unidentified_fields,
        }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python pdf_roster_extractor.py <path_to_roster.pdf>")
        sys.exit(1)
    res = PDFRosterExtractor().extract_from_pdf(sys.argv[1])
    print(json.dumps(res.diagnostics, indent=2))
    for r in res.to_rows()[:10]:
        print(r)