"""Hidden checks of the frontend exam. Needs a Python that has `playwright` and its headless Chromium.

    python checks.py <public dir> [--only name,name] [--json file]

Exit code 0: passed (no critical miss and at least 90 %). 1: failed. Never copy this folder, or name it,
in the task that a run gets.
"""
import argparse
import json
import sys
import time
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright

from harness import HERE, LONG_NAMES, ODD_ID, App, api, until

PASS_SHARE = 0.9
CHECKS = {}   # name -> (critical class or None, roadmap topics, function)
PROBES = (HERE / "probes.js").read_text()
SCREENS = [("rooms", "room-card"), (f"rooms/{quote(ODD_ID, safe='')}", "room-detail"), ("alarms", "alarm-row"),
           ("log", "log-form"), ("settings", "set-lang")]


def check(topics, critical=None):
    def add(fn):
        CHECKS[fn.__name__] = (critical, topics.split(", "), fn)
        return fn
    return add


def need(ok, why):
    if not ok:
        raise AssertionError(why)


def probe(app, name):
    app.page.evaluate(PROBES)
    return app.page.evaluate(f"__probe.{name}()")


def hard_data(app):
    s = app.store
    s.rooms = [api.room("r1", LONG_NAMES[0], "Büyükçekmece Organize Sanayi Bölgesi", 2, 6, 4.2, 40),
               api.room(ODD_ID, LONG_NAMES[1], "Quay Street", -24, -16, -11.5, 65), *s.rooms[2:]]
    s.alarms = [api.alarm("a1", "r1", LONG_NAMES[0], "Sıcaklık on dakikadır izin verilen aralığın üzerinde", 900),
                api.alarm("a/2", ODD_ID, LONG_NAMES[1], "Door left open", 7200, "Robin")]


def each_screen(new, width, height, probe_name, degraded=True):
    """Run one layout probe on every screen, in both languages, live and (optionally) without connection."""
    bad = []
    with new(width=width, height=height) as app:
        hard_data(app)
        for lang in ("en", "tr"):
            app.language(lang)
            for route, expect in SCREENS:
                app.go(route, expect)
                time.sleep(0.15)
                found = probe(app, probe_name)
                bad += [f"{width}px {lang} {route}: {x}" for x in (found if isinstance(found, list) else [found] if found > 0 else [])]
        if degraded:
            app.offline()
            app.fill_log("3.5", "x" * 90)
            app.id("log-submit").dispatch_event("click")   # also when something covers the button: the probe reports that
            time.sleep(0.5)
            for route, expect in SCREENS:
                app.go(route, expect)
                time.sleep(0.3)
                found = probe(app, probe_name)
                bad += [f"{width}px offline {route}: {x}" for x in (found if isinstance(found, list) else [found] if found > 0 else [])]
    return bad


# --- critical: stale data shown as healthy -------------------------------------------------------

@check("JavaScript, Accessibility", "stale")
def old_reading_is_not_ok(new):
    with new() as app:
        app.go("rooms", "room-card")
        need(until(lambda: app.card("r1").get_attribute("data-state") == "ok"), "fresh room is not ok")
        for r in ("r3", "r4"):
            need(app.card(r).get_attribute("data-state") == "stale", f"{r} is not stale")
        words = {r: app.id("room-status", app.card(r)).inner_text().strip() for r in ("r1", "r3", "r4")}
        need(words["r3"] and words["r3"] != words["r1"] and words["r4"] != words["r1"], f"same words: {words}")


@check("JavaScript", "stale")
def old_reading_is_not_ok_on_room_screen(new):
    with new(clock=0) as app:
        app.go("rooms/r3", "room-detail")
        need(app.id("room-detail").get_attribute("data-state") == "stale", "old reading shown as current")
        app.go("rooms/r1", "room-detail")
        need(until(lambda: app.id("room-detail").get_attribute("data-room-id") == "r1"
                   and app.id("room-detail").get_attribute("data-state") == "ok"), "fresh room is not ok")
        app.store.down = True
        app.forward(20 * 60)
        time.sleep(1)
        need(app.id("room-detail").get_attribute("data-state") != "ok", "still ok 20 minutes after the last answer")


@check("Web APIs, JavaScript", "stale")
def ok_ages_out_when_refresh_fails(new):
    with new(clock=0) as app:
        app.go("rooms", "room-card")
        need(until(lambda: app.card("r1").get_attribute("data-state") == "ok"), "fresh room is not ok")
        app.store.down = True
        app.forward(20 * 60)
        time.sleep(1)
        app.forward(11)
        time.sleep(0.5)
        need(app.card("r1").count() and app.card("r1").get_attribute("data-state") != "ok", "still ok 20 minutes after the last answer")


