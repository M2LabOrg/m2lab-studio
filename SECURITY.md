# Security Policy

## Reporting a vulnerability

Please report vulnerabilities privately, either with GitHub's **Report a vulnerability** button
(Security tab of this repository) or by email to **mmeclimate@gmail.com**. Include steps
to reproduce and the version or commit. Please do not open public issues for
security problems.

## Supported versions

Security fixes go to the latest release on `main`.

## How M2Lab Studio is protected

M2Lab Studio treats every dropped file as untrusted, runs the agent with
least-privilege tools and no shell, checks every AI call against a local policy
(redaction, allowed models, local-only folders, budgets, audit log), and listens
on localhost by default. The full threat model, and its limits, are in
[docs/studio/security-model.md](docs/studio/security-model.md).

## Your data stays out of the repository

The search index, chats, uploads and logs the app writes are git-ignored, and a pre-commit hook and a CI
check refuse them (see [CONTRIBUTING.md](CONTRIBUTING.md#never-commit-your-data)). If you find personal
data in this repository or its history, report it like a vulnerability above.

## Use at your own risk

This software is free and provided "as is", without warranty of any kind (see
[LICENSE](LICENSE), sections 7 and 8). AI output can be wrong. You are responsible
for checking results before relying on them, for the data you choose to send to
third-party AI providers, and for complying with their terms and with the law that
applies to your data.
