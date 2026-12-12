.PHONY: setup start stop restart logs shell build studio demo hooks check-data

## First-time setup: choose model, build image, pull model
setup: hooks
	@bash setup.sh

## Block commits that would add app data, secrets or large files
hooks:
	@git config core.hooksPath .githooks 2>/dev/null && echo "Git hooks on: commits are checked for personal data." || true

## Check the repository for tracked app data (also runs in CI)
check-data:
	@scripts/check-no-personal-data.sh

## Start the application (and Ollama) in the background
start:
	docker compose up -d
	@echo ""
	@echo "App running at http://localhost:5001"
	@echo "Run 'make logs' to follow output."

## Stop all containers
stop:
	docker compose down

## Restart the app container only (without re-pulling the model)
restart:
	docker compose restart app

## Follow app logs
logs:
	docker compose logs -f app

## Rebuild the image (after code changes)
build:
	docker compose build

## Open a shell inside the running app container
shell:
	docker compose exec app /bin/bash

## M2Lab Studio: build and start, then open http://localhost:5001/studio
studio:
	@mkdir -p inbox outbox
	docker compose up -d --build
	@echo ""
	@echo "M2Lab Studio is running at http://localhost:$${PORT:-5001}/studio"
	@echo "Drop files in ./inbox or drag them onto the page."

## Studio with sample files already in the inbox
demo: hooks studio
	@sleep 3
	docker compose exec app m2lab samples /data/inbox
	@echo "Sample files added. Watch them at http://localhost:$${PORT:-5001}/studio"
