"""visual_check.plot closes each layer PDF before deleting it (stand-ins for kicad-cli and PyMuPDF)."""
import tempfile
import types
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("m", REPO / "tools" / "visual_check.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

opened = set()


class Rect(tuple):
    def __new__(cls, *a):
        return super().__new__(cls, a)
    x0, y0, x1, y1 = (property(lambda s, i=i: s[i]) for i in range(4))
    width = property(lambda s: s[2] - s[0])

    def __add__(self, o):
        return Rect(*(a + b for a, b in zip(self, o)))


class Doc:
    def __init__(self, p):
        self.p = p
        opened.add(p)

    def __getitem__(self, i):
        return types.SimpleNamespace(get_drawings=lambda: [{"rect": Rect(0, 0, 10, 10)}],
                                     get_pixmap=lambda **k: types.SimpleNamespace(save=lambda f: None))

    def close(self):
        opened.discard(self.p)


early = []
remove = m.os.remove
m.os.remove = lambda p: (early.append(p) if p in opened else None, remove(p))
sys.modules["pymupdf"] = types.SimpleNamespace(open=Doc, Rect=Rect, Matrix=lambda a, b: None)
m._run = lambda cmd: Path(cmd[cmd.index("--output") + 1]).write_bytes(b"x")
with tempfile.TemporaryDirectory() as d:
    b = Path(d, "b.kicad_pcb")
    b.write_text('(kicad_pcb (layers (0 "F.Cu" signal) (2 "B.Cu" signal)))')
    names = m.plot(str(b), str(Path(d, "out")))
ok = not early and names == ["F.Cu.png", "B.Cu.png", "top.png", "bottom.png"]
print("ok" if ok else "WRONG: deleted while open: %s, %s" % (early, names))
sys.exit(0 if ok else 1)
