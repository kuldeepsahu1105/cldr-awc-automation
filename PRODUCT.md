# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

End users operating from their own laptops to configure and run Cloudera Cloud
Factory (CCF) and Anywhere Cloud (AWC) automation.

## Product Purpose

Provide approachable automation for CCF and AWC operations across bare metal,
virtualized infrastructure, hyperscalers and sovereign clouds.

## Operating Context

Operators use a private, prefix-specific configuration file and can use the
existing command-line and terminal interfaces. The requested graphical
interface runs locally in a browser and should expose all existing operations.

## Capabilities and Constraints

- Use the existing Ansible, shell and Python automation rather than Go.
- The current installation workflow starts from an existing CCF.
- DNS, certificate and AWC platform storage providers are independent of the
  infrastructure provider.
- Keep credentials private and require clear confirmation for operations that
  modify infrastructure.
- CDK-based CCF installation and end-to-end handoffs are not yet supported.

## Evidence on Hand

The existing commands and supported workflows are documented in `README.md`
and `docs/command-reference.md`.

## Product Principles

- Make operation names and prerequisites clear before execution.
- Reuse existing resources safely and surface failures.
- Keep configuration and generated artifacts distinct.
- Preserve command-line access alongside terminal and browser interfaces.
