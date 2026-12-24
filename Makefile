AWC_ENV_FILE ?= config/awc.env
export AWC_ENV_FILE

.PHONY: help menu projects context configure-ccf-prerequisites-for-awc deploy-ccf-cluster install-awc-app install deploy-data-service install-maui test

help:
	@./awc --help
	@./ccf --help
	@printf '\n%s\n' 'Make shortcuts: make configure-ccf-prerequisites-for-awc, make deploy-ccf-cluster, make install-awc-app, make install, make deploy-data-service, make install-maui, make test'

configure-ccf-prerequisites-for-awc:
	@./awc configure-ccf-prerequisites-for-awc --config "$(AWC_ENV_FILE)"

deploy-ccf-cluster:
	@./awc deploy-ccf-cluster --config "$(AWC_ENV_FILE)"

install-awc-app:
	@./awc install-awc-app --config "$(AWC_ENV_FILE)"

install:
	@./awc install-from-ccf --config "$(AWC_ENV_FILE)"

deploy-data-service:
	@./awc deploy-data-service --config "$(AWC_ENV_FILE)"

install-maui:
	@./awc install-maui --config "$(AWC_ENV_FILE)"

menu:
	@./ccf

projects:
	@./ccf list-projects

context:
	@./ccf show-context

test:
	@PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
