"""Elegir el motivo con clics: SAM 2.1 (Segment Anything) en ONNX, local y sin internet tras la descarga.

Cada clic dice «esto sí» o «esto no». El codificador de SAM mira la foto una sola vez (1-3 s) y se guarda en
memoria; cada clic después solo pasa por el decodificador, que tarda unas centésimas.
Los puntos van en fracciones (0..1) de la foto tal como se ve, ya enderezada con su EXIF y sin girar."""
from __future__ import annotations

import threading
from collections import OrderedDict

import numpy as np
from PIL import Image

from litofania import models

SIZE = 1024
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
DECODER = "sam2.1-base-plus/prompt_encoder_mask_decoder.onnx"
MAX_LADO = 2048          # lado largo de la silueta guardada

_EMB: OrderedDict[str, list[np.ndarray]] = OrderedDict()   # caché de las últimas fotos codificadas
_LOCK = threading.Lock()


def _embeddings(key: str, rgb: Image.Image, gpu: bool) -> tuple[list[np.ndarray], str]:
    enc, prov = models.session("sam2", gpu)
    with _LOCK:
        if key in _EMB:
            _EMB.move_to_end(key)
            return _EMB[key], prov
    x = np.asarray(rgb.convert("RGB").resize((SIZE, SIZE), Image.Resampling.BILINEAR), np.float32) / 255.0
    x = ((x - MEAN) / STD).transpose(2, 0, 1)[None].astype(np.float32)
    emb = enc.run(None, {enc.get_inputs()[0].name: x})
    with _LOCK:
        _EMB[key] = emb
        while len(_EMB) > 3:
            _EMB.popitem(last=False)
    return emb, prov


def mask(key: str, rgb: Image.Image, puntos: list[tuple[float, float, int]], gpu: bool = True) -> tuple[np.ndarray, str]:
    """Probabilidad 0..1 de motivo, al tamaño de `rgb` (sin pasar de MAX_LADO). `puntos`: (x, y, 1 = sí / 0 = no)."""
    if not puntos:
        raise ValueError("Marca al menos un punto")
    emb, prov = _embeddings(key, rgb, gpu)
    dec, _ = models.session("sam2", gpu, archivo=DECODER)
    pts = np.array([[[[x * SIZE, y * SIZE] for x, y, _ in puntos]]], np.float32)
    labels = np.array([[[1 if lab else 0 for _, _, lab in puntos]]], np.int64)
    feeds = {"input_points": pts, "input_labels": labels, "input_boxes": np.zeros((1, 0, 4), np.float32)}
    feeds.update({f"image_embeddings.{i}": e for i, e in enumerate(emb)})
    iou, masks, _ = dec.run(None, feeds)
    # Con un solo clic SAM duda entre parte, objeto y conjunto: se queda con el que más confía.
    # Con varios clics la primera salida es la que los tiene todos en cuenta.
    k = int(np.argmax(iou[0, 0])) if len(puntos) == 1 else 0
    logit = masks[0, 0, k].astype(np.float32)
    w, h = rgb.size
    f = min(1.0, MAX_LADO / max(w, h))
    size = (max(1, round(w * f)), max(1, round(h * f)))
    big = np.asarray(Image.fromarray(logit, mode="F").resize(size, Image.Resampling.BILINEAR))
    return 1.0 / (1.0 + np.exp(-np.clip(big, -30, 30))), models.DEVICE_NAMES.get(prov, prov)


def forget(key: str) -> None:
    with _LOCK:
        _EMB.pop(key, None)