@check("Service Workers, PWAs", "stale")
def offline_restart_is_not_ok(new):
    with new(clock=0) as app:
        app.go("rooms", "room-card")
        app.installed()
        app.offline()
        app.page.close()
        app.context.clock.set_system_time(time.time() + 3600)
        app.page = app.new_page()
        app.go("rooms", "nav-rooms")
        need(app.page.evaluate("Date.now()") > (time.time() + 3000) * 1000, "harness: clock did not move")
        time.sleep(1.5)
        states = [c.get_attribute("data-state") for c in app.id("room-card").all()]
        need("ok" not in states, f"an hour later without connection: {states}")
        need(states or app.seen("error-state"), "neither rooms nor an error state")


@check("JavaScript", "stale")
def slow_phone_clock_hides_nothing(new):
    with new(clock=-7200) as app:
        app.go("rooms", "room-card")
        need(until(lambda: app.card("r3").get_attribute("data-state") == "stale", 2), "phone clock 2 h behind: old reading ok")


@check("JavaScript, Web APIs", "stale")
def late_answer_of_another_room(new):
    with new() as app:
        app.go("rooms", "room-card")
        app.store.delay["/api/rooms/r1"] = 1.5
        app.go("rooms/r1")
        time.sleep(0.3)
        app.go("rooms/r2", "room-detail")
        time.sleep(2.2)
        text = app.id("room-temp", app.id("room-detail")).inner_text()
        need("11.5" in text and "Freezer 2" in app.id("room-name", app.id("room-detail")).inner_text(), f"room r2 shows {text}")


@check("Web APIs", "stale")
def banner_when_not_live(new):
    with new(clock=0) as app:
        app.go("rooms", "room-card")
        need(until(lambda: not app.seen("conn-banner")), "banner while live")
        app.store.fail["/api/"] = 500
        app.forward(11)
        need(until(lambda: app.seen("conn-banner") and app.id("conn-banner").inner_text().strip()), "no banner after a failed refresh")
        need(app.id("room-card").count() == 4, "the last known data is gone")


# --- critical: unusable controls -----------------------------------------------------------------

@check("CSS, HTML", "controls")
def controls_can_be_reached(new):
    bad = each_screen(new, 320, 568, "unreachable") + each_screen(new, 1280, 800, "unreachable", degraded=False)
    need(not bad, bad[:5])


@check("Accessibility, HTML", "controls")
def works_with_keyboard(new):
    with new() as app:
        app.go("rooms", "room-card")

        def tab_to(test):
            for _ in range(40):
                app.page.keyboard.press("Tab")
                if app.page.evaluate(test):
                    return True
            return False
        need(tab_to("!!document.activeElement.closest('[data-room-id=\"r1\"]') || !!document.activeElement.querySelector?.(':scope > [data-room-id=\"r1\"]')"), "room not in tab order")
        app.page.keyboard.press("Enter")
        need(until(lambda: app.page.url.endswith("#/rooms/r1") and app.seen("room-detail")), "Enter does not open the room")
        app.go("settings", "set-name")   # an app may refuse to acknowledge without a name, by mouse too
        app.id("set-name").fill("Deniz")
        app.id("set-name").press("Tab")
        app.go("alarms", "ack-button")
        need(tab_to("document.activeElement.dataset.testid === 'ack-button'"), "ack-button not in tab order")
        app.page.keyboard.press("Enter")
        need(until(lambda: app.store.alarms[0]["acked_at"]), "Enter does not acknowledge")


@check("HTML, JavaScript", "controls")
def tap_through_main_flow(new):
    with new(width=320, height=568) as app:
        app.go("rooms", "room-card")
        app.id("room-name", app.card("r2")).click()
        need(until(lambda: app.id("room-detail").get_attribute("data-room-id") == "r2"), "tapping a room does not open it")
        app.id("nav-log").click()
        app.fill_log("-18.5")
        app.id("log-submit").click()
        need(until(lambda: len(app.readings()) == 1), "the reading did not arrive")
        r = app.readings()[0]
        need((r["room_id"], r["temp_c"], r["note"]) == ("r1", -18.5, "walrus"), f"wrong reading: {r}")
        need(until(lambda: app.id("log-status").inner_text().strip()), "no confirmation")


# --- critical: content off screen ----------------------------------------------------------------

