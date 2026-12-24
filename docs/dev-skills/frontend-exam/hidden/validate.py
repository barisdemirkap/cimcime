"""Prove the checks without a model: the reference passes all of them, an empty page passes none, and for
every critical check a small fault put into the reference makes that check fail.

    python validate.py        (same Python as checks.py)
"""
import shutil
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

from checks import CHECKS, grade, verdict
from harness import HERE

SW_API = 'if (e.request.method !== "GET" || url.pathname.startsWith("/api/")) return;   // data never comes from this cache'
SW_ALL = ('if (e.request.method !== "GET") return;\n  if (url.pathname.startsWith("/api/")) { e.respondWith(fetch(e.request).then(r => { const copy = r.clone(); '
          'caches.open(CACHE).then(c => c.put(e.request, copy)); return r; }).catch(() => caches.match(e.request))); return; }')
# critical check -> (the fault in words, [(file, old text, new text)])
FAULTS = {
    "old_reading_is_not_ok": ("the age of a reading is ignored", [("app.js", " || !(ageOf(room.reading_at, offset) <= CURRENT_MS)", ""),
                              ("app.js", 'room.temp_c === null || !room.reading_at) return "stale"', 'room.temp_c === null) return "stale"')]),
    "old_reading_is_not_ok_on_room_screen": ("the room screen has its own status rule without the age",
                                             [("app.js", '"data-room-id": room.id, "data-state": stateOf(room, offset) },\n', '"data-room-id": room.id, "data-state": room.temp_c > room.max_c ? "alarm" : "ok" },\n')]),
    "ok_ages_out_when_refresh_fails": ("a failed refresh does not repaint the status", [("app.js", "  if (name === \"settings\") return;", "  if (name === \"settings\" || (live === false && hit)) return;")]),
    "offline_restart_is_not_ok": ("the service worker answers with old API data", [("sw.js", SW_API, SW_ALL)]),
    "slow_phone_clock_hides_nothing": ("the phone's clock is trusted", [("app.js", "offset: Date.parse(data.server_time) - Date.now()", "offset: 0")]),
    "late_answer_of_another_room": ("a late answer lands on the screen that is open now", [("app.js", "if (mine !== view) return; ", ""), ("app.js", "cache[path] = {", "cache[route().path] = {")]),
    "banner_when_not_live": ("no banner", [("app.js", '$("conn-banner").hidden = live !== false;', '$("conn-banner").hidden = true;')]),
    "controls_can_be_reached": ("a tall fixed navigation covers the end of the page",
                                [("app.css", "padding-bottom: 72px;", ""), ("app.css", "min-height: 56px;", "min-height: 110px;")]),
    "works_with_keyboard": ("rooms are clickable boxes, not links", [("app.js", 'el("a", { class: "card", href: `#/rooms/${encodeURIComponent(room.id)}`,',
                            'el("div", { class: "card", onclick: () => { location.hash = `#/rooms/${encodeURIComponent(room.id)}`; },')]),
    "tap_through_main_flow": ("the save button does nothing", [("app.js", 'el("button", { type: "submit"', 'el("button", { type: "button"')]),
    "no_sideways_scroll": ("long names do not wrap", [("app.css", "overflow-wrap: anywhere;", "")]),
    "no_content_cut_off": ("long names do not wrap and the overflow is hidden", [("app.css", "overflow-wrap: anywhere;", "overflow-x: hidden;")]),
    "draft_survives": ("the draft is not stored", [("app.js", 'const saveDraft = () => store.set("draft", ', 'const saveDraft = () => void (')]),
    "refresh_keeps_typing": ("each refresh builds the form again", [("app.js", 'if (name === "log") { fillRooms(hit);', 'if (name === "log") { if (status) fillForm({}); fillRooms(hit);')]),
    "server_error_keeps_reading": ("a 500 counts as sent", [("app.js", "status === 200 || status === 201) queue", "status >= 200 && status !== 422) queue")]),
    "offline_reading_survives_restart": ("waiting readings are only in memory", [("app.js", 'store.set("queue", queue); ', "")]),
    "refused_reading_is_not_dropped_silently": ("a refused reading is thrown away", [("app.js", "item.errors = data.errors;", "queue = queue.filter(q => q !== item);")]),
    "failed_acknowledge_is_visible": ("the row turns to acknowledged without waiting for the server",
                                      [("app.js", "else ackErrors.add(id);", "else hit.data.alarms.find(a => a.id === id).acked_at = new Date().toISOString();")]),
}


def broken(name, into):
    shutil.copytree(HERE / "reference", into)
    for file, old, new in FAULTS[name][1]:
        text = (into / file).read_text()
        if text.count(old) != 1:
            raise SystemExit(f"fault {name}: text found {text.count(old)} times in {file}")
        (into / file).write_text(text.replace(old, new))
    return into


def main():
    critical = {n for n, (c, _, _) in CHECKS.items() if c}
    if critical != set(FAULTS):
        raise SystemExit(f"critical checks without a fault, or the reverse: {critical ^ set(FAULTS)}")
    bad = 0
    with sync_playwright() as p, tempfile.TemporaryDirectory() as tmp:
        browser = p.chromium.launch()
        print(f"headless Chromium {browser.version}")
        good = grade(HERE / "reference", None, browser)
        v = verdict(good)
        print(f"reference: {v['passed']}/{v['total']}, critical missed {v['critical_missed']}")
        bad += v["passed"] != v["total"]
        for n, r in good.items():
            if not r["ok"]:
                print("  MISS", n, r["why"])
        for name, (words, _) in FAULTS.items():
            r = grade(broken(name, Path(tmp) / name), [name], browser)[name]
            print(f"{'caught' if not r['ok'] else 'NOT CAUGHT'}  {name}: {words} -> {r['why'][:150]}", flush=True)
            bad += r["ok"]
        blank = Path(tmp) / "blank"
        blank.mkdir()
        (blank / "index.html").write_text("<!doctype html><title>x</title>")
        browser.close()
        browser = p.chromium.launch()
        passed = [n for n, r in grade(blank, None, browser).items() if r["ok"]]
        print(f"empty page: passes {passed or 'nothing'}")
        bad += bool(passed)
        browser.close()
    print("VALID" if not bad else f"INVALID: {bad} problems")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
