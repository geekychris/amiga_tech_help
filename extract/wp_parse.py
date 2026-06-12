"""Parse a single mirrored WordPress (hertell.nu) HTML file into a record.

The Hertell site uses the 'newbasic' theme. The post container is
`<div id="post-{id}" class="post-{id} ...">` and the post body follows the
`<div class="post-title">` element. Symptom sub-sections in the long pages
are flagged by `<p><strong>...</strong></p>` lines ending in ':' — we split
the body on those boundaries so each symptom becomes its own record.
"""
from __future__ import annotations
import dataclasses
import re
from pathlib import Path
from typing import Iterable
from urllib.parse import unquote, urlparse, parse_qs

from bs4 import BeautifulSoup, Tag

from .refdes import find_custom_chips, find_models, find_refdes


@dataclasses.dataclass
class Section:
    """One symptom or topic section within a page."""
    heading: str | None       # the `<strong>Green Screen, Powerled flashes:</strong>` text, no trailing ':'
    text: str                 # plain text of the section body
    refdes: dict[str, int]    # {'U175': 3, 'C443': 1, ...}
    custom_chips: dict[str, int]
    models: list[str]
    linked_pdfs: list[str]
    linked_images: list[str]


@dataclasses.dataclass
class Page:
    source_url: str           # reconstructed canonical URL
    source_path: str          # path relative to repo root
    title: str
    post_id: int | None
    page_type: str            # 'post' | 'page' | 'unknown'
    body_text: str
    sections: list[Section]
    refdes_total: dict[str, int]
    custom_chips_total: dict[str, int]
    models_total: list[str]
    linked_pdfs: list[str]
    linked_images: list[str]


SYMPTOM_HEADING_RE = re.compile(r"\s*[:.\?]\s*$")


def _wp_file_to_url(path: Path, mirror_root: Path) -> str:
    """Reverse wget's filename mangling to the original URL.

    wget saves `https://wordpress.hertell.nu/?p=618` as
    `wordpress.hertell.nu/index.html?p=618.html`. The caller passes
    `mirror_root` = the per-host dir (e.g. `.../wordpress.hertell.nu`), so the
    relative path is just the filename portion.
    """
    host = mirror_root.name
    rel = path.relative_to(mirror_root)
    rest = str(rel)
    # wget appends .html to query-string filenames; remove the *final* .html only.
    if rest.endswith(".html") and "?" in rest:
        rest = rest[: -len(".html")]
    # Drop the literal index.html (`index.html?p=618` → `?p=618`).
    if rest.startswith("index.html"):
        rest = rest[len("index.html"):]
    if rest.startswith("?"):
        return f"https://{host}/{rest}"
    if rest == "" or rest == "/":
        return f"https://{host}/"
    return f"https://{host}/{rest}"


def _post_id_from_url(url: str) -> int | None:
    qs = parse_qs(urlparse(url).query)
    for key in ("p", "page_id"):
        if key in qs:
            try:
                return int(qs[key][0])
            except (TypeError, ValueError):
                pass
    return None


def _page_type_from_url(url: str) -> str:
    qs = parse_qs(urlparse(url).query)
    if "p" in qs:
        return "post"
    if "page_id" in qs:
        return "page"
    return "unknown"


