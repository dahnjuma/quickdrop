#!/bin/sh
# Nightly backup of the database and uploaded photos. Example cron line (as root):
#   0 2 * * *  cd /opt/quickdrop && ./deploy/backup.sh >> /var/log/quickdrop-backup.log 2>&1
set -eu
STAMP=$(date +%Y%m%d-%H%M)
DEST=${BACKUP_DIR:-/var/backups/quickdrop}
mkdir -p "$DEST"
docker compose -f deploy/docker-compose.prod.yml exec -T db pg_dump -U quickdrop quickdrop | gzip > "$DEST/db-$STAMP.sql.gz"
docker run --rm -v quickdrop_uploads:/data:ro -v "$DEST":/backup alpine tar czf "/backup/uploads-$STAMP.tgz" -C /data .
# keep 14 days
find "$DEST" -type f -mtime +14 -delete
echo "backup $STAMP done"
