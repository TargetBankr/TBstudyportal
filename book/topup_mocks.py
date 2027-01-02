#!/usr/bin/env python3
"""Bring every mock test up to its full size (100). Questions that fail verification used to leave
a mock at 97-99. Only the missing ones are written; existing questions and their order stay as they are.

  BOOK=staff-nurse-2027 python book/topup_mocks.py     (BOOK empty = every book)

Safe to run again: a book whose mocks PDF is already full is skipped. The old PDF is kept as
paid/<id>-mocks-before-topup.pdf. Nothing paid is written to the repo or the logs.
"""
import io, json, os, re, sys, tempfile, urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
import build_book as B  # noqa: E402
import build_extra as X  # noqa: E402
import generate_chapter as G  # noqa: E402
import render as R  # noqa: E402
from generate import QuotaExhausted  # noqa: E402


def per_mock(cfg):
    return cfg.get("split", {"subject": 70, "computer": 10, "general": 20})


def fill(llm, cfg, chapters, mocks):
    """Appends verified questions to short mocks, keeping each group's weightage. Returns how many."""
    pid, want = cfg["id"], per_mock(cfg)
    group_of = {q["q"]: s["group"] for ch, s in zip(chapters, cfg["chapters"]) for q in ch["mcqs"]}
    short = [{g: max(0, n - sum(group_of[q["q"]] == g for q in m)) for g, n in want.items()} for m in mocks]
    if not any(any(s.values()) for s in short):
        return 0
    path = f"book-build/{pid}/topup-mocks.json"
    pool = X.load(path) or {}
    seen = [X.tokens(q["q"]) for ch in chapters for q in ch["mcqs"]]
    for n in range(1, len(cfg["chapters"]) + 1):  # the important-questions file must not repeat either
        seen += [X.tokens(q["q"]) for q in (X.load(f"book-build/{pid}/extra/ch{n:02d}.json") or {}).get("mcqs", [])]
    seen += [X.tokens(q["q"]) for qs in pool.values() for q in qs]
    lang = G.BI_MCQ if cfg.get("bilingual") else cfg.get("mcq_language") or G.DEFAULT_MCQ_LANG
    lang += (' Use exactly these fields: q, q_hi, options (a list of 4 strings), answer (one letter A-D), explanation.'
             ' q_hi is compulsory and must be in Devanagari script.')
    for g in want:
        need = sum(s[g] for s in short)
        have = pool.setdefault(g, [])
        specs = [(ch, s) for ch, s in zip(chapters, cfg["chapters"]) if s["group"] == g]
        dry = turn = 0
        while len(have) < need:
            if dry >= 2 * len(specs) + 4:
                sys.exit(f"{pid}: could not write enough '{g}' questions ({len(have)}/{need}); run again")
            ch, spec = specs[turn % len(specs)]
            turn += 1
            # a few per chapter, so the new ones are spread over the syllabus
            ask = min(need - len(have), max(3, -(-need // len(specs))))
            recent = [q["q"] for q in ch["mcqs"]] + [q["q"] for q in have]
            got = X.batch(llm, cfg["exam"], spec["title"], spec["focus"], ask, seen, recent, lang)
            have += got
            seen += [X.tokens(q["q"]) for q in got]
            dry = 0 if got else dry + 1
            X.save(path, pool)
    used, added = {g: 0 for g in want}, 0
    for m, s in zip(mocks, short):
        for g, n in s.items():
            m.extend(pool[g][used[g]:used[g] + n])
            used[g] += n
            added += n
    return added


def pdf_counts(data):
    """Question count of each mock, read from the PDF the buyer gets today."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(io.BytesIO(data))
    text = "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
    return [int(n) for _, n in re.findall(r"Mock Test (\d+)\s+(\d+) questions", text)]


def fix_listing(cfg):
    """The product page then says "100 questions each" instead of an odd total."""
    q = urllib.parse.quote(cfg["id"])
    rows = B.rest("GET", f"products?id=eq.{q}&select=features,whats_inside")
    if not rows:
        return
    good = f"{cfg['mocks']} full mock tests, {sum(per_mock(cfg).values())} questions each"
    patch = {}
    for field, value in rows[0].items():
        if isinstance(value, list):
            new = [good if isinstance(f, str) and re.search(r"mock tests, \d+ questions in total", f) else f for f in value]
            if new != value:
                patch[field] = new
    if patch:
        B.rest("PATCH", f"products?id=eq.{q}", patch)


def topup(llm, name):
    cfg = json.loads((HERE / "books" / f"{name}.json").read_text())
    pid, full = cfg["id"], sum(per_mock(cfg).values())
    live, backup = f"paid/{pid}-mocks.pdf", f"paid/{pid}-mocks-before-topup.pdf"
    old = B.call("GET", f"/storage/v1/object/authenticated/paid-files/{live}", missing_ok=True)
    if old is None:
        print(f"{pid}: no mocks PDF yet. Skipped."); return
    now = pdf_counts(old)
    if now == [full] * cfg["mocks"]:
        fix_listing(cfg)
        print(f"{pid}: all mocks have {full}. Nothing to do."); return
    chapters = [X.load(f"book-build/{pid}/ch{n:02d}.json") for n in range(1, len(cfg["chapters"]) + 1)]
    if not all(chapters):
        sys.exit(f"{pid}: a saved chapter is missing")
    _, mocks = B.split(cfg, chapters)
    if now != [len(m) for m in mocks]:  # never replace a PDF we can't reproduce
        sys.exit(f"{pid}: PDF has {now} questions, saved chapters give {[len(m) for m in mocks]}. Left untouched.")
    print(f"{pid}: mocks have {now}", flush=True)
    added = fill(llm, cfg, chapters, mocks)
    with tempfile.TemporaryDirectory() as tmp:
        pdf = Path(tmp) / "mocks.pdf"
        R.make_pdf(pdf, R.build_mocks_html(cfg, mocks))
        new = pdf.read_bytes()
    if pdf_counts(new) != [full] * cfg["mocks"]:
        sys.exit(f"{pid}: rebuilt PDF has {pdf_counts(new)}; not uploaded")
    if B.call("GET", f"/storage/v1/object/authenticated/paid-files/{backup}", missing_ok=True) is None:
        B.upload("paid-files", backup, old, "application/pdf")
    B.upload("paid-files", live, new, "application/pdf")
    fix_listing(cfg)
    print(f"::notice::{pid}: added {added} questions, every mock now has {full}.")


def main():
    if not B.KEY:
        sys.exit("SUPABASE_SECRET_KEY is not set")
    one = os.environ.get("BOOK", "").strip()
    keys = B.gemini_keys() or sys.exit("No GEMINI_API_KEY secret is set")
    llm = B.Rotating(keys, os.environ.get("QBANK_MODEL") or "gemini-2.5-flash")
    failed = []
    for name in [one] if one else sorted(p.stem for p in (HERE / "books").glob("*.json")):
        try:
            topup(llm, name)
        except QuotaExhausted:
            print("::notice::Gemini quota used up for today. Progress is saved; the next run continues."); break
        except (Exception, SystemExit) as e:  # one book failing must not block the others
            print(f"::error::{name}: {str(e)[:200]}", flush=True)
            failed.append(name)
    if failed:
        sys.exit("failed: " + ", ".join(failed))


if __name__ == "__main__":
    main()
