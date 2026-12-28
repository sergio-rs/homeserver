# Shortcuts for the Compose project. Run `make help` for the list. ./homeserver is the installer
# and module manager (docs/cli.md); init, check and up here call it.
SHELL := /bin/bash
COMPOSE := docker compose

.PHONY: help init backrest-init media-init music-init music-requests-init jellyfin-user jellyfin-message jellyfin-messages jellyfin-message-cancel jellyfin-skip-intro spanish-tracks arr-init seerr-init manga-init photos-prepare photos-init vault-backup home-prepare photos-backup sync-init dns-init backup-drive backup-offsite backup-remote emulation-backup monitoring-prepare monitoring-init debrid-key torbox-key torbox-move debrid-cleanup agent-token agent-login agent-run aiostreams-init agents-share check network config up release public-check down restart ps logs pull

# In a second checkout (a git worktree: its .git is a file) every target that starts, stops or configures the apps
# would replace the running server's, so only these read-only ones run there.
READ_ONLY := help config check public-check ps logs
ifeq ($(if $(wildcard .git),$(wildcard .git/HEAD),none),)
ifneq ($(filter-out $(READ_ONLY),$(or $(MAKECMDGOALS),help)),)
$(error This is a git worktree, a second checkout: make $(MAKECMDGOALS) here would replace or reconfigure the server that runs from the main checkout. Run it there, after merging)
endif
endif

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

init: ## First-time setup: .env, modules, folders, secrets, prepare steps (./homeserver init; re-runnable)
	@./homeserver init

backrest-init: ## Create the Backrest config and passwords (once; no-op if it exists)
	@./scripts/backrest-init.sh

media-init: ## Set up Jellyfin's user, libraries and transcoding (once; after make up)
	@./scripts/media-init.py jellyfin

music-init: ## Create Navidrome's admin user (once; after make up)
	@./scripts/media-init.py navidrome

music-requests-init: ## Give Soulbeet's admin a password of its own and each person their Navidrome library (after make up)
	@./scripts/media-init.py soulbeet

jellyfin-user: ## Add or update a viewer-only Jellyfin user: make jellyfin-user NAME=Rosa [LIBRARIES=Movies,Series]
	@./scripts/jellyfin-user.py "$(NAME)" $(if $(LIBRARIES),--libraries "$(LIBRARIES)")

jellyfin-message: ## Leave a Jellyfin pop-up for someone's next visit: make jellyfin-message NAME=Rosa TITLE="Ola!" TEXT="..." [DAYS=14]
	@./scripts/jellyfin-message.py add "$$NAME" "$$TITLE" "$$TEXT" $(if $(DAYS),--days "$(DAYS)")

jellyfin-messages: ## List the Jellyfin messages still waiting
	@./scripts/jellyfin-message.py list

jellyfin-message-cancel: ## Drop a waiting Jellyfin message: make jellyfin-message-cancel ID=...
	@./scripts/jellyfin-message.py cancel "$(ID)"

jellyfin-skip-intro: ## Skip Intro/Credits buttons in Jellyfin, from chapters and SkipMe.db (re-runnable; restarts Jellyfin once)
	@./scripts/jellyfin-skip-intro.py

spanish-tracks: ## List the Movies and Series whose Spanish audio doesn't say Castilian (read only)
	@./scripts/spanish-tracks.py

jellyfin-metadata: ## Episode titles from TheTVDB beside TMDB, Anime and Series (re-runnable; restarts Jellyfin once)
	@./scripts/jellyfin-metadata.py

debrid-key: ## Store the Real-Debrid API token in .env (input hidden)
	@./scripts/debrid-key.sh

torbox-key: ## Store the TorBox API key in .env (input hidden)
	@./scripts/debrid-key.sh torbox

torbox-move: ## Say what the library needs moved to another TorBox account; MOVE=1 moves it and changes the key
	@./scripts/debrid-move.py $(if $(filter 1,$(MOVE)),--move) $(if $(LIMIT),--limit $(LIMIT))

