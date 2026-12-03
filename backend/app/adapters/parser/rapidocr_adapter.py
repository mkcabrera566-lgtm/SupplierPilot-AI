"""Offline RapidOCR adapter (ONNX Runtime CPU) with SHA-256 model integrity check (ADR-005)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from app.modules.documents.ports.parser import PageOcrBox, PageOcrResult

MODEL_VERSION = "rapidocr-onnxruntime-1.4.4-ppocrv4-cpu"

PINNED_MODEL_SHA256: dict[str, str] = {
    "ch_PP-OCRv4_det_infer.onnx": "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9",
    "ch_PP-OCRv4_rec_infer.onnx": "48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b",
    "ch_ppocr_mobile_v2.0_cls_infer.onnx": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
}


class OfflineOCRAssetError(RuntimeError):
    """Raised when offline OCR models are missing or fail SHA-256 verification."""


def _default_models_dir() -> Path:
    override = os.environ.get("RAPIDOCR_MODELS_DIR", "").strip()
    if override:
        return Path(override)
    import rapidocr_onnxruntime

    return Path(rapidocr_onnxruntime.__file__).resolve().parent / "models"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class OfflineRapidOCRAdapter:
    """Air-gapped CPU RapidOCR engine with strict SHA-256 verification & bounded ONNX threads."""

    def __init__(
        self,
        *,
        models_dir: Path | None = None,
        expected_hashes: dict[str, str] | None = None,
        intra_op_num_threads: int = 2,
        inter_op_num_threads: int = 1,
    ) -> None:
        self._models_dir = models_dir or _default_models_dir()
        self._expected_hashes = expected_hashes if expected_hashes is not None else PINNED_MODEL_SHA256
        self._intra_threads = max(1, int(os.environ.get("ORT_INTRA_OP_NUM_THREADS", intra_op_num_threads)))
        self._inter_threads = max(1, int(os.environ.get("ORT_INTER_OP_NUM_THREADS", inter_op_num_threads)))
        self._engine = None

    @property
    def model_version(self) -> str:
        return MODEL_VERSION

    def verify_offline_assets(self) -> dict[str, str]:
        """Verify all pinned ONNX model files exist locally and match exact SHA-256 digests."""
        verified: dict[str, str] = {}
        for filename, expected_sha in self._expected_hashes.items():
            model_path = self._models_dir / filename
            if not model_path.is_file():
                raise OfflineOCRAssetError(
                    f"Offline RapidOCR model missing: {model_path} (no network downloads allowed)"
                )
            actual_sha = _sha256_file(model_path)
            if actual_sha != expected_sha:
                raise OfflineOCRAssetError(
                    f"Offline RapidOCR model checksum mismatch for {filename}: "
                    f"expected {expected_sha[:16]}..., got {actual_sha[:16]}..."
                )
            verified[filename] = actual_sha
        return verified

    def _get_engine(self):
        if self._engine is None:
            self.verify_offline_assets()
            from rapidocr_onnxruntime import RapidOCR

            self._engine = RapidOCR(
                det_model_path=str(self._models_dir / "ch_PP-OCRv4_det_infer.onnx"),
                rec_model_path=str(self._models_dir / "ch_PP-OCRv4_rec_infer.onnx"),
                cls_model_path=str(self._models_dir / "ch_ppocr_mobile_v2.0_cls_infer.onnx"),
                intra_op_num_threads=self._intra_threads,
                inter_op_num_threads=self._inter_threads,
            )
        return self._engine

    def recognize_image(self, image_bytes: bytes) -> PageOcrResult:
        engine = self._get_engine()
        result, _ = engine(image_bytes)
        boxes: list[PageOcrBox] = []
        if result:
            for item in result:
                polygon_raw, text_val, score = item[0], item[1], item[2]
                poly = [(float(pt[0]), float(pt[1])) for pt in polygon_raw]
                conf = max(0.0, min(1.0, float(score)))
                boxes.append(
                    PageOcrBox(
                        text=str(text_val),
                        confidence=conf,
                        polygon_px=poly,
                    )
                )
        return PageOcrResult(model_version=self.model_version, boxes=boxes)