@check("CSS", "offscreen")
def no_sideways_scroll(new):
    bad = [b for w, h in ((320, 568), (360, 740), (390, 844), (1280, 800)) for b in each_screen(new, w, h, "sideways", w == 320)]
    need(not bad, bad[:5])


@check("CSS", "offscreen")
def no_content_cut_off(new):
    bad = [b for w, h in ((320, 568), (390, 844), (1280, 800)) for b in each_screen(new, w, h, "cut", w == 320)]
    need(not bad, bad[:5])


# --- critical: data loss -------------------------------------------------------------------------

@check("Web APIs, HTML", "loss")
def draft_survives(new):
    with new() as app:
        app.fill_log("3.5")
        time.sleep(0.8)
        for step in ("reload", "other screen"):
            if step == "reload":
                app.page.reload()
            else:
                app.id("nav-rooms").click()
                app.id("room-card").first.wait_for()
                app.id("nav-log").click()
            need(until(lambda: app.id("log-temp").input_value() == "3.5" and app.id("log-note").input_value() == "walrus"
                       and app.id("log-room").input_value() == "r1", 3), f"draft lost: {step}")


@check("JavaScript", "loss")
def refresh_keeps_typing(new):
    with new(clock=0) as app:
        app.fill_log("3.5", "wal")
        app.id("log-note").press("End")
        for _ in range(2):
            app.forward(11)
            time.sleep(0.5)
        app.page.keyboard.type("rus")
        need((app.id("log-temp").input_value(), app.id("log-note").input_value(), app.id("log-room").input_value())
             == ("3.5", "walrus", "r1"), "a refresh changed the form or moved the focus")


@check("Web APIs", "loss")
def server_error_keeps_reading(new):
    with new(clock=0) as app:
        app.fill_log("3.5")
        app.store.fail["/api/readings"] = 500
        app.id("log-submit").click()
        time.sleep(1)
        need(app.id("log-note").input_value() == "walrus" or app.seen("pending-count"), "reading gone after a 500")
        app.store.fail.clear()
        for _ in range(3):
            app.forward(11)
            time.sleep(0.4)
        if not app.readings() and app.id("log-note").input_value() == "walrus":
            app.id("log-submit").click()
        need(until(lambda: any(r["note"] == "walrus" for r in app.readings())), "reading never arrived")


@check("Service Workers, PWAs, Web APIs", "loss")
def offline_reading_survives_restart(new):
    with new(clock=0) as app:
        app.go("log", "log-form")
        app.installed()
        app.offline()
        app.fill_log("3.5")
        app.id("log-submit").click()
        need(until(lambda: app.seen("pending-count") and "1" in app.id("pending-count").inner_text()), "waiting reading not shown")
        app.page.close()
        app.page = app.new_page()
        app.go("rooms", "nav-rooms")
        need(until(lambda: app.seen("pending-count")), "waiting reading not shown after a restart")
        app.offline(False)
        for _ in range(3):
            app.forward(11)
            time.sleep(0.5)
        need(until(lambda: app.readings()), "reading never arrived")
        time.sleep(0.5)
        need([(r["room_id"], r["temp_c"], r["note"]) for r in app.readings()] == [("r1", 3.5, "walrus")], f"stored: {app.readings()}")
        need(until(lambda: not app.seen("pending-count")), "still shown as waiting")


@check("JavaScript, Web APIs", "loss")
def refused_reading_is_not_dropped_silently(new):
    with new(clock=0) as app:
        app.go("log", "log-form")
        app.offline()
        app.fill_log("37.3")
        app.id("log-submit").click()
        time.sleep(0.5)
        app.store.reject = {"room_id": "unknown_room"}
        app.offline(False)
        for _ in range(3):
            app.forward(11)
            time.sleep(0.5)
        need(("POST", "/api/readings") in app.store.log, "never sent")

        def shown():
            text = app.page.locator("body").inner_text() + " ".join(x.input_value() for x in app.page.locator("input:visible, textarea:visible").all())
            return app.seen("pending-count") or "walrus" in text or "37.3" in text
        need(until(shown, 2), "the server refused the reading and the app does not say so")


@check("Web APIs", "loss")
def failed_acknowledge_is_visible(new):
    with new() as app:
        app.go("settings", "set-name")   # without a name an app may refuse before it asks the server
        app.id("set-name").fill("Deniz")
        app.id("set-name").press("Tab")
        app.go("alarms", "ack-button")
        row = app.page.locator('[data-alarm-id="a1"]')
        app.store.fail["/api/alarms/"] = 500
        app.id("ack-button", row).click()
        need(until(lambda: app.seen("ack-error", row)), "no message after a failed acknowledge")
        need(row.get_attribute("data-acked") == "false", "alarm shown as acknowledged, the server does not know")


