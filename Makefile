# Docker Desktop on a Mac may put its `docker` command where an older Terminal window
# can't see it (~/.docker/bin, or inside the app). Look there too, so `make demo` still works.
USER_PATH := $(PATH)
export M2LAB_USER_PATH := $(USER_PATH)
export PATH := $(PATH):/usr/local/bin:/opt/homebrew/bin:$(HOME)/.docker/bin:/Applications/Docker.app/Contents/Resources/bin

.PHONY: setup start stop restart logs shell build studio studio-build pull demo hooks check-data security test need-docker run-local demo-local

## First-time setup: choose model, build image, pull model
setup: hooks need-docker
	@bash setup.sh

## Block commits that would add app data, secrets or large files
hooks:
	@git config core.hooksPath .githooks 2>/dev/null && echo "Git hooks on: commits are checked for personal data." || true

## Docker targets call this first: explains what to do if Docker is missing or stopped
need-docker:
	@scripts/need-docker.sh

## No Docker: set up Python in .venv (first time only) and open Studio at http://localhost:5001/studio
run-local: hooks
	@scripts/run-local.sh

## No Docker, with the sample files in the inbox
demo-local: hooks
	@scripts/run-local.sh --demo

## Check the repository for tracked app data (also runs in CI)
check-data:
	@scripts/check-no-personal-data.sh

## Security checks on this computer: data and secrets, bandit, pip-audit of every lock file
security:
	@scripts/security-check.sh

## Run the Studio tests (needs: pip install -e "./studio[dev]" -r client/requirements.txt)
test:
	@cd studio && python -m pytest -q tests

## Start the application (and Ollama) in the background
start: need-docker
	docker compose up -d
	@echo ""
	@echo "App running at http://localhost:5001"
	@echo "Run 'make logs' to follow output."

## Stop all containers
stop: need-docker
	docker compose down

## Restart the app container only (without re-pulling the model)
restart: need-docker
	docker compose restart app

## Follow app logs
logs: need-docker
	docker compose logs -f app

## Rebuild the image (after code changes)
build: need-docker
	docker compose build

## Open a shell inside the running app container
shell: need-docker
	docker compose exec app /bin/bash

## Download the ready-made image (falls back to building it here if the download fails)
pull: need-docker
	@if docker compose pull app 2>/dev/null; then echo "Using the ready-made image."; \
	elif docker image inspect "$${M2LAB_IMAGE:-ghcr.io/m2laborg/m2lab-studio:latest}" >/dev/null 2>&1; then \
		echo "Couldn't check for a newer image, so using the one you already have."; \
	else echo "Couldn't download the ready-made image, so building it here (5 to 10 minutes, first time only)."; \
		docker compose build app; fi

## M2Lab Studio: get the image and start, then open http://localhost:5001/studio
studio: need-docker pull
	@mkdir -p inbox outbox
	docker compose up -d
	@echo ""
	@echo "M2Lab Studio is running at http://localhost:$${PORT:-5001}/studio"
	@echo "Drop files in ./inbox or drag them onto the page."

## Same, but built from this folder (use after changing the code)
studio-build: need-docker
	@mkdir -p inbox outbox
	docker compose up -d --build
	@echo ""
	@echo "M2Lab Studio is running at http://localhost:$${PORT:-5001}/studio"
	@echo "Drop files in ./inbox or drag them onto the page."

## Studio with sample files already in the inbox
demo: hooks need-docker studio
	@sleep 3
	docker compose exec app m2lab samples /data/inbox
	@echo "Sample files added. Watch them at http://localhost:$${PORT:-5001}/studio"
