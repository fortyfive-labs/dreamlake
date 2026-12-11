# Testing the Python SDK

From the SDK checkout, install the development extra. The `test/` directory includes Episode and storage fixtures. The `tests/` directory includes API, transport and resource contract tests.

```bash
uv sync --extra dev
uv run pytest test/test_basic_session.py tests/test_client_session_transport.py
uv run pytest test/ tests/ --import-mode=importlib
```

Use `--import-mode=importlib` when collecting both directories because some modules share a filename. Individual tests can require an optional SDK extra or external service.

## Remote Episode fixtures

With `DREAMLAKE_URL` unset, the remote Episode fixture skips its remote cases. To run them, point it at a test server and supply a valid token in `DREAMLAKE_API_KEY`. The fixture checks for a JSON health response with `status: ok`.

The workspace's `docker/docker-compose.test.yml` publishes the test server on 3000, MongoDB on 27018 and MinIO on 9002/9003. The default development stack also uses MongoDB port 27018. Run the test stack with its ports available.

```bash
# From the DreamLake workspace root
docker compose -f docker/docker-compose.test.yml up -d
curl http://localhost:3000/health
cd dreamlake-py
DREAMLAKE_URL=http://localhost:3000 uv run pytest test/test_logging.py
```

A 401 requires a credential accepted by the selected server. SDK clients do not need the server's JWT signing secret. For local-only checks select a local fixture such as `test/test_basic_session.py`.
