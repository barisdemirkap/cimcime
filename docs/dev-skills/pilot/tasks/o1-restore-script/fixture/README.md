# farm-server restore (fixture)

The farm server keeps its data in one SQLite file, `$DATA_DIR/farm.db` (default `/var/lib/farm`),
and runs as the systemd unit `farm-server`. Backups are plain copies of that file.

`restore.sh` (to be written) is run by the operator on the Pi, as root, when the data must be put
back from a backup:

    restore.sh [--dry-run] <backup.db>

It stops `farm-server` (`systemctl stop farm-server`), puts the backup in place of
`$DATA_DIR/farm.db`, and starts the service again (`systemctl start farm-server`). `--dry-run` prints
what would happen and changes nothing. `sqlite3` is installed.