def _text_of(node: Tag) -> str:
    """Get readable text from a BeautifulSoup node, preserving paragraph breaks."""
    # bs4's get_text() with a separator gives us clean paragraphs.
    text = node.get_text(separator="\n", strip=True)
    # Squeeze 3+ newlines into 2.
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def _split_into_sections(post_div: Tag) -> list[Section]:
    """Walk the post body, splitting at `<strong>...:</strong>` symptom headers.

    The header pattern is a `<p>` whose only meaningful content is a `<strong>`
    whose stripped text ends in a punctuation marker (`:`, `?`, `.`). The first
    section before any heading gets `heading=None` (intro).
    """
    sections: list[Section] = []
    current_heading: str | None = None
    current_chunks: list[str] = []
    current_pdfs: list[str] = []
    current_images: list[str] = []

    def flush() -> None:
        if not current_chunks and current_heading is None:
            return
        text = "\n\n".join(c.strip() for c in current_chunks if c.strip())
        sec = Section(
            heading=current_heading,
            text=text,
            refdes=dict(find_refdes(text)),
            custom_chips=dict(find_custom_chips(text)),
            models=find_models(text),
            linked_pdfs=list(current_pdfs),
            linked_images=list(current_images),
        )
        sections.append(sec)

    for child in post_div.descendants:
        if not isinstance(child, Tag):
            continue
        if child.name == "p":
            # Identify symptom header: a `<p>` whose only strong tag's stripped
            # text ends with punctuation. Many of Hertell's symptom headers also
            # have nbsp before the strong; we tolerate that.
            strong = child.find("strong", recursive=False) or child.find("strong")
            text_of_p = child.get_text(strip=True)
            text_of_strong = strong.get_text(strip=True) if strong else ""
            is_heading = bool(
                strong
                and text_of_strong
                # the strong dominates the paragraph
                and len(text_of_strong) >= len(text_of_p) - 2
                and SYMPTOM_HEADING_RE.search(text_of_strong)
            )
            if is_heading:
                flush()
                current_heading = re.sub(r"[:\?.\s]+$", "", text_of_strong).strip()
                current_chunks = []
                current_pdfs = []
                current_images = []
                continue
            # Regular paragraph text.
            current_chunks.append(child.get_text(separator=" ", strip=True))
            # Collect linked PDFs in this paragraph.
            for a in child.find_all("a", href=True):
                href = a["href"]
                if href.lower().endswith(".pdf"):
                    current_pdfs.append(href)
            # Collect inline images.
            for img in child.find_all("img"):
                if img.get("src"):
                    current_images.append(img["src"])
        elif child.name in ("img",):
            if child.get("src"):
                current_images.append(child["src"])
    flush()

    # If after a flush we got nothing (e.g. a stub page), return at least one
    # empty section with body text so downstream code has something to index.
    if not sections:
        body = _text_of(post_div)
        sections.append(
            Section(
                heading=None,
                text=body,
                refdes=dict(find_refdes(body)),
                custom_chips=dict(find_custom_chips(body)),
                models=find_models(body),
                linked_pdfs=[],
                linked_images=[],
            )
        )
    return sections


def parse_file(html_path: Path, mirror_root: Path) -> Page | None:
    """Parse one mirrored HTML file. Returns None if it isn't a post/page."""
    raw = html_path.read_bytes()
    soup = BeautifulSoup(raw, "lxml")

    # Find the WordPress post/page container. Class begins with 'post-<id>'.
    post_div = soup.find("div", id=re.compile(r"^post-\d+$"))
    if post_div is None:
        return None

    # Title: prefer the in-body post-title, fall back to <title>.
    pt = post_div.find(class_="post-title")
    if pt:
        title = pt.get_text(strip=True)
    else:
        tt = soup.find("title")
        title = tt.get_text(strip=True) if tt else ""
    # Strip the site-name suffix WordPress appends to <title>.
    title = re.sub(r"\s*\|\s*John[^|]*$", "", title).strip()

    source_url = _wp_file_to_url(html_path, mirror_root)
    post_id = _post_id_from_url(source_url)
    page_type = _page_type_from_url(source_url)

    # Sections
    sections = _split_into_sections(post_div)
    body_text = "\n\n".join(s.text for s in sections if s.text)

    # Roll-up signals
    refdes_total: dict[str, int] = {}
    chips_total: dict[str, int] = {}
    pdfs: list[str] = []
    images: list[str] = []
    for s in sections:
        for k, v in s.refdes.items():
            refdes_total[k] = refdes_total.get(k, 0) + v
        for k, v in s.custom_chips.items():
            chips_total[k] = chips_total.get(k, 0) + v
        pdfs.extend(s.linked_pdfs)
        images.extend(s.linked_images)
    pdfs = sorted(set(pdfs))
    images = sorted(set(images))
    models_total = find_models(body_text)

    return Page(
        source_url=source_url,
        source_path=str(html_path),
        title=title,
        post_id=post_id,
        page_type=page_type,
        body_text=body_text,
        sections=sections,
        refdes_total=refdes_total,
        custom_chips_total=chips_total,
        models_total=models_total,
        linked_pdfs=pdfs,
        linked_images=images,
    )


def iter_post_files(mirror_root: Path) -> Iterable[Path]:
    """Yield WordPress single-post/page files; skip indexes, archives, feeds.

    We only want files whose query string is `?p=<id>` or `?page_id=<id>` —
    everything else (tag pages, pagination, monthly archives, RSS) is either a
    duplicate listing of posts we already collect or non-content noise.
    """
    for p in mirror_root.rglob("index.html?*.html"):
        name = p.name
        if not re.search(r"\?(p|page_id)=\d+\.html$", name):
            continue
        yield p
