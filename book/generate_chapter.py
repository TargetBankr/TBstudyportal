#!/usr/bin/env python3
"""Write one book chapter with Gemini: notes + verified MCQs + revision sheet.

  GEMINI_API_KEY=... python book/generate_chapter.py --exam "HSSC MPHW 2027" \
      --number 2 --title "Maternal Health" --focus "ANC, danger signs, JSY" --out out/ch02.json

Output is the JSON shape that book/render.py reads.
"""
import argparse, json, os, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from generate import Gemini, clean_item, LETTERS  # noqa: E402
sys.path.insert(0, str(HERE))
from render import chapter as render_chapter  # noqa: E402

NOTES = """Write one chapter of exam notes for <<EXAM>> (Indian government recruitment exam).
Chapter: <<TITLE>>. Cover: <<FOCUS>>
Language: <<LANG>>
Use only standard, current, textbook-correct facts (current Government of India guidelines where relevant). Leave out anything you are unsure of.
Return ONLY JSON: {"title_hi":"short subtitle","sections":[{"title":"...","blocks":[...]}],"revision":[{"title":"...","items":["..."]}]}
Write 7-10 sections and exactly 8 revision groups of 4 short items.
Allowed blocks:
{"type":"p","text":"..."}
{"type":"h3","text":"..."}
{"type":"list","items":["..."]}
{"type":"table","head":["..."],"rows":[["..."]]}
{"type":"trick","items":["..."]}   memory trick
{"type":"exam","items":["..."]}    how the exam asks it
{"type":"warn","items":["..."]}    common mistake
{"type":"flow","steps":[["short","short"]]}   3-5 steps
{"type":"cards","items":[["heading","text"]]}  exactly 3 cards
Every section needs a table, flow or cards where the content allows. **text** makes bold. No other markup."""

MCQ = """Write <<N>> multiple-choice questions for <<EXAM>>, chapter <<TITLE>>, answerable from these notes:
<<NOTES>>
Exactly 4 options of similar length, exactly one correct, no "all/none of the above", no duplicate facts.
<<MCQLANG>>
Return ONLY JSON: {"questions":[{"q":"","q_hi":"","options":["","","",""],"answer":"B","explanation":""}]}"""

DEFAULT_MCQ_LANG = '"q" in English, "q_hi" the same question in natural Hinglish (Devanagari with English technical terms), explanation one short sentence in the same Hinglish.'

# Full English + Hindi books ("bilingual": true in the book config). render.t() splits on ‖.
BI_NOTES = """
FULLY BILINGUAL: every string value you return (title, text, list item, table head and cell, trick, exam, warn, flow, card, revision) must be written as "English ‖ हिंदी": complete English first, then the same in Hindi (Devanagari, technical terms may stay in English). Do not repeat pure numbers, units or abbreviations. "title_hi" is the Hindi subtitle only. To keep the chapter compact, write 6-7 sections with short sentences."""

BI_MCQ = ('"q" in English only, "q_hi" the same question in Hindi (Devanagari, technical terms in English). '
          'Each option as "English ‖ हिंदी" (no ‖ for numbers, units or abbreviations). '
          'explanation as "English ‖ हिंदी", one short sentence each, under 140 characters per language.')

SOLVE = """Solve each question independently as a strict examiner. You are not shown the key.
If no option or more than one option is defensible, or the wording is flawed, answer "X".
<<QS>>
Return ONLY JSON: {"results":[{"n":1,"answer":"B"}]}"""


def fill(s, **kw):
    for k, v in kw.items():
        s = s.replace(f"<<{k}>>", str(v))
    return s


def rows(x, key):
    """Gemini sometimes returns the bare list instead of {key: [...]}."""
    if isinstance(x, dict):
        x = x.get(key, [])
    return [r for r in x if isinstance(r, dict)] if isinstance(x, list) else []


def make(llm, a):
    bi = getattr(a, "bilingual", False)
    big = {"max_out": 60000} if bi else {}  # two languages need about twice the room
    for attempt in range(3):
        notes = llm.ask_json(fill(NOTES, EXAM=a.exam, TITLE=a.title, FOCUS=a.focus, LANG=a.language)
                             + (BI_NOTES if bi else ""), temperature=0.5, **big)
        if isinstance(notes, list) and len(notes) == 1:
            notes = notes[0]
        if not isinstance(notes, dict):
            continue
        ch = {"exam": a.exam, "number": a.number, "title": a.title, "title_hi": notes.get("title_hi", ""),
              "sections": notes.get("sections", []), "revision": notes.get("revision", []), "mcqs": []}
        try:
            render_chapter(ch)  # catches a malformed block before we spend more calls
            if ch["sections"] and ch["revision"]:
                break
        except (KeyError, ValueError, TypeError, AttributeError) as e:
            print(f"notes attempt {attempt + 1} malformed: {e!r}")
    else:
        sys.exit("Gemini kept returning malformed notes")

    seen = set()
    for _ in range(4 + a.mcqs // 20):
        need = a.mcqs - len(ch["mcqs"])
        if need <= 0:
            break
        raw = llm.ask_json(fill(MCQ, MCQLANG=getattr(a, "mcq_language", None) or (BI_MCQ if bi else DEFAULT_MCQ_LANG), N=min(need + 6, 30 if bi else 40), EXAM=a.exam, TITLE=a.title,
                                NOTES=json.dumps(ch["sections"], ensure_ascii=False)
                                + "\nDo not repeat these questions:\n" + "\n".join(m["q"] for m in ch["mcqs"])), **big)
        cand = []
        for r in rows(raw, "questions"):
            it = clean_item({**r, "explanation": ""} if bi else r)
            if it and it["q"].lower() not in seen:
                seen.add(it["q"].lower())
                it["q_hi"] = str(r.get("q_hi", ""))
                if bi:  # clean_item cuts at 300 characters, too short for two languages
                    it["explanation"] = " ".join(str(r.get("explanation", "")).split())[:600]
                cand.append(it)
        if not cand:
            continue
        blind = [{"n": i, "q": c["q"], "options": dict(zip(LETTERS, c["options"]))} for i, c in enumerate(cand, 1)]
        res = llm.ask_json(fill(SOLVE, QS=json.dumps(blind, ensure_ascii=False)), model=llm.verify_model, temperature=0.1)
        got = {r.get("n"): str(r.get("answer", "")).upper() for r in rows(res, "results")}
        for i, c in enumerate(cand, 1):
            if got.get(i) == c["answer"] and len(ch["mcqs"]) < a.mcqs:
                ch["mcqs"].append({k: c[k] for k in ("q", "q_hi", "options", "answer", "explanation")})
        print(f"verified {len(ch['mcqs'])}/{a.mcqs}")
    if not ch["mcqs"]:
        sys.exit("No MCQ passed verification")
    return ch


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--exam", required=True); ap.add_argument("--title", required=True)
    ap.add_argument("--focus", required=True); ap.add_argument("--number", type=int, default=1)
    ap.add_argument("--mcqs", type=int, default=40); ap.add_argument("--out", required=True)
    ap.add_argument("--language", default="Hindi in Devanagari with technical terms in English")
    ap.add_argument("--model", default=os.environ.get("QBANK_MODEL", "gemini-2.5-flash"))
    a = ap.parse_args()
    key = os.environ.get("GEMINI_API_KEY") or sys.exit("Set GEMINI_API_KEY")
    ch = make(Gemini(key, a.model), a)
    out = Path(a.out); out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(ch, ensure_ascii=False, indent=1))
    print("wrote", out)
