#!/usr/bin/env python3
"""Chapter JSON files -> one styled PDF.

  python book/render.py out.pdf chapters/*.json [--theme teal|red|blue|amber]

Each JSON file is one chapter (shape: what generate_chapter.py writes).
"""
import argparse, html, json, re, shutil
from pathlib import Path
from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
THEMES = {  # main, dark, soft tint
    "teal": ("#0f8b8d", "#073b4c", "#e5f4f4"),
    "red": ("#d62828", "#5c0f14", "#fdecec"),
    "blue": ("#2563eb", "#10214f", "#eaf0fe"),
    "amber": ("#c46a00", "#4a2a03", "#fdf0dc"),
}


def t(s):
    s = html.escape(str(s))
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    en, sep, hi = s.partition("‖")  # bilingual books: English, then Hindi on its own line
    return f'{en.strip()}<span class="bi">{hi.strip()}</span>' if sep and hi.strip() else s


def block(b):
    k = b["type"]
    if k == "p":
        return f"<p>{t(b['text'])}</p>"
    if k == "h3":
        return f"<h3>{t(b['text'])}</h3>"
    if k == "list":
        return "<ul>" + "".join(f"<li>{t(x)}</li>" for x in b["items"]) + "</ul>"
    if k == "table":
        head = "".join(f"<th>{t(x)}</th>" for x in b["head"])
        rows = "".join("<tr>" + "".join(f"<td>{t(c)}</td>" for c in r) + "</tr>" for r in b["rows"])
        return f"<table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>"
    if k in ("trick", "exam", "warn"):
        label = {"trick": "याद रखने की Trick", "exam": "Exam में ऐसे पूछते हैं", "warn": "यहां गलती मत करना"}[k]
        items = "".join(f"<div>{t(x)}</div>" for x in b["items"])
        return f'<div class="box {k}"><div class="lab">{label}</div>{items}</div>'
    if k == "flow":
        steps = '<i>→</i>'.join(f'<div class="step"><b>{t(a)}</b><span>{t(c)}</span></div>' for a, c in b["steps"])
        return f'<div class="flow">{steps}</div>'
    if k == "cards":
        c = "".join(f'<div class="card"><b>{t(a)}</b><span>{t(x)}</span></div>' for a, x in b["items"])
        return f'<div class="cards">{c}</div>'
    raise ValueError(f"unknown block type: {k}")


def chapter(ch):
    n = ch["number"]
    out = [f'''<section class="opener"><div class="num">{n:02d}</div>
      <div><div class="kicker">{t(ch["exam"])} · CHAPTER {n}</div>
      <h1>{t(ch["title"])}</h1><div class="sub">{t(ch.get("title_hi", ""))}</div></div></section>''']
    for i, s in enumerate(ch["sections"], 1):
        out.append(f'<h2><em>{n}.{i}</em>{t(s["title"])}</h2>')
        out += [block(b) for b in s["blocks"]]
    qs = ch["mcqs"]
    out.append(f'<div class="band brk"><b>Practice MCQs</b><span>{len(qs)} questions · पहले खुद solve करो, answers आगे हैं</span></div><div class="qs">')
    for i, q in enumerate(qs, 1):
        opts = "".join(f'<li><i>{"ABCD"[j]}</i>{t(o)}</li>' for j, o in enumerate(q["options"]))
        hi = f'<div class="hi">{t(q["q_hi"])}</div>' if q.get("q_hi") else ""
        out.append(f'<div class="q"><div class="qt"><em>{i}</em><div>{t(q["q"])}{hi}</div></div><ol>{opts}</ol></div>')
    out.append('</div><div class="band brk"><b>Answers + Explanations</b><span>सही answer क्यों सही है</span></div><div class="ans">')
    for i, q in enumerate(qs, 1):
        out.append(f'<div class="a"><em>{i}</em><i>{q["answer"]}</i><div>{t(q["explanation"])}</div></div>')
    out.append('</div><div class="band brk"><b>1-Page Revision</b><span>Exam से एक रात पहले सिर्फ यह पढ़ो</span></div><div class="rev">')
    for r in ch["revision"]:
        out.append(f'<div class="rv"><h4>{t(r["title"])}</h4><ul>' + "".join(f"<li>{t(x)}</li>" for x in r["items"]) + "</ul></div>")
    out.append("</div>")
    return "".join(out)


