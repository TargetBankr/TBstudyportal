#!/usr/bin/env python3
"""Build a whole book and list it on target1st.in as a DRAFT product.

  GEMINI_API_KEY=... SUPABASE_SECRET_KEY=... python book/build_book.py book/books/mphw-2027.json

Safe to run again and again. Each finished chapter is saved in the private `paid-files`
bucket, so a run that hits the Gemini quota picks up where it stopped. Nothing paid is
written to the repo, to artifacts or to the logs (this repo may be public).
It only ever creates a draft. A product that is no longer a draft is never touched.
"""
import io, json, os, random, re, sys, tempfile, types, urllib.error, urllib.parse, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
import generate_chapter as G  # noqa: E402
import render as R  # noqa: E402
from generate import FatalAPIError, Gemini, QuotaExhausted  # noqa: E402

SB = os.environ.get("SB_URL", "https://gkjiscpvuautdorvuvwr.supabase.co")
KEY = os.environ.get("SUPABASE_SECRET_KEY", "")
MAX_BYTES = 15 * 1024 * 1024


def call(method, path, body=None, headers=None, missing_ok=False):
    h = {"apikey": KEY, **(headers or {})}
    if KEY.startswith("eyJ"):
        h["Authorization"] = "Bearer " + KEY
    req = urllib.request.Request(SB + path, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors="replace")
        if missing_ok and e.code in (400, 404) and "not" in txt.lower() and "found" in txt.lower():
            return None
        sys.exit(f"Supabase {method} {path.split('?')[0]} failed: {e.code} {txt[:300]}")


def upload(bucket, path, data, ctype):
    if len(data) > MAX_BYTES:
        sys.exit(f"{path} is {len(data)/1e6:.1f} MB, over the bucket's 15 MB limit")
    call("POST", f"/storage/v1/object/{bucket}/{path}", data, {"Content-Type": ctype, "x-upsert": "true"})


def rest(method, path, obj=None, prefer=None):
    h = {"Content-Type": "application/json"}
    if prefer:
        h["Prefer"] = prefer
    out = call(method, "/rest/v1/" + path, None if obj is None else json.dumps(obj).encode(), h)
    return json.loads(out) if out else None


def gemini_keys():
    """Every non-empty GEMINI* env var, deduplicated. -> [(name, key)]"""
    out, seen = [], set()
    for name in sorted(os.environ):
        v = os.environ[name].strip()
        if name.startswith("GEMINI") and v and v not in seen:
            seen.add(v); out.append((name, v))
    return out


# Newer keys are refused gemini-2.5 ("not available to new users"); free quota is also per model.
FALLBACK_MODELS = ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"]


class Rotating(Gemini):
    """Moves to another model when one is overloaded, out of quota or refused, then to the next key."""

    def __init__(self, keys, model):
        super().__init__(keys[0][1], model)
        self.keys, self.i, self.m = keys, 0, 0
        self.models = [model] + [x for x in FALLBACK_MODELS if x != model]
        self.dead = set()  # models this key has no quota or no access for
        self.spent = False  # true once any key has run out of quota

    def _next_model(self, skip):
        for step in range(1, len(self.models)):
            m = (self.m + step) % len(self.models)
            if m not in self.dead and m not in skip:
                return m
        return None

    def ask_json(self, prompt, model=None, **k):
        k.setdefault("attempts", 3)  # switching models beats waiting on a busy one
        busy = set()
        while True:
            use = self.models[self.m]
            try:
                return super().ask_json(prompt, model=use, **k)
            except (QuotaExhausted, FatalAPIError) as e:
                why = str(e).replace(self.api_key, "***")[:250]
                print(f"    {self.keys[self.i][0]} / {use} unavailable: {why}", flush=True)
                quota = isinstance(e, QuotaExhausted)
                self.spent = self.spent or quota
                self.dead.add(self.m)
                # a bad key fails on every model; anything else is worth trying on another one
                nxt = self._next_model(busy) if quota or why.startswith("notfound") else None
                if nxt is not None:
                    self.m = nxt
                    continue
                if self.i + 1 >= len(self.keys):
                    if self.spent:
                        raise QuotaExhausted(why)
                    sys.exit("No Gemini key works: " + why)
                self.i, self.m, self.dead, busy = self.i + 1, 0, set(), set()
                self.api_key, self._client = self.keys[self.i][1], None
            except RuntimeError:  # overloaded or garbled replies
                busy.add(self.m)
                nxt = self._next_model(busy)
                if nxt is None:
                    raise
                self.m = nxt
                print(f"    {use} keeps failing, switching to {self.models[nxt]}", flush=True)


