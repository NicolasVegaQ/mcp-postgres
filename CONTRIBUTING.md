# Contributing

Contributions are welcome!

## Development Setup

```bash
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -e .
```

## Running Tests

```bash
python -m unittest discover -s tests -v
```

## Pull Request Guidelines

- Keep changes focused and modular under `src/mcp_postgres/`.
- Add or update unit tests in `tests/` for any new security rule, config option, or tool.
- Never commit `.env` files, real database hosts, or credentials.
- Use clear [Conventional Commits](https://www.conventionalcommits.org/) messages (`feat:`, `fix:`, `docs:`, `chore:`).
