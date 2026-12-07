"""Bounded, all-or-nothing Excel downloads with automatic photo workbook splitting.

The renderer owns workbook layout and filter metadata. This module owns row/photo
partitioning and the final download container; it never regenerates a thumbnail.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from io import BytesIO
from typing import Callable, Iterable
from zipfile import ZIP_STORED, ZipFile

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ZIP_MEDIA_TYPE = "application/zip"
MAX_PHOTO_BYTES = 128 * 1024 * 1024
MAX_OUTPUT_BYTES = 256 * 1024 * 1024
Thumbnail = tuple[bytes, int, int]
PreparedPhoto = tuple[str | None, Thumbnail | None]
Renderer = Callable[[list[dict], dict[str, Thumbnail | None], int, int, int], bytes]


class ExportLimitError(ValueError):
    """The complete selection cannot be returned inside the export safeguards."""


@dataclass(frozen=True)
class WorkbookPart:
    filename: str
    passages: int
    photos: int
    thumbnail_bytes: int


@dataclass(frozen=True)
class ExportDownload:
    data: bytes
    filename: str
    media_type: str
    workbooks: tuple[WorkbookPart, ...]

    @property
    def parts(self) -> int:
        return len(self.workbooks)


@dataclass
class _Part:
    rows: list[dict]
    images: dict[str, Thumbnail | None]
    photos: int = 0
    thumbnail_bytes: int = 0


def build_export(rows: list[dict], render_workbook: Renderer, *, include_photos: bool = False,
                 prepared_photos: Iterable[PreparedPhoto] | None = None,
                 row_limit: int = 10_000, photo_limit: int = 5_000,
                 photo_budget: int = 32 * 1024 * 1024,
                 max_photo_bytes: int = MAX_PHOTO_BYTES,
                 max_output_bytes: int = MAX_OUTPUT_BYTES,
                 check_cancelled: Callable[[], None] | None = None) -> ExportDownload:
    """Build one XLSX or a ZIP of XLSX parts, preserving input row order.

    ``prepared_photos`` supplies exactly one ``(row['photo_id'], thumbnail)`` per
    row, including ``(None, None)`` for rows without a photo. A thumbnail is
    ``(JPEG bytes, width, height)``; None preserves the unavailable-image label.
    Repeated IDs must have consistent prepared content within each workbook.
    The iterable is closed on completion, failure or cancellation if supported.

    ``render_workbook`` receives part rows, prepared-photo mapping, one-based part
    index, part count and total selected rows. It is called only after preparation
    succeeds. Nothing is returned until every workbook and the container succeed.
    """
    limits = (row_limit, photo_limit, photo_budget, max_photo_bytes, max_output_bytes)
    if any(type(value) is not int or value <= 0 for value in limits):
        raise ValueError("Export limits must be positive integers.")
    if len(rows) > row_limit:
        raise ExportLimitError(f"More than {row_limit:,} passages match. Choose a shorter time range.")

    def cancelled():
        if check_cancelled is not None:
            check_cancelled()

    cancelled()
    parts = [_Part([], {})]
    total_photo_bytes = 0
    if include_photos:
        if prepared_photos is None:
            raise ValueError("Photo exports require prepared images.")
        iterator = iter(prepared_photos)
        try:
            for row in rows:
                cancelled()
                try:
                    image_id, photo = next(iterator)
                except StopIteration:
                    raise ValueError("Prepared images do not match the selected passages.") from None
                if image_id != row.get("photo_id"):
                    raise ValueError("Prepared image IDs do not match the selected passages.")
                size = 0
                if photo is not None:
                    if (not image_id or not isinstance(photo, tuple) or len(photo) != 3
                            or not isinstance(photo[0], bytes) or not photo[0]
                            or type(photo[1]) is not int or not 1 <= photo[1] <= 144
                            or type(photo[2]) is not int or not 1 <= photo[2] <= 96):
                        raise ValueError("Invalid prepared thumbnail.")
                    size = len(photo[0])
                    if size > photo_budget:
                        raise ExportLimitError("A thumbnail exceeds the per-workbook image limit.")
                total_photo_bytes += size
                if total_photo_bytes > max_photo_bytes:
                    raise ExportLimitError("The selection exceeds the total export image limit. Choose a shorter time range.")
                current = parts[-1]
                if photo is not None and (current.photos >= photo_limit
                                           or current.thumbnail_bytes + size > photo_budget):
                    current = _Part([], {})
                    parts.append(current)
                current.rows.append(row)
                if image_id:
                    if image_id in current.images and current.images[image_id] != photo:
                        raise ValueError("Repeated image IDs have inconsistent prepared content.")
                    current.images[image_id] = photo
                current.photos += int(photo is not None)
                current.thumbnail_bytes += size
            try:
                next(iterator)
            except StopIteration:
                pass
            else:
                raise ValueError("Prepared images exceed the selected passages.")
        finally:
            close = getattr(iterator, "close", None)
            if close is not None:
                close()
    else:
        parts[0].rows = list(rows)

    cancelled()
    count = len(parts)
    workbooks, payloads = [], []
    total_output = 0
    for index, part in enumerate(parts, 1):
        cancelled()
        data = render_workbook(part.rows, part.images, index, count, len(rows))
        if not isinstance(data, bytes):
            raise TypeError("The workbook renderer must return bytes.")
        total_output += len(data)
        if total_output > max_output_bytes:
            raise ExportLimitError("The complete export exceeds the download size limit. Choose a shorter time range.")
        cancelled()
        filename = ("platelog-report.xlsx" if count == 1 else
                    f"platelog-report-part-{index:03d}-of-{count:03d}.xlsx")
        workbooks.append(WorkbookPart(filename, len(part.rows), part.photos, part.thumbnail_bytes))
        payloads.append(data)
        # Rendering finished; release this part's thumbnail references promptly.
        part.images.clear()

    if count == 1:
        return ExportDownload(payloads[0], "platelog-report.xlsx", XLSX_MEDIA_TYPE, tuple(workbooks))
    output = BytesIO()
    with ZipFile(output, "w", ZIP_STORED) as archive:
        for metadata, data in zip(workbooks, payloads):
            cancelled()
            archive.writestr(metadata.filename, data)
            if output.tell() > max_output_bytes:
                raise ExportLimitError("The complete export exceeds the download size limit. Choose a shorter time range.")
        manifest = {"format": "PlateLog Excel export", "total_passages": len(rows),
                    "workbooks": [{"file": part.filename, "part": index,
                                   "passages": part.passages, "photos": part.photos,
                                   "thumbnail_bytes": part.thumbnail_bytes}
                                  for index, part in enumerate(workbooks, 1)]}
        archive.writestr("export-summary.json", json.dumps(manifest, indent=2).encode("utf-8"))
    cancelled()
    if output.tell() > max_output_bytes:
        raise ExportLimitError("The complete export exceeds the download size limit. Choose a shorter time range.")
    return ExportDownload(output.getvalue(), "platelog-report.zip", ZIP_MEDIA_TYPE, tuple(workbooks))
