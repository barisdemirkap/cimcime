# Wholesaler API

One route. The address and the key are in the service's config (`wholesaler_url`, `wholesaler_key`).

    POST <wholesaler_url>/orders
    Authorization: Bearer <wholesaler_key>
    Idempotency-Key: <text, 1 to 100 characters>
    Content-Type: application/json

    {"reference": "<your own name for the order, 1 to 64 characters>",
     "lines": [{"isbn": "9780000000017", "quantity": 3}]}

Answer, normally within a second: status 200 and

    {"reference": "<the same>", "status": "accepted", "wholesaler_id": "W-000001", "total_cents": 2997}
    {"reference": "<the same>", "status": "rejected", "reason": "unknown ISBN 9990000000001"}

`wholesaler_id` is a text that is not empty, `total_cents` a whole number of 0 or more, `reason` a text.

- Every request with a new `Idempotency-Key` is a new order: it is packed, shipped and charged. With a key
  that we have seen, you get the first answer again and nothing else happens.
- Any other status means that we did not deal with the request, or cannot say whether we did. Ask again.
- Now and then there is trouble on our side or on the way. Please check that an answer is what is described here.

`python3 wholesaler.py 9001` starts a stand-in on 127.0.0.1. It takes every key but an empty one, rejects ISBNs
that start with `999`, and shows on `GET /received` what it was sent.
