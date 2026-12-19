# Installation & Isolated Testing

## Standardized Cross-Machine Installer

```bash
# Interactive wizard
./installer/install.sh

# Scriptable profiles
./installer/install.sh --profile standalone --non-interactive
./installer/install.sh --profile worker --non-interactive
./installer/install.sh --profile pi --non-interactive
./installer/install.sh --profile dev --non-interactive
```

## Automated & Isolated Testing

Run all unit + ASGI end-to-end tests locally:
```bash
uv run ruff check .
uv run python -m tests.run_all
```

Run the entire suite inside an isolated Docker container (zero host state, zero GPU required):
```bash
docker compose -f docker-compose.test.yml run --rm brain-test
```
