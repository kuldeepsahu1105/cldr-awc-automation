AWC_ENV_FILE ?= config/awc.env
export AWC_ENV_FILE

.PHONY: help menu projects context test

help:
	@./awc --help
	@./ccf --help
	@printf '\n%s\n' 'Make shortcuts: make menu, make projects, make context, make test'

menu:
	@./ccf

projects:
	@./ccf projects

context:
	@./ccf context

test:
	@PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
