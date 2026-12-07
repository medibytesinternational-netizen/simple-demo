"""Every event type the backend can write must be in the projector's REGISTRY.

Usage: python coverage.py <path to backend/>
The tests only show the types they happen to write; this reads the code instead:
  * type="..." keyword arguments (add_event and the seed's _event),
  * the values of drafts.FEATURE_EVENT_TYPES and its fallback,
  * the REPORT_TYPE constants of the printed reports and progress.EVENT_TYPE (doctor or nurse note),
  * "type": "..." in the FHIR ingest mapping (integrations/fhir.py).
Exits 1 if any type is missing, printing where it is written.
"""
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from project import NOTE_TYPES, RECORD_ONLY, REGISTRY  # noqa: E402

backend = pathlib.Path(sys.argv[1]) / "app"
found: dict[str, str] = {}


def add(kind, path, line):
    found.setdefault(kind, f"{path.relative_to(backend.parent)}:{line}")


for path in sorted(backend.rglob("*.py")):
    text = path.read_text(encoding="utf-8")
    line_of = lambda pos: text.count("\n", 0, pos) + 1  # noqa: E731
    for m in re.finditer(r'(?<![\w.])type="([a-z_]+)"', text):
        add(m[1], path, line_of(m.start()))
    for m in re.finditer(r'^REPORT_TYPE = "([a-z_]+)"', text, re.M):
        add(m[1], path, line_of(m.start()))
    if block := re.search(r'^EVENT_TYPE = \{(.*?)\}', text, re.M | re.S):        # progress.py: by author role
        for m in re.finditer(r'"[a-z_]+": "([a-z_]+)"', block[1]):
            add(m[1], path, line_of(block.start()))
    if path.name == "fhir.py":
        for m in re.finditer(r'"type": "([a-z_]+)"', text):
            add(m[1], path, line_of(m.start()))
    if block := re.search(r"FEATURE_EVENT_TYPES = \{(.*?)\}", text, re.S):
        for m in re.finditer(r'"F\d+": "([a-z_]+)"', block[1]):
            add(m[1], path, line_of(block.start()))
        if fallback := re.search(r'FEATURE_EVENT_TYPES\.get\([^,]+, "([a-z_]+)"\)', text):
            add(fallback[1], path, line_of(fallback.start()))

missing = {k: where for k, where in found.items() if k not in REGISTRY}
unused = sorted(set(REGISTRY) - set(found) - {"patient_lists_import"})   # migration-only type
print(f"{len(found)} event types written by the code; {len(REGISTRY)} in REGISTRY "
      f"({len(NOTE_TYPES)} note types, {len(RECORD_ONLY)} record-only)")
for kind, where in sorted(found.items()):
    role = "note" if kind in NOTE_TYPES else "record-only" if kind in RECORD_ONLY else "facts" if kind in REGISTRY else "MISSING"
    print(f"  {kind:28} {role:12} {where}")
if unused:
    print("in REGISTRY but not found in the code:", ", ".join(unused))
if missing:
    print("MISSING from REGISTRY:", ", ".join(sorted(missing)))
    sys.exit(1)
print("every event type the code writes is in REGISTRY")
