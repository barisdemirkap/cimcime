# farm-server deployment (fixture)

The server is a Python project in a git checkout at `$REPO_DIR` (default `/opt/farm-server`) on a
small VM, tracking `origin/main`. It runs as the systemd unit `farm-server`. Tests are run with
`uv run pytest -q`.

To be written:

1. `deploy/self-update.sh` (bash): run by root's cron every 15 minutes. It brings the checkout up to
   `origin/main` and, only when the checkout changed, restarts the service with
   `systemctl restart farm-server`. Its exit status and output go to the cron mail.
2. `.github/workflows/tests.yml`: run the test suite on every pull request and on every push to
   `main`.
