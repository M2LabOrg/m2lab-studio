# Installing M2Lab Studio

M2Lab Studio runs on your own computer and opens in your browser at **http://localhost:5001/studio**.
There are two ways to run it. Both give you the same Studio.

| | Without Docker | With Docker |
|---|---|---|
| Best for | A first try, a new Mac | Keeping Studio running in the background |
| You need | Nothing extra (Python is set up for you) | Docker Desktop or Colima |
| Start it with | `make demo-local` | `make demo` |
| Stop it with | Ctrl+C in the Terminal window | `make stop` |

## Which computer?

| | With Docker | Without Docker |
|---|---|---|
| **Mac** (Apple silicon or Intel) | Docker Desktop or Colima, then `make demo` | `make demo-local` |
| **Linux** | Docker Engine with Compose, then `make demo` | `make demo-local` |
| **Windows** | Docker Desktop. Windows has no `make`, so in PowerShell, in the Studio folder: `mkdir inbox, outbox` then `docker compose up -d` (or use WSL, where `make demo` works) | Not directly: the scripts need bash. Install WSL (Ubuntu) and follow the Linux steps. |

Docker is the easiest choice on every system. Studio has been tested end to end on Macs; Linux
and Windows use the same Docker image. To scan with your phone, see [phone access](phone-access.md),
which also says how to find your computer's address and what to allow in the firewall.

## Before you start (Mac)

Open **Terminal** (press Cmd+Space, type *Terminal*, press Return).

If you have never used `git` on this Mac, the first `git` command asks to install the *Command Line Developer Tools*.
Click **Install** and wait for it to finish (a few minutes). That also installs `make`.

Then download Studio:

```bash
git clone https://github.com/M2LabOrg/m2lab-studio.git && cd m2lab-studio
```

## Option 1: without Docker (easiest)

```bash
make demo-local
```

The first time, this:

1. Sets up a private copy of Python inside the `m2lab-studio` folder (in `.venv`). Nothing else on your computer changes.
2. Installs Studio into it (a few minutes, one time only).
3. Adds four sample files to the `inbox` folder and opens Studio in your browser.

Next time, `make run-local` (without the samples) or `make demo-local` starts in a few seconds.
To stop Studio, press **Ctrl+C** in the Terminal window.

**If it says Python is missing.** Studio needs Python 3.11, 3.12 or 3.13. A Mac only comes with 3.9, which is too old.
The script offers to install **uv**, a small free tool that downloads the right Python for Studio only. It needs no
admin password. You can also install it yourself and run `make demo-local` again:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Prefer something else? `brew install python@3.12` with [Homebrew](https://brew.sh), or the installer from
[python.org](https://www.python.org/downloads/) (choose 3.12), work too.

No `make`? Run the script directly: `scripts/run-local.sh --demo`. Options: `--port 5002` to use another port,
`--no-browser` to not open the browser.

## Option 2: with Docker

Docker runs Studio in its own sealed box, in the background, and restarts it with your computer.

1. Install one of these:
   - **Docker Desktop**: [docker.com/products/docker-desktop](https://www.docker.com/products/docker-desktop/).
     On an M-series Mac, choose **Apple silicon**. Open it once and wait until it says **Engine running**,
     then open a **new** Terminal window (the old one can't see Docker yet).
   - **Colima** (free, no app window), with [Homebrew](https://brew.sh):
     `brew install colima docker docker-compose`, then `colima start`.
     Homebrew prints one line to add to `~/.docker/config.json` so that `docker compose` works: add it.
   - **Linux**: [Docker Engine](https://docs.docker.com/engine/install/) with the Compose plugin.
2. Run:

```bash
make demo
```

The first time, it downloads Studio's ready-made image (Apple silicon, Intel and Linux are all covered).
If the download isn't possible, it builds the image on your computer instead, which takes 5 to 10 minutes.
Then open http://localhost:5001/studio.
`make stop` stops it, `make studio` starts it again (and fetches any newer version), `make logs` shows what it is doing.
Changed the code yourself? `make studio-build` builds from your copy.

No copy of the repository at all? This runs the same image straight away, with `inbox` and `outbox` folders in the
current folder:

```bash
docker run -d --name m2lab-studio --restart unless-stopped \
  -p 127.0.0.1:5001:5001 -e M2LAB_PUBLISHED_ON=127.0.0.1 \
  -v "$PWD/inbox:/data/inbox" -v "$PWD/outbox:/data/outbox" -v "$PWD/kb_data:/app/client/kb_data" \
  ghcr.io/m2laborg/m2lab-studio:latest
```

If Docker is missing, stopped, or installed where your Terminal window can't see it yet, `make demo` tells you what
to do instead of failing with a cryptic error.

## Choosing a model

The first time Studio opens, it asks which AI model to use: your own [OpenRouter](https://openrouter.ai) key,
a model running on your computer (Ollama, LM Studio and others), or **No AI for now**. You can change this later
in Settings. See [the main README](../../README.md#models).

## Common problems

| What you see | What to do |
|---|---|
| `make: docker: No such file or directory` | You have an older copy. Run `git pull`, then `make demo-local` (no Docker), or install Docker (Option 2). |
| Docker Desktop says *Engine running*, but the Terminal says `docker` isn't found | Open a new Terminal window and try again. Docker Desktop's command only appears in windows opened after it was installed. `make demo` finds it anyway and says how to fix it for good. |
| *Port 5001 is already in use* | Studio is probably already running: open http://localhost:5001/studio. If it runs in Docker, `make stop` first. Or use another port: `scripts/run-local.sh --port 5002`. |
| Studio freezes, or pages such as Settings stay blank (Mac, without Docker) | Homebrew's SQLite 3.51.0 and 3.51.1 have a fault that can freeze Studio. Press Ctrl+C, run `git pull`, then `make run-local`: it spots the faulty version and replaces Studio's Python. Your files and jobs are kept. |
| The install stops with an error about a package | Delete the `.venv` folder in `m2lab-studio` and run `make demo-local` again. If it still fails, [open an issue](https://github.com/M2LabOrg/m2lab-studio/issues) and paste the last lines. |
| `xcrun: error: invalid active developer path` | Run `xcode-select --install`, click Install, then try again. |