debrid-cleanup: ## List debrid torrents nothing in the library uses; DELETE=1 deletes them
	@./scripts/debrid-cleanup.py $(if $(DELETE),--delete) $(if $(ALL),--all)

aiostreams-init: ## Create/update the homeserver's own AIOStreams setup (config/aiostreams/)
	@./scripts/aiostreams-init.py

arr-init: ## Configure Radarr/Sonarr/Prowlarr/Decypharr (re-runnable; after make up)
	@./scripts/arr-init.py

seerr-init: ## Connect Seerr to Jellyfin, Radarr and Sonarr (re-runnable; after arr-init)
	@./scripts/seerr-init.py

manga-init: ## Add the manga sources to Suwayomi and show their chapters in Kavita (re-runnable; after make up)
	@./scripts/manga-init.py

agent-token: ## Store the Claude Code token for the download agent in .env (input hidden)
	@./scripts/agent-token.sh

agent-login: ## Log the download agent in to Codex with a ChatGPT account (AGENT_PROVIDER=codex)
	docker exec -it arr-agent codex login --device-auth

agent-run: ## Wake the download agent now (it only runs Claude if there are new problems)
	@docker exec arr-agent python3 -c "import urllib.request; urllib.request.urlopen(urllib.request.Request('http://localhost:8080/alert', data=b'{}'))" && echo "Woken: make logs s=arr-agent"

check: ## Fail early if something the enabled modules need is missing (./homeserver doctor)
	@./homeserver doctor

network: ## Create the shared "proxy" network if missing
	@docker network inspect proxy >/dev/null 2>&1 || docker network create proxy

config: ## Validate and print the merged Compose config
	$(COMPOSE) config

up: ## Start or update the enabled modules (./homeserver up)
	@./homeserver up

release: ## Publish the next release of what CI passed on main (asks which kind, the usual one first: before v1.0.0 that is the final v1.0.0; kind=rc skips that question)
	@scripts/release.sh $(kind)

public-check: ## Check HEAD for private details before it is pushed, without publishing anything
	@scripts/public-export.py check

down: ## Stop every service
	$(COMPOSE) down

restart: ## Restart a service: make restart s=homepage
	$(COMPOSE) restart $(s)

ps: ## Show service status
	$(COMPOSE) ps

logs: ## Follow logs, optionally for one service: make logs s=tsdproxy
	$(COMPOSE) logs -f --tail=100 $(s)

pull: ## Pull the pinned images
	$(COMPOSE) pull --ignore-buildable

home-prepare: ## Write Home Assistant's configuration.yaml and the http settings that let TSDProxy in (before its first start)
	./scripts/home-prepare.py

photos-prepare: ## Generate Immich secrets and create its NVMe folders
	./scripts/photos-init.py --prepare

photos-init: ## Configure the Immich account and read-only photo library (after starting it)
	./scripts/photos-init.py

sync-init: ## Make Syncthing private (no discovery or relays) and give its page a login (after starting it)
	./scripts/sync-init.py

dns-init: ## Give AdGuard Home its login and start its DNS (after starting it)
	./scripts/dns-init.py

agents-share: ## Share the AI assistants' memory folder through Syncthing (after starting it)
	./homeserver agents share

vault-backup: ## Make Backrest skip Vaultwarden's live database; its consistent copies are kept (stops Backrest a minute)
	@$(COMPOSE) exec -T backrest sh -c 'if pgrep -x restic >/dev/null; then echo "Backrest is busy; retry after it finishes."; exit 1; fi'
	$(COMPOSE) stop backrest
	@set -a; . ./.env; set +a; docker run --rm --user 0 -v "$$APPDATA_DIR/backrest/config:/config" \
	  -v "$(CURDIR)/scripts/backrest-vault.py:/configure.py:ro" python:3.13-alpine python /configure.py \
	  || { $(COMPOSE) up -d --no-deps backrest; exit 1; }
	$(COMPOSE) up -d --no-deps backrest