def mix_options(ch):
    """Spread the correct answer over A-D. Runs once per chapter; the saved copy is marked."""
    if ch.get("shuffled"):
        return False
    for q in ch["mcqs"]:
        if re.search(r"(?i)(\boption|विकल्प)\s*\(?[A-D]\b", q.get("explanation", "")):
            continue  # the explanation names a letter, so moving the options would break it
        right = q["options"][G.LETTERS.index(q["answer"])]
        opts = q["options"][:]
        random.Random(q["q"]).shuffle(opts)
        q["options"], q["answer"] = opts, G.LETTERS[opts.index(right)]
    ch["shuffled"] = True
    return True


def get_chapters(cfg, llm):
    done, failed = [], []
    for n, spec in enumerate(cfg["chapters"], 1):
        key = f"book-build/{cfg['id']}/ch{n:02d}.json"
        raw = call("GET", f"/storage/v1/object/authenticated/paid-files/{key}", missing_ok=True)
        if raw:
            ch = json.loads(raw)
            if mix_options(ch):
                upload("paid-files", key, json.dumps(ch, ensure_ascii=False).encode(), "application/json")
            done.append(ch); print(f"chapter {n}: already done"); continue
        want = cfg["practice_per_chapter"] + spec["mock"]
        print(f"chapter {n}: writing ({want} MCQs)", flush=True)
        a = types.SimpleNamespace(exam=cfg["exam"], title=spec["title"], focus=spec["focus"],
                                  language=cfg["language"], mcq_language=cfg.get("mcq_language"),
                                  bilingual=cfg.get("bilingual", False), number=n, mcqs=want)
        best = None
        for attempt in range(1, 4):
            try:
                ch = G.make(llm, a)
            except QuotaExhausted:
                raise
            except (Exception, SystemExit) as e:
                if str(e).startswith("No Gemini key"):
                    raise
                print(f"chapter {n}: attempt {attempt} failed ({type(e).__name__})", flush=True)
                continue
            if best is None or len(ch["mcqs"]) > len(best["mcqs"]):
                best = ch
            if len(best["mcqs"]) >= want * 0.85:
                break
            print(f"chapter {n}: attempt {attempt} got only {len(ch['mcqs'])}/{want} verified", flush=True)
        # A full set of practice questions is enough; other chapters' spares fill the mocks.
        if best is None or len(best["mcqs"]) < cfg["practice_per_chapter"]:
            print(f"chapter {n}: failed for now, moving on to the next one", flush=True)
            failed.append(n); continue
        mix_options(best)
        upload("paid-files", key, json.dumps(best, ensure_ascii=False).encode(), "application/json")
        done.append(best)
    if failed:
        sys.exit(f"chapters {failed} failed; all others are saved, run again to retry only these")
    return done


def split(cfg, chapters):
    """Practice questions stay in the chapter; the rest are dealt into the mocks, never repeated."""
    book, pools = [], {}
    for ch, spec in zip(chapters, cfg["chapters"]):
        qs = ch["mcqs"]
        keep = min(cfg["practice_per_chapter"], len(qs))
        book.append({**ch, "mcqs": qs[:keep], "book_title": cfg["book_title"], "book_tag": cfg["book_tag"]})
        pools.setdefault(spec["group"], []).append(qs[keep:])
    mocks = [[] for _ in range(cfg["mocks"])]
    per_mock = cfg.get("split", {"subject": 70, "computer": 10, "general": 20})  # questions per mock, by chapter group
    for group, groups in pools.items():
        flat = []
        for j in range(max(map(len, groups))):  # round-robin so every chapter is represented
            flat += [pool[j] for pool in groups if j < len(pool)]
        for i, q in enumerate(flat[: per_mock[group] * len(mocks)]):
            mocks[i % len(mocks)].append(q)
    for i, m in enumerate(mocks):
        random.Random(i).shuffle(m)
    return book, mocks


