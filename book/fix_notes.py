#!/usr/bin/env python3
"""Fill thin or missing syllabus topics in a finished book's notes and replace placeholder
revision sheets, then rebuild the notes PDF in place. MCQs, answers and mocks are not touched.

  BOOK=radiographer-2027 python book/fix_notes.py

Topics per chapter number are listed in fixes.json. Progress is saved per chapter under
book-build/<id>/fixed/, so a run stopped by the Gemini quota continues later. The old notes PDF
is kept as paid/<id>-notes-before-fix.pdf. Nothing paid is written to the repo or the logs.
"""
import json, os, re, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
import build_book as B  # noqa: E402
import build_extra as X  # noqa: E402
import generate_chapter as G  # noqa: E402
import render as R  # noqa: E402
from generate import QuotaExhausted  # noqa: E402

PLACEHOLDER = re.compile(r"^\W*(item|group|point|heading)\s*\d+\b", re.I)

ADD = """You are completing the notes of one chapter for <<EXAM>> (Indian government recruitment exam).
Chapter: <<TITLE>>. The chapter already has these sections: <<HAVE>>
Write the missing detail on: <<TOPICS>>
Cover every item listed, with exam-useful facts (values, names, steps). Use only standard textbook-correct facts; leave out anything you are unsure of.
Return ONLY JSON: {"sections":[{"title":"...","blocks":[...]}]}
Write 3-7 sections.
Allowed blocks:
{"type":"p","text":"..."}
{"type":"h3","text":"..."}
{"type":"list","items":["..."]}
{"type":"table","head":["..."],"rows":[["..."]]}
{"type":"trick","items":["..."]}
{"type":"exam","items":["..."]}
{"type":"warn","items":["..."]}
{"type":"flow","steps":[["short","short"]]}
**text** makes bold. No other markup.
<<LANG>>"""

CHECK = """You are a strict examiner for <<EXAM>>. Below are exam-note sections as JSON.
Correct every factual error and remove any statement you cannot confirm. Keep the structure, the block types and the language format. Do not shorten correct content.
<<SECTIONS>>
Return ONLY JSON: {"sections":[...]}"""

REVISION = """Make the last-night revision sheet for this chapter of <<EXAM>> notes, using only facts in the notes.
<<NOTES>>
Exactly 8 groups of 4 short items. Each group title names a real topic. Every item is a real fact with its value or name, never a placeholder.
<<LANG>>
Return ONLY JSON: {"revision":[{"title":"...","items":["..."]}]}"""


def lang(cfg):
    if cfg.get("bilingual"):
        return ('Every string must be written as "English ‖ हिंदी": complete English first, then the same in Hindi '
                '(Devanagari, technical terms may stay in English). Do not repeat pure numbers, units or abbreviations.')
    return f'Write every string in {cfg["language"]}. Do not use the ‖ character.'


def bad_revision(rev):
    try:
        cells = [s for r in rev for s in [r["title"], *r["items"]]]
    except (KeyError, TypeError):
        return True
    return len(rev) < 4 or any(PLACEHOLDER.match(str(s)) for s in cells)


def renders(ch):
    try:
        R.chapter(ch)
        return True
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


def sections_from(llm, ch, prompt, least):
    for _ in range(3):
        got = X.patient(llm, prompt, max_out=60000, temperature=0.4)
        secs = got.get("sections") if isinstance(got, dict) else None
        if secs and len(secs) >= least and renders({**ch, "sections": secs}):
            return secs
    return None