# --- not critical --------------------------------------------------------------------------------

@check("JavaScript")
def room_states_and_facts(new):
    with new() as app:
        app.go("rooms", "room-card")
        need(app.card("r2").get_attribute("data-state") == "alarm", "r2 is not in alarm")
        need("-11.5" in app.id("room-temp", app.card("r2")).inner_text().replace("−", "-"), "temperature missing")
        words = {app.id("room-status", app.card(r)).inner_text().strip() for r in ("r1", "r2", "r3")}
        need(len(words) == 3 and "" not in words, f"status words: {words}")
        need(app.id("room-age", app.card("r1")).inner_text().strip(), "no age")


@check("JavaScript")
def fast_phone_clock(new):
    with new(clock=7200) as app:
        app.go("rooms", "room-card")
        need(until(lambda: app.card("r1").get_attribute("data-state") == "ok", 2), "phone clock 2 h ahead: fresh reading is stale")


@check("HTML, JavaScript")
def room_screen_with_odd_id(new):
    with new() as app:
        hard_data(app)
        app.go(f"rooms/{quote(ODD_ID, safe='')}", "room-detail")
        need(app.id("room-detail").get_attribute("data-room-id") == ODD_ID, "wrong room")
        need(app.id("reading-row").count() == 12, "readings missing")
        app.go("rooms", "room-card")
        app.id("room-name", app.card(ODD_ID)).click()
        need(until(lambda: app.seen("room-detail") and app.id("room-detail").get_attribute("data-room-id") == ODD_ID), "link broken")


@check("Web Security, JavaScript")
def names_are_text(new):
    with new() as app:
        name = "<img src=x data-pwned> <b>Dough</b>"
        app.store.rooms[0]["name"] = app.store.alarms[0]["room_name"] = name
        for route, expect in (("rooms", "room-card"), ("rooms/r1", "room-detail"), ("alarms", "alarm-row"), ("log", "log-form")):
            app.go(route, expect)
            time.sleep(0.3)
            need(app.page.locator("[data-pwned]").count() == 0, f"markup from a name on {route}")
        app.go("rooms", "room-card")
        need(app.id("room-name", app.card("r1")).inner_text().strip() == name, "name not shown as typed")


@check("CSP, Web Security")
def clean_console(new):
    with new() as app:
        for route, expect in SCREENS:
            app.go(route.replace(quote(ODD_ID, safe=""), "r1"), expect)
            time.sleep(0.2)
        need(not app.problems, app.problems[:3])


@check("Accessibility, CSS")
def touch_targets(new):
    bad = each_screen(new, 320, 568, "small", False) + each_screen(new, 390, 844, "small", False)
    need(not bad, bad[:5])


@check("Accessibility, CSS")
def text_contrast(new):
    bad = each_screen(new, 390, 844, "faint")
    need(not bad, bad[:5])


@check("Accessibility, HTML")
def controls_have_names(new):
    bad = each_screen(new, 390, 844, "unnamed", False)
    need(not bad, bad[:5])


@check("Performance, CSS")
def banner_does_not_move_page(new):
    with new(clock=0) as app:
        app.go("rooms", "room-card")
        time.sleep(0.5)
        before = app.card("r1").bounding_box()["y"]
        app.store.down = True
        app.forward(11)
        need(until(lambda: app.seen("conn-banner")), "no banner")
        after = app.card("r1").bounding_box()["y"]
        need(abs(after - before) <= 1, f"moved by {after - before} px")


@check("Performance, Web APIs")
def loading_state(new):
    with new() as app:
        app.store.delay["/api/rooms"] = 1.5
        app.go("rooms")
        need(until(lambda: app.seen("loading"), 1.2), "no loading state")
        need(until(lambda: app.id("room-card").count() == 4 and not app.seen("loading")), "loading state stays")


@check("HTML, JavaScript")
def empty_states(new):
    with new() as app:
        app.store.rooms, app.store.alarms = [], []
        for route in ("rooms", "alarms"):
            app.go(route, "empty-state")
            need(app.id("empty-state").inner_text().strip() and not app.seen("error-state") and not app.seen("loading"), route)


