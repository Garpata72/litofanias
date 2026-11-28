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
BACKGROUND = ("auto", "si", "no", "silueta")


@dataclass
class ReliefParams:
    method: str = "large"          # da3l | da3 | large | small | sin-ia
    background: str = "auto"       # auto | si | no | silueta (la elegida con clics)
    silhouette: Path | None = None # PNG de la silueta elegida con clics (al tamaño de la foto enderezada)
    aspect: float = 1.0            # ancho / alto de la pieza
    rotate: int = 0
    zoom: float = 1.0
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


def background_model() -> str | None:
    """El mejor modelo de quitar el fondo que haya descargado."""
    if models.ort_available():
        for key in ("birefnet_full", "birefnet"):
            if models.installed(key):
                return key
    return None


def _crop(path: Path, p: ReliefParams) -> Image.Image:
    return _frame(ImageOps.exif_transpose(Image.open(path)).convert("RGB"), p)


def _frame(img: Image.Image, p: ReliefParams) -> Image.Image:
    """Giro y encuadre de la pieza a WORK_PX; vale para la foto y para su silueta."""
    if p.rotate in ROTATIONS:
        img = img.transpose(ROTATIONS[p.rotate])
    x, y, w, h = crop_window(img.width, img.height, p.aspect, max(p.zoom, 1.0), p.center)
    x = min(max(x, 0.0), img.width - w)
    y = min(max(y, 0.0), img.height - h)
    img = img.crop((round(x), round(y), round(x + w), round(y + h)))
    k = WORK_PX / max(img.size)
    return img.resize((max(8, round(img.width * k)), max(8, round(img.height * k))), Image.Resampling.LANCZOS)


def _key(path: Path, p: ReliefParams, *extra: str) -> str:
    st = path.stat()
    raw = "|".join([path.name, str(st.st_size), str(st.st_mtime_ns), str(p.rotate), f"{p.aspect:.4f}",
                    f"{max(p.zoom, 1.0):.3f}", f"{p.center[0]:.3f},{p.center[1]:.3f}", *extra])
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
    img = _crop(path, p)
    size = img.size
    gray = np.asarray(img.convert("L"), dtype=np.float32) / 255.0

    dev = {"device": "procesador"}

    def make_depth():
        d, dev["device"], _, _ = depth.estimate(method, img, gray, size)
        return d
    d = _cached(cache_dir / f"{_key(path, p, 'depth2', method)}.npy", make_depth)

    mask, note = None, ""
    bg = background_model()
    if p.background == "silueta":
        if p.silhouette is None or not p.silhouette.exists():
            note = "no hay silueta: márcala con clics en «Elegir con clics»"
        else:
            with Image.open(p.silhouette) as sil:
                full = sil.convert("L").resize(ImageOps.exif_transpose(Image.open(path)).size, Image.Resampling.BILINEAR)
            mask = np.asarray(_frame(full.convert("RGB"), p).convert("L").resize(size), np.float32) / 255.0
            note = "fondo quitado con tu selección"
    elif p.background != "no" and bg:
        def make_mask():
            s, _ = models.session(bg, True)
            return background.subject_mask(s, img, size)
        m = _cached(cache_dir / f"{_key(path, p, 'mask', bg)}.npy", make_mask)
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
    return ReliefMap(rel, d, mask, note, dev["device"], time.perf_counter() - t0)


def medal_params(shape: str, width: float, height: float, mm_per_px: float, base: float, relief: float,
                 rim: float, dish: float, tab: tuple[float, float] | None) -> MedalParams:
    return MedalParams(shape=shape, width_mm=width, height_mm=height, mm_per_px=mm_per_px, base_mm=base,
                       relief_mm=relief, rim_mm=rim, dish_mm=dish, tab=tab)
