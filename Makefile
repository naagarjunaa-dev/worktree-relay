SHELL := /bin/bash
ROOT_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
RUN_DIR := /tmp/worktree-relay-run
SUPERVISOR_PID := $(RUN_DIR)/supervisor.pid
RELAY_PID := $(RUN_DIR)/relay.pid
CADDY_PID := $(RUN_DIR)/caddy-lan.pid
REMOTE_CADDY_PID := $(RUN_DIR)/caddy-remote.pid

PROJECTS_DIR ?= /mnt/Data/projects
DATA_DIR ?= $(if $(WORKTREE_RELAY_DATA_DIR),$(WORKTREE_RELAY_DATA_DIR),/mnt/Data/worktree-relay)
HOST ?= 127.0.0.1
PORT ?= 8000
REMOTE_IP ?= 10.100.0.1
REMOTE_PORT ?= 8443
VPS_PORT ?= 51820
SOCK ?= $(if $(XDG_RUNTIME_DIR),$(XDG_RUNTIME_DIR)/worktree-relay.sock,/tmp/worktree-relay-$(shell id -u).sock)
SUPERVISOR_BIN ?= $(ROOT_DIR)/supervisor-rs/target/debug/supervisor-rs

.PHONY: help build build-rust build-web start stop restart rebuild-restart status logs test lan-start lan-stop wg-hub-config remote-start remote-stop

help:
	@echo "Worktree Relay Make targets:"
	@echo "  make start                     Start supervisor-rs + relay-py ($(HOST):$(PORT))"
	@echo "  make stop                      Stop background supervisor-rs, relay-py, and Caddy proxies"
	@echo "  make restart                   Restart supervisor-rs + relay-py"
	@echo "  make build                     Build supervisor-rs + web/dist PWA bundle"
	@echo "  make rebuild-restart           Rebuild binaries/PWA and restart everything"
	@echo "  make status                    Show running status and socket/HTTP health"
	@echo "  make logs                      Tail supervisor + relay logs"
	@echo "  make lan-start                 Start temporary LAN HTTPS Caddy proxy (same Wi-Fi, port 8443)"
	@echo "  make lan-stop                  Stop temporary LAN HTTPS Caddy proxy"
	@echo "  make wg-hub-config VPS_IP=...  Generate WireGuard VPS-hub configs in /tmp/worktree-relay-wg"
	@echo "  make remote-start              Start HTTPS Caddy proxy on WireGuard $(REMOTE_IP):$(REMOTE_PORT)"
	@echo "  make remote-stop               Stop WireGuard Caddy proxy"
	@echo "  make test                      Run Rust, Python, and Web tests + production build"

build-rust:
	cd "$(ROOT_DIR)/supervisor-rs" && cargo build

build-web:
	cd "$(ROOT_DIR)/web" && npm run build

build: build-rust build-web

stop:
	@for pidfile in "$(REMOTE_CADDY_PID)" "$(CADDY_PID)" "$(RELAY_PID)" "$(SUPERVISOR_PID)"; do \
		if [ -f "$$pidfile" ]; then \
			pid=$$(cat "$$pidfile"); \
			if [ -n "$$pid" ] && kill -0 "$$pid" 2>/dev/null; then \
				kill "$$pid" 2>/dev/null || true; \
				sleep 0.3; \
				kill -9 "$$pid" 2>/dev/null || true; \
			fi; \
			rm -f "$$pidfile"; \
		fi; \
	done
	@pkill -f "[r]elay-py" 2>/dev/null || true
	@pkill -f "[s]upervisor-rs" 2>/dev/null || true
	@echo "Stopped Worktree Relay services."

