# Contributing

Thank you for considering a contribution to the SimonsVoss MobileKey
integration!

## Reporting bugs and requesting features

- Use the GitHub issue templates; they ask for everything needed to help
  quickly.
- For bugs, always attach the diagnostics file (Settings → Devices &
  services → SimonsVoss MobileKey → ⋮ → Download diagnostics, or from a
  device page). Secrets are redacted automatically, including inside the
  raw JSON payloads.
- Enable debug logging when relevant:

  ```yaml
  logger:
    default: info
    logs:
      custom_components.simonsvoss_mobilekey: debug
  ```

## Development environment

1. Fork and clone the repository.
2. Copy or symlink `custom_components/simonsvoss_mobilekey` into the
   `config/custom_components` folder of a Home Assistant development
   instance (the official devcontainer works well).
3. Restart Home Assistant and configure the integration through the UI.

## Coding standards

- Python 3.14+, fully typed, async end to end.
- Code must pass `ruff check .` and `ruff format --check .` with the
  configuration of Home Assistant core, which applies when the repository is
  checked out as the `config` folder of a core development environment
  (`tests/ruff.toml` extends the core one).
- mypy must pass with the strict options of Home Assistant, set in
  `pyproject.toml`.
- Follow the Home Assistant [integration quality scale]; the status of every
  rule is tracked in `custom_components/simonsvoss_mobilekey/quality_scale.yaml`
  and must be kept up to date by pull requests.
- All code, comments and user-facing strings are written in English; new UI
  strings go through `strings.json` and the translation files.
- Never commit credentials, tokens or unredacted diagnostics.

## Tests

The tests run on the Home Assistant version of `pytest-homeassistant`, set in
`requirements_test.txt`. This package starts with Home Assistant 2026.11, later
than the minimum supported version (`homeassistant` in `hacs.json`).

```shell
uv venv .venv --python 3.14
VIRTUAL_ENV=.venv uv pip install -r requirements_test.txt \
  -c https://raw.githubusercontent.com/home-assistant/core/2026.11.3/homeassistant/package_constraints.txt
.venv/bin/mypy
.venv/bin/pytest --cov
```

The fixtures describe an imaginary installation. Never replace them with the
data of a real one.

## Shared files

The workflows, `renovate.json` and `pyproject.toml` come from
[svalsemey/hassio-harness](https://github.com/svalsemey/hassio-harness): change
what every integration shares there. Local additions to these files survive the
updates.

## Pull requests

- Keep pull requests small and focused on a single change.
- Describe the motivation and the observed and expected behavior.
- Update `quality_scale.yaml`, translations and documentation along with the
  code.
- CI (validation, security and requirements workflows) must pass before review.

[integration quality scale]: https://contributors.home-assistant.io/core/quality-scale/
