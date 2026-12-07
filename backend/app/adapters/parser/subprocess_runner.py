"""Sandboxed subprocess runner for untrusted document parsing (ADR-005).

Executes parsing inside an isolated child process with:
- Scrubbed environment (zero DB passwords, JWT secrets, or API keys leaked to parser)
- Strict wall-clock timeout with whole-process-group termination
- Isolated temporary workspace directory cleaned up after execution
- Explicit Linux RLIMIT_AS/RLIMIT_CPU when running on POSIX containers
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from app.modules.documents.ports.parser import ParsedDocument


class ParserSandboxTimeoutError(TimeoutError):
    pass


class ParserSandboxError(RuntimeError):
    pass


_SAFE_ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "PYTHONPATH",
        "LANG",
        "LC_ALL",
        "RAPIDOCR_MODELS_DIR",
        "OMP_NUM_THREADS",
        "ORT_INTRA_OP_NUM_THREADS",
        "ORT_INTER_OP_NUM_THREADS",
    }
)


def _build_scrubbed_env(tmp_dir: Path, max_memory_mb: int, backend_root: Path | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in _SAFE_ENV_ALLOWLIST}
    env["TEMP"] = str(tmp_dir)
    env["TMP"] = str(tmp_dir)
    env["TMPDIR"] = str(tmp_dir)
    env["PYTHONNOUSERSITE"] = "1"
    if backend_root is not None:
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{backend_root}{os.pathsep}{existing_pp}" if existing_pp else str(backend_root)
        )
    # Bound ONNX Runtime & OpenMP threads to prevent CPU/RAM oversubscription (ADR-008)
    env.setdefault("OMP_NUM_THREADS", "2")
    env.setdefault("ORT_INTRA_OP_NUM_THREADS", "2")
    env.setdefault("ORT_INTER_OP_NUM_THREADS", "1")
    env["SP_PARSER_MAX_MEMORY_MB"] = str(max_memory_mb)
    env["SP_PARSER_MAX_TMP_MB"] = "256"
    # Explicitly disable proxies / outbound internet hints inside parser subprocess
    env["HTTP_PROXY"] = ""
    env["HTTPS_PROXY"] = ""
    env["ALL_PROXY"] = ""
    return env


_MAX_OUTPUT_JSON_BYTES = 50 * 1024 * 1024


def run_parse_in_sandbox(
    file_path: Path,
    *,
    detected_mime: str,
    document_sha256: str,
    enable_ocr: bool = False,
    timeout_seconds: float = 120.0,
    max_memory_mb: int = 1024,
) -> ParsedDocument:
    """Execute document parsing in an isolated child process group rooted in an ephemeral tmpdir.

    Note: In production/SaaS/Private deployments, this runs inside the dedicated non-root,
    network-isolated (`internal: true`), read-only-rootfs `worker-ocr` container (ADR-005).
    """
    backend_root = Path(__file__).resolve().parents[3]
    with tempfile.TemporaryDirectory(prefix="sp-parse-sandbox-") as tmp:
        tmp_dir = Path(tmp)
        output_json = tmp_dir / "parsed_result.json"
        cmd = [
            sys.executable,
            "-m",
            "app.adapters.parser.worker_entry",
            "--input",
            str(file_path.resolve()),
            "--mime",
            detected_mime,
            "--sha256",
            document_sha256,
            "--output",
            str(output_json),
            "--enable-ocr" if enable_ocr else "--disable-ocr",
        ]
        env = _build_scrubbed_env(tmp_dir, max_memory_mb, backend_root=backend_root)

        creationflags = 0
        start_new_session = False
        if sys.platform == "win32":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            start_new_session = True

        proc = subprocess.Popen(
            cmd,
            cwd=str(tmp_dir),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=creationflags,
            start_new_session=start_new_session,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            _terminate_process_group(proc)
            proc.communicate()
            raise ParserSandboxTimeoutError(
                f"Document parser exceeded wall-clock limit of {timeout_seconds}s"
            ) from exc

        if proc.returncode != 0:
            err_tail = (stderr or stdout or "").strip()[-800:]
            raise ParserSandboxError(
                f"Parser subprocess failed (exit={proc.returncode}): {err_tail}"
            )

        if not output_json.exists():
            raise ParserSandboxError("Parser subprocess exited 0 without producing output JSON")
        if output_json.stat().st_size > _MAX_OUTPUT_JSON_BYTES:
            raise ParserSandboxError("Parser subprocess output exceeded maximum allowed size")

        raw = json.loads(output_json.read_text(encoding="utf-8"))
        return ParsedDocument.model_validate(raw)


def _terminate_process_group(proc: subprocess.Popen) -> None:
    try:
        if sys.platform == "win32":
            # Kill process tree cleanly on Windows
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                timeout=10,
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:  # noqa: BLE001
        with contextlib.suppress(Exception):
            proc.kill()
