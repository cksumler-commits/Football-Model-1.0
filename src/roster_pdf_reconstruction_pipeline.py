from statistics import median
from collections import Counter
import math

from roster_pdf_reconstruction import (
    _word_geometry,
    _group_visual_rows,
    _row_text,
    _row_features,
    _is_page_metadata,
    _is_header_text,
    _detect_columns,
    _split_row_into_cells,
    _assign_words_to_structural_regions,
    _detect_parallel_lanes,
    _merge_record_rows,
    _bbox_union,
)


class RosterReconstructionPipeline:
    """
    Reconstruct candidate player records from existing PDF structure.

    Responsibilities:
        1. Preserve visual reading order.
        2. Identify candidate player boundaries.
        3. Separate parallel content lanes.
        4. Associate rows with candidate records.
        5. Recover fragments when association is sufficiently clear.
        6. Preserve ambiguous material as unassigned content.
        7. Normalize reconstructed records into generic columns.
        8. Audit source-word accounting.

    This class does not map generic columns to football fields.
    """

    REGION_CONFIDENCE = {
        "table_row": 0.92,
        "table": 0.82,
        "container": 0.88,
        "separator_region": 0.84,
        "text_region": 0.62,
        "page_remainder": 0.42,
    }

    def __init__(
        self,
        page_number,
        source_words,
        structure_page=None,
    ):
        self.page_number = page_number
        self.source_words = list(source_words or [])
        self.structure_page = structure_page or {}

        self.geometries = [
            geometry
            for geometry in (
                _word_geometry(word)
                for word in self.source_words
            )
            if geometry is not None
        ]

        self.median_height = (
            median(item["height"] for item in self.geometries)
            if self.geometries
            else 0.0
        )

        self.row_tolerance = max(
            2.0,
            self.median_height * 0.65,
        )

        self.page_rows = []
        self.source_to_global_row = {}

        self.records = []
        self.assigned_word_ids = set()

        self.candidate_number = 0
        self.parallel_lane_count = 0

        self.region_diagnostics = []
        self.association_hypotheses = []

    # ========================================================
    # BASIC GEOMETRY
    # ========================================================

    @staticmethod
    def _center_y(row):
        return (
            float(row["bbox"][1])
            + float(row["bbox"][3])
        ) / 2

    @staticmethod
    def _center_x(row):
        return (
            float(row["bbox"][0])
            + float(row["bbox"][2])
        ) / 2

    @staticmethod
    def _row_bbox(row):
        return row["bbox"]

    @staticmethod
    def _horizontal_overlap(first, second):
        """
        Return horizontal overlap relative to the narrower box.
        """

        if not first or not second:
            return 0.0

        intersection = max(
            0.0,
            min(first[2], second[2])
            - max(first[0], second[0]),
        )

        first_width = max(1.0, first[2] - first[0])
        second_width = max(1.0, second[2] - second[0])

        return intersection / min(first_width, second_width)

    @staticmethod
    def _vertical_gap(first, second):
        """
        Return the vertical gap between two boxes.
        Overlapping boxes have a gap of zero.
        """

        if first[3] < second[1]:
            return second[1] - first[3]

        if second[3] < first[1]:
            return first[1] - second[3]

        return 0.0

    # ========================================================
    # VISUAL ROW RECONSTRUCTION
    # ========================================================

    def _build_visual_rows(self, geometries):
        rows = _group_visual_rows(
            geometries,
            self.row_tolerance,
        )

        result = []

        for local_index, row in enumerate(rows):
            cells, gap_threshold, position_tolerance = (
                _detect_columns(
                    [row],
                    self.median_height,
                )
            )

            cells = _split_row_into_cells(
                row,
                cells,
                position_tolerance,
            )

            text = _row_text(row)

            bbox = [
                min(item["x0"] for item in row),
                min(item["y0"] for item in row),
                max(item["x1"] for item in row),
                max(item["y1"] for item in row),
            ]

            source_words = [
                item["source"] for item in row
            ]

            global_indices = [
                self.source_to_global_row[id(word)]
                for word in source_words
                if id(word) in self.source_to_global_row
            ]

            global_index = (
                min(global_indices)
                if global_indices
                else -1
            )

            nonempty_cells = [
                cell for cell in cells
                if cell.get("text")
            ]

            header_hits = sum(
                1
                for cell in nonempty_cells
                if _is_header_text(cell["text"])
            )

            is_header = (
                header_hits >= 2
                or (
                    len(nonempty_cells) == 1
                    and _is_header_text(text)
                )
            )

            features = _row_features(cells, text)

            result.append({
                "row_index": global_index,
                "local_row_index": local_index,
                "text": text,
                "cells": cells,
                "bbox": bbox,
                "source_words": source_words,
                "word_count": len(source_words),
                "is_header_candidate": is_header,
                "is_metadata_candidate": _is_page_metadata(text),
                "features": features,
                "column_gap_threshold": gap_threshold,
            })

        return result

    def _build_page_visual_rows(self):
        rows = _group_visual_rows(
            self.geometries,
            self.row_tolerance,
        )

        self.page_rows = rows

        for row_index, row in enumerate(rows):
            for item in row:
                self.source_to_global_row[
                    id(item["source"])
                ] = row_index

    # ========================================================
    # ANCHOR RECONSTRUCTION
    # ========================================================

    def _estimate_row_spacing(self, rows):
        centers = sorted(
            self._center_y(row)
            for row in rows
        )

        gaps = [
            second - first
            for first, second in zip(
                centers,
                centers[1:],
            )
            if second > first
        ]

        return median(gaps) if gaps else self.median_height

    def _build_anchor_descriptors(self, rows):
        """
        Build player-boundary hypotheses from multiple independent clues.

        Strong identity rows remain independent. Weak name-only rows are
        not allowed to create a record boundary by themselves: they must
        either pair with a number-only row or have nearby profile evidence
        (for example, measurements/classification) that supports a roster
        entry. This prevents headings, staff names, hometowns, and school
        names from becoming player candidates solely because they look
        like proper nouns.

        Weak fragments may support a nearby strong anchor even when they
        occupy a different horizontal field column. In that case, tight
        vertical alignment and an unambiguous nearest anchor are required.
        """

        row_spacing = self._estimate_row_spacing(rows)

        weak_attachment_distance = max(
            self.median_height * 3.5,
            row_spacing * 1.8,
        )
        tight_alignment_distance = max(
            self.median_height * 2.5,
            min(
                row_spacing * 0.55,
                weak_attachment_distance,
            ),
        )

        strong_rows = [
            row for row in rows
            if (
                row["features"]["is_anchor"]
                and row["features"]["anchor_strength"] >= 0.84
            )
        ]

        weak_rows = [
            row for row in rows
            if (
                row["features"]["is_anchor"]
                and row["features"]["anchor_strength"] < 0.84
            )
        ]

        descriptors = []

        for row in strong_rows:
            descriptors.append({
                "anchor": row,
                "anchor_rows": [row],
                "anchor_strength": (
                    row["features"]["anchor_strength"]
                ),
                "anchor_types": [
                    row["features"]["anchor_type"]
                ],
                "supporting_anchor_rows": [],
            })

        pending_weak_rows = []

        # Attach weak clues to strong anchors. Horizontal overlap remains
        # useful evidence, but it is not mandatory when the rows are very
        # close vertically and one anchor is clearly nearer than all others.
        for weak_row in weak_rows:
            nearby = []

            for descriptor in descriptors:
                anchor = descriptor["anchor"]

                distance = abs(
                    self._center_y(weak_row)
                    - self._center_y(anchor)
                )

                if distance > weak_attachment_distance:
                    continue

                overlap = self._horizontal_overlap(
                    weak_row["bbox"],
                    anchor["bbox"],
                )

                if (
                    overlap < 0.15
                    and distance > tight_alignment_distance
                ):
                    continue

                nearby.append({
                    "distance": distance,
                    "overlap": overlap,
                    "descriptor": descriptor,
                })

            nearby.sort(key=lambda item: item["distance"])

            if nearby:
                best = nearby[0]
                if len(nearby) == 1:
                    unambiguous = True
                else:
                    separation = (
                        nearby[1]["distance"] - best["distance"]
                    )
                    unambiguous = separation >= max(
                        1.0,
                        self.median_height * 0.50,
                    )

                if unambiguous:
                    descriptor = best["descriptor"]
                    descriptor["anchor_rows"].append(weak_row)
                    descriptor["supporting_anchor_rows"].append(
                        weak_row["row_index"]
                    )
                    descriptor["anchor_types"].append(
                        weak_row["features"]["anchor_type"]
                    )
                    continue

            pending_weak_rows.append(weak_row)

        # Pair number-only and name-only clues when their relationship is
        # spatially unambiguous. This preserves layouts where identity
        # information is split across separate visual rows.
        consumed = set()

        for row in pending_weak_rows:
            if id(row) in consumed:
                continue

            if row["features"]["anchor_type"] != "number_only":
                continue

            possible_names = []

            for other in pending_weak_rows:
                if other is row or id(other) in consumed:
                    continue

                if (
                    other["features"]["anchor_type"]
                    != "name_only"
                ):
                    continue

                distance = abs(
                    self._center_y(row)
                    - self._center_y(other)
                )

                overlap = self._horizontal_overlap(
                    row["bbox"],
                    other["bbox"],
                )

                if (
                    distance <= weak_attachment_distance
                    and (
                        overlap >= 0.15
                        or distance <= tight_alignment_distance
                    )
                ):
                    possible_names.append({
                        "distance": distance,
                        "row": other,
                    })

            possible_names.sort(
                key=lambda item: item["distance"]
            )

            if possible_names:
                best = possible_names[0]
                if len(possible_names) == 1:
                    unambiguous = True
                else:
                    separation = (
                        possible_names[1]["distance"]
                        - best["distance"]
                    )
                    unambiguous = separation >= max(
                        1.0,
                        self.median_height * 0.50,
                    )

                if unambiguous:
                    name_row = best["row"]

                    descriptors.append({
                        "anchor": name_row,
                        "anchor_rows": [row, name_row],
                        "anchor_strength": 0.78,
                        "anchor_types": [
                            "number_only",
                            "name_only",
                        ],
                        "supporting_anchor_rows": [
                            row["row_index"],
                        ],
                    })

                    consumed.add(id(row))
                    consumed.add(id(name_row))

        # A name-only row is promoted to a candidate boundary only when
        # another nearby row independently contains multiple profile
        # signals. Proper nouns by themselves are not enough.
        used_profile_support_rows = set()

        for row in pending_weak_rows:
            if id(row) in consumed:
                continue

            anchor_type = row["features"]["anchor_type"]

            if anchor_type == "name_only":
                possible_support = []

                for other in rows:
                    if other is row:
                        continue

                    if (
                        other["features"]["is_anchor"]
                        or other["is_header_candidate"]
                        or other["is_metadata_candidate"]
                    ):
                        continue

                    if id(other) in used_profile_support_rows:
                        continue

                    features = other["features"]
                    profile_signal_count = sum([
                        bool(features.get("has_position")),
                        bool(features.get("has_height")),
                        bool(features.get("has_weight")),
                        bool(features.get("has_class")),
                        bool(features.get("has_number")),
                    ])

                    if profile_signal_count < 2:
                        continue

                    distance = abs(
                        self._center_y(row)
                        - self._center_y(other)
                    )

                    if distance > weak_attachment_distance:
                        continue

                    overlap = self._horizontal_overlap(
                        row["bbox"],
                        other["bbox"],
                    )

                    if (
                        overlap < 0.15
                        and distance > tight_alignment_distance
                    ):
                        continue

                    possible_support.append({
                        "distance": distance,
                        "row": other,
                    })

                possible_support.sort(
                    key=lambda item: item["distance"]
                )

                if not possible_support:
                    # Preserve this content as unresolved rather than
                    # manufacturing a player candidate from proper nouns.
                    continue

                best_support = possible_support[0]

                if len(possible_support) > 1:
                    separation = (
                        possible_support[1]["distance"]
                        - best_support["distance"]
                    )
                    if separation < max(
                        1.0,
                        self.median_height * 0.50,
                    ):
                        continue

                support_row = best_support["row"]
                used_profile_support_rows.add(id(support_row))

                descriptors.append({
                    "anchor": row,
                    "anchor_rows": [row, support_row],
                    "anchor_strength": 0.78,
                    "anchor_types": [
                        "name_only",
                        "profile_context",
                    ],
                    "supporting_anchor_rows": [
                        support_row["row_index"],
                    ],
                })
                continue

            # Number-only clues remain possible boundaries. Their
            # confidence stays weak until corroborated by other evidence.
            descriptors.append({
                "anchor": row,
                "anchor_rows": [row],
                "anchor_strength": (
                    row["features"]["anchor_strength"]
                ),
                "anchor_types": [anchor_type],
                "supporting_anchor_rows": [],
            })

        descriptors.sort(
            key=lambda item: (
                self._center_y(item["anchor"]),
                item["anchor"]["bbox"][0],
            )
        )

        return descriptors

    # ========================================================
    # ROW-TO-RECORD ASSOCIATION
    # ========================================================

    def _anchor_bbox(self, descriptor):
        return _bbox_union([
            row["bbox"]
            for row in descriptor["anchor_rows"]
        ])

    def _assign_rows_to_candidates(
        self,
        rows,
        descriptors,
        region_bbox,
    ):
        """
        Assign rows only when their relationship to a candidate
        is sufficiently supported.

        Unlike the old midpoint approach, a row is not automatically
        assigned simply because it falls between two anchors.
        """

        if not descriptors:
            return [], list(rows)

        centers = [
            self._center_y(item["anchor"])
            for item in descriptors
        ]

        row_spacing = self._estimate_row_spacing(rows)

        candidate_groups = []

        for index, descriptor in enumerate(descriptors):
            if index == 0:
                top = float("-inf")
            else:
                top = (
                    centers[index - 1]
                    + centers[index]
                ) / 2

            if index == len(descriptors) - 1:
                bottom = float("inf")
            else:
                bottom = (
                    centers[index]
                    + centers[index + 1]
                ) / 2

            candidate_groups.append({
                "descriptor": descriptor,
                "rows": list(descriptor["anchor_rows"]),
                "top": top,
                "bottom": bottom,
                "assignments": [],
                "recovered_fragments": [],
            })

        anchor_row_ids = {
            id(row)
            for descriptor in descriptors
            for row in descriptor["anchor_rows"]
        }

        unassigned = []

        region_width = max(
            1.0,
            region_bbox[2] - region_bbox[0],
        )

        region_height = max(
            1.0,
            region_bbox[3] - region_bbox[1],
        )

        for row in rows:
            if id(row) in anchor_row_ids:
                continue

            if (
                row["is_header_candidate"]
                or row["is_metadata_candidate"]
            ):
                unassigned.append(row)
                continue

            row_center = self._center_y(row)

            possible = []

            for group in candidate_groups:
                descriptor = group["descriptor"]
                anchor = descriptor["anchor"]

                if not (
                    group["top"] < row_center <= group["bottom"]
                ):
                    continue

                anchor_center = self._center_y(anchor)
                distance = abs(row_center - anchor_center)

                if len(candidate_groups) == 1:
                    maximum_distance = max(
                        self.median_height * 5.0,
                        min(
                            region_height * 0.60,
                            row_spacing * 6.0,
                        ),
                    )
                else:
                    band_height = group["bottom"] - group["top"]

                    maximum_distance = max(
                        self.median_height * 3.0,
                        band_height * 0.72,
                    )

                if distance > maximum_distance:
                    continue

                vertical_score = max(
                    0.0,
                    1.0 - distance / max(1.0, maximum_distance),
                )

                anchor_bbox = self._anchor_bbox(descriptor)

                horizontal_overlap = self._horizontal_overlap(
                    row["bbox"],
                    anchor_bbox,
                )

                horizontal_score = (
                    0.5 + 0.5 * horizontal_overlap
                )

                left_alignment = 1.0 - min(
                    1.0,
                    abs(
                        row["bbox"][0]
                        - anchor_bbox[0]
                    ) / max(1.0, region_width * 0.25),
                )

                score = (
                    0.65 * vertical_score
                    + 0.25 * horizontal_score
                    + 0.10 * left_alignment
                )

                possible.append({
                    "group": group,
                    "score": score,
                    "vertical_distance": distance,
                    "horizontal_overlap": horizontal_overlap,
                })

            if not possible:
                unassigned.append(row)
                continue

            possible.sort(
                key=lambda item: item["score"],
                reverse=True,
            )

            best = possible[0]

            if len(possible) > 1:
                margin = (
                    best["score"]
                    - possible[1]["score"]
                )
            else:
                margin = 1.0

            # Rows close to a boundary between two candidates
            # remain unresolved instead of being forced into one.
            if (
                best["score"] < 0.48
                or margin < 0.10
            ):
                unassigned.append(row)
                continue

            best["group"]["rows"].append(row)

            best["group"]["assignments"].append({
                "row_index": row["row_index"],
                "score": round(best["score"], 3),
                "vertical_distance": round(
                    best["vertical_distance"],
                    2,
                ),
                "horizontal_overlap": round(
                    best["horizontal_overlap"],
                    3,
                ),
                "method": "anchor_band_and_geometry",
            })

        return candidate_groups, unassigned

    # ========================================================
    # FRAGMENT RECOVERY
    # ========================================================

    def _recover_fragments(
        self,
        candidate_groups,
        unassigned_rows,
    ):
        """
        Reconsider unassigned rows after the first association pass.

        Recovery requires one clearly better candidate. Ambiguous
        fragments remain unassigned.
        """

        remaining = []

        row_spacing = self._estimate_row_spacing(
            unassigned_rows
        ) if unassigned_rows else self.median_height

        maximum_distance = max(
            self.median_height * 3.0,
            row_spacing * 2.5,
        )

        for row in unassigned_rows:
            if (
                row["is_header_candidate"]
                or row["is_metadata_candidate"]
                or row["features"]["is_anchor"]
            ):
                remaining.append(row)
                continue

            possible = []

            for group in candidate_groups:
                group_bbox = _bbox_union([
                    item["bbox"]
                    for item in group["rows"]
                ])

                if not group_bbox:
                    continue

                vertical_gap = self._vertical_gap(
                    row["bbox"],
                    group_bbox,
                )

                if vertical_gap > maximum_distance:
                    continue

                vertical_score = max(
                    0.0,
                    1.0 - vertical_gap / maximum_distance,
                )

                horizontal_overlap = self._horizontal_overlap(
                    row["bbox"],
                    group_bbox,
                )

                horizontal_score = (
                    0.5 + 0.5 * horizontal_overlap
                )

                score = (
                    0.70 * vertical_score
                    + 0.30 * horizontal_score
                )

                possible.append({
                    "group": group,
                    "score": score,
                    "vertical_gap": vertical_gap,
                    "horizontal_overlap": horizontal_overlap,
                })

            if not possible:
                remaining.append(row)
                continue

            possible.sort(
                key=lambda item: item["score"],
                reverse=True,
            )

            best = possible[0]

            margin = (
                best["score"] - possible[1]["score"]
                if len(possible) > 1
                else 1.0
            )

            minimum_score = (
                0.58 if len(possible) == 1
                else 0.68
            )

            if (
                best["score"] >= minimum_score
                and margin >= 0.15
            ):
                group = best["group"]

                group["rows"].append(row)

                group["recovered_fragments"].append({
                    "row_index": row["row_index"],
                    "text": row["text"],
                    "score": round(best["score"], 3),
                    "vertical_gap": round(
                        best["vertical_gap"],
                        2,
                    ),
                    "horizontal_overlap": round(
                        best["horizontal_overlap"],
                        3,
                    ),
                    "method": "conservative_fragment_recovery",
                })

            else:
                remaining.append(row)

        return remaining

    # ========================================================
    # CROSS-LANE ASSOCIATION HYPOTHESES
    # ========================================================

    def _build_cross_lane_association_hypotheses(
        self,
        lane_records,
        lane_specs,
        region_id,
    ):
        """
        Build reviewable records by associating fragments from a
        non-anchor lane with independently reconstructed anchor-lane
        candidates.

        Original lane candidates are never modified or discarded.
        Association is attempted only when one lane has repeated,
        strong player-boundary evidence and the other lane does not.
        This avoids merging two genuinely independent player columns.
        """

        if len(lane_specs) < 2 or not lane_records:
            return {
                "hypotheses": [],
                "diagnostics": {
                    "attempted": False,
                    "reason": "The region did not contain multiple detected lanes.",
                },
            }

        records_by_lane = {}
        for lane, record in lane_records:
            records_by_lane.setdefault(lane["lane_index"], []).append(record)

        strong_anchor_types = {
            "name_and_number",
            "name_and_position",
            "number_and_position",
        }

        lane_scores = []
        for lane_index, records in records_by_lane.items():
            strengths = []
            strong_count = 0
            for record in records:
                features = record.get("record_features") or {}
                anchor_type = features.get("anchor_type", "")
                strengths.append(
                    float(features.get("anchor_strength", 0.0) or 0.0)
                )
                if anchor_type in strong_anchor_types:
                    strong_count += 1

            lane_scores.append({
                "lane_index": lane_index,
                "records": records,
                "record_count": len(records),
                "strong_anchor_count": strong_count,
                "mean_anchor_strength": (
                    sum(strengths) / len(strengths) if strengths else 0.0
                ),
            })

        lane_scores.sort(
            key=lambda item: (
                item["strong_anchor_count"],
                item["mean_anchor_strength"],
                item["record_count"],
            ),
            reverse=True,
        )

        primary = lane_scores[0]
        secondary = lane_scores[1:]
        secondary_strong_count = sum(
            item["strong_anchor_count"] for item in secondary
        )

        # Two lanes with substantial identity evidence are more likely
        # to be independent columns than fragments of the same records.
        if (
            primary["strong_anchor_count"] < 2
            or secondary_strong_count
            > max(1, int(primary["strong_anchor_count"] * 0.25))
        ):
            return {
                "hypotheses": [],
                "diagnostics": {
                    "attempted": False,
                    "reason": (
                        "The lane evidence does not distinguish one "
                        "player-anchor lane from fragment-only lanes."
                    ),
                    "lane_evidence": [
                        {
                            "lane_index": item["lane_index"],
                            "record_count": item["record_count"],
                            "strong_anchor_count": item["strong_anchor_count"],
                            "mean_anchor_strength": round(
                                item["mean_anchor_strength"], 3
                            ),
                        }
                        for item in lane_scores
                    ],
                },
            }

        anchor_positions = []
        for record in primary["records"]:
            anchor_row_index = record.get("anchor_row_index")
            if (
                not isinstance(anchor_row_index, int)
                or anchor_row_index < 0
                or anchor_row_index >= len(self.page_rows)
            ):
                continue

            geometry_row = self.page_rows[anchor_row_index]
            if not geometry_row:
                continue

            y0 = min(item["y0"] for item in geometry_row)
            y1 = max(item["y1"] for item in geometry_row)
            anchor_positions.append({
                "record": record,
                "center_y": (y0 + y1) / 2,
            })

        anchor_positions.sort(key=lambda item: item["center_y"])

        if len(anchor_positions) < 2:
            return {
                "hypotheses": [],
                "diagnostics": {
                    "attempted": False,
                    "reason": (
                        "Fewer than two usable anchor positions were "
                        "available for cross-lane alignment."
                    ),
                },
            }

        anchor_gaps = [
            second["center_y"] - first["center_y"]
            for first, second in zip(
                anchor_positions, anchor_positions[1:]
            )
            if second["center_y"] > first["center_y"]
        ]
        typical_anchor_spacing = (
            median(anchor_gaps)
            if anchor_gaps
            else self.median_height * 5.0
        )
        maximum_vertical_distance = max(
            self.median_height * 2.5,
            typical_anchor_spacing * 0.45,
        )

        hypotheses = []
        hypothesis_number = 0
        matched_row_count = 0
        unmatched_row_count = 0

        for secondary_lane in secondary:
            secondary_words = []
            secondary_word_record_ids = {}
            seen_word_ids = set()
            for record in secondary_lane["records"]:
                for word in record.get("source_words", []):
                    word_id = id(word)
                    secondary_word_record_ids.setdefault(
                        word_id,
                        record["record_id"],
                    )
                    if word_id not in seen_word_ids:
                        seen_word_ids.add(word_id)
                        secondary_words.append(word)

            secondary_geometries = [
                geometry
                for geometry in (
                    _word_geometry(word) for word in secondary_words
                )
                if geometry is not None
            ]
            if not secondary_geometries:
                continue

            secondary_rows = self._build_visual_rows(secondary_geometries)
            matched_by_record = {
                item["record"]["record_id"]: []
                for item in anchor_positions
            }

            for row in secondary_rows:
                # A strong identity row in another lane is a separate
                # record boundary, not a profile-detail fragment.
                if (
                    row["features"]["anchor_strength"] >= 0.84
                    and row["features"]["anchor_type"] in strong_anchor_types
                ):
                    unmatched_row_count += 1
                    continue

                ranked = sorted(
                    [
                        (
                            abs(
                                self._center_y(row)
                                - anchor["center_y"]
                            ),
                            anchor,
                        )
                        for anchor in anchor_positions
                    ],
                    key=lambda item: item[0],
                )

                if not ranked:
                    unmatched_row_count += 1
                    continue

                best_distance, best_anchor = ranked[0]
                if best_distance > maximum_vertical_distance:
                    unmatched_row_count += 1
                    continue

                if len(ranked) > 1:
                    separation_margin = ranked[1][0] - best_distance
                    if separation_margin < max(
                        1.0, self.median_height * 0.50
                    ):
                        unmatched_row_count += 1
                        continue
                else:
                    separation_margin = maximum_vertical_distance

                proximity_score = max(
                    0.0,
                    1.0 - best_distance / max(
                        1.0, maximum_vertical_distance
                    ),
                )
                matched_by_record[
                    best_anchor["record"]["record_id"]
                ].append({
                    "row": row,
                    "distance": best_distance,
                    "score": proximity_score,
                    "separation_margin": separation_margin,
                    "lane_index": secondary_lane["lane_index"],
                })

            for anchor in anchor_positions:
                primary_record = anchor["record"]
                matches = matched_by_record.get(
                    primary_record["record_id"], []
                )
                if not matches:
                    continue

                combined_words = list(
                    primary_record.get("source_words", [])
                )
                combined_ids = {id(word) for word in combined_words}
                association_rows = []

                for match in matches:
                    row = match["row"]
                    for word in row["source_words"]:
                        if id(word) not in combined_ids:
                            combined_ids.add(id(word))
                            combined_words.append(word)

                    contributing_record_ids = sorted({
                        secondary_word_record_ids[id(word)]
                        for word in row["source_words"]
                        if id(word) in secondary_word_record_ids
                    })
                    association_rows.append({
                        "row_index": row["row_index"],
                        "text": row["text"],
                        "bbox": row["bbox"],
                        "lane_index": match["lane_index"],
                        "source_record_ids": contributing_record_ids,
                        "vertical_distance": round(match["distance"], 2),
                        "proximity_score": round(match["score"], 3),
                        "method": "anchor_band_alignment",
                    })

                combined_geometries = [
                    geometry
                    for geometry in (
                        _word_geometry(word) for word in combined_words
                    )
                    if geometry is not None
                ]
                combined_bbox = _bbox_union([
                    [
                        item["x0"], item["y0"],
                        item["x1"], item["y1"],
                    ]
                    for item in combined_geometries
                ])

                coherence_score = round(
                    sum(item["score"] for item in matches) / len(matches),
                    3,
                )
                if coherence_score >= 0.80 and len(matches) >= 2:
                    coherence_label = "high"
                elif coherence_score >= 0.58:
                    coherence_label = "medium"
                else:
                    coherence_label = "low"

                hypothesis_number += 1
                hypothesis = dict(primary_record)
                hypothesis["record_id"] = (
                    f"page_{self.page_number}_region_{region_id}_"
                    f"association_{hypothesis_number}"
                )
                hypothesis["source_words"] = combined_words
                hypothesis["word_count"] = len(combined_words)
                hypothesis["bbox"] = combined_bbox
                hypothesis["association_hypothesis"] = True
                hypothesis["association_status"] = "needs_review"
                hypothesis["source_record_ids"] = sorted({
                    primary_record["record_id"],
                    *(
                        source_record_id
                        for row_evidence in association_rows
                        for source_record_id in row_evidence["source_record_ids"]
                    ),
                })
                hypothesis["association_evidence"] = {
                    "method": "cross_lane_anchor_band_alignment",
                    "region_id": region_id,
                    "primary_lane_index": primary["lane_index"],
                    "associated_lane_index": secondary_lane["lane_index"],
                    "primary_anchor_row": primary_record.get(
                        "anchor_row_index"
                    ),
                    "matched_rows": association_rows,
                    "matched_row_count": len(matches),
                    "maximum_vertical_distance": round(
                        maximum_vertical_distance, 2
                    ),
                }
                hypothesis["record_coherence_score"] = coherence_score
                hypothesis["record_coherence_confidence"] = coherence_label
                hypothesis["review_required"] = True
                hypotheses.append(hypothesis)
                matched_row_count += len(matches)

        return {
            "hypotheses": hypotheses,
            "diagnostics": {
                "attempted": True,
                "method": "cross_lane_anchor_band_alignment",
                "region_id": region_id,
                "primary_lane_index": primary["lane_index"],
                "primary_anchor_count": len(anchor_positions),
                "secondary_lane_count": len(secondary),
                "hypothesis_count": len(hypotheses),
                "matched_row_count": matched_row_count,
                "unmatched_row_count": unmatched_row_count,
                "typical_anchor_spacing": round(
                    typical_anchor_spacing, 2
                ),
                "maximum_vertical_distance": round(
                    maximum_vertical_distance, 2
                ),
                "lane_evidence": [
                    {
                        "lane_index": item["lane_index"],
                        "record_count": item["record_count"],
                        "strong_anchor_count": item["strong_anchor_count"],
                        "mean_anchor_strength": round(
                            item["mean_anchor_strength"], 3
                        ),
                    }
                    for item in lane_scores
                ],
            },
        }

    # ========================================================
    # GENERIC COLUMN NORMALIZATION
    # ========================================================

    def _normalize_records(self, records):
        """
        Infer generic columns from repeated spatial boundaries.

        A normal word gap is not automatically a column boundary.
        Boundaries require repeated evidence and sufficiently large
        whitespace relative to ordinary gaps within visual rows.
        """

        record_rows = {}
        observations = []
        total_visual_rows = 0
        suppressed_gap_count = 0

        for record in records:
            record_id = record["record_id"]
            source_words = record.get("source_words", [])
            record_bbox = record.get("bbox")

            if not record_bbox:
                record_rows[record_id] = []
                continue

            record_x0 = float(record_bbox[0])
            record_x1 = float(record_bbox[2])

            record_width = max(
                1.0,
                record_x1 - record_x0,
            )

            geometries = [
                geometry
                for geometry in (
                    _word_geometry(word)
                    for word in source_words
                )
                if geometry is not None
            ]

            rows = _group_visual_rows(
                geometries,
                self.row_tolerance,
            )

            record_rows[record_id] = rows
            total_visual_rows += len(rows)

            for row_index, row in enumerate(rows):
                gaps = [
                    right["x0"] - left["x1"]
                    for left, right in zip(row, row[1:])
                ]

                ordinary_gaps = [
                    gap for gap in gaps
                    if 0 < gap < self.median_height * 2.0
                ]

                ordinary_gap = (
                    median(ordinary_gaps)
                    if ordinary_gaps
                    else max(1.0, self.median_height * 0.25)
                )

                minimum_column_gap = max(
                    5.0,
                    self.median_height * 0.90,
                    ordinary_gap * 2.2,
                )

                for left, right in zip(row, row[1:]):
                    gap = right["x0"] - left["x1"]

                    if gap < minimum_column_gap:
                        suppressed_gap_count += 1
                        continue

                    boundary_x = (
                        left["x1"] + right["x0"]
                    ) / 2

                    relative_x = (
                        boundary_x - record_x0
                    ) / record_width

                    if not 0.02 < relative_x < 0.98:
                        continue

                    observations.append({
                        "x": relative_x,
                        "record_id": record_id,
                        "row_key": f"{record_id}:{row_index}",
                        "gap": gap,
                        "gap_ratio": gap / max(1.0, ordinary_gap),
                    })

        # Cluster spatially recurring gaps.
        clusters = []

        for observation in sorted(
            observations,
            key=lambda item: item["x"],
        ):
            matching = None

            for cluster in clusters:
                center = median(
                    item["x"] for item in cluster
                )

                if abs(observation["x"] - center) <= 0.025:
                    matching = cluster
                    break

            if matching is None:
                clusters.append([observation])
            else:
                matching.append(observation)

        boundaries = []

        for cluster in clusters:
            record_support = len({
                item["record_id"]
                for item in cluster
            })

            row_support = len({
                item["row_key"]
                for item in cluster
            })

            median_gap_ratio = median(
                item["gap_ratio"]
                for item in cluster
            )

            if len(records) > 1:
                supported = (
                    record_support >= 2
                    or (
                        record_support >= 1
                        and row_support >= 3
                    )
                )
            else:
                supported = row_support >= 2

            if not supported or median_gap_ratio < 2.0:
                continue

            boundaries.append({
                "x": median(
                    item["x"] for item in cluster
                ),
                "record_support": record_support,
                "row_support": row_support,
                "observations": len(cluster),
                "median_gap_ratio": round(
                    median_gap_ratio,
                    2,
                ),
            })

        boundaries.sort(
            key=lambda item: item["x"]
        )

        # Merge boundaries that are effectively the same divider.
        merged_boundaries = []

        for boundary in boundaries:
            if (
                merged_boundaries
                and abs(
                    boundary["x"]
                    - merged_boundaries[-1]["x"]
                ) <= 0.025
            ):
                previous = merged_boundaries[-1]

                previous["x"] = median([
                    previous["x"],
                    boundary["x"],
                ])

                previous["record_support"] = max(
                    previous["record_support"],
                    boundary["record_support"],
                )

                previous["row_support"] = max(
                    previous["row_support"],
                    boundary["row_support"],
                )

            else:
                merged_boundaries.append(dict(boundary))

        boundaries = merged_boundaries

        column_count = len(boundaries) + 1

        columns = [
            {
                "column_index": index,
                "label": f"Field {index + 1}",
                "x_start_relative": (
                    boundaries[index - 1]["x"]
                    if index > 0
                    else 0.0
                ),
            }
            for index in range(column_count)
        ]

        normalized_records = {}

        for record in records:
            record_id = record["record_id"]
            rows = record_rows.get(record_id, [])
            record_bbox = record.get("bbox")

            if not record_bbox:
                normalized_records[record_id] = []
                continue

            record_x0 = float(record_bbox[0])
            record_x1 = float(record_bbox[2])

            record_width = max(
                1.0,
                record_x1 - record_x0,
            )

            field_fragments = [
                [] for _ in range(column_count)
            ]

            for visual_row_index, row in enumerate(rows):
                cell_words = [
                    [] for _ in range(column_count)
                ]

                for word in row:
                    relative_x = (
                        word["cx"] - record_x0
                    ) / record_width

                    column_index = 0

                    for boundary_index, boundary in enumerate(
                        boundaries
                    ):
                        if (
                            relative_x
                            >= boundary["x"] - 0.012
                        ):
                            column_index = boundary_index + 1

                    cell_words[column_index].append(word)

                for column_index, words in enumerate(cell_words):
                    if not words:
                        continue

                    words.sort(
                        key=lambda item: item["x0"]
                    )

                    bbox = [
                        min(item["x0"] for item in words),
                        min(item["y0"] for item in words),
                        max(item["x1"] for item in words),
                        max(item["y1"] for item in words),
                    ]

                    field_fragments[column_index].append({
                        "visual_row_index": visual_row_index,
                        "text": " ".join(
                            item["text"] for item in words
                        ),
                        "bbox": bbox,
                        "source_words": [
                            item["source"] for item in words
                        ],
                    })

            normalized_fields = []

            for column_index, fragments in enumerate(
                field_fragments
            ):
                source_words = [
                    word
                    for fragment in fragments
                    for word in fragment["source_words"]
                ]

                normalized_fields.append({
                    "field_index": column_index,
                    "label": f"Field {column_index + 1}",
                    "text": "\n".join(
                        fragment["text"]
                        for fragment in fragments
                    ),
                    "fragments": fragments,
                    "source_words": source_words,
                    "bbox": _bbox_union([
                        fragment["bbox"]
                        for fragment in fragments
                    ]),
                    "word_count": len(source_words),
                    "contributing_visual_rows": [
                        fragment["visual_row_index"]
                        for fragment in fragments
                    ],
                })

            normalized_records[record_id] = normalized_fields

        # Check that normalization did not duplicate or lose words.
        normalized_word_ids = []

        for fields in normalized_records.values():
            for field in fields:
                normalized_word_ids.extend(
                    id(word)
                    for word in field["source_words"]
                )

        normalized_counts = Counter(normalized_word_ids)

        duplicate_normalized_words = sum(
            count - 1
            for count in normalized_counts.values()
            if count > 1
        )

        return {
            "strategy": "repeated_gap_and_record_relative_alignment",
            "column_count": column_count,
            "columns": columns,
            "records": normalized_records,
            "diagnostics": {
                "records_processed": len(records),
                "visual_rows_processed": total_visual_rows,
                "relative_column_boundaries": boundaries,
                "suppressed_gap_count": suppressed_gap_count,
                "normalized_word_count": len(normalized_word_ids),
                "duplicate_normalized_word_count": (
                    duplicate_normalized_words
                ),
            },
        }

    # ========================================================
    # MAIN PIPELINE
    # ========================================================

    def run(self):
        if not self.geometries:
            return {
                "page_number": self.page_number,
                "source_words": self.source_words,
                "visual_rows": [],
                "rows": [],
                "records": [],
                "association_hypotheses": [],
                "columns": [],
                "normalization": {
                    "strategy": "repeated_gap_and_record_relative_alignment",
                    "column_count": 0,
                    "columns": [],
                    "records": {},
                    "diagnostics": {
                        "records_processed": 0,
                        "visual_rows_processed": 0,
                        "reason": "No usable word geometry was extracted.",
                    },
                },
                "unassigned_text": "",
                "unassigned_content": [],
                "structure": self.structure_page,
                "diagnostics": {
                    "word_count": 0,
                    "row_count": 0,
                    "record_count": 0,
                    "assigned_word_count": 0,
                    "unassigned_word_count": 0,
                    "reason": "No usable word geometry was extracted.",
                },
            }

        self._build_page_visual_rows()

        page_column_starts, gap_threshold, position_tolerance = (
            _detect_columns(
                self.page_rows,
                self.median_height,
            )
        )

        visual_rows = []

        for row_index, row in enumerate(self.page_rows):
            cells = _split_row_into_cells(
                row,
                page_column_starts,
                position_tolerance,
            )

            text = _row_text(row)

            visual_rows.append({
                "row_index": row_index,
                "text": text,
                "cells": cells,
                "bbox": _bbox_union([
                    [
                        item["x0"],
                        item["y0"],
                        item["x1"],
                        item["y1"],
                    ]
                    for item in row
                ]),
                "word_count": len(row),
                "is_header_candidate": _is_header_text(text),
                "is_metadata_candidate": _is_page_metadata(text),
                "source_words": [
                    item["source"] for item in row
                ],
                "features": _row_features(cells, text),
            })

        structural_regions = _assign_words_to_structural_regions(
            self.geometries,
            self.structure_page,
        )

        for region in structural_regions:
            region_geometries = region.get("geometries", [])

            if not region_geometries:
                continue

            region_type = region.get(
                "region_type",
                "page_remainder",
            )

            lane_result = _detect_parallel_lanes(
                region_geometries,
                self.median_height,
            )

            if lane_result:
                lane_specs = lane_result["lanes"]
                lane_evidence = lane_result["evidence"]
                self.parallel_lane_count += len(lane_specs)

            else:
                region_bbox = _bbox_union([
                    [
                        item["x0"],
                        item["y0"],
                        item["x1"],
                        item["y1"],
                    ]
                    for item in region_geometries
                ])

                lane_specs = [{
                    "lane_index": 0,
                    "x_min": region_bbox[0],
                    "x_max": region_bbox[2],
                }]

                lane_evidence = None

            region_record_count = 0
            region_lane_records = []

            for lane in lane_specs:
                lane_geometries = [
                    item
                    for item in region_geometries
                    if (
                        lane["x_min"] - 1.0
                        <= item["cx"]
                        < lane["x_max"] + 1.0
                    )
                ]

                if not lane_geometries:
                    continue

                lane_rows = self._build_visual_rows(
                    lane_geometries
                )

                eligible_rows = [
                    row
                    for row in lane_rows
                    if (
                        not row["is_header_candidate"]
                        and not row["is_metadata_candidate"]
                    )
                ]

                if not eligible_rows:
                    continue

                descriptors = self._build_anchor_descriptors(
                    eligible_rows
                )

                if not descriptors:
                    continue

                region_bbox = _bbox_union([
                    [
                        item["x0"],
                        item["y0"],
                        item["x1"],
                        item["y1"],
                    ]
                    for item in lane_geometries
                ])

                candidate_groups, unassigned_rows = (
                    self._assign_rows_to_candidates(
                        eligible_rows,
                        descriptors,
                        region_bbox,
                    )
                )

                unassigned_rows = self._recover_fragments(
                    candidate_groups,
                    unassigned_rows,
                )

                for group in candidate_groups:
                    group_rows = sorted(
                        group["rows"],
                        key=lambda item: (
                            self._center_y(item),
                            item["bbox"][0],
                        ),
                    )

                    if not group_rows:
                        continue

                    descriptor = group["descriptor"]
                    anchor = descriptor["anchor"]

                    record = _merge_record_rows(
                        self.page_number,
                        group_rows,
                        anchor["row_index"],
                    )

                    self.candidate_number += 1
                    region_record_count += 1

                    record_id = (
                        f"page_{self.page_number}_"
                        f"candidate_{self.candidate_number}"
                    )

                    record["record_id"] = record_id
                    record["record_features"] = (
                        anchor["features"]
                    )

                    content_score = anchor["features"]["score"]

                    content_confidence = min(
                        1.0,
                        content_score / 10.0,
                    )

                    segmentation_score = (
                        self.REGION_CONFIDENCE.get(
                            region_type,
                            0.50,
                        )
                    )

                    if lane_result:
                        segmentation_score = 0.78

                    segmentation_score += (
                        descriptor["anchor_strength"] - 0.75
                    ) * 0.12

                    segmentation_score = max(
                        0.0,
                        min(1.0, segmentation_score),
                    )

                    if segmentation_score >= 0.85:
                        confidence = "high"
                    elif segmentation_score >= 0.65:
                        confidence = "medium"
                    else:
                        confidence = "low"

                    record["confidence"] = confidence
                    record["confidence_score"] = round(
                        segmentation_score,
                        3,
                    )

                    record["content_confidence_score"] = round(
                        content_confidence,
                        3,
                    )

                    record["segmentation_confidence"] = confidence
                    record["segmentation_score"] = round(
                        segmentation_score,
                        3,
                    )

                    record["segmentation_method"] = (
                        "structural_region_parallel_lane"
                        if lane_result
                        else f"structural_region_{region_type}"
                    )

                    record["structural_region_id"] = (
                        region["region_id"]
                    )

                    record["structural_region_type"] = region_type
                    record["structural_region_bbox"] = (
                        region.get("bbox")
                    )

                    record["lane_index"] = lane["lane_index"]
                    record["lane_count"] = len(lane_specs)
                    record["lane_bounds"] = [
                        lane["x_min"],
                        lane["x_max"],
                    ]

                    record["boundary_evidence"] = {
                        "anchor_type": descriptor["anchor_types"],
                        "anchor_strength": round(
                            descriptor["anchor_strength"],
                            3,
                        ),
                        "anchor_row": anchor["row_index"],
                        "supporting_anchor_rows": (
                            descriptor["supporting_anchor_rows"]
                        ),
                        "region_type": region_type,
                        "region_evidence": region.get(
                            "evidence",
                            {},
                        ),
                        "parallel_lane_evidence": lane_evidence,
                        "candidate_count_in_lane": len(descriptors),
                        "assigned_rows": group["assignments"],
                        "recovered_fragments": (
                            group["recovered_fragments"]
                        ),
                    }

                    record["recovered_fragments"] = (
                        group["recovered_fragments"]
                    )

                    record["review_required"] = True

                    self.records.append(record)
                    region_lane_records.append((lane, record))

                    for word in record.get("source_words", []):
                        self.assigned_word_ids.add(id(word))

            association_result = (
                self._build_cross_lane_association_hypotheses(
                    region_lane_records,
                    lane_specs,
                    region["region_id"],
                )
                if lane_result
                else {
                    "hypotheses": [],
                    "diagnostics": {
                        "attempted": False,
                        "reason": "No parallel lanes were detected.",
                    },
                }
            )
            region_hypotheses = association_result["hypotheses"]
            self.association_hypotheses.extend(region_hypotheses)

            self.region_diagnostics.append({
                "region_id": region["region_id"],
                "region_type": region_type,
                "word_count": len(region_geometries),
                "candidate_record_count": region_record_count,
                "lane_split": bool(lane_result),
                "lane_evidence": lane_evidence,
                "cross_lane_association": association_result["diagnostics"],
            })

        # ----------------------------------------------------
        # NORMALIZATION AFTER RECORD RECONSTRUCTION
        # ----------------------------------------------------

        normalization = self._normalize_records(
            self.records
        )

        for record in self.records:
            record["normalized_fields"] = (
                normalization["records"].get(
                    record["record_id"],
                    [],
                )
            )

        association_normalization = self._normalize_records(
            self.association_hypotheses
        )
        for hypothesis in self.association_hypotheses:
            hypothesis["normalized_fields"] = (
                association_normalization["records"].get(
                    hypothesis["record_id"],
                    [],
                )
            )

        # ----------------------------------------------------
        # SOURCE-WORD ACCOUNTING
        # ----------------------------------------------------

        unassigned_geometries = [
            geometry
            for geometry in self.geometries
            if (
                id(geometry["source"])
                not in self.assigned_word_ids
            )
        ]

        unassigned_rows = _group_visual_rows(
            unassigned_geometries,
            self.row_tolerance,
        )

        unassigned_content = []

        for row in unassigned_rows:
            text = _row_text(row)

            source_row_words = [
                item["source"] for item in row
            ]

            global_indices = [
                self.source_to_global_row[id(word)]
                for word in source_row_words
                if id(word) in self.source_to_global_row
            ]

            global_row_index = (
                min(global_indices)
                if global_indices
                else -1
            )

            if _is_page_metadata(text):
                reason = "page metadata"

            elif _is_header_text(text):
                reason = "header or field label"

            else:
                reason = (
                    "no sufficiently supported record association"
                )

            unassigned_content.append({
                "page_number": self.page_number,
                "row_index": global_row_index,
                "text": text,
                "bbox": _bbox_union([
                    [
                        item["x0"],
                        item["y0"],
                        item["x1"],
                        item["y1"],
                    ]
                    for item in row
                ]),
                "reason": reason,
                "source_words": source_row_words,
            })

        # Count source words appearing in more than one record.
        assigned_occurrences = Counter(
            id(word)
            for record in self.records
            for word in record.get("source_words", [])
        )

        duplicate_record_assignments = sum(
            count - 1
            for count in assigned_occurrences.values()
            if count > 1
        )

        assigned_word_count = len(self.assigned_word_ids)
        unassigned_word_count = len(unassigned_geometries)

        total_word_count = len(self.geometries)

        structure_type = self.structure_page.get(
            "structure_type",
            "unavailable",
        )

        return {
            "page_number": self.page_number,
            "source_words": self.source_words,
            "visual_rows": visual_rows,
            "rows": visual_rows,
            "records": self.records,
            "association_hypotheses": self.association_hypotheses,
            "association_normalization": association_normalization,
            "columns": page_column_starts,
            "normalization": normalization,
            "structure": self.structure_page,
            "structural_regions": self.region_diagnostics,
            "unassigned_text": "\n".join(
                item["text"]
                for item in unassigned_content
            ),
            "unassigned_content": unassigned_content,
            "diagnostics": {
                "word_count": total_word_count,
                "row_count": len(visual_rows),
                "record_count": len(self.records),
                "association_hypothesis_count": len(self.association_hypotheses),
                "column_count": len(page_column_starts) + 1,
                "anchor_count": len(self.records),
                "median_text_height": round(
                    self.median_height,
                    2,
                ),
                "row_tolerance": round(
                    self.row_tolerance,
                    2,
                ),
                "gap_threshold": round(gap_threshold, 2),
                "column_boundaries": page_column_starts,
                "structure_type": structure_type,
                "structural_region_count": len(
                    structural_regions
                ),
                "parallel_lane_count": (
                    self.parallel_lane_count
                ),
                "assigned_word_count": assigned_word_count,
                "unassigned_word_count": unassigned_word_count,
                "duplicate_record_assignments": (
                    duplicate_record_assignments
                ),
                "source_word_accounting": {
                    "total": total_word_count,
                    "assigned": assigned_word_count,
                    "unassigned": unassigned_word_count,
                    "accounted_for": (
                        assigned_word_count
                        + unassigned_word_count
                    ),
                    "coverage_complete": (
                        assigned_word_count
                        + unassigned_word_count
                        == total_word_count
                    ),
                    "assignment_unique": (
                        duplicate_record_assignments == 0
                    ),
                    "duplicate_record_assignments": (
                        duplicate_record_assignments
                    ),
                    "complete": (
                        assigned_word_count
                        + unassigned_word_count
                        == total_word_count
                        and duplicate_record_assignments == 0
                    ),
                },
                "segmentation_strategy": (
                    "structure_lanes_scored_anchors_"
                    "conservative_fragment_recovery"
                ),
                "reason": (
                    "Candidate records were reconstructed using "
                    "structural regions, independent content lanes, "
                    "scored name/number boundaries, conservative "
                    "row association, and supplemental fragment "
                    "recovery. Generic normalization followed."
                    if self.records
                    else
                    "No sufficiently supported record boundaries "
                    "were found. All extracted words remain "
                    "available in unassigned content."
                ),
            },
        }