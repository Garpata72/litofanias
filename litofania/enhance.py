"""«Mejorar foto»: ampliar y limpiar con Real-ESRGAN y recuperar caras con GFPGAN, todo en local (ONNX).

- Real-ESRGAN x4plus amplía ×4 y de paso quita ruido y bloques de JPEG. Para ×2 o «solo limpiar» se amplía ×4 y se
  reduce con Lanczos al tamaño pedido. Va por mosaicos con solape, así cabe cualquier foto en la memoria.
- YuNet encuentra las caras (5 puntos: ojos, nariz y comisuras); cada cara se endereza a 512×512 como las de FFHQ,
  GFPGAN 1.4 la rehace y se pega de vuelta con un borde difuminado.

Solo necesita numpy, Pillow y onnxruntime (DirectML o CUDA si hay gráfica)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageFilter

from litofania import models

MAX_LADO = 8000          # lado largo máximo del resultado (una foto de 8000 px ya da 1,6 m a 0,2 mm/px)

# Puntos de FFHQ a 512 px (ojo izq., ojo dcho., nariz, boca izq., boca dcha.), los que espera GFPGAN.
FFHQ_512 = np.array([[0.37691676, 0.46864664], [0.62285697, 0.46912813], [0.50123859, 0.61331904],
                     [0.39308822, 0.72541100], [0.61150205, 0.72490465]], np.float32) * 512


@dataclass
class Resultado:
    imagen: Image.Image
    caras: int = 0
    segundos: float = 0.0
    dispositivo: str = "procesador"
    pasos: list[str] = field(default_factory=list)


# ───────── Ampliar / limpiar (Real-ESRGAN) ─────────

def _esrgan_tiles(s, rgb: np.ndarray, tile: int, pad: int = 16) -> np.ndarray:
    """Real-ESRGAN ×4 por mosaicos: cada trozo lleva `pad` px de margen que luego se descarta (evita costuras)."""
    h, w, _ = rgb.shape
    out = np.zeros((h * 4, w * 4, 3), np.float32)
    x = rgb.astype(np.float32) / 255.0
    name = s.get_inputs()[0].name
    for y0 in range(0, h, tile):
        for x0 in range(0, w, tile):
            y1, x1 = min(y0 + tile, h), min(x0 + tile, w)
            ya, xa = max(y0 - pad, 0), max(x0 - pad, 0)
            yb, xb = min(y1 + pad, h), min(x1 + pad, w)
            blk = np.ascontiguousarray(x[ya:yb, xa:xb].transpose(2, 0, 1)[None])
            r = s.run(None, {name: blk})[0][0].transpose(1, 2, 0)
            oy, ox = (y0 - ya) * 4, (x0 - xa) * 4
            out[y0 * 4:y1 * 4, x0 * 4:x1 * 4] = r[oy:oy + (y1 - y0) * 4, ox:ox + (x1 - x0) * 4]
    return (np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8)


def upscale(rgb: Image.Image, escala: int, gpu: bool = True) -> tuple[Image.Image, str]:
    """Amplía ×`escala` (1 = mismo tamaño, solo limpia). Devuelve (imagen, dispositivo)."""
    s, prov = models.session("esrgan", gpu)
    w, h = rgb.size
    tw, th = w * escala, h * escala
    k = min(1.0, MAX_LADO / max(tw, th))
    tw, th = max(1, round(tw * k)), max(1, round(th * k))
    src = rgb
    if max(w, h) > 2000 and max(w, h) * 4 > max(tw, th) * 2:
        # Foto ya grande: basta con ampliar el doble de lo pedido; no se calculan píxeles que luego se tiran.
        f = max(tw, th) / 2 / max(w, h)
        src = rgb.resize((max(1, round(w * f)), max(1, round(h * f))), Image.LANCZOS)
    tile = 384 if prov != "CPUExecutionProvider" else 192
    big = Image.fromarray(_esrgan_tiles(s, np.asarray(src.convert("RGB")), tile))
    if big.size != (tw, th):
        big = big.resize((tw, th), Image.LANCZOS)
    return big, models.DEVICE_NAMES.get(prov, prov)


# ───────── Caras (YuNet + GFPGAN) ─────────

def detect_faces(rgb: Image.Image, umbral: float = 0.7, gpu: bool = True) -> list[np.ndarray]:
    """Caras como matrices 5×2 de puntos (ojo izq., ojo dcho., nariz, boca izq., boca dcha.) en píxeles de `rgb`,
    de la más grande a la más pequeña. YuNet trabaja a 640×640: la foto se encoge y se rellena a ese cuadrado."""
    s, _ = models.session("yunet", gpu)
    w, h = rgb.size
    k = 640 / max(w, h)
    small = rgb.convert("RGB").resize((max(1, round(w * k)), max(1, round(h * k))), Image.BILINEAR)
    canvas = np.zeros((640, 640, 3), np.float32)
    a = np.asarray(small, np.float32)[..., ::-1]           # YuNet espera BGR de 0 a 255
    canvas[:a.shape[0], :a.shape[1]] = a
    outs = dict(zip([o.name for o in s.get_outputs()], s.run(None, {s.get_inputs()[0].name: canvas.transpose(2, 0, 1)[None]})))
    boxes, scores, kps = [], [], []
    for st in (8, 16, 32):
        n = 640 // st
        cls, obj = outs[f"cls_{st}"][0, :, 0], outs[f"obj_{st}"][0, :, 0]
        sc = np.sqrt(np.clip(cls, 0, 1) * np.clip(obj, 0, 1))
        idx = np.nonzero(sc >= umbral)[0]
        if not len(idx):
            continue
        r, c = (idx // n).astype(np.float32), (idx % n).astype(np.float32)
        b = outs[f"bbox_{st}"][0, idx]
        cx, cy = (c + b[:, 0]) * st, (r + b[:, 1]) * st
        bw, bh = np.exp(b[:, 2]) * st, np.exp(b[:, 3]) * st
        boxes.append(np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], 1))
        p = outs[f"kps_{st}"][0, idx].reshape(-1, 5, 2)
        kps.append(np.stack([(c[:, None] + p[..., 0]) * st, (r[:, None] + p[..., 1]) * st], -1))
        scores.append(sc[idx])
    if not boxes:
        return []
    boxes, scores, kps = np.concatenate(boxes), np.concatenate(scores), np.concatenate(kps)
    keep = _nms(boxes, scores, 0.3)
    keep.sort(key=lambda i: -(boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1]))
    return [kps[i] / k for i in keep]


def _nms(b: np.ndarray, s: np.ndarray, iou: float) -> list[int]:
    order, keep = list(np.argsort(-s)), []
    area = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    while order:
        i = order.pop(0)
        keep.append(int(i))
        rest = []
        for j in order:
            xx = max(0.0, min(b[i, 2], b[j, 2]) - max(b[i, 0], b[j, 0]))
            yy = max(0.0, min(b[i, 3], b[j, 3]) - max(b[i, 1], b[j, 1]))
            inter = xx * yy
            if inter / (area[i] + area[j] - inter + 1e-9) <= iou:
                rest.append(j)
        order = rest
    return keep


def _similarity(src: np.ndarray, dst: np.ndarray) -> tuple[complex, complex]:
    """Giro + escala + traslado (sin deformar) que lleva `src` a `dst`, como números complejos: z' = a·z + t."""
    zs, zd = src[:, 0] + 1j * src[:, 1], dst[:, 0] + 1j * dst[:, 1]
    ms, md = zs.mean(), zd.mean()
    a = np.sum(np.conj(zs - ms) * (zd - md)) / np.sum(np.abs(zs - ms) ** 2)
    return a, md - a * ms


