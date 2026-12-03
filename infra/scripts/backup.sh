#!/bin/sh
# ADR-012 V1 skeleton, not a working backup.
# Stop admission and all writers, including workers and beat; drain transactions.
# Capture pg_dump -Fc and immutable objects while writes remain quiesced.
# Create and verify a cryptographic manifest against the database snapshot.
# Encrypt and store off-host, keeping keys separately; then resume writes.
# Regularly verify an isolated full-stack restore. HA/SaaS need physical base
# backups and continuous WAL PITR aligned with immutable object retention.
set -eu
printf '%s\n' 'Backup is not implemented; no snapshot was created.' >&2
exit 1
