"""UX phases 2 to 4 are front-end only. These checks pin the rules that must never drift: shortcuts never act on a
clinical record, quick actions only name real permissions, recents hold IDs only for the session, the tour calls no API.
(The browser run is in UX-IMPLEMENTATION-REPORT.md.)"""

from __future__ import annotations

import re
from pathlib import Path

from app.services.identity import PERMISSIONS

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"


def read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


def test_ctrl_enter_only_presses_a_data_save_button_and_only_on_data_entry_forms():
    keys = read("components/shortcuts.tsx")
    # the single place a key presses a button
    assert keys.count(".click()") == 1 and "[data-save]" in keys and "[data-entry-form]" in keys
    marked = [p.relative_to(SRC).as_posix() for p in SRC.rglob("*.tsx") if "data-save" in p.read_text(encoding="utf-8") and p.name != "shortcuts.tsx"]
    assert sorted(marked) == ["features/f06/MedicineOrders.tsx", "features/f07/IcuReadingForm.tsx", "pages/Tasks.tsx"]  # reading, dose, task: never approve, sign or dismiss


def test_no_shortcut_names_a_sensitive_action():
    keys = read("components/shortcuts.tsx").lower()
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", keys, flags=re.S)
    for word in ("approve", "acknowledge", "dismiss", "reject", "sign"):
        assert f'"{word}' not in code and f"/{word}" not in code


def test_quick_actions_use_real_permissions_and_real_pages():
    src = read("components/Launchpad.tsx")
    block = src.split("const QUICK_ACTIONS", 1)[1].split("];", 1)[0]
    perms = re.findall(r'perm: "(\w+)"', block)
    pages = re.findall(r'page: "([\w-]+)"', block)
    assert perms and all(p in PERMISSIONS for p in perms)
    modules = read("components/modules.ts")
    assert all(f'id: "{p}"' in modules for p in pages)


def test_go_key_pages_exist():
    keys = read("components/shortcuts.tsx")
    modules = read("components/modules.ts")
    for page in re.findall(r'page: "([\w-]+)"', keys):
        assert f'id: "{page}"' in modules


def test_recents_are_ids_only_session_only_and_cleared_with_the_open_patient():
    # The offline preview keeps them in this tab only; signed-in staff read their own list from the server.
    recents = read("components/recents.ts")
    assert "sessionStorage" in recents and "localStorage" not in recents
    api = read("api.ts")
    assert "if (id) { if (DEMO_MODE) rememberPatient(id); } else clearRecents();" in api
    hook = read("components/useRecents.ts")
    assert 'get("/recent-patients")' in hook and "enabled: !DEMO_MODE" in hook and "localStorage" not in hook
    # Sidebar: every role, in place of the old "Open <patient>" link, keeps the heading with an empty note and closes the phone sidebar.
    chrome = read("components/Chrome.tsx")
    assert '!collapsed && location.pathname === "/dashboard" ? <RecentPatients showEmpty onOpen={onClose} /> : null' in chrome  # dashboard only
    assert "hx-open-patient" not in chrome
    # The open patient stays in the list (marked), so the newest view is always first; the sidebar shows 5.
    sidebar = read("components/RecentPatients.tsx")
    assert "ids.map((id) => directory.rows.find" in sidebar and "ids.filter(" not in sidebar and 'aria-current={r.id === open ? "true"' in sidebar
    assert "export function useRecentIds(limit = 5)" in hook
    shell = read("components/Shell.tsx")
    assert "post(`/recent-patients/${encodeURIComponent(patientId)}`).then(() => queryClient.invalidateQueries({ queryKey: RECENTS_QUERY_KEY })" in shell


def test_the_tour_calls_no_api_and_keeps_its_preference_in_the_browser():
    tour = read("components/Tour.tsx")
    assert "localStorage" in tour and "fetch(" not in tour and "../api" not in tour


def test_lab_h_l_marker_uses_only_the_stored_flag():
    notes = read("pages/Notes.tsx")
    assert 'lab.flag === "high" || lab.flag === "low"' in notes
    assert "reference_range.split" not in notes and "parseFloat(lab.reference_range" not in notes  # no threshold is parsed from free text


def test_a_lost_connection_toast_never_replays_a_write():
    toaster = read("components/Toaster.tsx")
    assert "Nothing was sent again" in toaster and "apiFetch(\"/auth/me\")" in toaster


def test_discharge_missing_document_links_use_pages_the_server_already_names():
    panel = read("features/f09/ReadinessPanel.tsx")
    progress = (SRC.parents[1] / "backend" / "app" / "routes" / "progress.py").read_text(encoding="utf-8")
    pairs = {"consult_note": "/notes?tab=consult", "admission_note": "/notes?tab=admission", "round_note": "/notes?tab=round"}
    nav = read("components/modules.ts")
    for key, route in pairs.items():
        assert f'"{key}"' in progress and route in progress  # the server's own checklist points the same place
        assert f'{key}: "{route.split("=")[1]}"' in panel and f'to: "{route}"' in nav
    assert 'lab_result: "labs"' in panel and 'to: "/notes?tab=labs"' in nav and "/notes?tab=labs" in progress
    assert "procedure" not in panel.split("DOCUMENT_PAGE")[1].split("\n")[0]  # no page of its own, so no guessed link


def test_icu_value_error_shows_the_server_message_and_the_keypad_hint_is_only_a_hint():
    form = read("features/f07/IcuReadingForm.tsx")
    assert "record.error" in form and 'id="icu-value-err"' in form and "serverMessage" in form
    assert 'inputMode={NUMBER_ENTRY.has(category) ? "decimal" : "text"}' in form
    assert "pattern=" not in form and "maxLength" not in form  # the server stays the only validator


def test_launchpad_counts_on_patient_pages_belong_to_the_open_patient_only():
    pad = read("components/Launchpad.tsx")
    assert "p.id === openPatientId ? counts[item.count] : 0" in pad
    assert "from \"../api\"" not in pad and "useQuery" not in pad  # no new request
