#!/usr/bin/env python3
"""Extra "important questions" file for one book at a time: subject chapters only, fully bilingual,
no repeats of the book's own questions, plus short notes for syllabus topics the book doesn't name.

  BOOK=staff-nurse-2027 python book/build_extra.py     (BOOK empty = every book in extra.json, in order)

Each exam is kept apart: its own prompts, storage folder (book-build/<id>/extra/) and PDF.
Progress is saved after every batch, so a run stopped by the Gemini quota continues later.
The finished PDF is added to the product's paid files, so new buyers of a live product get it.
Nothing paid is written to the repo, to artifacts or to the logs.
"""
import json, os, random, re, sys, tempfile, time, urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
import build_book as B  # noqa: E402
import generate_chapter as G  # noqa: E402
import render as R  # noqa: E402
from generate import QuotaExhausted, clean_item, norm, LETTERS  # noqa: E402

PROMPT = """You are setting important multiple-choice questions for ONE exam only: <<EXAM>>.
Chapter: <<TITLE>>. Write <<N>> questions on: <<TOPICS>>
Stay strictly inside this chapter and this post's syllabus. Use only standard, textbook-correct facts; leave out anything you are unsure of.
Exactly 4 options of similar length, exactly one correct, no "all/none of the above". Never refer to an option by its letter.
Mix recall, concept and application questions at the level of a diploma-holder recruitment exam.
<<MCQLANG>>
Do not repeat or reword any of these existing questions:
<<AVOID>>
Return ONLY JSON: {"questions":[{"q":"","q_hi":"","options":["","","",""],"answer":"B","explanation":""}]}"""


def load(path):
    raw = B.call("GET", f"/storage/v1/object/authenticated/paid-files/{path}", missing_ok=True)
    return json.loads(raw) if raw else None


def save(path, obj):
    B.upload("paid-files", path, json.dumps(obj, ensure_ascii=False).encode(), "application/json")


def tokens(q):
    return frozenset(norm(q).split())


def repeated(q, seen):
    a = tokens(q)
    return not a or any(len(a & b) / len(a | b) >= 0.75 for b in seen)


def shuffled(q):
    """Spread the correct answer over A-D instead of wherever the model likes to put it."""
    right = q["options"][LETTERS.index(q["answer"])]
    opts = q["options"][:]
    random.Random(q["q"]).shuffle(opts)
    return {**q, "options": opts, "answer": LETTERS[opts.index(right)]}


def patient(llm, *args, **kwargs):
    """Gemini's "high demand" spells can outlast the normal retries; wait them out."""
    for wait in (120, 300, 600):
        try:
            return llm.ask_json(*args, **kwargs)
        except RuntimeError as e:
            print(f"    Gemini unavailable ({str(e)[:80]}); waiting {wait}s", flush=True)
            time.sleep(wait)
    return llm.ask_json(*args, **kwargs)


def batch(llm, exam, title, topics, need, seen, recent, lang=None):
    raw = patient(llm, G.fill(PROMPT, EXAM=exam, TITLE=title, TOPICS=topics, MCQLANG=lang or G.BI_MCQ,
                              N=min(need + 5, 30), AVOID="\n".join(recent) or "(none)"), max_out=60000)
    cand, local, why = [], [], {"invalid": 0, "repeat": 0}
    got_rows = G.rows(raw, "questions")
    for r in got_rows:
        opts = r.get("options")
        if isinstance(opts, dict):  # some models answer {"A": ..}
            r = {**r, "options": [opts.get(x, "") for x in LETTERS]}
        it = clean_item({**r, "explanation": ""})
        hi = " ".join(str(r.get("q_hi", "")).split())
        expl = " ".join(str(r.get("explanation", "")).split())[:600]
        if not it or not re.search("[\u0900-\u097f]", hi) or re.search(r"(?i)\boption\s*\(?[A-D]\b", expl):
            why["invalid"] += 1
            if why["invalid"] == 1:  # shape only, never content
                print(f"    rejected: fields {sorted(map(str, r))[:8]}, cleaned={bool(it)}, hindi={bool(re.search('[' + chr(0x900) + '-' + chr(0x97f) + ']', hi))}", flush=True)
            continue
        if repeated(it["q"], seen + local):
            why["repeat"] += 1
            continue
        local.append(tokens(it["q"]))
        cand.append({"q": it["q"], "q_hi": hi, "options": it["options"], "answer": it["answer"], "explanation": expl})
    if not cand:  # counts only: the log may be public
        print(f"    nothing usable: returned {len(got_rows)}, {why}, reply type {type(raw).__name__}"
              f"{' keys ' + str(list(raw)[:4])[:80] if isinstance(raw, dict) else ''}", flush=True)
        return []
    blind = [{"n": i, "q": c["q"], "options": dict(zip(LETTERS, c["options"]))} for i, c in enumerate(cand, 1)]
    res = patient(llm, G.fill(G.SOLVE, QS=json.dumps(blind, ensure_ascii=False)), model=llm.verify_model, temperature=0.1)
    got = {str(r.get("n")): str(r.get("answer", "")).upper() for r in G.rows(res, "results")}
    ok = [shuffled(c) for i, c in enumerate(cand, 1) if got.get(str(i)) == c["answer"]][:need]
    print(f"    returned {len(got_rows)}, {why}, checked {len(cand)}, passed {len(ok)}", flush=True)
    return ok