def screenshots(cfg, pdf_path):
    import pypdfium2 as pdfium
    from PIL import Image
    urls = []
    doc = pdfium.PdfDocument(str(pdf_path))
    for n in range(min(8, len(doc))):
        page = doc[n].render(scale=1.75).to_pil().convert("RGB")
        page.thumbnail((1040, 1860))
        canvas = Image.new("RGB", (1080, 1920), "#073b4c")
        canvas.paste(page, ((1080 - page.width) // 2, (1920 - page.height) // 2))
        buf = io.BytesIO(); canvas.save(buf, "WEBP", quality=80)
        path = f"previews/{cfg['id']}/shot-{n+1}.webp"
        upload("public-assets", path, buf.getvalue(), "image/webp")
        urls.append(f"{SB}/storage/v1/object/public/public-assets/{path}")
    return urls


def saved(path):
    raw = call("GET", f"/storage/v1/object/authenticated/paid-files/{path}", missing_ok=True)
    return json.loads(raw) if raw else None


def latest_chapters(cfg):
    """Every chapter as the buyer gets it today: the fixed copy where the notes fix wrote one."""
    pid, out = cfg["id"], []
    for n in range(1, len(cfg["chapters"]) + 1):
        ch = saved(f"book-build/{pid}/fixed/ch{n:02d}.json") or saved(f"book-build/{pid}/ch{n:02d}.json")
        if ch is None:
            sys.exit(f"{pid}: saved chapter {n} is missing")
        out.append(ch)
    return out


def whats_new(pid):
    """Only claims what is really in the paid files."""
    notes = []
    if saved(f"book-build/{pid}/fixed/done.json"):
        notes.append("Notes updated: December 2026")
    row = rest("GET", f"product_files?product_id=eq.{urllib.parse.quote(pid)}&select=paid_files")
    if row and any("important-questions" in f["path"] for f in row[0]["paid_files"] or []):
        notes.append("New: 500 Important Questions added")
    return notes


def demo_html(cfg, chapters, updates=()):
    """Cover, product link, index of every chapter, then chapter 1 and the link again."""
    url = f"https://target1st.in/products/{cfg['id']}/"
    price = cfg["product"]["price"]
    new = "".join(f" · {u}" for u in updates)
    def cta(head, sub):
        return (f'<a class="cta" href="{url}"><b>{head}</b><span>{sub}</span>'
                f'<i>Get the full PDF for ₹{price} →</i></a>')
    demo = [{**chapters[0], "mcqs": chapters[0]["mcqs"][:10], "book_title": cfg["book_title"],
             "book_tag": "Free sample: Chapter 1" + new}]
    doc = R.build_html(demo, cfg["theme"])
    first = cta("यह free preview है: Chapter 1", f"Full PDF में {len(chapters)} chapters, practice MCQs explanations के साथ और {cfg['mocks']} full mock tests{new}")
    last = cta("Chapter 1 अच्छा लगा?", f"बाकी {len(chapters) - 1} chapters और {cfg['mocks']} full mock tests भी इसी तरह हैं")
    rows = "".join(f'<li><em>{i:02d}</em>{R.t(c["title"])}</li>' for i, c in enumerate(chapters, 1))
    index = (f'<div class="band brk"><b>Index: Full Book</b><span>{len(chapters)} chapters + {cfg["mocks"]} mock tests · '
             f'Chapter 1 इस preview में free है</span></div><ol class="toc">{rows}</ol>')
    mark = '<section class="opener">'
    doc = doc.replace(mark, f'<div class="ctapage">{first}</div>' + index + mark, 1)
    return doc + f'<div class="ctapage">{last}</div>'


def main():
    cfg = json.loads(Path(sys.argv[1]).read_text())
    if not KEY:
        sys.exit("SUPABASE_SECRET_KEY is not set. Add it in GitHub: Settings > Secrets and variables > Actions.")
    pid = cfg["id"]
    if os.environ.get("DEMO_ONLY") == "true":  # rebuild the free preview and its page images; paid files and text untouched
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "demo.pdf"
            R.make_pdf(out, demo_html(cfg, latest_chapters(cfg), whats_new(pid)))
            upload("paid-files", f"demo/{pid}.pdf", out.read_bytes(), "application/pdf")
            shots = screenshots(cfg, out)
        rest("PATCH", f"products?id=eq.{urllib.parse.quote(pid)}", {"screenshots": shots})
        print(f"::notice::{pid}: free preview rebuilt ({len(shots)} page images)."); return
    q = urllib.parse.quote(pid)
    existing = rest("GET", f"products?id=eq.{q}&select=status,has_file")
    if existing and (existing[0]["status"] != "draft" or existing[0]["has_file"]):
        print(f"{pid} is already listed (status: {existing[0]['status']}). Nothing to do."); return
    keys = gemini_keys() or sys.exit("No GEMINI_API_KEY secret is set")
    print(f"{len(keys)} Gemini key(s): " + ", ".join(n for n, _ in keys))
    llm = Rotating(keys, os.environ.get("QBANK_MODEL") or "gemini-2.5-flash")
    try:
        chapters = get_chapters(cfg, llm)
    except QuotaExhausted:
        print("::notice::Gemini quota used up for today. Finished chapters are saved; the next scheduled run continues."); return

    book, mocks = split(cfg, chapters)
    import topup_mocks  # imported here because it imports this file
    try:
        topup_mocks.fill(llm, cfg, chapters, mocks)  # no mock goes out short of 100
    except QuotaExhausted:
        print("::notice::Gemini quota used up while filling the mocks; the next scheduled run continues."); return
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        R.make_pdf(t / "notes.pdf", R.build_html(book, cfg["theme"]))
        R.make_pdf(t / "mocks.pdf", R.build_mocks_html(cfg, mocks))
        R.make_pdf(t / "demo.pdf", demo_html(cfg, book))
        files = [{"path": f"paid/{pid}-notes.pdf", "label": "Notes + MCQs"},
                 {"path": f"paid/{pid}-mocks.pdf", "label": f"{cfg['mocks']} Mock Tests"}]
        upload("paid-files", files[0]["path"], (t / "notes.pdf").read_bytes(), "application/pdf")
        upload("paid-files", files[1]["path"], (t / "mocks.pdf").read_bytes(), "application/pdf")
        upload("paid-files", f"demo/{pid}.pdf", (t / "demo.pdf").read_bytes(), "application/pdf")
        shots = screenshots(cfg, t / "demo.pdf")

    p = cfg["product"]
    n_practice = sum(len(c["mcqs"]) for c in book)
    n_mock = sorted({len(m) for m in mocks})
    fix = lambda s: s.replace("{practice}", str(n_practice)).replace("720", str(n_practice))
    # Always built from the real chapters, so the page never promises what the book lacks.
    topics = [{"title": f"Chapter {i}: {c['title']}", "points": s.get("topics") or [x.strip() for x in s["focus"].split(",")][:6]}
              for i, (c, s) in enumerate(zip(book, cfg["chapters"]), 1)]
    features = [fix(f) for f in p["features"]]
    if n_mock != [sum(cfg.get("split", {"x": 100}).values())]:
        features = [f"{cfg['mocks']} full mock tests, {sum(map(len, mocks))} questions in total" if "mock tests" in f else f for f in features]
    if not existing:
        top = rest("GET", "products?select=sort_order&order=sort_order.desc&limit=1")
        rest("POST", "products", {**p, "id": pid, "status": "draft", "features": features,
             "meta_description": fix(p["meta_description"]), "topic_breakdown": topics, "whats_inside": features, "screenshots": shots, "has_file": False, "has_demo": False,
             "exam_overview": p["exam_overview"], "sort_order": (top[0]["sort_order"] if top else 0) + 1})
    rest("POST", "product_files?on_conflict=product_id",
         {"product_id": pid, "paid_file_path": files[0]["path"], "paid_files": files, "demo_file_path": f"demo/{pid}.pdf"},
         prefer="resolution=merge-duplicates")
    rest("PATCH", f"products?id=eq.{q}&status=eq.draft", {"has_file": True, "has_demo": True, "screenshots": shots})
    print(f"::notice::Done. {pid} is in target1st.in/admin as a draft.")


if __name__ == "__main__":
    main()