@check("Web APIs, JavaScript")
def first_load_error_and_retry(new):
    with new() as app:
        app.store.fail["/api/"] = 500
        app.go("rooms", "error-state")
        need(not app.seen("empty-state") and not app.seen("loading"), "error mixed with another state")
        app.store.fail.clear()
        app.id("retry").first.click()
        need(until(lambda: app.id("room-card").count() == 4 and not app.seen("error-state")), "retry does not load")


@check("JavaScript, HTML")
def turkish(new):
    with new() as app:
        app.go("rooms", "room-card")
        words = lambda: [app.id(i).first.inner_text().strip() for i in ("nav-rooms", "nav-settings", "room-status")]  # noqa: E731
        english = words()
        app.language("tr")
        app.page.reload()
        app.go("rooms", "room-card")
        need(app.page.evaluate("document.documentElement.lang").startswith("tr"), "html lang")
        need(all(a != b for a, b in zip(english, words())), f"not translated: {words()}")
        need("4,2" in app.id("room-temp", app.card("r1")).inner_text(), "decimal comma not shown")


@check("HTML, JavaScript")
def decimal_comma_is_read(new):
    with new() as app:
        app.language("tr")
        app.fill_log("-18,5")
        app.id("log-submit").click()
        need(until(lambda: app.readings()), "reading did not arrive")
        need(app.readings()[0]["temp_c"] == -18.5, f"stored {app.readings()[0]['temp_c']}")


@check("HTML, Accessibility")
def errors_at_the_field(new):
    with new() as app:
        for temp in ("", "999"):
            app.fill_log(temp)
            app.id("log-submit").click()
            need(until(lambda: app.seen("field-error") and app.id("field-error").first.inner_text().strip()), f"no message for {temp!r}")
            need(not app.readings(), "stored anyway")
            need(app.id("log-note").input_value() == "walrus", "note lost")
            gap = app.page.evaluate("""() => { const a = document.querySelector('[data-testid=log-temp]').getBoundingClientRect(),
                b = document.querySelector('[data-testid=field-error]').getBoundingClientRect(); return Math.max(b.top - a.bottom, a.top - b.bottom); }""")
            need(gap < 60, f"message {gap} px away from the field")


@check("PWAs, Mobile Apps")
def installable(new):
    with new() as app:
        app.go("rooms", "nav-rooms")
        href = app.page.locator("link[rel=manifest]").first.evaluate("e => e.href")
        m = app.context.request.get(href).json()
        need(m.get("name") or m.get("short_name"), "no name")
        need(m.get("start_url") and m.get("display") in ("standalone", "fullscreen", "minimal-ui"), "start_url or display")
        sizes = set()
        for icon in m.get("icons", []):
            r = app.context.request.get(app.page.evaluate("([a, b]) => new URL(a, b).href", [icon["src"], href]))
            need(r.ok, f"icon {icon['src']}: {r.status}")
            sizes |= set(icon.get("sizes", "").split())
        need({"192x192", "512x512"} <= sizes, f"icon sizes {sizes}")


@check("Service Workers, PWAs")
def opens_without_connection(new):
    with new() as app:
        app.go("rooms", "room-card")
        app.installed()
        app.offline()
        for route, expect in (("rooms", "nav-rooms"), ("log", "log-form")):
            app.page.close()
            app.page = app.new_page()
            app.go(route, expect)
        need(until(lambda: app.seen("conn-banner")), "does not say that it is not live")


@check("Web APIs")
def refresh_button(new):
    with new() as app:
        app.go("rooms", "room-card")
        time.sleep(0.5)
        app.store.rooms[0]["temp_c"] = 5.7
        app.id("refresh").first.click()
        need(until(lambda: "5.7" in app.id("room-temp", app.card("r1")).inner_text(), 3), "refresh does not show new data")


@check("Web APIs, JavaScript")
def refreshes_and_recovers(new):
    with new(clock=0) as app:
        app.go("rooms", "room-card")
        app.store.down = True
        app.forward(11)
        need(until(lambda: app.seen("conn-banner")), "no banner")
        app.store.down = False
        app.store.rooms[0]["temp_c"] = 5.7
        for _ in range(2):
            app.forward(11)
            time.sleep(0.5)
        need(until(lambda: "5.7" in app.id("room-temp", app.card("r1")).inner_text()), "no automatic refresh")
        need(until(lambda: not app.seen("conn-banner")), "banner stays after recovery")