def quotas(total, n):
    return [total // n + (i < total % n) for i in range(n)]


def chapter_questions(llm, cfg, spec, number, want, gap, book_qs, seen):
    path = f"book-build/{cfg['id']}/extra/ch{number:02d}.json"
    state = load(path) or {"mcqs": []}
    qs = state["mcqs"]
    seen += [tokens(q["q"]) for q in qs]
    empty = 0
    while len(qs) < want and empty < 6:  # six dry batches in a row: give up for this run
        gap_left = gap["count"] - len(qs) if gap else 0
        topics = gap["topics"] if gap_left > 0 else spec["focus"] + (". Also " + gap["topics"] if gap else "")
        need = gap_left if gap_left > 0 else want - len(qs)
        recent = [q["q"] for q in book_qs] + [q["q"] for q in qs]
        got = batch(llm, cfg["exam"], spec["title"], topics, need, seen, recent)
        qs += got
        seen += [tokens(q["q"]) for q in got]
        empty = 0 if got else empty + 1
        save(path, {"mcqs": qs})
        print(f"  chapter {number}: {len(qs)}/{want}", flush=True)
    return qs


def topup_notes(llm, cfg, gaps):
    """Short notes for the syllabus topics the book's chapter plan doesn't name."""
    if not gaps:
        return None
    path = f"book-build/{cfg['id']}/extra/topup.json"
    ch = load(path)
    if ch:
        return ch
    focus = "; ".join(g["topics"] for g in gaps)
    for _ in range(3):
        n = patient(llm, G.fill(G.NOTES, EXAM=cfg["exam"], TITLE="Syllabus top-up", FOCUS=focus,
                                LANG=cfg["language"]) + G.BI_NOTES, temperature=0.4, max_out=60000)
        if isinstance(n, list) and len(n) == 1:
            n = n[0]
        try:
            ch = {"sections": n["sections"]}
            sections_html(ch)  # rejects malformed blocks
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
        if ch["sections"]:
            save(path, ch)
            return ch
    sys.exit("Gemini kept returning malformed top-up notes")


def sections_html(ch):
    out = []
    for i, s in enumerate(ch["sections"], 1):
        out.append(f'<h2><em>{i}</em>{R.t(s["title"])}</h2>')
        out += [R.block(b) for b in s["blocks"]]
    return "".join(out)


def build_html(cfg, notes, chapters):
    total = sum(len(q) for _, q in chapters)
    out = R.style(cfg["theme"]) + R.cover(cfg["exam"], f"{total} Important Questions", cfg["book_tag"],
                                          ["Chapter-wise", "English + हिंदी", "Answers + Explanations"])
    toc = "".join(f"<li><em>{i:02d}</em>{R.t(title)}</li>" for i, (title, _) in enumerate(chapters, 1))
    out += f'<div class="band brk"><b>Contents</b><span>Chapter-wise important questions</span></div><ol class="toc">{toc}</ol>'
    if notes:
        out += '<div class="band brk"><b>Syllabus Top-up Notes</b><span>इन topics को भी पढ़ो</span></div>' + sections_html(notes)
    for n, (title, qs) in enumerate(chapters, 1):
        out += f'<div class="band brk"><b>Chapter {n}: {R.t(title)}</b><span>{len(qs)} questions</span></div><div class="qs">'
        for i, q in enumerate(qs, 1):
            opts = "".join(f'<li><i>{LETTERS[j]}</i>{R.t(o)}</li>' for j, o in enumerate(q["options"]))
            out += f'<div class="q"><div class="qt"><em>{i}</em><div>{R.t(q["q"])}<div class="hi">{R.t(q["q_hi"])}</div></div></div><ol>{opts}</ol></div>'
        out += f'</div><div class="band brk"><b>Chapter {n}: Answers</b><span>explanations के साथ</span></div><div class="ans">'
        for i, q in enumerate(qs, 1):
            out += f'<div class="a"><em>{i}</em><i>{q["answer"]}</i><div>{R.t(q["explanation"])}</div></div>'
        out += "</div>"
    return out


def attached(pid):
    rows = B.rest("GET", f"product_files?product_id=eq.{urllib.parse.quote(pid)}&select=paid_file_path,paid_files")
    if not rows:
        sys.exit(f"{pid} has no product files yet; build the book first")
    files = rows[0]["paid_files"] or [{"path": rows[0]["paid_file_path"], "label": "Notes + MCQs"}]
    return files


def make_one(llm, name, extra):
    cfg = json.loads((HERE / "books" / f"{name}.json").read_text())
    pid = cfg["id"]
    out_path = f"paid/{pid}-important-questions.pdf"
    files = attached(pid)
    want_total = f'{extra["questions"]} Important Questions'
    # Naming a book rebuilds its file in place, e.g. to fill a shortfall.
    if any(f["path"] == out_path and (f["label"] == want_total or not os.environ.get("BOOK")) for f in files):
        print(f"{pid}: already attached. Nothing to do."); return
    print(f"===== {pid}", flush=True)

    # The book's own questions (practice and mocks both come from these saved chapters).
    saved = []
    for n in range(1, len(cfg["chapters"]) + 1):
        ch = load(f"book-build/{pid}/ch{n:02d}.json")
        if ch is None:
            sys.exit(f"{pid}: saved chapter {n} is missing, cannot check for repeats")
        saved.append(ch)
    seen = [tokens(q["q"]) for ch in saved for q in ch["mcqs"]]

    subject = [(i, s) for i, s in enumerate(cfg["chapters"]) if s["group"] == "subject"]
    gaps = extra["gaps"].get(name, [])
    by_title = {g["chapter"]: g for g in gaps}
    missing = set(by_title) - {s["title"] for _, s in subject}
    if missing:
        sys.exit(f"extra.json names unknown chapters for {name}: {sorted(missing)}")
    notes = topup_notes(llm, cfg, gaps)

    chapters = []
    for (i, spec), want in zip(subject, quotas(extra["questions"], len(subject))):
        qs = chapter_questions(llm, cfg, spec, i + 1, want, by_title.get(spec["title"]), saved[i]["mcqs"], seen)
        chapters.append((spec["title"], qs))

    # Some topics run dry before their share; let the other chapters make up the difference.
    for (i, spec), (_, qs) in zip(subject, chapters):
        short = extra["questions"] - sum(len(q) for _, q in chapters)
        if short <= 0:
            break
        try:
            qs[:] = chapter_questions(llm, cfg, spec, i + 1, len(qs) + min(short, 10), None, saved[i]["mcqs"], seen)
        except (QuotaExhausted, RuntimeError, SystemExit) as e:  # extras only; keep what is already saved
            print(f"    stopped filling the shortfall: {str(e)[:100]}", flush=True)
            break

    total = sum(len(q) for _, q in chapters)
    if total < extra["questions"] * 0.95:
        sys.exit(f"{pid}: only {total}/{extra['questions']} questions passed; not attaching")
    with tempfile.TemporaryDirectory() as tmp:
        pdf = Path(tmp) / "extra.pdf"
        R.make_pdf(pdf, build_html(cfg, notes, chapters))
        B.upload("paid-files", out_path, pdf.read_bytes(), "application/pdf")
    files = [f for f in attached(pid) if f["path"] != out_path]
    files.append({"path": out_path, "label": f"{total} Important Questions"})
    B.rest("PATCH", f"product_files?product_id=eq.{urllib.parse.quote(pid)}", {"paid_files": files})
    print(f"::notice::{pid}: {total} questions added to the product's files.")


def main():
    extra = json.loads((HERE / "extra.json").read_text())
    if not B.KEY:
        sys.exit("SUPABASE_SECRET_KEY is not set")
    one = os.environ.get("BOOK", "").strip()
    keys = B.gemini_keys() or sys.exit("No GEMINI_API_KEY secret is set")
    llm = B.Rotating(keys, os.environ.get("QBANK_MODEL") or "gemini-2.5-flash")
    failed = []
    try:
        for name in [one] if one else extra["order"]:  # one exam is finished before the next starts
            try:
                make_one(llm, name, extra)
            except SystemExit as e:  # one exam failing must not block the others
                print(f"::error::{name}: {e}")
                failed.append(name)
    except QuotaExhausted:
        print("::notice::Gemini quota used up for today. Progress is saved; the next run continues.")
    if failed:
        sys.exit("failed: " + ", ".join(failed))


if __name__ == "__main__":
    main()