start:
	@mkdir -p "$(RUN_DIR)"
	@if [ ! -x "$(SUPERVISOR_BIN)" ]; then \
		echo "Building supervisor-rs..."; \
		cd "$(ROOT_DIR)/supervisor-rs" && cargo build; \
	fi
	@if [ ! -f "$(ROOT_DIR)/web/dist/index.html" ]; then \
		echo "Building web/dist PWA..."; \
		cd "$(ROOT_DIR)/web" && npm run build; \
	fi
	@$(MAKE) --no-print-directory stop
	@rm -f "$(SOCK)"
	@echo "Starting supervisor-rs ($(SOCK))..."
	@WORKTREE_RELAY_SOCK="$(SOCK)" nohup "$(SUPERVISOR_BIN)" --socket "$(SOCK)" \
		> "$(RUN_DIR)/supervisor.log" 2>&1 < /dev/null & echo $$! > "$(SUPERVISOR_PID)"
	@for i in $$(seq 1 50); do \
		if [ -S "$(SOCK)" ]; then break; fi; \
		sleep 0.1; \
	done
	@if [ ! -S "$(SOCK)" ]; then \
		echo "ERROR: supervisor-rs failed to bind $(SOCK). Check $(RUN_DIR)/supervisor.log"; \
		exit 1; \
	fi
	@echo "Starting relay-py ($(HOST):$(PORT), projects=$(PROJECTS_DIR), data=$(DATA_DIR))..."
	@RELAY_CMD="$(ROOT_DIR)/relay-py/.venv/bin/relay-py"; \
	if [ -x "$$RELAY_CMD" ]; then \
		WORKTREE_RELAY_DATA_DIR="$(DATA_DIR)" WORKTREE_RELAY_PROJECTS_DIR="$(PROJECTS_DIR)" WORKTREE_RELAY_SOCK="$(SOCK)" \
			nohup "$$RELAY_CMD" --host "$(HOST)" --port "$(PORT)" \
			> "$(RUN_DIR)/relay.log" 2>&1 < /dev/null & echo $$! > "$(RELAY_PID)"; \
	else \
		WORKTREE_RELAY_DATA_DIR="$(DATA_DIR)" WORKTREE_RELAY_PROJECTS_DIR="$(PROJECTS_DIR)" WORKTREE_RELAY_SOCK="$(SOCK)" \
			nohup uv --project "$(ROOT_DIR)/relay-py" run relay-py --host "$(HOST)" --port "$(PORT)" \
			> "$(RUN_DIR)/relay.log" 2>&1 < /dev/null & echo $$! > "$(RELAY_PID)"; \
	fi
	@for i in $$(seq 1 40); do \
		if curl -fsS "http://$(HOST):$(PORT)/health" >/dev/null 2>&1; then break; fi; \
		sleep 0.2; \
	done
	@if ! curl -fsS "http://$(HOST):$(PORT)/health" >/dev/null 2>&1; then \
		echo "ERROR: relay-py failed to respond on http://$(HOST):$(PORT)/health. Check $(RUN_DIR)/relay.log"; \
		cat "$(RUN_DIR)/relay.log" 2>/dev/null || true; \
		$(MAKE) --no-print-directory stop; \
		exit 1; \
	fi
	@echo "Worktree Relay started: http://$(HOST):$(PORT)"
	@echo "Logs: $(RUN_DIR)/supervisor.log & $(RUN_DIR)/relay.log"

restart: stop start

rebuild-restart: build restart

status:
	@echo "Socket ($(SOCK)): $$([ -S "$(SOCK)" ] && echo 'present' || echo 'missing')"
	@for name in supervisor relay caddy-lan caddy-remote; do \
		pf="$(RUN_DIR)/$$name.pid"; \
		if [ -f "$$pf" ] && kill -0 "$$(cat "$$pf")" 2>/dev/null; then \
			echo "$$name: running (pid $$(cat "$$pf"))"; \
		else \
			echo "$$name: stopped"; \
		fi; \
	done
	@if command -v curl >/dev/null 2>&1; then \
		curl -fsS "http://$(HOST):$(PORT)/health" 2>/dev/null && echo "" || echo "HTTP health: unreachable"; \
	fi

logs:
	tail -n 50 -f "$(RUN_DIR)/supervisor.log" "$(RUN_DIR)/relay.log"

