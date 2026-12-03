Implemented M1.1 and applied revision `0001_m1_foundation` to the live PostgreSQL database. The work includes role-separated connection pools, tenant transaction guards, advisory-locked migrations, RLS policies, audit partitions, and live security tests.

Verification: **21 tests passed**, including tenant isolation and role-privilege checks. Ruff passed, the migration runner succeeded on a repeat run, and `docker-compose.yml` retains LF line endings. The test run reported one existing Starlette deprecation warning.

The changes are uncommitted.