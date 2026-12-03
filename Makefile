.PHONY: help install lock upgrade sync \
        format format-check lint lint-ci lint-fix lint-loc lint-readme lint-all \
        typecheck typecheck-fast typecheck-stop typecheck-fresh \
        test test-fast test-unit test-integration test-cov test-all \
        check ci-local precommit clean \
        dev serve \
        docker-build docker-up docker-down docker-logs docker-prod-config docker-npm-config \
        setup info

DOCKER_COMPOSE := $(shell if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then echo "docker compose"; elif command -v docker-compose >/dev/null 2>&1; then echo "docker-compose"; else echo "docker compose"; fi)

.DEFAULT_GOAL := help

help: ## Display this help message
	@awk 'BEGIN {FS = ":.*##"; printf "\nUsage:\n  make \033[36m<target>\033[0m\n"} /^[a-zA-Z0-9_-]+:.*?##/ { printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

install: ## Install project and development dependencies with uv
	uv sync --group dev

sync: install ## Alias for install

lock: ## Resolve and update uv.lock
	uv lock

upgrade: ## Upgrade locked dependencies
	uv lock --upgrade

format: ## Format Python code
	uv run ruff format gtex_link tests

format-check: ## Check formatting without writing
	uv run ruff format --check gtex_link tests

lint: ## Lint Python code
	uv run ruff check gtex_link tests

lint-ci: ## Lint Python code with GitHub-Actions output
	uv run ruff check gtex_link tests --output-format=github

lint-fix: ## Lint and apply safe fixes
	uv run ruff check gtex_link tests --fix

lint-loc: ## Enforce per-file line budget (see AGENTS.md "File Size Discipline")
	uv run python scripts/check_file_size.py

lint-readme: ## Enforce the GeneFoundry README Standard v1
	uv run python scripts/check_readme.py

typecheck: ## Type check package
	uv run mypy gtex_link

typecheck-fast: ## Type check with mypy daemon and fallback
	@tmp_log=$$(mktemp); \
	if uv run dmypy run -- gtex_link >$$tmp_log 2>&1; then \
		cat $$tmp_log; \
	elif grep -Eq "Daemon crashed!|INTERNAL ERROR|No data received" $$tmp_log; then \
		echo "dmypy crashed; retrying with a fresh daemon..."; \
		uv run dmypy stop >/dev/null 2>&1 || true; \
		if uv run dmypy run -- gtex_link >$$tmp_log 2>&1; then \
			cat $$tmp_log; \
		else \
			cat $$tmp_log; \
			echo "Falling back to plain mypy..."; \
			uv run dmypy stop >/dev/null 2>&1 || true; \
			uv run mypy gtex_link; \
		fi; \
	else \
		cat $$tmp_log; \
		rm -f $$tmp_log; \
		exit 1; \
	fi; \
	rm -f $$tmp_log

typecheck-stop: ## Stop mypy daemon
	uv run dmypy stop

typecheck-fresh: ## Clear mypy cache and run typecheck
	rm -rf .mypy_cache
	uv run mypy gtex_link

test: ## Run tests quickly
	uv run pytest tests -q

test-fast: ## Run tests in parallel with pytest-xdist
	uv run pytest tests -q -n auto

test-unit: ## Run unit tests in parallel
	uv run pytest tests -q -n auto -m "not integration and not slow"

test-integration: ## Run integration tests serially
	uv run pytest tests -q -m "integration"

test-cov: ## Run tests with coverage
	uv run pytest tests --cov=gtex_link --cov-report=term-missing --cov-report=html

test-all: test-cov ## Alias for full test run with coverage

check: format lint ## Format and lint

lint-all: format-check lint-ci lint-loc lint-readme typecheck-fast ## Run all non-pytest static checks

ci-local: format-check lint-ci lint-loc lint-readme typecheck-fast test-fast ## Fast local CI-equivalent checks

precommit: ci-local ## Run checks expected before commit

clean: ## Remove local caches and generated reports
	rm -rf .pytest_cache .ruff_cache .mypy_cache htmlcov .coverage coverage.xml dist build

dev: ## Start unified REST + MCP development server
	uv run gtex-link serve --transport unified --host 127.0.0.1 --port 8000 --dev

serve: ## Start unified REST + MCP server (Streamable HTTP)
	uv run gtex-link serve --transport unified --host 127.0.0.1 --port 8000

docker-build: ## Build Docker image
	$(DOCKER_COMPOSE) -f docker/docker-compose.yml build

docker-up: ## Start Docker development stack
	$(DOCKER_COMPOSE) -f docker/docker-compose.yml up -d

docker-down: ## Stop Docker development stack
	$(DOCKER_COMPOSE) -f docker/docker-compose.yml down

docker-logs: ## Follow Docker logs
	$(DOCKER_COMPOSE) -f docker/docker-compose.yml logs -f

docker-prod-config: ## Render production Compose configuration
	$(DOCKER_COMPOSE) -f docker/docker-compose.yml config

docker-npm-config: ## Render NPM Compose configuration
	$(DOCKER_COMPOSE) -f docker/docker-compose.npm.yml --env-file .env.docker.example config

setup: ## Run comprehensive setup for Docker + NPM deployment
	./setup_gtex_link.sh

info: ## Show project information
	@echo "Project: GTEx-Link"
	@echo "uv: $(shell uv --version 2>/dev/null || echo 'not installed')"
