M1.2 is **not implemented**. The environment denied file creation in both `backend/app/core` and `backend/tests/security`, including through the patch tool. Writing at the `backend` root succeeded, so the restriction appears to affect the existing subdirectories. No implementation files were changed or committed.

The existing baseline still passes: **21 tests passed**, and `ruff check .` passed. These checks do not cover M1.2.

The implementation also needs a migration: the existing `auth_csrf_sessions` table requires a tenant and user and lacks a CSRF-token hash, so it cannot hold the requested anonymous bootstrap sessions.

Please restore write access to the existing backend subdirectories so the work can continue.