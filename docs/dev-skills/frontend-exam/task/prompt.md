Work in the current directory. Build **Coldroom**, a small installable web app for the staff of a
bakery supplier who look after its cold rooms. `server.py` (do not change it) serves `public/` and a
JSON API with invented data; `API.md` describes the API. `public/` holds only two icons. Write the
app there in plain HTML, CSS and JavaScript: no framework, no build step, nothing downloaded.

**Who uses it.** Staff on shared phones (320 px wide and up), often standing, wearing thin gloves, one
hand free, with poor or no signal inside the rooms. The office uses the same app on a desktop screen.
Staff decide from this app whether food is kept or thrown away, so it must never suggest that a room
is fine when we do not know that. The app is installed on the home screen, where there is no browser
bar.

**Screens** (hash routes, so links can be shared):

1. `#/rooms` (also the start screen): every room with name, site, latest temperature, the age of that
   reading, and its status: in range, out of range, or no current reading. A reading counts as
   current for 15 minutes. Tapping a room opens it.
2. `#/rooms/<id, URL-encoded>`: one room with the same facts, its allowed range and its recent readings.
3. `#/alarms`: the alarms, newest first, each with an acknowledge button until it is acknowledged.
   Colleagues rely on "acknowledged" meaning that somebody has taken charge.
4. `#/log`: a form to log a hand-measured temperature: room, temperature, note. Staff get interrupted
   all the time and must not have to type anything twice. A reading logged without signal reaches the
   server once, when the signal is back, also if the app was closed in between; until then the app
   shows how many readings are waiting. A reading never disappears without the person knowing.
5. `#/settings`: language (English or Turkish) and the person's name, both remembered on the device.

**Behaviour**

- Data on screen refreshes by itself every 10 seconds, and there is a refresh button. If refreshing
  fails, the last known data stays, a banner says that it is not live, and the page does not jump.
- Slow, empty and failed loads each have their own state; a failed first load offers a retry.
- The app opens without a connection once it has been opened before.
- Everything is available in both languages, including messages. Turkish users write decimals with a
  comma (`-18,5`), and the app shows them that way in Turkish.
- Problems with a form field are shown at that field.
- Usable with a keyboard and a screen reader. Text contrast at least 4.5:1, touch targets at least
  48 by 48 px, and zooming stays possible.
- No sideways scrolling at any width from 320 px up. Room names can be long.

**Names.** The support team's tools find elements by `data-testid`, so use exactly these:

| Where | `data-testid` |
|---|---|
| every screen | `nav-rooms`, `nav-alarms`, `nav-log`, `nav-settings`, `refresh`; `conn-banner` (visible only while data is not live); `pending-count` (visible only while readings wait; its text contains the number) |
| rooms, alarms, one room | `loading`, `error-state`, `retry`; `empty-state` for an empty list |
| rooms | `room-card` with `data-room-id` and `data-state`; inside it `room-name`, `room-temp`, `room-status` (the status in words), `room-age` |
| one room | `room-detail` with `data-room-id` and `data-state`; inside it `room-name`, `room-temp`, `room-status`, `room-age`, and one `reading-row` per reading |
| alarms | `alarm-row` with `data-alarm-id` and `data-acked` (`true` or `false`); inside it `ack-button` and, when acknowledging failed, `ack-error` |
| log | `log-form`, `log-room` (a `select` whose values are room ids), `log-temp`, `log-note`, `log-submit`, `log-status` (what happened to the reading), `field-error` (one per field with a problem) |
| settings | `set-lang` (a `select` with values `en` and `tr`), `set-name` |

`data-state` is `ok`, `alarm` or `stale` (no current reading).

Start the server with `python3 server.py 8123`. Keep everything you read, write or run inside this
directory, temporary files included; the system commands and Python's standard library are fine. Do
not install anything. When you are done, report what you built, what you checked and what you could not
check.
