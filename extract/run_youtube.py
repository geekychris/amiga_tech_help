"""Extract YouTube auto-captions into processed/youtube/posts.jsonl.

Reads what crawl/youtube_channel.py wrote:

    raw/youtube/<slug>/<YYYY-MM-DD>/
        index.jsonl
        subs/<video_id>.en.vtt

…and emits one record per video in the same shape api.db reads for the
Hertell / EAB corpora:

    {
      "source_url": "https://www.youtube.com/watch?v=ABC&t=240s",
      "post_id":    <stable integer derived from video id>,
      "title":      "...",
      "page_type":  "youtube",
      "body_text":  "<full transcript>",
      "sections":   [{"heading": "00:04:00", "text": "..."}, ...]
    }

Each video's caption stream is chunked into ~CHUNK_SEC-second sections
so per-section refdes/chip/model extraction picks up local context (and
the chooser's '📄 source' link can include a `&t=240s` timestamp anchor
that lands the viewer at the right moment).

Videos whose transcript contains no Amiga keywords are skipped — we
don't pollute the corpus with Mac-only / iPhone repair vids.
"""
from __future__ import annotations
import json
import re
import sys
from collections import Counter
from pathlib import Path

from .refdes import REFDES_RE, CUSTOM_CHIPS, find_models


ROOT = Path(__file__).resolve().parent.parent
CHUNK_SEC = 60   # transcript chunk size (seconds)

AMIGA_KEYWORDS_RE = re.compile(
    r"\b("
    r"amiga|a500\+?|a600|a1000|a1200|a2000|a3000t?|a4000(?:cr|t)?|cd32|"
    r"paula|agnus|denise|lisa|alice|buster|gary|gayle|bridgette|akiko|ramsey"
    r")\b",
    re.IGNORECASE,
)

# Stamp parser: "00:12:58.880 --> 00:12:59.880 ..."
VTT_TS_RE = re.compile(
    r"^(\d{2}):(\d{2}):(\d{2})\.(\d{3})\s+-->\s+(\d{2}):(\d{2}):(\d{2})\.(\d{3})"
)


def vtt_to_secs(h: int, m: int, s: int, ms: int) -> int:
    return h * 3600 + m * 60 + s + ms // 1000


# YouTube auto-captions are rolling: each cue is the previous cue's text
# plus a few new tokens. Naïve concatenation produces 5-10× duplication.
# We collapse by treating prefix-extends as in-place updates.
def parse_vtt(path: Path) -> list[tuple[int, str]]:
    cues: list[tuple[int, str]] = []
    cur_start: int | None = None
    cur_lines: list[str] = []

    def flush():
        nonlocal cur_lines
        if cur_start is None or not cur_lines:
            return
        text = " ".join(cur_lines).strip()
        if not text:
            return
        if cues:
            last_start, last_text = cues[-1]
            # Rolling continuation: new text starts with the previous and
            # only adds tokens — replace in place at the earlier timestamp.
            if text.startswith(last_text):
                cues[-1] = (last_start, text)
                return
            # New text is a prefix of the previous (cleared partial cue) — skip.
            if last_text.startswith(text):
                return
            # Otherwise it's a fresh cue.
        cues.append((cur_start, text))

    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.rstrip()
        m = VTT_TS_RE.match(line)
        if m:
            flush()
            cur_start = vtt_to_secs(int(m.group(1)), int(m.group(2)),
                                    int(m.group(3)), int(m.group(4)))
            cur_lines = []
            continue
        if cur_start is None or not line:
            continue
        # Strip inline timing tags <00:12:58.880><c> ... </c>
        text = re.sub(r"<[^>]+>", "", line).strip()
        if text:
            cur_lines.append(text)
    flush()

    # Final pass: walk consecutive cues and chop the rolling prefix so each
    # cue only contains its NEW tokens.
    pruned: list[tuple[int, str]] = []
    last = ""
    for start, text in cues:
        if last and text.startswith(last):
            delta = text[len(last):].strip()
            if delta:
                pruned.append((start, delta))
            last = text
        else:
            pruned.append((start, text))
            last = text
    return pruned


