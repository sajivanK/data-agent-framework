"""Load the vendored sla.py, but only if it is an unedited copy.

fm_sla_due must be calculated exactly like the live agent calculates it, so
the generator uses the agent's own code (a vendored copy) instead of a
rewrite. VENDORED.md records the SHA-256 of that copy. If the file changed,
we stop: either someone edited the copy, or the original changed and the
copy needs a refresh.

Line endings are normalised (CRLF to LF) before hashing, so a Windows
checkout never causes a false alarm. Only a real code change does.
"""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
from types import ModuleType

from packs.fm.generator.config import GeneratorError

VENDOR_DIR = Path(__file__).resolve().parent / "vendor"


def recorded_hash(file_name: str) -> str:
    """The SHA-256 for file_name from the table in VENDORED.md."""
    for line in (VENDOR_DIR / "VENDORED.md").read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 4 and cells[0] == file_name:
            return cells[3].lower()
    raise GeneratorError(f"VENDORED.md has no row for {file_name}")


def content_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def load_vendored_sla() -> ModuleType:
    path = VENDOR_DIR / "sla.py"
    expected, actual = recorded_hash("sla.py"), content_hash(path)
    if actual != expected:
        raise GeneratorError(
            f"vendor/sla.py was changed (sha256 {actual[:12]}..., VENDORED.md says "
            f"{expected[:12]}...). Never edit it here: copy it again from the help desk "
            f"and update VENDORED.md")
    spec = importlib.util.spec_from_file_location("vendored_sla", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module