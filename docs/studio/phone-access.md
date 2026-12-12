# Using M2Lab Studio from your phone

Your computer stays the host. Your phone becomes a scanner over your own Wi-Fi: snap
receipts, book pages and notes, and they go straight into the inbox. Results, reviews
and questions stay on the computer.

Phone access is **off by default**: the Studio only answers this computer.

1. Turn it on and make the app reachable on your network:
   - Docker: in `.env` set `M2LAB_PHONE_ACCESS=1` and `BIND_ADDRESS=0.0.0.0`, then `make studio`.
   - Without Docker: `M2LAB_PHONE_ACCESS=1 HOST=0.0.0.0 make run-local` (or `... m2lab studio` inside `.venv`).
2. Find the pairing code: **Settings → Phone** on the computer, the app log
   (`make logs`), or the file `outbox/.state/pairing-code`.
   With Docker, the computer's own browser also counts as a remote device (requests
   arrive through Docker's network). Pair it with the **owner code** instead (in the
   log and in `outbox/.state/owner-code`), which gives it full access.
3. On the phone (same Wi-Fi), open `http://<your-computer's-address>:5001/pair?code=CODE`.
   The phone gets a cookie and opens the scanner. Add it to the home screen to use it like an app.

Every request that does not come from the computer itself must carry the pairing
cookie. This also holds whenever the app listens beyond this computer (`BIND_ADDRESS`
or `HOST` other than 127.0.0.1), even with phone access off. After 10 wrong codes from one device (or 50 in all)
pairing pauses for 15 minutes. To revoke all phones, delete `outbox/.state/pairing-code`
and restart: a new code is made.

What a paired phone can do: scan receipts, book pages and notes and send them in.
What it cannot do: read results, ask questions, approve, see your files or expenses, or
change any setting. Those need this computer (or a browser paired with the owner code),
so a lost phone or a leaked pairing link exposes none of your documents.

Notes
- This is plain HTTP on your local network. Use it on networks you trust, and turn it
  off when you don't need it. Do not expose the port to the internet.
- The camera button on the Inbox opens the phone camera; photos are processed like any image.
