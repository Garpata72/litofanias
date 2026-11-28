"""Bajorrelieve a partir de una foto: recorte, mapa de profundidad (IA local), fondo y medalla lista para imprimir.

El mapa de profundidad y la máscara del fondo se guardan en una caché para que cambiar el tamaño, el grosor o la
forma de la pieza sea instantáneo: solo cambiar el recorte, el giro o el método vuelve a llamar a la IA."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from litofania import background, depth, marigold, models
from litofania.basrelief import aislar, blur, compress, normalize, sharpen
from litofania.heightmap import ROTATIONS, crop_window
from litofania.medal import MedalParams

WORK_PX = 800          # resolución de trabajo validada: la compresión del gradiente depende de ella
BACKGROUND = ("auto", "si", "no")


@dataclass
class ReliefParams:
    method: str = "large"          # da3l | da3 | large | small | sin-ia
    background: str = "auto"       # auto | si | no
    aspect: float = 1.0            # ancho / alto de la pieza
    rotate: int = 0
    crop: tuple[float, float, float, float] | None = None   # recorte x, y, ancho, alto en fracciones (tras girar)
    zoom: float = 1.0              # <1: la foto queda más pequeña que la pieza y el resto es campo liso
    center: tuple[float, float] = (0.5, 0.5)
    compress: float = 4.0
    detail: float = 0.15
    volume: float = 0.4            # parte de la forma global (nariz, mejillas) que se conserva sin comprimir (0..1)
    sharpen: float = 0.3           # nitidez del relieve (0..1): realza el detalle fino que la IA suaviza


@dataclass
class ReliefMap:
    rel: np.ndarray                # relieve 0..1, fondo liso
    depth: np.ndarray              # profundidad 0..1 (sin comprimir)
    mask: np.ndarray | None        # máscara del motivo si se ha quitado el fondo
    note: str
    device: str
    seconds: float


def default_method() -> str:
    if marigold.available():
        return "marigold"
    if models.ort_available():
        for key in ("da3", "large", "small"):
            if models.installed(key):
                return key
    return "sin-ia"


ZOOM_MIN = 0.25
FEATHER = 0.02          # fracción del lado en la que el relieve baja hasta el campo liso en los bordes de la foto


def frame(img_w: float, img_h: float, p: ReliefParams) -> tuple[float, float, float, float]:
    """Ventana de la pieza sobre la foto (x, y, ancho, alto en píxeles). Donde la ventana cabe en la foto no se
    sale de ella; donde es mayor (zoom < 1) la foto queda entera dentro. Igual que window_ en relieve.js."""
    x, y, w, h = crop_window(img_w, img_h, p.aspect, max(p.zoom, ZOOM_MIN), p.center)
    x = min(max(x, 0.0), img_w - w) if w <= img_w else min(max(x, img_w - w), 0.0)
    y = min(max(y, 0.0), img_h - h) if h <= img_h else min(max(y, img_h - h), 0.0)
    return x, y, w, h


def _crop(path: Path, p: ReliefParams) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """La parte de la foto que cae en la pieza, a la resolución de trabajo, y el margen (izquierda, arriba,
    derecha, abajo, en píxeles de esa resolución) que queda liso alrededor cuando la foto no llena la pieza."""
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    if p.rotate in ROTATIONS:
        img = img.transpose(ROTATIONS[p.rotate])
    if p.crop is not None:      # el mismo recorte que la vista «Recortar» (como en la litofanía)
        cx, cy, cw, ch = p.crop
        box = (round(cx * img.width), round(cy * img.height), round((cx + cw) * img.width), round((cy + ch) * img.height))
        if box[2] - box[0] >= 2 and box[3] - box[1] >= 2:
            img = img.crop(box)
    # Mismo encuadre que dibuja la vista «Encuadre» del modo Bajorrelieve (relieve.js): si cambia uno, cambiar el otro.
    x, y, w, h = frame(img.width, img.height, p)
    x0, y0 = max(x, 0.0), max(y, 0.0)
    x1, y1 = min(x + w, img.width), min(y + h, img.height)
    img = img.crop((round(x0), round(y0), round(x1), round(y1)))
    k = WORK_PX / max(w, h)          # la pieza entera mide WORK_PX por el lado mayor
    out = img.resize((max(8, round(img.width * k)), max(8, round(img.height * k))), Image.Resampling.LANCZOS)
    W, H = max(8, round(w * k)), max(8, round(h * k))
    left, top = max(0, round((x0 - x) * k)), max(0, round((y0 - y) * k))
    return out, (left, top, max(0, W - left - out.width), max(0, H - top - out.height))


def _pad(a: np.ndarray, pad: tuple[int, int, int, int], fill=0.0, feather: bool = False) -> np.ndarray:
    """Coloca `a` en la pieza con el margen `pad`; con `feather` baja suavemente hasta `fill` en los bordes
    de la foto que quedan dentro de la pieza, para que no haya un escalón."""
    left, top, right, bottom = pad
    if not any(pad):
        return a
    if feather:
        rows, cols = a.shape
        f = max(2.0, FEATHER * max(rows + top + bottom, cols + left + right))
        def ramp(n, lo, hi):
            i = np.arange(n) + 0.5
            r = np.ones(n)
            if lo:
                r = np.minimum(r, i / f)
            if hi:
                r = np.minimum(r, (n - i) / f)
            return np.clip(r, 0.0, 1.0)
        a = fill + (a - fill) * ramp(rows, top, bottom)[:, None] * ramp(cols, left, right)[None, :]
    return np.pad(a, ((top, bottom), (left, right)), constant_values=fill)


def _key(path: Path, p: ReliefParams, *extra: str) -> str:
    st = path.stat()
    raw = "|".join([path.name, str(st.st_size), str(st.st_mtime_ns), str(p.rotate), str(p.crop), f"{p.aspect:.4f}",
                    f"{max(p.zoom, ZOOM_MIN):.3f}", f"{p.center[0]:.3f},{p.center[1]:.3f}", *extra])
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _cached(file: Path, make) -> np.ndarray:
    if file.exists():
        try:
            return np.load(file)
        except Exception:
            pass
    a = make()
    file.parent.mkdir(parents=True, exist_ok=True)
    np.save(file, a.astype(np.float32))
    return a


def compute(path: Path, p: ReliefParams, cache_dir: Path) -> ReliefMap:
    """Relieve 0..1 de la foto recortada a la proporción de la pieza."""
    import time
    t0 = time.perf_counter()
    method = p.method
    if method == "marigold":
        if not marigold.available():
            raise FileNotFoundError("Falta Marigold: ejecuta instalar_marigold.bat una vez o elige otro método")
    elif method != "sin-ia" and not (models.ort_available() and models.installed(method)):
        raise FileNotFoundError("Falta el modelo de profundidad: instálalo en el panel o elige «Sin IA»")
    img, pad = _crop(path, p)
    size = img.size
    gray = np.asarray(img.convert("L"), dtype=np.float32) / 255.0

    dev = {"device": "procesador"}

    def make_depth():
        d, dev["device"], _, _ = depth.estimate(method, img, gray, size)
        return d
    d = _cached(cache_dir / f"{_key(path, p, 'depth2', method)}.npy", make_depth)

    mask, note = None, ""
    if p.background != "no" and models.ort_available() and models.installed("birefnet"):
        def make_mask():
            s, _ = models.session("birefnet", False)      # en el procesador: en la gráfica compite con la profundidad
            return background.subject_mask(s, img, size)
        m = _cached(cache_dir / f"{_key(path, p, 'mask')}.npy", make_mask)
        ok, coverage, share = background.dominant(m)
        if p.background == "si" or ok:
            mask = m
            note = "fondo quitado"
        else:
            note = "sin motivo claro: se deja la foto entera"
    elif p.background == "si":
        note = "no se ha podido quitar el fondo: falta el modelo (BiRefNet)"

    rel = compress(d, depth_px=max(d.shape) / 8, alpha=p.compress, detail=p.detail, detail_src=gray)
    if p.volume > 0:      # devuelve parte del volumen que la compresión se come: la forma suave de la profundidad
        coarse = blur(d, max(d.shape) / 100)
        rel = normalize(rel + p.volume * normalize(coarse, 0.5, 99.5), 0.2, 99.8)
    rel = sharpen(rel, p.sharpen)
    if mask is not None:
        rel = aislar(rel, mask)
    if any(pad):      # zoom < 1: la foto no llena la pieza y alrededor queda el campo liso
        rel = _pad(rel, pad, 0.0, feather=True)
        d = _pad(d, pad, 0.0)
        mask = None if mask is None else _pad(mask.astype(np.float32), pad, 0.0) > 0.5
    return ReliefMap(rel, d, mask, note, dev["device"], time.perf_counter() - t0)


def medal_params(shape: str, width: float, height: float, mm_per_px: float, base: float, relief: float,
                 rim: float, dish: float, tab: tuple[float, float] | None) -> MedalParams:
    return MedalParams(shape=shape, width_mm=width, height_mm=height, mm_per_px=mm_per_px, base_mm=base,
                       relief_mm=relief, rim_mm=rim, dish_mm=dish, tab=tab)
