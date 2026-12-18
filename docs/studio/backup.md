# Back up and restore

Studio keeps its own data on this computer: jobs and their history, paused jobs, projects and chats, lessons,
recipes, receipts, the knowledge base and graph, your settings and policy, and the reports in the outbox.
One backup puts all of it in a dated zip.

## Make a backup

- **Settings → Backup → Make a backup now**, then **Download**. Or in Terminal: `m2lab backup`
  (`--to ~/iCloud/StudioBackups` to save it elsewhere, `--no-outputs` to leave out reports and Excel files).
- Backups are saved in `outbox/backups/`. Copy them somewhere safe: iCloud Drive, Google Drive or a USB disk.

A backup **never** holds your API key, your phone pairings or the owner and pairing codes. Your original files are
not in it either: they stay in the inbox folder, which you keep wherever it already lives.

## Restore

- **Settings → Backup → Restore**: choose the zip. It is checked straight away and put back the next time Studio
  starts, before any job runs. Or stop Studio and run `m2lab restore path/to/backup.zip`.
- Before anything is replaced, Studio saves a backup of what is there now (`…-before-restore.zip`).
- Your API key and inbox folder on this computer are kept. Phones need to pair again.

Restore refuses a zip that isn't a Studio backup, has damaged files, points outside Studio's folders or would
unpack to more than 20 GB.

## Away for a while

Make a backup before you leave the Mac mini running for weeks, and keep the zip off the machine. Time Machine
covers the computer; the Studio backup is the one you can restore on a different computer.
