# Contributing

Thanks for your interest in Immich Memories!

## Before you start

- Read [PROJECT_PLAN.md](PROJECT_PLAN.md) for scope and the
  [roadmap](docs/ROADMAP.md) for what is planned when. Features listed under
  "Future functionality" are intentionally postponed.
- Look for an existing issue or open one before larger changes.
- Security vulnerabilities: see [SECURITY.md](SECURITY.md). Do not file them publicly.

## Development

Setup and commands are in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Pull requests

- One issue per PR, small and focused, branch from `main`.
- Fill in the PR template, including the tests you actually ran.
- All CI checks must pass.
- The project owner reviews and merges.

## Ground rules

- Never include real photos, personal data, API keys or other secrets — not in code,
  tests, screenshots or issues.
- No telemetry, analytics, tracking or external CDNs.
- The application must never modify Immich data.
- New dependencies need a short justification.

AI-assisted contributions follow [AGENTS.md](AGENTS.md).

## License

By contributing you agree that your contributions are licensed under the
[MIT License](LICENSE).
