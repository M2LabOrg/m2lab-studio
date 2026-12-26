# Using M2Lab Studio from your phone

Your computer stays the host. Your phone becomes a scanner: snap receipts, book pages and
notes, and they go straight into the inbox. Results, reviews and questions stay on the
computer.

Phone access is **off by default**: the Studio only answers this computer.

## Which phones work

Any recent iPhone or Android phone, in its normal browser: Safari or Chrome on iPhone, and
Chrome, Samsung Internet or Firefox on Android. There is nothing to install. The scanner uses
the phone's own camera app through the browser's "Take a photo" button, which works over plain
http on your home network. Phones from before about 2018 may show the page imperfectly.

iPhones save photos as HEIC. Safari turns them into JPEG when it sends them, so this normally
just works. If a HEIC file does arrive, Studio says so and asks you to choose
**Settings → Camera → Formats → Most Compatible** on the iPhone.

## 1. Turn phone access on

- **Docker**: in `.env` set `M2LAB_PHONE_ACCESS=1` and `BIND_ADDRESS=0.0.0.0`, then `make studio`
  (or `docker compose up -d` on Windows).
- **Without Docker**: `M2LAB_PHONE_ACCESS=1 HOST=0.0.0.0 make run-local`.

## 2. Pair with a QR code

On the computer, press **Use your phone**. It is on the Scan page, on Expenses, next to the chat
box and in Settings → Phone.

1. Check the computer's address. Studio fills it in when it can; see "Finding the address" below.
2. Press **Show QR code** and point the phone's camera at it. Tap the link that appears.
3. The phone opens the scanner. Choose **Add to Home Screen** to keep it like an app.

Each QR code works **once** and only for **10 minutes**, so a photo of it is useless later. The
window shows when the phone is paired. Every paired phone is listed with when it was last used;
unpair one, or **Unpair all phones** in Settings.

You can still pair by typing a code (Settings → Phone → *Pair by typing a code instead*). That
code does not expire, so the QR code is the safer way. Either way the phone gets its own
secret and shows up in the list, so you can unpair it alone. A phone that was paired by typing
a code in an older version has to pair once more.

With Docker, the computer's own browser also counts as a remote device (requests arrive
through Docker's network). Pair it with the **owner code** (Settings → Phone, the log, or
`outbox/.state/owner-code`), which gives it full access. Never use the owner code on a phone.

## Finding the address

| Computer | Where |
|---|---|
| Mac | System Settings → Wi-Fi → Details → IP address |
| Windows | Run `ipconfig` and use the **IPv4 Address** of the Wi-Fi adapter. With WSL, use this Windows address, not the one inside WSL. |
| Linux | `hostname -I` (the first address is usually the one) |

Add `:5001` if Studio uses its usual port, for example `192.168.1.20:5001`.

### Away from home: Tailscale

Install [Tailscale](https://tailscale.com) on the computer and the phone, signed in to the same
account. Use the computer's Tailscale address (it starts with `100.`). It works anywhere, and
nothing is opened to the internet. Studio refuses to make a QR code for an internet address.

With Tailscale Serve, or any other proxy on the computer, Studio sees every visitor as another
device: add the name you use to `M2LAB_ALLOWED_HOSTS`, then pair your own browser with the owner code.

## Firewall

- **Windows**: the first time, Windows asks whether Docker Desktop (or Python) may use the
  network. Allow **private networks** only. If you dismissed it, allow port 5001 for private
  networks in *Windows Defender Firewall*.
- **Mac**: if asked whether to accept incoming connections, allow it.
- **Linux**: usually nothing to do. With ufw on: `sudo ufw allow 5001/tcp`.

## What a paired phone can and cannot do

It can scan receipts, book pages and notes and send them in. It cannot read results, ask
questions, approve, see your files, expenses or the pairing code, make QR codes, or change any
setting. So a lost phone or a leaked link exposes none of your documents.

Every request that does not come from the computer itself must carry a pairing cookie, even with
phone access off. After 10 wrong tries from one device (or 50 in all),
pairing pauses for 15 minutes. Only hashes of QR links and phone secrets are stored, in
`outbox/.state/phones.json`.

## Notes

- This is plain HTTP on your own network. Use it on networks you trust, and turn it off when
  you don't need it. Do not expose the port to the internet.
- The camera button on the Inbox opens the phone camera; photos are processed like any image.
