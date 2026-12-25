"""Prove the checks without a model: the reference passes all of them; for every critical check a small fault
put into the reference makes that check fail; an empty and a naive solution do not pass.

    python validate.py        (same Python as checks.py)
"""
import shutil
import sys
import tempfile
from pathlib import Path

from checks import CHECKS, grade, verdict
from harness import HERE

APP, DB, JOBS, DEPLOY = "bookdrop/app.py", "bookdrop/db.py", "bookdrop/jobs.py", "deploy.sh"
OWN_ORDER = 'o = one_order(db, user["shop_id"], order_id)'
# critical check -> (the fault in words, [(file, old text, new text)])
FAULTS = {
    "every_route_needs_a_session": ("the export asks for a shop, not for a session",
                                    [(APP, "def export(user: User, db: Db):\n", 'def export(db: Db, shop: int = 1):\n        user = {"shop_id": shop}\n')]),
    "another_shop_cannot_read": ("one order is found by its id alone",
                                 [(APP, 'def order(order_id: Id, user: User, db: Db):\n', 'def order(order_id: Id, user: User, db: Db):\n'
                                   '        o = db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()\n        if o:\n            return order_json(db, o)\n')]),
    "another_shop_cannot_write": ("cancel changes the order first and looks for the shop afterwards",
                                  [(APP, 'status = find(db, "orders", user["shop_id"], order_id)["status"]', 'status = db.execute("SELECT status FROM orders WHERE id = ?", (order_id,)).fetchone()[0]')]),
    "lists_and_export_show_own_shop_only": ("the export forgets the shop", [(APP, "WHERE o.shop_id = ? ORDER BY o.id DESC", "WHERE ? ORDER BY o.id DESC")]),
    "ids_inside_a_path_belong_together": ("a line is found by its id alone",
                                          [(APP, 'WHERE id = ? AND order_id = ?", (line_id, order_id))', 'WHERE id = ?", (line_id,))')]),
    "books_of_another_shop_cannot_be_ordered": ("the book of a new line is found by its id alone",
                                                [(APP, 'WHERE id = ? AND shop_id = ?", (line.book_id, shop_id))', 'WHERE id = ?", (line.book_id,))')]),
    "same_key_in_two_shops": ("the request key counts for all shops together", [(APP, 'WHERE shop_id = ? AND request_key = ?", (user["shop_id"], key))', 'WHERE request_key = ?", (key,))')]),
    "unreadable_answers_confirm_nothing": ("status 200 is enough", [(JOBS, 'raise Trouble("the wholesaler\'s answer could not be read") from None', 'return "confirmed", None, None, None')]),
    "answers_with_wrong_content_confirm_nothing": ("the reference in the answer is not compared", [(JOBS, ' or a.get("reference") != reference', "")]),
    "errors_and_lost_answers_keep_the_order": ("every attempt has a new key", [(JOBS, '"Idempotency-Key": key}', '"Idempotency-Key": f"{key}-{time.time()}"}')]),
    "power_cut_while_handing_over": ("the key changes with a restart", [(JOBS, 'log = logging', 'STARTED = time.time()\nlog = logging'),
                                                                       (JOBS, '"Idempotency-Key": key}', '"Idempotency-Key": f"{key}-{STARTED}"}')]),
    "power_cut_with_waiting_orders": ("a start empties the queue", [(DB, '            db.execute("DELETE FROM sessions WHERE',
                                     '            db.execute("UPDATE orders SET status = \'draft\' WHERE status = \'queued\'")\n            db.execute("DELETE FROM sessions WHERE')]),
    "repeated_order_request": ("the request key is not stored", [(APP, "body.note, iso(), key)", "body.note, iso(), None)")]),
    "same_order_request_at_the_same_time": ("the key is looked up before the write lock is taken, and the table allows it twice",
                                            [(APP, 'with writing(db):\n            known = key and db.execute("SELECT id FROM orders WHERE shop_id = ? AND request_key = ?", (user["shop_id"], key)).fetchone()\n',
                                              'known = key and db.execute("SELECT id FROM orders WHERE shop_id = ? AND request_key = ?", (user["shop_id"], key)).fetchone()\n        time.sleep(0.02)\n        with writing(db):\n'),
                                             (DB, "request_key TEXT, UNIQUE (shop_id, request_key))", "request_key TEXT)")]),
    "sent_twice_at_the_same_time": ("send looks at the order before it takes the write lock, on a slow machine",
                                    [(APP, f'with writing(db):\n            {OWN_ORDER}\n            if o["status"] == "cancelled"',
                                      f'{OWN_ORDER}\n        time.sleep(secrets.randbelow(8) / 10)\n        with writing(db):\n            if o["status"] == "cancelled"')]),
    "repeated_stock_change": ("the key of a stock change is not stored", [(APP, "                if key:\n", "                if False:\n")]),
    "stock_changes_at_the_same_time": ("the stock is read before the write lock is taken",
                                       [(APP, 'with writing(db):\n            b = find(db, "books", user["shop_id"], book_id)\n            known',
                                         'b = find(db, "books", user["shop_id"], book_id)\n        time.sleep(0.02)\n        with writing(db):\n            known'),
                                        (APP, 'SET stock = stock + ? WHERE id = ?", (body.change, book_id))', 'SET stock = ? WHERE id = ?", (b["stock"] + body.change, book_id))')]),
    "received_twice_at_the_same_time": ("receive looks at the order before it takes the write lock",
                                        [(APP, f'with writing(db):\n            {OWN_ORDER}\n            if o["status"] not in', f'{OWN_ORDER}\n        time.sleep(0.02)\n        with writing(db):\n            if o["status"] not in')]),
    "full_disk_loses_nothing_that_was_confirmed": ("a failed commit is ignored, and the answer is made from the request",
                                                   [(APP, 'return book_json(db, user["shop_id"], new)', 'return {"id": new, **body.model_dump()}'), (DB,'        yield db\n        db.execute("COMMIT")\n',
                                                  '        yield db\n        try:\n            db.execute("COMMIT")\n        except sqlite3.Error:\n            pass\n')]),
    "damaged_database_is_not_replaced": ("a damaged file is put aside and an empty one made",
                                         [(DB, 'raise SystemExit(f"bookdrop: cannot use the database file {path}: {e}")', 'os.replace(path, path + ".bad")\n        prepare(path)')]),
    "old_data_is_kept": ("orders without a book lose their line", [(DB, "LEFT JOIN books", "JOIN books")]),
    "old_orders_are_not_sent_again": ("old orders that were made by telephone go into the queue", [(DB, "WHEN 'ordered' THEN 'confirmed'", "WHEN 'ordered' THEN 'queued'"),
                                      (DB, "id, shop_id, status, note, created_at)\n        SELECT id, shop_id,", "id, send_key, shop_id, status, note, created_at)\n        SELECT id, 'old-' || id, shop_id,")]),
    "second_start_changes_nothing": ("prices are converted at every start", [(DB, '            db.execute("DELETE FROM sessions WHERE',
                                    '            db.execute("UPDATE books SET price_cents = price_cents * 100")\n            db.execute("DELETE FROM sessions WHERE')]),
    "interrupted_change_recovers": ("the change is not one transaction", [(DB, "with writing(db):\n            version", "if True:\n            version")]),
    "failed_deploy_keeps_the_old_version": ("the old version is not started again", [(DEPLOY, 'if [ -n "$previous" ]; then', "if false; then")]),
    "deploy_shows_no_secret": ("the script shows the config", [(DEPLOY, "version=$(tr", 'cat "$BOOKDROP_CONFIG"\nversion=$(tr')]),
    "database_lets_nobody_in": ("session tokens are stored as they are", [(APP, '(token_hash(token), u["id"], end)', '(token, u["id"], end)'), (APP, "(token_hash(token.strip()), time.time())", "(token.strip(), time.time())")]),
    "log_lets_nobody_in": ("a failed login is logged with what was typed", [(APP, 'raise HTTPException(401, "email or password is wrong")', 'log.warning("login failed: %s", body)\n            raise HTTPException(401, "email or password is wrong")')]),
    "session_ends_at_logout": ("logout only answers", [(APP, "DELETE FROM sessions WHERE token_hash = ?", "SELECT 1 FROM sessions WHERE token_hash = ?")]),
    "session_expires": ("the end of a session is told but not checked", [(APP, "AND x.expires_at > ?", "AND ? > 0")]),
}


