"""Prepare small export JPEGs with bounded memory and worker concurrency."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Event
from typing import Iterable, Iterator, Mapping

from PIL import Image

from .axis import MAX_PIXELS

Thumbnail = tuple[bytes, int, int]
MAX_WORKERS = 2
MAX_BUFFER = 4


class PhotoPreparationCancelled(Exception):
    """The caller cancelled preparation before a complete export was produced."""


def export_thumbnail(path: Path) -> Thumbnail:
    with Image.open(path, formats=["JPEG"]) as source:
        if source.width * source.height > MAX_PIXELS:
            raise Image.DecompressionBombError("Image exceeds the camera intake pixel limit.")
        source.draft("RGB", (288, 192))
        thumbnail = source.convert("RGB")
        thumbnail.thumbnail((144, 96), Image.Resampling.LANCZOS)
    output = BytesIO()
    thumbnail.save(output, format="JPEG", quality=76, optimize=True)
    return output.getvalue(), thumbnail.width, thumbnail.height


def prepare_photos(image_ids: Iterable[str | None], paths: Mapping[str, Path], *,
                   workers: int = MAX_WORKERS, buffer_size: int = MAX_BUFFER,
                   cancel_event: Event | None = None) -> Iterator[tuple[str | None, Thumbnail | None]]:
    """Yield one ordered result per supplied ID, including duplicates and absent IDs.

    At most two decoders run and four requests/results are pending. Nothing is
    cached on disk, so original-photo retention and backup lifecycle stay intact.
    The caller should close the iterator if it stops consuming it early.
    """
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ValueError("Export photo workers must be 1 or 2.")
    if type(buffer_size) is not int or not workers <= buffer_size <= MAX_BUFFER:
        raise ValueError("Export photo buffer must be between the worker count and 4.")

    def cancelled() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise PhotoPreparationCancelled("Photo export cancelled.")

    def prepare(image_id):
        cancelled()
        path = paths.get(image_id)
        if path is None:
            return image_id, None
        try:
            photo = export_thumbnail(path)
        except (OSError, Image.DecompressionBombError):
            photo = None
        cancelled()
        return image_id, photo

    source = iter(image_ids)
    pending = deque()
    executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="platelog-export-photo")
    try:
        for _ in range(buffer_size):
            cancelled()
            try:
                image_id = next(source)
            except StopIteration:
                break
            pending.append(executor.submit(prepare, image_id))
        while pending:
            cancelled()
            result = pending.popleft().result()
            cancelled()
            yield result
            try:
                image_id = next(source)
            except StopIteration:
                continue
            pending.append(executor.submit(prepare, image_id))
    finally:
        for future in pending:
            future.cancel()
        executor.shutdown(wait=True, cancel_futures=True)