def fix_chapter(llm, cfg, ch, topics):
    for part in [topics] if isinstance(topics, str) else topics or []:  # a list = one request each
        have = "; ".join(s["title"].partition("‖")[0].strip() for s in ch["sections"])
        new = sections_from(llm, ch, G.fill(ADD, EXAM=cfg["exam"], TITLE=ch["title"], HAVE=have, TOPICS=part, LANG=lang(cfg)), 2)
        if not new:
            sys.exit(f"chapter {ch['number']}: no usable new sections")
        checked = sections_from(llm, ch, G.fill(CHECK, EXAM=cfg["exam"], SECTIONS=json.dumps(new, ensure_ascii=False)), len(new))
        if not checked:
            print(f"chapter {ch['number']}: check pass unusable, keeping the unchecked text", flush=True)
        ch = {**ch, "sections": ch["sections"] + (checked or new)}
    for _ in range(3):
        got = X.patient(llm, G.fill(REVISION, EXAM=cfg["exam"], NOTES=json.dumps(ch["sections"], ensure_ascii=False), LANG=lang(cfg)), max_out=60000)
        rev = got.get("revision") if isinstance(got, dict) else None
        if rev and not bad_revision(rev) and renders({**ch, "revision": rev}):
            return {**ch, "revision": rev}
    sys.exit(f"chapter {ch['number']}: revision sheet still unusable")


def main():
    name = os.environ.get("BOOK", "").strip()
    # empty (the daily run) = every book in fixes.json, in order; finished ones are skipped
    for n in [name] if name else json.loads((HERE / "fixes.json").read_text()):
        if not fix_book(n):
            break


def fix_book(name):
    """False when the Gemini quota ran out."""
    cfg = json.loads((HERE / "books" / f"{name}.json").read_text())
    fixes = json.loads((HERE / "fixes.json").read_text()).get(name, {})
    pid = cfg["id"]
    if not B.KEY:
        sys.exit("SUPABASE_SECRET_KEY is not set")
    if X.load(f"book-build/{pid}/fixed/done.json"):
        print(f"{pid}: notes already fixed. Nothing to do."); return True
    keys = B.gemini_keys() or sys.exit("No GEMINI_API_KEY secret is set")
    llm = B.Rotating(keys, os.environ.get("QBANK_MODEL") or "gemini-2.5-flash")

    chapters, failed = [], []
    for n in range(1, len(cfg["chapters"]) + 1):
        ch = X.load(f"book-build/{pid}/fixed/ch{n:02d}.json")
        if ch is None:
            ch = X.load(f"book-build/{pid}/ch{n:02d}.json")
            if ch is None:
                sys.exit(f"saved chapter {n} is missing")
            topics = fixes.get(str(n))
            if topics or bad_revision(ch.get("revision", [])):
                print(f"chapter {n}: fixing ({'topics + ' if topics else ''}revision)", flush=True)
                try:
                    ch = fix_chapter(llm, cfg, ch, topics)
                except QuotaExhausted:
                    print("::notice::Gemini quota used up for today. Progress is saved; the next run continues."); return False
                except (RuntimeError, SystemExit) as e:
                    print(f"::warning::chapter {n} failed: {str(e)[:120]}", flush=True)
                    failed.append(n); continue
                X.save(f"book-build/{pid}/fixed/ch{n:02d}.json", ch)
        chapters.append(ch)
    if failed:
        sys.exit(f"chapters {failed} failed; the rest are saved, run again")

    book, _ = B.split(cfg, chapters)  # same practice questions, same order as before
    live, backup = f"paid/{pid}-notes.pdf", f"paid/{pid}-notes-before-fix.pdf"
    old = B.call("GET", f"/storage/v1/object/authenticated/paid-files/{backup}", missing_ok=True)
    if old is None:
        B.upload("paid-files", backup, B.call("GET", f"/storage/v1/object/authenticated/paid-files/{live}"), "application/pdf")
    with tempfile.TemporaryDirectory() as tmp:
        pdf = Path(tmp) / "notes.pdf"
        R.make_pdf(pdf, R.build_html(book, cfg["theme"]))
        B.upload("paid-files", live, pdf.read_bytes(), "application/pdf")
    X.save(f"book-build/{pid}/fixed/done.json", {"done": True})
    print(f"::notice::{pid}: fixed notes are live.")
    return True


if __name__ == "__main__":
    main()
