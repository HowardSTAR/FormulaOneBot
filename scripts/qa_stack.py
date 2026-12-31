"""Run pytest against disposable PostgreSQL and Redis. No project volumes or .env."""
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time
from contextlib import ExitStack

ROOT = Path(__file__).resolve().parents[1]


def exit_on_termination():
    # Uvicorn re-raises SIGTERM on shutdown. Unwind ExitStack to stop Docker too.
    def terminate(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, terminate)


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=180).strip()


def start(stack, image, port, *options, command=()):
    cid = docker("run", "-d", "--rm", "--label", "turbotears.qa=temporary", "-p", f"127.0.0.1::{port}", *options, image, *command)
    stack.callback(docker, "stop", "-t", "2", cid)
    address = docker("port", cid, f"{port}/tcp")
    if not address.startswith("127.0.0.1:"):
        raise RuntimeError(f"Expected a loopback port, received {address!r}")
    return cid, address


def start_postgres(stack):
    key = secrets.token_hex(18)
    pg, host = start(stack, "postgres:17-bookworm", 5432,
                     "-e", "POSTGRES_USER=tt_test", "-e", "POSTGRES_DB=tt_test",
                     "-e", f"POSTGRES_PASSWORD={key}", "--tmpfs", "/var/lib/postgresql/data")
    for _ in range(90):
        if subprocess.run(["docker", "exec", pg, "pg_isready", "-h", "127.0.0.1",
                           "-U", "tt_test", "-q"]).returncode == 0:
            return pg, f"postgresql://tt_test:{key}@{host}/tt_test"
        time.sleep(.5)
    raise RuntimeError("Test PostgreSQL did not start")


def main():
    key = secrets.token_hex(18)
    with ExitStack() as stack:
        pg, url = start_postgres(stack)
        _, address = start(stack, "redis:7-alpine", 6379, "--tmpfs", "/data",
                               command=("redis-server", "--requirepass", key, "--save", ""))
        provider = stack.enter_context(subprocess.Popen(
            ["node", "postman/mocks/jolpica/default.js"], cwd=ROOT, text=True,
            env=dict(os.environ, QA_STANDALONE="1"), stdout=subprocess.PIPE))
        stack.callback(provider.terminate)
        port = int(provider.stdout.readline())
        env = dict(os.environ, PYTHON_DOTENV_DISABLED="1", TT_REQUIRE_POSTGRES="1",
                   FORECAST_SIMULATION_URL=f"http://127.0.0.1:{port}",
                   TT_TEST_URL=url,
                   QA_REDIS_URL=f"redis://:{key}@{address}/0",
                   QA_POSTGRES_CONTAINER=pg)
        return subprocess.call([sys.executable, "-m", "pytest", "-q", "-rfs", *sys.argv[1:]],
                               cwd=ROOT, env=env)


if __name__ == "__main__":
    sys.exit(main())