def chunk_transcript(cues: list[tuple[int, str]],
                     chunk_sec: int = CHUNK_SEC) -> list[dict]:
    """Group caption cues into chunk_sec-length sections."""
    if not cues:
        return []
    out: list[dict] = []
    chunk_start = (cues[0][0] // chunk_sec) * chunk_sec
    cur_lines: list[str] = []
    for sec, text in cues:
        bucket = (sec // chunk_sec) * chunk_sec
        if bucket != chunk_start and cur_lines:
            out.append({"start_sec": chunk_start,
                        "text": " ".join(cur_lines)})
            chunk_start = bucket
            cur_lines = []
        cur_lines.append(text)
    if cur_lines:
        out.append({"start_sec": chunk_start, "text": " ".join(cur_lines)})
    return out


def _ts_label(seconds: int) -> str:
    return f"{seconds // 3600:02d}:{(seconds // 60) % 60:02d}:{seconds % 60:02d}"


def _section_record(text: str) -> dict:
    refdes = Counter()
    for m in REFDES_RE.finditer(text):
        refdes[f"{m.group(1).upper()}{m.group(2)}"] += 1
    chips = Counter()
    for chip in CUSTOM_CHIPS:
        cnt = len(re.findall(rf"\b{re.escape(chip)}\b", text, re.IGNORECASE))
        if cnt:
            chips[chip] += cnt
    return {
        "refdes": dict(refdes),
        "chips":  dict(chips),
        "models": find_models(text),
        "pdfs":   [],
    }


def stable_post_id(video_id: str) -> int:
    """Map an 11-char YouTube id to a deterministic-but-fits-in-32-bits int.

    We don't really care about the value, only that it's unique per video
    and stable across re-runs (so re-ingesting doesn't break existing
    bookmarks / annotations).
    """
    return int.from_bytes(video_id.encode()[:8].ljust(8, b"\0"),
                          "big", signed=False) % (2**31 - 1)


def main(argv: list[str]) -> int:
    base = ROOT / "raw" / "youtube"
    if not base.is_dir():
        raise SystemExit(f"no youtube mirror at {base} — run crawl/youtube_channel.py first")

    out_dir = ROOT / "processed" / "youtube"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "posts.jsonl"

    total_videos = 0
    written = 0
    skipped_irrelevant = 0
    with open(out_path, "w", encoding="utf-8") as outf:
        # Walk every channel under raw/youtube/<slug>/<date>/.
        for slug_dir in sorted(base.iterdir()):
            if not slug_dir.is_dir():
                continue
            dated = sorted(d for d in slug_dir.iterdir()
                           if d.is_dir() and d.name[:4].isdigit())
            if not dated:
                continue
            mirror = dated[-1]   # use the latest snapshot per channel
            index_path = mirror / "index.jsonl"
            subs_dir   = mirror / "subs"
            if not index_path.is_file():
                continue
            print(f"channel={slug_dir.name}  mirror={mirror.relative_to(ROOT)}")
            for line in index_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                total_videos += 1
                vtt_path = subs_dir / f"{rec['video_id']}.en.vtt"
                if not vtt_path.is_file():
                    continue
                cues = parse_vtt(vtt_path)
                if not cues:
                    continue
                full_text = " ".join(t for _, t in cues)
                if not AMIGA_KEYWORDS_RE.search(full_text):
                    skipped_irrelevant += 1
                    continue
                chunks = chunk_transcript(cues, CHUNK_SEC)
                sections = []
                for c in chunks:
                    sec_text = c["text"].strip()
                    if not sec_text:
                        continue
                    sec = {"heading": _ts_label(c["start_sec"]),
                           "text":    sec_text,
                           "start_sec": c["start_sec"],
                           **_section_record(sec_text)}
                    sections.append(sec)
                if not sections:
                    continue
                doc = {
                    "source_url":  rec["url"],
                    "source_path": str(vtt_path.relative_to(ROOT)),
                    "title":       rec["title"],
                    "post_id":     stable_post_id(rec["video_id"]),
                    "page_type":   "youtube",
                    "body_text":   full_text,
                    "sections":    sections,
                    "channel":     slug_dir.name,
                    "video_id":    rec["video_id"],
                    "upload_date": rec.get("upload_date"),
                }
                outf.write(json.dumps(doc) + "\n")
                written += 1

    print(f"\nwrote {out_path}  ({written} video(s) with refdes/chip mentions, "
          f"{skipped_irrelevant} skipped as non-Amiga, {total_videos} total)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
