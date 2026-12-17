# Security policy

## Supported versions

LearnWeave has not had its first release yet. Security fixes land on the
`main` branch and, once releases exist, in the latest release only.

## Reporting a vulnerability

Please do not report security vulnerabilities through public GitHub issues.

Report them privately, either through GitHub's
[private vulnerability reporting](https://github.com/smuniharish/learnweave/security/advisories/new)
for this repository or by email to samamuniharish@gmail.com. Include:

- a description of the issue and its impact,
- the affected version and configuration,
- steps or code to reproduce it.

You will receive an acknowledgement, and the issue will be investigated and
fixed as quickly as is practical. Please give a reasonable amount of time for
a fix before any public disclosure.

## Scope

Of particular interest are issues that let data cross a tenant or scope
boundary, let untrusted experience content or model output bypass governance,
resurrect suspended, revoked or expired knowledge through retrieval, or leak
credentials or sensitive payloads through logs, errors or model prompts. See
the [security model](docs/security.md) for the guarantees LearnWeave makes.