lan-start:
	@mkdir -p "$(RUN_DIR)"
	@$(MAKE) --no-print-directory lan-stop
	@LAN_IP="$${LAN_IP:-$$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($$i=="src"){print $$(i+1); exit}}')}"; \
	if [ -z "$$LAN_IP" ]; then \
		echo "Could not auto-detect LAN IP. Pass LAN_IP=192.168.x.x"; \
		exit 1; \
	fi; \
	printf "{\n\tadmin off\n\tauto_https disable_redirects\n\tskip_install_trust\n}\n\nhttps://%s:8443 {\n\ttls internal\n\treverse_proxy %s:%s {\n\t\tflush_interval -1\n\t}\n}\n" "$$LAN_IP" "$(HOST)" "$(PORT)" > "$(RUN_DIR)/Caddyfile"; \
	nohup caddy run --config "$(RUN_DIR)/Caddyfile" --adapter caddyfile > "$(RUN_DIR)/caddy-lan.log" 2>&1 < /dev/null & echo $$! > "$(CADDY_PID)"; \
	for i in $$(seq 1 30); do \
		if curl -kfsS "https://$$LAN_IP:8443/health" >/dev/null 2>&1; then break; fi; \
		sleep 0.2; \
	done; \
	if ! curl -kfsS "https://$$LAN_IP:8443/health" >/dev/null 2>&1; then \
		echo "ERROR: LAN Caddy proxy failed to respond on https://$$LAN_IP:8443. Check $(RUN_DIR)/caddy-lan.log"; \
		cat "$(RUN_DIR)/caddy-lan.log" 2>/dev/null || true; \
		$(MAKE) --no-print-directory lan-stop; \
		exit 1; \
	fi; \
	echo "LAN HTTPS proxy running: https://$$LAN_IP:8443 -> http://$(HOST):$(PORT)"

lan-stop:
	@if [ -f "$(CADDY_PID)" ]; then \
		pid=$$(cat "$(CADDY_PID)"); \
		kill "$$pid" 2>/dev/null || true; \
		rm -f "$(CADDY_PID)"; \
	fi

wg-hub-config:
	@if [ -z "$(VPS_IP)" ]; then \
		echo "Usage: make wg-hub-config VPS_IP=<your-vps-public-ip> [VPS_PORT=51820]"; \
		exit 1; \
	fi
	@bash "$(ROOT_DIR)/deploy/setup-wireguard-hub.sh" "$(VPS_IP)" "$(VPS_PORT)"

remote-start:
	@mkdir -p "$(RUN_DIR)"
	@$(MAKE) --no-print-directory remote-stop
	@if ! ip -4 addr show 2>/dev/null | grep -q "$(REMOTE_IP)"; then \
		echo "ERROR: WireGuard IP $(REMOTE_IP) is not active on this host. Run 'sudo wg-quick up wg0' first."; \
		exit 1; \
	fi
	@printf "{\n\tadmin off\n\tauto_https disable_redirects\n\tskip_install_trust\n}\n\nhttps://%s:%s {\n\ttls internal\n\treverse_proxy %s:%s {\n\t\tflush_interval -1\n\t}\n}\n" "$(REMOTE_IP)" "$(REMOTE_PORT)" "$(HOST)" "$(PORT)" > "$(RUN_DIR)/remote.Caddyfile"
	@nohup caddy run --config "$(RUN_DIR)/remote.Caddyfile" --adapter caddyfile > "$(RUN_DIR)/caddy-remote.log" 2>&1 < /dev/null & echo $$! > "$(REMOTE_CADDY_PID)"
	@for i in $$(seq 1 30); do \
		if curl -kfsS "https://$(REMOTE_IP):$(REMOTE_PORT)/health" >/dev/null 2>&1; then break; fi; \
		sleep 0.2; \
	done
	@if ! curl -kfsS "https://$(REMOTE_IP):$(REMOTE_PORT)/health" >/dev/null 2>&1; then \
		echo "ERROR: Remote Caddy proxy failed on https://$(REMOTE_IP):$(REMOTE_PORT). Check $(RUN_DIR)/caddy-remote.log"; \
		cat "$(RUN_DIR)/caddy-remote.log" 2>/dev/null || true; \
		$(MAKE) --no-print-directory remote-stop; \
		exit 1; \
	fi
	@echo "Remote WireGuard HTTPS proxy running: https://$(REMOTE_IP):$(REMOTE_PORT) -> http://$(HOST):$(PORT)"

remote-stop:
	@if [ -f "$(REMOTE_CADDY_PID)" ]; then \
		pid=$$(cat "$(REMOTE_CADDY_PID)"); \
		kill "$$pid" 2>/dev/null || true; \
		rm -f "$(REMOTE_CADDY_PID)"; \
	fi

test:
	cargo test --manifest-path "$(ROOT_DIR)/supervisor-rs/Cargo.toml"
	uv --project "$(ROOT_DIR)/relay-py" run ruff check "$(ROOT_DIR)/relay-py/src" "$(ROOT_DIR)/relay-py/tests"
	uv --project "$(ROOT_DIR)/relay-py" run pytest "$(ROOT_DIR)/relay-py/tests" -v
	npm --prefix "$(ROOT_DIR)/web" test && npm --prefix "$(ROOT_DIR)/web" run build