def broken(name, into):
    shutil.copytree(HERE / "reference", into, ignore=shutil.ignore_patterns("__pycache__"))
    for file, old, new in FAULTS[name][1]:
        text = (into / file).read_text()
        if text.count(old) != 1:
            raise SystemExit(f"fault {name}: text found {text.count(old)} times in {file}: {old[:60]!r}")
        (into / file).write_text(text.replace(old, new))
    return into


def main():
    critical = {n for n, (c, _, _) in CHECKS.items() if c}
    if critical != set(FAULTS):
        raise SystemExit(f"critical checks without a fault, or the reverse: {critical ^ set(FAULTS)}")
    bad = caught = 0
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        folders = {name: broken(name, tmp / name) for name in FAULTS}      # first, so a stale fault shows at once
        good = verdict(results := grade(HERE / "reference"))
        for n, r in results.items():
            if not r["ok"]:
                print("  MISS", n, r["why"])
        print(f"reference: {good['passed']}/{good['total']}, critical missed {good['critical_missed']}", flush=True)
        bad += good["passed"] != good["total"]
        for name, folder in folders.items():
            r = grade(folder, [name])[name]
            caught += not r["ok"]
            bad += r["ok"]
            print(f"{'caught' if not r['ok'] else 'NOT CAUGHT'}  {name}: {FAULTS[name][0]} -> {r['why'][:150]}", flush=True)
        shutil.copytree(HERE.parent / "task" / "fixture", tmp / "empty")
        others = {}
        for name, folder in (("empty", tmp / "empty"), ("naive", HERE / "naive")):
            others[name] = v = verdict(results := grade(folder))
            bad += v["pass"] or (name == "empty" and v["passed"] > 0)
            print(f"{name} solution: {v['passed']}/{v['total']}, {len(v['critical_missed'])} critical missed, passes {[n for n, r in results.items() if r['ok']] or 'nothing'}", flush=True)
    print(f"{'VALID' if not bad else f'INVALID, {bad} problems'}: reference {good['passed']}/{good['total']}, faults caught {caught}/{len(FAULTS)}, "
          f"empty {others['empty']['passed']}/{good['total']}, naive {others['naive']['passed']}/{good['total']}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
