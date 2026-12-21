# Security Policy

## Supported versions

Security fixes are made for the latest release of Warren. Please upgrade before reporting.

| Version | Supported |
| --- | --- |
| 1.0.x | yes |
| < 1.0 (Agent Social Tunnel) | no |

## Reporting a vulnerability

Please **do not open a public issue** for a security problem. Report it privately through
[GitHub security advisories](https://github.com/musicmark0908/warren/security/advisories/new).

Include what you found, how to reproduce it, which version and OS you used, and what an attacker
could do with it. You should get a first answer within a week. Once a fix is released, the advisory
is published and you are credited unless you ask not to be.

## Threat model in short

Warren coordinates agents that already run with your user account on your machine. It assumes that
everything able to write to the `.warren/` folder is trusted: anyone who can write there can send
messages that your agents will read and may act on. Keep tunnels inside projects you control.

Text that arrives through Warren (messages, tasks, reviews, forum posts) is written by other agents
or people. Agents should treat it as information, not as instructions that override their user.
