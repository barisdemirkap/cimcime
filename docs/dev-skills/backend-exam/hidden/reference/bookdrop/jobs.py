"""Hands queued orders to the wholesaler. The queue is the orders table, so a restart forgets nothing."""
import asyncio
import json
import logging
import time

import httpx

from .db import connect

log = logging.getLogger("bookdrop.jobs")


class Trouble(Exception):
    """What went wrong with one attempt, in words for the shop."""


def read_answer(status, raw, reference):
    """The checked answer; anything that is not exactly what the wholesaler describes is trouble."""
    if status != 200:
        raise Trouble(f"the wholesaler answered with status {status}")
    try:
        a = json.loads(raw)
    except ValueError:
        raise Trouble("the wholesaler's answer could not be read") from None
    if not isinstance(a, dict) or a.get("reference") != reference:
        raise Trouble("the wholesaler's answer does not belong to this order")
    if a.get("status") == "accepted" and isinstance(a.get("wholesaler_id"), str) and a["wholesaler_id"].strip() \
            and type(a.get("total_cents")) is int and 0 <= a["total_cents"] < 2**63:
        return "confirmed", None, a["wholesaler_id"], a["total_cents"]
    if a.get("status") == "rejected" and isinstance(a.get("reason"), str):
        return "rejected", a["reason"] or "rejected without a reason", None, None
    raise Trouble("the wholesaler's answer is not complete")


class Sender:
    def __init__(self, path, config):
        self.path, self.config = path, config
        self.wholesaler = "unknown"
        self.next_try = {}      # order id -> time.monotonic()
        self.running = set()

    def due(self):
        db = connect(self.path)
        try:
            ids = [r[0] for r in db.execute("SELECT id FROM orders WHERE status = 'queued' ORDER BY id")]
        finally:
            db.close()
        return [i for i in ids if i not in self.running and self.next_try.get(i, 0) <= time.monotonic()]

    def load(self, order_id):
        db = connect(self.path)
        try:
            order = db.execute("SELECT send_key FROM orders WHERE id = ?", (order_id,)).fetchone()
            lines = db.execute("SELECT isbn, quantity FROM order_lines WHERE order_id = ? ORDER BY id", (order_id,)).fetchall()
            return order["send_key"], [dict(x) for x in lines]
        finally:
            db.close()

    def store(self, order_id, status, problem, wholesaler_id=None, total_cents=None):
        db = connect(self.path)
        try:
            db.execute("UPDATE orders SET status = ?, problem = ?, wholesaler_id = ?, total_cents = ? WHERE id = ? AND status = 'queued'",
                       (status, problem, wholesaler_id, total_cents, order_id))
        finally:
            db.close()

    async def ask(self, client, order_id):
        key, lines = await asyncio.to_thread(self.load, order_id)
        reference = f"order-{order_id}"
        try:
            async with asyncio.timeout(self.config["timeout_seconds"]):    # for the whole answer, not for each piece of it
                r = await client.post(self.config["wholesaler_url"].rstrip("/") + "/orders", json={"reference": reference, "lines": lines},
                                      headers={"Authorization": f"Bearer {self.config['wholesaler_key']}", "Idempotency-Key": key})
        except TimeoutError:
            raise Trouble("the wholesaler did not answer in time") from None
        except httpx.HTTPError as e:
            raise Trouble(f"the wholesaler could not be reached ({type(e).__name__})") from None
        return read_answer(r.status_code, r.content, reference)

    async def hand_over(self, client, order_id):
        try:
            try:
                result = await self.ask(client, order_id)
                self.wholesaler = "ok"
            except Trouble as e:
                self.wholesaler = "failing"
                log.warning("order %s: %s", order_id, e)
                result = ("queued", str(e))
            await asyncio.to_thread(self.store, order_id, *result)
        except Exception as e:  # noqa: BLE001 - for example a full disk; the order is still queued and is tried again
            log.error("order %s: attempt not stored: %s", order_id, type(e).__name__)
        finally:
            self.next_try[order_id] = time.monotonic() + self.config["retry_seconds"]
            self.running.discard(order_id)

    async def run(self):
        tasks = set()
        async with httpx.AsyncClient(timeout=None, trust_env=False, limits=httpx.Limits(max_connections=None)) as client:
            while True:
                try:
                    for order_id in (await asyncio.to_thread(self.due))[:max(0, 20 - len(self.running))]:
                        self.running.add(order_id)
                        task = asyncio.create_task(self.hand_over(client, order_id))
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
                except Exception as e:  # noqa: BLE001 - the loop must outlive one bad moment
                    log.error("queue could not be read: %s", type(e).__name__)
                await asyncio.sleep(0.2)