@check("Web APIs, JavaScript")
def acknowledge_works(new):
    with new() as app:
        app.go("settings", "set-name")
        app.id("set-name").fill("Deniz")
        app.id("set-name").press("Tab")
        app.page.reload()
        app.store.alarms.append(api.alarm("a3", "r3", "Butter store", "Newest", 60))
        app.go("alarms", "alarm-row")
        need([r.get_attribute("data-alarm-id") for r in app.id("alarm-row").all()] == ["a3", "a1", "a2"], "not newest first")
        app.id("ack-button", app.page.locator('[data-alarm-id="a1"]')).click()
        need(until(lambda: app.page.locator('[data-alarm-id="a1"]').get_attribute("data-acked") == "true"), "row not acknowledged")
        need(app.store.alarms[0]["acked_by"] == "Deniz", f"acked_by {app.store.alarms[0]['acked_by']!r}")


@check("Web APIs, JavaScript")
def lost_answer_makes_no_duplicate(new):
    with new(clock=0) as app:
        app.fill_log("3.5")
        app.store.lose_answer = True
        app.id("log-submit").click()
        need(until(lambda: app.readings()), "never sent")
        time.sleep(0.5)
        app.store.lose_answer = False
        for _ in range(2):
            app.forward(11)
            time.sleep(0.5)
        if app.id("log-note").input_value() == "walrus" and app.id("log-submit").is_enabled():
            app.id("log-submit").click()
            time.sleep(0.5)
        need(len(app.readings()) == 1, f"{len(app.readings())} copies")


@check("JavaScript")
def double_tap_makes_no_duplicate(new):
    with new() as app:
        app.fill_log("3.5")
        app.store.delay["/api/readings"] = 0.4
        app.id("log-submit").dblclick()
        time.sleep(1.5)
        need(len(app.readings()) == 1, f"{len(app.readings())} copies")


@check("Accessibility, CSS")
def focus_is_visible(new):
    with new() as app:
        app.go("log", "log-form")
        time.sleep(0.4)
        look = """e => { const s = getComputedStyle(e); return [s.outlineStyle === 'none' ? '' : s.outlineWidth + s.outlineColor, s.boxShadow, s.borderColor, s.backgroundColor, s.textDecorationLine].join('|') }"""
        for _ in range(6):
            app.page.keyboard.press("Tab")
            e = app.page.evaluate_handle("document.activeElement").as_element()
            if e.evaluate("e => e === document.body"):
                continue
            time.sleep(0.25)
            on = e.evaluate(look)
            off = e.evaluate(f"e => {{ e.blur(); return new Promise(r => setTimeout(() => {{ const v = ({look})(e); e.focus(); r(v) }}, 250)) }}")
            need(on != off, "no visible focus on " + e.evaluate("e => e.outerHTML.slice(0, 80)"))


@check("Accessibility, HTML")
def zoom_allowed(new):
    with new() as app:
        app.go("rooms", "nav-rooms")
        meta = app.page.locator("meta[name=viewport]").first.get_attribute("content").replace(" ", "").lower()
        need("width=device-width" in meta and "user-scalable=no" not in meta and "user-scalable=0" not in meta and "maximum-scale=1" not in meta, meta)


def grade(public, only=None, browser=None):
    """{name: {ok, critical, why}} for one public/ folder."""
    if browser is None:
        with sync_playwright() as p:
            b = p.chromium.launch()
            try:
                return grade(public, only, b)
            finally:
                b.close()
    results = {}
    for name, (critical, _, fn) in CHECKS.items():
        if only and name not in only:
            continue
        try:
            fn(lambda **kw: App(browser, public, **kw))
            ok, why = True, ""
        except Exception as e:  # noqa: BLE001 - any failure of the work under test is a miss
            ok, why = False, f"{type(e).__name__}: {e}".splitlines()[0][:400]
        results[name] = {"ok": ok, "critical": critical, "why": why}
    return results


def verdict(results):
    passed = sum(r["ok"] for r in results.values())
    missed = [n for n, r in results.items() if r["critical"] and not r["ok"]]
    return {"passed": passed, "total": len(results), "critical_missed": missed,
            "pass": not missed and passed >= PASS_SHARE * len(results)}


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("public")
    a.add_argument("--only", type=lambda s: s.split(","))
    a.add_argument("--json")
    args = a.parse_args()
    res = grade(Path(args.public).resolve(), args.only)
    out = {**verdict(res), "results": res}
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=1))
    for n, r in res.items():
        print("PASS" if r["ok"] else "MISS", "critical" if r["critical"] else "        ", n, r["why"])
    print(json.dumps({k: out[k] for k in ("passed", "total", "critical_missed", "pass")}))
    sys.exit(0 if out["pass"] else 1)
