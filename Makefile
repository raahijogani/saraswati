.DEFAULT_GOAL := help

.PHONY: help check check-frontend check-api check-db check-compose check-orchestration

help:
	@./scripts/check.sh --help

check:
	@./scripts/check.sh all

check-frontend:
	@./scripts/check.sh frontend

check-api:
	@./scripts/check.sh api

check-db:
	@./scripts/check.sh db

check-compose:
	@./scripts/check.sh compose

check-orchestration:
	@./scripts/check.sh orchestration
