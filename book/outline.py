"""Temporary: print each chapter's section headings, ENCRYPTED (this repo's logs are public)."""
import base64, gzip, json, os, subprocess, sys, tempfile
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
import build_extra as X  # noqa: E402
import fix_notes as F  # noqa: E402

out = {}
for name in os.environ["BOOKS"].split():
    cfg = json.loads((HERE / "books" / f"{name}.json").read_text())
    rows = out[name] = []
    for n in range(1, len(cfg["chapters"]) + 1):
        ch = X.load(f"book-build/{cfg['id']}/ch{n:02d}.json")
        secs = [[s.get("title", "").partition("‖")[0].strip(),
                 [b.get("text", "").partition("‖")[0].strip() for b in s.get("blocks", []) if b.get("type") == "h3"],
                 len(json.dumps(s, ensure_ascii=False))] for s in ch["sections"]]
        rows.append({"n": n, "bad_revision": F.bad_revision(ch.get("revision", [])), "sections": secs})
with tempfile.TemporaryDirectory() as t:
    key = base64.b64encode(os.urandom(32))
    Path(t, "k").write_bytes(key)
    Path(t, "d").write_bytes(gzip.compress(json.dumps(out, ensure_ascii=False).encode()))
    subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-pass", f"file:{t}/k", "-in", f"{t}/d", "-out", f"{t}/d.enc"], check=True)
    subprocess.run(["openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", str(HERE / "outline.pub"), "-pkeyopt", "rsa_padding_mode:oaep", "-in", f"{t}/k", "-out", f"{t}/k.enc"], check=True)
    print("KEY:" + base64.b64encode(Path(t, "k.enc").read_bytes()).decode())
    data = base64.b64encode(Path(t, "d.enc").read_bytes()).decode()
    for i in range(0, len(data), 4000):
        print("DAT:" + data[i:i + 4000])