def _affine(a: complex, t: complex) -> tuple:
    """Coeficientes de PIL (salida → entrada) para z_entrada = a·z_salida + t."""
    return (a.real, -a.imag, t.real, a.imag, a.real, t.imag)


_FEATHER = None


def _feather() -> Image.Image:
    """Máscara de 512×512 para pegar la cara: opaca en el centro y difuminada hacia los bordes."""
    global _FEATHER
    if _FEATHER is None:
        m = Image.new("L", (512, 512), 0)
        m.paste(255, (40, 40, 472, 472))
        _FEATHER = m.filter(ImageFilter.GaussianBlur(24))
    return _FEATHER


def restore_faces(rgb: Image.Image, faces: list[np.ndarray], fuerza: float = 0.8, gpu: bool = True,
                  min_ojos: float = 12.0) -> tuple[Image.Image, int]:
    """Rehace cada cara con GFPGAN y la mezcla con la original (`fuerza` 1 = solo la de la IA).
    Se saltan las caras con los ojos a menos de `min_ojos` px: son demasiado pequeñas para que mejoren."""
    s, _ = models.session("gfpgan", gpu)
    name = s.get_inputs()[0].name
    out = rgb.convert("RGB").copy()
    hechas = 0
    for kp in faces:
        if np.hypot(*(kp[1] - kp[0])) < min_ojos:
            continue
        a, t = _similarity(FFHQ_512, kp)                 # cara 512 → foto
        crop = out.transform((512, 512), Image.AFFINE, _affine(a, t), Image.BICUBIC)
        x = (np.asarray(crop, np.float32) / 255.0 - 0.5) / 0.5
        y = s.run(None, {name: x.transpose(2, 0, 1)[None]})[0][0].transpose(1, 2, 0)
        y = (np.clip(y, -1, 1) + 1) * 127.5
        y = y * fuerza + np.asarray(crop, np.float32) * (1 - fuerza)
        face = Image.fromarray((y + 0.5).astype(np.uint8))
        # Vuelta a la foto: solo el recuadro que ocupa la cara.
        corners = np.array([[0, 0], [512, 0], [512, 512], [0, 512]], np.float64)
        zc = a * (corners[:, 0] + 1j * corners[:, 1]) + t
        x0, y0 = int(max(0, np.floor(zc.real.min()))), int(max(0, np.floor(zc.imag.min())))
        x1, y1 = int(min(out.width, np.ceil(zc.real.max()))), int(min(out.height, np.ceil(zc.imag.max())))
        if x1 - x0 < 2 or y1 - y0 < 2:
            continue
        ai = 1 / a                                         # foto → cara
        ti = -t * ai + ai * (x0 + 1j * y0)
        coef = _affine(ai, ti)
        size = (x1 - x0, y1 - y0)
        patch = face.transform(size, Image.AFFINE, coef, Image.BICUBIC)
        mask = _feather().transform(size, Image.AFFINE, coef, Image.BILINEAR)
        region = out.crop((x0, y0, x1, y1))
        out.paste(Image.composite(patch, region, mask), (x0, y0))
        hechas += 1
    return out, hechas