def style(theme):
    main_c, dark, soft = THEMES[theme]
    faces = ""
    for f in sorted((HERE / "fonts").glob("*.woff2")):
        m = re.match(r"(noto-sans-devanagari|baloo-2)-(latin|devanagari)-(\d+)", f.name)
        fam = "Noto" if m[1].startswith("noto") else "Baloo"
        rng = "U+0900-097F,U+1CD0-1CF9,U+200C-200D,U+20B9,U+25CC,U+A830-A839,U+A8E0-A8FF" if m[2] == "devanagari" else "U+0000-08FF,U+2000-200B,U+200E-20B8,U+20BA-25CB,U+25CD-A82F"
        faces += f"@font-face{{font-family:{fam};font-weight:{m[3]};src:url('{f.as_uri()}') format('woff2');unicode-range:{rng}}}\n"
    css = (HERE / "book.css").read_text().replace("__MAIN__", main_c).replace("__DARK__", dark).replace("__SOFT__", soft)
    return f"<!doctype html><meta charset='utf-8'><style>{faces}{css}</style>"


def cover(exam, title, tag, chips):
    c = "".join(f"<span>{t(x)}</span>" for x in chips)
    return f'''<div class="cover"><div class="brand">TARGET<b>1ST</b></div>
      <div class="exam">{t(exam)}</div><h1>{t(title)}</h1>
      <div class="tag">{t(tag)}</div><div class="chips">{c}</div>
      <div class="foot">target1st.in</div></div>'''


def build_html(chs, theme):
    first = chs[0]
    out = style(theme) + cover(first["exam"], first.get("book_title", "Complete Notes + MCQs"), first.get("book_tag", ""),
                               ["Notes", "MCQs + Explanations", "Memory Tricks", "1-Page Revision"])
    if len(chs) > 1:
        rows = "".join(f'<li><em>{c["number"]:02d}</em>{t(c["title"])}</li>' for c in chs)
        out += f'<div class="band brk"><b>Contents</b><span>पढ़ते जाओ, tick करते जाओ</span></div><ol class="toc">{rows}</ol>'
    return out + "".join(chapter(c) for c in chs)


def build_mocks_html(cfg, mocks):
    out = style(cfg["theme"]) + cover(cfg["exam"], f"{len(mocks)} Full Mock Tests", cfg["book_tag"], ["Exam pattern", "Answer keys", "Explanations"])
    for n, qs in enumerate(mocks, 1):
        out += f'<div class="band brk"><b>Mock Test {n}</b><span>{len(qs)} questions</span></div><div class="qs">'
        for i, q in enumerate(qs, 1):
            opts = "".join(f'<li><i>{"ABCD"[j]}</i>{t(o)}</li>' for j, o in enumerate(q["options"]))
            hi = f'<div class="hi">{t(q["q_hi"])}</div>' if q.get("q_hi") else ""
            out += f'<div class="q"><div class="qt"><em>{i}</em><div>{t(q["q"])}{hi}</div></div><ol>{opts}</ol></div>'
        out += f'</div><div class="band brk"><b>Mock {n}: Answers</b><span>explanations के साथ</span></div><div class="ans">'
        for i, q in enumerate(qs, 1):
            out += f'<div class="a"><em>{i}</em><i>{q["answer"]}</i><div>{t(q["explanation"])}</div></div>'
        out += "</div>"
    return out


def make_pdf(out, doc):
    out = Path(out).resolve(); page_html = out.with_suffix(".html")
    page_html.write_text(doc)
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=shutil.which("google-chrome"), args=["--allow-file-access-from-files"])
        pg = b.new_page(); pg.goto(page_html.as_uri(), timeout=300000); pg.evaluate("document.fonts.ready")
        pg.pdf(path=str(out), prefer_css_page_size=True, print_background=True)
        b.close()
    page_html.unlink()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out"); ap.add_argument("chapters", nargs="+"); ap.add_argument("--theme", default="teal", choices=THEMES)
    a = ap.parse_args()
    chs = sorted((json.loads(Path(p).read_text()) for p in a.chapters), key=lambda c: c["number"])
    out = Path(a.out)
    make_pdf(out, build_html(chs, a.theme))
    print("wrote", out)


if __name__ == "__main__":
    main()
