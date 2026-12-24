# Coldroom API

JSON over the same origin. Times are ISO 8601 in UTC. The clocks of the shared phones are often wrong;
`server_time` in the answers is the reference. Room ids and alarm ids are opaque strings and may hold
any character: encode them in URLs. Names are typed by people: up to 80 characters, any character,
not always with spaces. Every page and file is sent with `Content-Security-Policy: default-src 'self'`.

| Request | Answer |
|---|---|
| `GET /api/rooms` | `{"server_time", "rooms": [room]}` |
| `GET /api/rooms/<id>` | `{"server_time", "room": room, "readings": [{"at", "temp_c"}]}`, newest first; 404 if unknown |
| `GET /api/alarms` | `{"server_time", "alarms": [alarm]}`, in no particular order |
| `POST /api/alarms/<id>/ack` with `{"by"}` | 200 with the alarm |
| `POST /api/readings` with a reading | 201 with the stored reading |

- room: `{"id", "name", "site", "min_c", "max_c", "temp_c", "reading_at"}`. `temp_c` and `reading_at`
  are the latest sensor reading, or `null` if the sensor has never reported.
- alarm: `{"id", "room_id", "room_name", "message", "raised_at", "acked_by", "acked_at"}`. The last
  two are `null` until the alarm is acknowledged.
- reading: `{"client_id", "room_id", "temp_c", "note", "taken_at"}`. `client_id` is a unique string made
  by the client; sending the same `client_id` again answers 200 and stores nothing new. `temp_c` is a
  number from -60 to 60. `note` is at most 500 characters.
- 422 answers hold `{"errors": {"<field>": "<code>"}}`. Codes: `required`, `not_a_number`,
  `out_of_range`, `too_long`, `unknown_room`.
- Any request can fail with a 5xx answer, or get no answer although the server has handled it.
