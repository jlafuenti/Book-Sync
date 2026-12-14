"""Open an MP4-family audio file for its tags even when mutagen cannot parse
its legacy Nero `chpl` chapter atom.

mutagen parses the chapter atom while it opens the file, and any failure there
aborts the whole open: no tags to read, no tags to write. Two failures have
been seen: a title that is not valid UTF-8 (``chapter N title: ...``, issue
#935) and an atom truncated partway through an entry (``unpack requires a
buffer of 8 bytes``, issue #977). Rather than match error messages, a failed
open is retried with the chapter loader made tolerant; if that succeeds, the
chapter atom was the only fault. The tag
readers and writers do not need the chapter list, and `MP4Tags.save` rewrites
only `ilst` and the parent atom sizes, so the `chpl` bytes stay where they
are. This module therefore parses *around* the bad atom.

The file is deliberately not repaired here. A purchased media file is never
edited unless the operator clicks Repair in Troubleshoot
(`services.chapter_repair`). That module keeps using the strict parser in
`check_chapter_encoding`, so Troubleshoot still lists these files.
"""

import logging

import mutagen
import mutagen.mp4

logger = logging.getLogger(__name__)


class _TolerantChapters(mutagen.mp4.MP4Chapters):
    def load(self, atoms, fileobj):
        try:
            super().load(atoms, fileobj)
        except Exception as e:
            logger.warning("[mp4] Unreadable chpl chapter list, chapters ignored: %s", e)
            self._chapters = []


class MP4(mutagen.mp4.MP4):
    """mutagen.mp4.MP4 with the tolerant chapter loader. Named `MP4` on purpose:
    the writers and the extractor dispatch on `type(audio).__name__`."""

    MP4Chapters = _TolerantChapters


def open_ignoring_chapters(filepath):
    """The file opened with its `chpl` chapter atom ignored, or ``None`` when
    it still cannot be opened (so the fault lies somewhere other than the
    chapter atom, or the file is not an MP4 at all)."""
    try:
        return MP4(filepath)
    except Exception:
        return None


def open_audio(filepath):
    """`mutagen.File`, but an MP4-family file whose only fault is a chapter
    atom mutagen cannot parse is reopened with its chapters ignored. Any other
    error propagates as before."""
    try:
        return mutagen.File(filepath)
    except mutagen.mp4.MP4MetadataError as e:
        audio = open_ignoring_chapters(filepath)
        if audio is None:
            raise
        logger.warning("[mp4] %s: %s; reopening without chapters", filepath, e)
        return audio
