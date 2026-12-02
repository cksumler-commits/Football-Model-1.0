"""Page-level structure analysis for college roster extraction."""
import re


class RosterPageAnalyzer:
    TABLE_NAME_HEADERS = {
        "name", "player", "playername", "fullname",
        "athlete", "studentathlete", "rostername",
        "staff", "staffmember", "employee", "person",
    }
    PLAYER_HEADERS = {
        "jerseynumber", "number", "jersey", "height", "ht",
        "weight", "wt", "class", "classyear", "position",
        "pos", "experience", "hometown", "highschool",
        "previousschool",
    }
    CARD_SELECTORS = (
        ".sidearm-roster-player", ".roster-player", ".roster-item",
        ".player-card", ".roster-card", ".staff-card", ".coach-card",
        "[class*='roster-player']", "[class*='player-card']",
        "[class*='staff-card']", "[class*='coach-card']",
    )
    NAME_SELECTORS = (
        ".sidearm-roster-player-name", ".roster-player-name",
        ".player-name", ".staff-name", ".coach-name",
        "[class*='player-name']", "[class*='staff-name']",
        "[class*='coach-name']", "h2", "h3", "h4",
    )
    STAFF_TERMS = re.compile(
        r"\b(?:head|assistant|associate|director|analyst|coordinator|"
        r"manager|operations|personnel|recruiting|recruitment|trainer|"
        r"coach|graduate|quality control|strength|conditioning|scouting|"
        r"video|equipment|player development|academic|administrative|"
        r"sports medicine|athletic training|executive|chief|deputy|"
        r"communications|engagement|compliance|support|services)\b",
        re.IGNORECASE,
    )

    @staticmethod
    def _normalize(value):
        return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())

    @classmethod
    def analyze(cls, soup):
        evidence, layouts = [], []
        roster_tables = staff_tables = 0
        tables = soup.find_all("table")

        for table_index, table in enumerate(tables):
            rows = table.find_all("tr")
            headers = []
            header_row_index = None
            for row in rows[:10]:
                cells = row.find_all(["th", "td"], recursive=False)
                candidate = [
                    " ".join(cell.get_text(" ", strip=True).split())
                    for cell in cells
                ]
                normalized = {cls._normalize(value) for value in candidate}
                if normalized.intersection(cls.TABLE_NAME_HEADERS):
                    headers = candidate
                    header_row_index = rows.index(row)
                    break

            normalized = {cls._normalize(value) for value in headers}
            if not normalized.intersection(cls.TABLE_NAME_HEADERS):
                continue

            table_identity_parts = [
                " ".join(table.get("class", []) or ""),
                str(table.get("id", "") or ""),
                str(table.get("aria-label", "") or ""),
            ]
            ancestor = table.parent
            for _ in range(4):
                if ancestor is None:
                    break
                table_identity_parts.extend(
                    ancestor.get("class", []) or []
                )
                table_identity_parts.append(
                    str(ancestor.get("id", "") or "")
                )
                ancestor = ancestor.parent
            table_identity = " ".join(table_identity_parts).casefold()
            has_staff_structure = bool(
                re.search(r"staff|coach|personnel|directory", table_identity)
            )
            has_explicit_staff_header = bool(
                normalized.intersection({
                    "title", "role", "jobtitle", "responsibility",
                    "department", "staffrole", "jobfunction", "stafftitle",
                })
            )

            position_index = next(
                (
                    index for index, value in enumerate(headers)
                    if cls._normalize(value) == "position"
                ),
                None,
            )
            sample_start = (header_row_index or 0) + 1
            sample_rows = rows[sample_start:sample_start + 5]
            staff_title_count = 0
            if position_index is not None and not has_explicit_staff_header:
                for sample_row in sample_rows:
                    cells = sample_row.find_all(
                        ["th", "td"], recursive=False
                    )
                    if (
                        position_index < len(cells)
                        and cls.STAFF_TERMS.search(
                            cells[position_index].get_text(" ", strip=True)
                        )
                    ):
                        staff_title_count += 1
            staff_title_threshold = max(
                1, (len(sample_rows) + 1) // 2
            )
            has_staff_title_values = (
                position_index is not None
                and staff_title_count >= staff_title_threshold
            )

            # Explicit staff semantics take precedence over generic headers
            # such as "Position", which can mean different things by context.
            if has_explicit_staff_header or (
                has_staff_structure
                and normalized.intersection({"position", "title", "role"})
            ) or has_staff_title_values:
                staff_tables += 1
                evidence.append({
                    "type": "staff_table",
                    "index": table_index,
                    "headers": headers,
                    "staff_structure": has_staff_structure,
                    "explicit_staff_header": has_explicit_staff_header,
                })
            elif normalized.intersection(cls.PLAYER_HEADERS):
                roster_tables += 1
                evidence.append({
                    "type": "roster_table", "index": table_index,
                    "headers": headers, "row_count": max(0, len(rows) - 1),
                })

        if roster_tables:
            layouts.append("table")
        if staff_tables:
            layouts.append("staff_table")

        cards = []
        for selector in cls.CARD_SELECTORS:
            try:
                matches = soup.select(selector)
            except Exception:
                matches = []
            for card in matches:
                if card not in cards:
                    cards.append(card)

        selector_union = ", ".join(cls.CARD_SELECTORS)
        leaves = []
        for card in cards:
            try:
                nested = bool(card.select_one(selector_union))
            except Exception:
                nested = False
            if not nested:
                leaves.append(card)

        card_count = staff_cues = 0
        for card in leaves:
            found_name = False
            for selector in cls.NAME_SELECTORS:
                try:
                    elements = card.select(selector)
                except Exception:
                    elements = []
                if any(
                    2 <= len(element.get_text(" ", strip=True).split()) <= 5
                    for element in elements
                ):
                    found_name = True
                    break
            if not found_name:
                continue
            card_count += 1
            text = card.get_text(" ", strip=True)
            classes = " ".join(card.get("class", []) or [])
            if cls.STAFF_TERMS.search(text) or re.search(
                r"staff|coach", classes, re.IGNORECASE
            ):
                staff_cues += 1

        if card_count:
            layouts.append("cards")
            evidence.append({
                "type": "card_collection", "card_count": card_count,
                "staff_card_cues": staff_cues,
            })

        jsonld_count = len(soup.find_all(
            "script",
            attrs={"type": re.compile(r"ld\+json", re.IGNORECASE)},
        ))
        if jsonld_count:
            layouts.append("structured_data")
            evidence.append({
                "type": "structured_data", "script_count": jsonld_count,
            })

        profile_links = len(soup.select(
            "a[href*='roster'], a[href*='player'], a[href*='athlete']"
        ))
        if profile_links:
            evidence.append({"type": "profile_links", "count": profile_links})

        order = []
        if roster_tables:
            order.append("HTML Table")
        if card_count:
            order.append("Roster Cards")
        if jsonld_count:
            order.append("Structured JSON-LD")
        if staff_tables or staff_cues:
            order.append("Staff Directory")
        order.append("Pattern-Based Roster")

        signal_count = roster_tables + card_count + jsonld_count + staff_tables
        confidence = min(1.0, 0.45 + 0.12 * signal_count) if signal_count else 0.0

        return {
            "layouts": list(dict.fromkeys(layouts)),
            "primary_layout": (
                layouts[0] if len(layouts) == 1
                else "hybrid" if layouts else "unknown"
            ),
            "confidence": round(confidence, 2),
            "confidence_basis": "Heuristic structure-signal score, not a calibrated probability.",
            "table_count": len(tables),
            "roster_table_count": roster_tables,
            "staff_table_count": staff_tables,
            "card_count": card_count,
            "staff_card_cues": staff_cues,
            "structured_data_count": jsonld_count,
            "profile_link_count": profile_links,
            "recommended_strategy_order": order,
            "evidence": evidence,
        }