photos-backup: ## Add the database dump hook to the existing Backrest appdata plan
	$(COMPOSE) build backrest
	@$(COMPOSE) exec -T backrest sh -c 'if pgrep -x restic >/dev/null; then echo "Backrest is busy; retry after it finishes."; exit 1; fi'
	$(COMPOSE) stop backrest
	@./scripts/photos-init.py --backup-config || { $(COMPOSE) up -d --no-deps backrest; exit 1; }
	$(COMPOSE) up -d --no-deps backrest

backup-drive: ## Add the backup-disk repository (media-drive) and its plans to Backrest
	@set -a; . ./.env; set +a; mkdir -p "$$BACKUP_DRIVE_DIR/restic"
	@$(COMPOSE) exec -T backrest sh -c 'if pgrep -x restic >/dev/null; then echo "Backrest is busy; retry after it finishes."; exit 1; fi'
	$(COMPOSE) stop backrest
	@./scripts/photos-init.py --backup-drive-config || { $(COMPOSE) up -d --no-deps backrest; exit 1; }
	$(COMPOSE) up -d --no-deps backrest

backup-offsite: ## Add the offsite repository (OFFSITE_REPO_* in .env) and its nightly plans to Backrest
	@set -a; . ./.env; set +a; [ -n "$$OFFSITE_REPO_URL" ] || { echo 'OFFSITE_REPO_URL is empty in .env (docs/runbook.md, "A copy somewhere else").'; exit 1; }
	@$(COMPOSE) exec -T backrest sh -c 'if pgrep -x restic >/dev/null; then echo "Backrest is busy; retry after it finishes."; exit 1; fi'
	$(COMPOSE) stop backrest
	@set -a; . ./.env; set +a; docker run --rm --user 0 -e OFFSITE_REPO_URL -e OFFSITE_REPO_USER -e OFFSITE_REPO_PASSWORD -e OFFSITE_PLANS \
	  -v "$$APPDATA_DIR/backrest/config:/config" \
	  -v "$(CURDIR)/scripts/backrest-offsite.py:/configure.py:ro" python:3.13-alpine python /configure.py \
	  || { $(COMPOSE) up -d --no-deps backrest; exit 1; }
	$(COMPOSE) up -d --no-deps backrest

backup-remote: ## Point Backrest's second repository at its copy on another machine (BACKUP_REMOTE_* in .env)
	@set -a; . ./.env; set +a; [ -n "$$BACKUP_REMOTE_URL" ] || { echo 'BACKUP_REMOTE_URL is empty in .env (docs/runbook.md, "The second copy on another machine").'; exit 1; }
	@[ "$$(docker inspect -f '{{.State.Running}}' backrest 2>/dev/null)" != true ] || $(COMPOSE) exec -T backrest sh -c 'if pgrep -x restic >/dev/null; then echo "Backrest is busy; retry after it finishes."; exit 1; fi'
	$(COMPOSE) stop backrest
	@set -a; . ./.env; set +a; docker run --rm --user 0 -e BACKUP_REMOTE_URL -e BACKUP_REMOTE_USER -e BACKUP_REMOTE_PASSWORD \
	  -v "$$APPDATA_DIR/backrest/config:/config" \
	  -v "$(CURDIR)/scripts/backrest-offsite.py:/configure.py:ro" python:3.13-alpine python /configure.py remote \
	  || { echo 'Backrest stays stopped, as its old address may be gone. Fix that and run this again, or start it as it was: ./homeserver up'; exit 1; }
	$(COMPOSE) up -d --no-deps backrest

emulation-backup: ## Add private emulation recovery/game plans (requires populated EMULATION_DIR)
	python3 scripts/emulation-init.py

monitoring-prepare: ## Generate monitoring credentials and create host folders
	./scripts/monitoring-init.py --prepare

monitoring-init: ## Configure service checks and the metrics agent (after starting the hubs)
	./scripts/monitoring-init.py; status=$$?; $(COMPOSE) up -d beszel-agent && exit $$status
