import re
from html.parser import HTMLParser

BLOCK_TAGS = frozenset({"p", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "li", "div"})
SKIP_TAGS = frozenset({"script", "style", "head", "noscript", "svg"})


class _BlockExtractor(HTMLParser):
    """Extract ordered readable text blocks from EPUB HTML without dropping nested content."""

    def __init__(self) -> None:
        super().__init__()
        self.blocks: list[str] = []
        self._buf: list[str] = []
        self._skip_depth = 0
        self._block_depth = 0

    def _flush(self) -> None:
        if self._buf:
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            if text:
                self.blocks.append(text)
            self._buf = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in BLOCK_TAGS:
            self._flush()
            self._block_depth += 1

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t in BLOCK_TAGS:
            self._flush()
            self._block_depth = max(0, self._block_depth - 1)

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._block_depth > 0:
            self._buf.append(data)

    def close(self) -> None:
        super().close()
        self._flush()


def extract_blocks(html_content: str) -> list[str]:
    parser = _BlockExtractor()
    parser.feed(html_content)
    parser.close()
    return parser.blocks


def extract_preceding_passage(
    html_content: str,
    reading_progress: float,
    *,
    max_chars: int = 8000,
    safety_margin_ratio: float = 0.01,
    min_safety_chars: int = 400,
) -> tuple[str, int, int]:
    """Extract a strictly preceding passage using cumulative character offsets.

    Returns (passage_text, end_char_offset, total_chars).

    To guard against EPUB structure drift (short dialogue lines vs. long
    paragraphs, front-matter variance), maps reading_progress onto cumulative
    characters rather than raw paragraph counts and subtracts a conservative
    backward safety margin. Never reads ahead at 0% progress.
    """
    blocks = extract_blocks(html_content)
    if not blocks:
        return "", 0, 0

    # Cumulative end-offset per block.
    cum_ends: list[int] = []
    total_chars = 0
    for block in blocks:
        total_chars += len(block)
        cum_ends.append(total_chars)

    if total_chars == 0:
        return "", 0, 0

    clamped = max(0.0, min(1.0, float(reading_progress)))
    if clamped <= 0.0:
        return "", 0, total_chars

    raw_target = int(clamped * total_chars)
    margin = max(min_safety_chars, int(safety_margin_ratio * total_chars))
    safe_target = raw_target - margin

    if safe_target <= 0:
        # Reader is still within the opening safety buffer; take only text strictly
        # before raw_target (never reading ahead).
        safe_target = raw_target

    # Include only blocks whose entire text ends at or before safe_target.
    end_block_idx = 0
    for idx, end_pos in enumerate(cum_ends):
        if end_pos <= safe_target:
            end_block_idx = idx + 1
        else:
            break

    if end_block_idx == 0:
        # Single opening block is longer than safe_target: slice strictly up to safe_target.
        head = blocks[0][: min(safe_target, max_chars)].strip()
        return head, len(head), total_chars

    selected_blocks = blocks[:end_block_idx]
    kept: list[str] = []
    acc = 0
    for block in reversed(selected_blocks):
        sep = 2 if kept else 0
        if acc + len(block) + sep > max_chars:
            if not kept:
                # Guarantee max_chars even for an oversized single block.
                kept.append(block[-max_chars:].strip())
            break
        kept.append(block)
        acc += len(block) + sep

    kept.reverse()
    passage = "\n\n".join(kept).strip()
    return passage, cum_ends[end_block_idx - 1], total_chars
