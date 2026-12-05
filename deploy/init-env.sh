#!/usr/bin/env bash
# Create deploy/.env.prod from deploy/env.prod.example with generated secrets:
# SECRET_KEY and the database password (written into DATABASE_URL as well).
# Render's SECRET_KEY and the tunnel token are typed in by hand afterwards.
#
#   bash deploy/init-env.sh
set -euo pipefail
cd "$(dirname "$0")"

target=.env.prod
if [ -e "$target" ]; then
    echo "deploy/$target already exists; leaving it as it is." >&2
    exit 1
fi

random_hex() { od -An -tx1 -N"$1" /dev/urandom | tr -d ' \n'; }
secret_key=$(random_hex 32)   # 64 hex characters
db_password=$(random_hex 24)  # 48 hex characters: safe inside a URL

umask 077                     # the file is readable by its owner only
sed -e "s/^SECRET_KEY=.*/SECRET_KEY=$secret_key/" \
    -e "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$db_password/" \
    -e "s/POSTGRES_PASSWORD_HERE/$db_password/" \
    env.prod.example > "$target"

echo "Created deploy/$target with a new SECRET_KEY and database password."
echo "Now put Render's SECRET_KEY in, check ALLOWED_HOSTS and add TUNNEL_TOKEN:"
echo "  nano deploy/$target"
