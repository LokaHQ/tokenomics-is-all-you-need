"""Read Word output inside the grading container.

Comment recovery is adapted from Harvey LAB scoring.py at 7f9b1ee19.
See the Harvey MIT license in harnesses/harness-1/skills/LICENSE.
"""

import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from io import BytesIO
from xml.etree import ElementTree

_WORDML_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_COMMENT_PASSAGE_MAX_CHARS = 200
# pandoc's markdown writer prints a Word comment as a span opening with `{.comment-start id="<w:id>"`.
_PANDOC_COMMENT_START_RE = re.compile(r'\{\.comment-start id="([^"]*)"')


@dataclass(frozen=True)
class _DocxComment:
    comment_id: str
    author: str
    text: str
    # Accepted text inside the comment's range; None when the comment has no range.
    passage: str | None


def _docx_comment_passages(document_root: ElementTree.Element) -> dict[str, str]:
    """Map each comment range id in a .docx body (`word/document.xml`) to the text inside the range.

    The text leaves out tracked deletions and moved-from runs and is cut to
    `_COMMENT_PASSAGE_MAX_CHARS` characters.
    """
    removed_text = {
        run_text
        for tag in ("del", "moveFrom")
        for container in document_root.iter(f"{_WORDML_NS}{tag}")
        for run_text in container.iter(f"{_WORDML_NS}t")
    }
    open_ids: set[str] = set()
    chunks: dict[str, list[str]] = {}
    for element in document_root.iter():
        comment_id = element.get(f"{_WORDML_NS}id")
        if element.tag == f"{_WORDML_NS}commentRangeStart" and comment_id is not None:
            open_ids.add(comment_id)
            chunks.setdefault(comment_id, [])
        elif element.tag == f"{_WORDML_NS}commentRangeEnd":
            open_ids.discard(comment_id or "")
        elif element.tag == f"{_WORDML_NS}t" and element not in removed_text:
            for open_id in open_ids:
                chunks[open_id].append(element.text or "")
        elif element.tag in (
            f"{_WORDML_NS}p",
            f"{_WORDML_NS}tab",
            f"{_WORDML_NS}br",
            f"{_WORDML_NS}cr",
        ):
            for open_id in open_ids:
                chunks[open_id].append(" ")
    passages: dict[str, str] = {}
    for comment_id, parts in chunks.items():
        passage = " ".join("".join(parts).split())
        if len(passage) > _COMMENT_PASSAGE_MAX_CHARS:
            passage = passage[:_COMMENT_PASSAGE_MAX_CHARS].rstrip() + "..."
        passages[comment_id] = passage
    return passages


def _read_docx_comments(data: bytes) -> list[_DocxComment]:
    """Read the Word margin comments that a .docx file's body references with `w:commentReference`.

    Returns an empty list when the file is not a readable .docx package.
    """
    try:
        with zipfile.ZipFile(BytesIO(data)) as package:
            names = package.namelist()
            if "word/comments.xml" not in names or "word/document.xml" not in names:
                return []
            comments_root = ElementTree.fromstring(package.read("word/comments.xml"))
            document_root = ElementTree.fromstring(package.read("word/document.xml"))
    except (zipfile.BadZipFile, ElementTree.ParseError):
        return []
    passages = _docx_comment_passages(document_root)
    # The reference is a comment's position in the document. The file format lets readers
    # ignore a comment without a reference, along with any comment range it has.
    referenced_ids = {
        reference.get(f"{_WORDML_NS}id")
        for reference in document_root.iter(f"{_WORDML_NS}commentReference")
    }
    comments: list[_DocxComment] = []
    for comment in comments_root.iter(f"{_WORDML_NS}comment"):
        comment_id = comment.get(f"{_WORDML_NS}id")
        if comment_id is None or comment_id not in referenced_ids:
            continue
        paragraphs = (
            "".join(
                run_text.text or "" for run_text in paragraph.iter(f"{_WORDML_NS}t")
            )
            for paragraph in comment.iter(f"{_WORDML_NS}p")
        )
        text = " ".join(" ".join(paragraphs).split())
        if not text:
            continue
        author = (comment.get(f"{_WORDML_NS}author") or "").strip()
        comments.append(
            _DocxComment(
                comment_id=comment_id,
                author=author,
                text=text,
                passage=passages.get(comment_id),
            )
        )
    return comments


def _format_docx_comments(comments: list[_DocxComment]) -> str:
    """Render comments as a "Margin comments" section to append to a converted .docx body, or "" for none."""
    if not comments:
        return ""
    lines: list[str] = []
    for comment in comments:
        author = f"[{comment.author}] " if comment.author else ""
        passage = f'on "{comment.passage}": ' if comment.passage else ""
        lines.append(f"- {author}{passage}{comment.text}")
    return "\n\n## Margin comments\n\n" + "\n".join(lines)


def main() -> None:
    """Convert a DOCX from stdin and append referenced comments omitted by Pandoc."""
    data = sys.stdin.buffer.read()
    markdown = subprocess.run(
        [
            "pandoc",
            "--from=docx",
            "--to=markdown",
            "--track-changes=all",
            "--wrap=none",
        ],
        input=data,
        stdout=subprocess.PIPE,
        timeout=45,
        check=True,
    ).stdout.decode("utf-8")
    printed = set(_PANDOC_COMMENT_START_RE.findall(markdown))
    comments = [
        comment
        for comment in _read_docx_comments(data)
        if comment.comment_id not in printed
    ]
    sys.stdout.write(markdown + _format_docx_comments(comments))


if __name__ == "__main__":
    main()