# ───────── Todo junto ─────────

def _is_gray(rgb: Image.Image) -> bool:
    a = np.asarray(rgb.resize((64, 64)), np.int16)
    return float(np.abs(a - a.mean(axis=2, keepdims=True)).mean()) < 2.0


def needed(escala: int, caras: bool) -> list[str]:
    """Modelos que hacen falta para esta mejora."""
    return (["esrgan"] if escala else []) + (["yunet", "gfpgan"] if caras else [])


def enhance(img: Image.Image, escala: int = 2, caras: bool = True, fuerza: float = 0.7, gpu: bool = True) -> Resultado:
    """`escala`: 0 = no tocar el tamaño ni limpiar, 1 = solo limpiar, 2 o 4 = ampliar. Conserva la transparencia."""
    t0 = time.perf_counter()
    alpha = img.getchannel("A") if img.mode in ("RGBA", "LA") else None
    rgb = img.convert("RGB")
    gris = _is_gray(rgb)
    res = Resultado(rgb)
    if escala:
        res.imagen, res.dispositivo = upscale(rgb, escala, gpu)
        res.pasos.append("limpiada" if escala == 1 else f"ampliada ×{escala}")
    if caras:
        faces = detect_faces(res.imagen, gpu=gpu)
        res.imagen, res.caras = restore_faces(res.imagen, faces, fuerza, gpu)
        if not escala:
            res.dispositivo = models.DEVICE_NAMES.get(models.session("gfpgan", gpu)[1], "procesador")
        res.pasos.append(f"{res.caras} cara{'s' if res.caras != 1 else ''} recuperada{'s' if res.caras != 1 else ''}")
    if gris:                                           # la IA tiñe un poco las fotos en blanco y negro
        res.imagen = res.imagen.convert("L").convert("RGB")
    if alpha is not None:
        res.imagen = res.imagen.copy()
        res.imagen.putalpha(alpha.resize(res.imagen.size, Image.LANCZOS))
    res.segundos = time.perf_counter() - t0
    return res
