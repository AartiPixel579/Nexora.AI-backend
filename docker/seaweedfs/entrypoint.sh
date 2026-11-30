#!/bin/sh
# =====================================================================
# Nexora.AI - SeaweedFS start script (local S3-compatible storage)
#
# Replaces MinIO, whose free Docker images are no longer published.
# 1. Writes the S3 login file from .env values (no keys hard-coded in the repo)
# 2. Starts SeaweedFS with its S3 API on port 8333
# =====================================================================
set -e

: "${S3_ACCESS_KEY_ID:?S3_ACCESS_KEY_ID must be set in .env}"
: "${S3_SECRET_ACCESS_KEY:?S3_SECRET_ACCESS_KEY must be set in .env}"

mkdir -p /etc/seaweedfs
cat > /etc/seaweedfs/s3.json <<EOF
{
  "identities": [
    {
      "name": "nexora-local",
      "credentials": [
        { "accessKey": "${S3_ACCESS_KEY_ID}", "secretKey": "${S3_SECRET_ACCESS_KEY}" }
      ],
      "actions": ["Admin", "Read", "List", "Tagging", "Write"]
    }
  ]
}
EOF

echo "nexora-seaweedfs: S3 login file written, starting SeaweedFS"

# server = master + volume + filer in one process; -s3 adds the S3 API
exec weed server \
  -dir=/data \
  -ip.bind=0.0.0.0 \
  -s3 \
  -s3.port=8333 \
  -s3.config=/etc/seaweedfs/s3.json