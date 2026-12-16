#!/usr/bin/env python3
"""Run build_book.py for one book (BOOK=<file name without .json>) or for every file in books/.
Books that are already listed exit in a second; one failing book doesn't stop the others."""
import os, subprocess, sys
from pathlib import Path

here = Path(__file__).resolve().parent
one = os.environ.get("BOOK", "").strip()
if os.environ.get("DEMO_ONLY") == "true" and not one:
    sys.exit("demo_only needs a book name")
books = [here / "books" / f"{one}.json"] if one else sorted((here / "books").glob("*.json"))
failed = []
for b in books:
    print(f"===== {b.stem}", flush=True)
    if subprocess.call([sys.executable, str(here / "build_book.py"), str(b)]):
        failed.append(b.stem)
if failed:
    sys.exit("failed: " + ", ".join(failed))
