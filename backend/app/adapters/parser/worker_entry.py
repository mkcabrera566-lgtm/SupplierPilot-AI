"""Sandboxed parser subprocess CLI entrypoint (ADR-005).

Applies fail-closed POSIX resource limits (RLIMIT_AS, RLIMIT_CPU, RLIMIT_FSIZE, RLIMIT_NPROC)
in Linux containers. Designed to run inside a network-isolated (`internal: true`), non-root,
read-only-rootfs `worker-ocr` container with bounded `/tmp` tmpfs.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from app.adapters.parser.dispatcher import DefaultDocumentParser


def _apply_posix_limits() -> None:
    if sys.platform == "win32":
        return
    import resource

    max_mb = max(256, int(os.environ.get("SP_PARSER_MAX_MEMORY_MB", "1024")))
    max_cpu = max(10, int(os.environ.get("SP_PARSER_MAX_CPU_SECONDS", "120")))
    max_fsize_mb = max(32, int(os.environ.get("SP_PARSER_MAX_TMP_MB", "256")))
    allow_unconstrained = os.environ.get("SP_ALLOW_UNCONSTRAINED_SANDBOX", "") == "1"

    limits = [
        (resource.RLIMIT_AS, max_mb * 1024 * 1024),
        (resource.RLIMIT_CPU, max_cpu),
        (resource.RLIMIT_FSIZE, max_fsize_mb * 1024 * 1024),
    ]
    if hasattr(resource, "RLIMIT_NPROC"):
        limits.append((resource.RLIMIT_NPROC, 32))

    for res_const, soft_limit in limits:
        try:
            _, hard = resource.getrlimit(res_const)
            target = soft_limit if hard == resource.RLIM_INFINITY else min(soft_limit, hard)
            resource.setrlimit(res_const, (target, target))
        except Exception as exc:
            if not allow_unconstrained:
                raise RuntimeError(
                    f"Fail-closed sandbox limit setup failed for resource {res_const}: {exc}"
                ) from exc


def main(argv: list[str] | None = None) -> int:
    _apply_posix_limits()
    parser = argparse.ArgumentParser(description="SupplierPilot isolated document parser worker")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--mime", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--enable-ocr", dest="enable_ocr", action="store_true", default=False)
    parser.add_argument("--disable-ocr", dest="enable_ocr", action="store_false")
    args = parser.parse_args(argv)

    engine = DefaultDocumentParser()
    parsed = engine.parse(
        args.input,
        detected_mime=args.mime,
        document_sha256=args.sha256,
        enable_ocr=args.enable_ocr,
    )
    args.output.write_text(parsed.model_dump_json(), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
