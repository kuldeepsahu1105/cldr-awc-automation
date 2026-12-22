AWC_ENV_FILE ?= config/awc.env
export AWC_ENV_FILE

.PHONY: help menu projects test

help:
	@./awc --help
	@printf '\n%s\n' 'Make shortcuts: make menu, make projects, make test'

menu:
	@./awc

projects:
	@./awc projects

test:
	@PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
