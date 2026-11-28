"""API local de litofanías. Se sirve en 127.0.0.1 y no necesita internet."""
from __future__ import annotations

import io
import json
import math
import threading
import time
from functools import lru_cache
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field

from app import storage
from litofania.contours import prepare_mask
from litofania.collage import MAX_PHOTOS, Photo
from litofania.generate import generate, generate_sphere
from litofania.heightmap import FlatParams
from litofania import printing
from litofania import text as engraving
from litofania import accessories
from litofania import enhance, marigold, models, relief, segment
from litofania.basrelief import shade
from litofania.medal import MedalParams, build as medal_build
from litofania.shapes import _masked_flat
from litofania.shapes import SHAPES, Lamp, signed_volume
from litofania.threemf import read_stl, write_3mf
from litofania.stl import write_stl
from litofania.textures import Fill, flat_fill, prepare_texture

STATIC = Path(__file__).resolve().parent / "static"
MAX_UPLOAD = 40 * 1024 * 1024
PREVIEW_TRIANGLES = 700_000

app = FastAPI(title="Litofanías")
storage.ensure_dirs()
SERVER = None  # lo pone run.py para poder cerrar la app desde el botón de apagado


class CollageItem(BaseModel):
    """Una foto del collage con su propio giro, recorte y encuadre dentro de su celda."""
    imagen_id: str
    girar: Literal[0, 90, 180, 270] = 0
    recorte: tuple[float, float, float, float] | None = None
    zoom: float = Field(1.0, ge=0.2, le=8)
    centro_x: float = Field(0.5, ge=0, le=1)
    centro_y: float = Field(0.5, ge=0, le=1)


class LitoRequest(BaseModel):
    imagen_id: str
    forma: Literal["plana", "arco", "cilindro", "cono", "esfera", "cupula"] = "plana"
    ancho: float = Field(150.0, ge=20, le=400)      # plana y arco: ancho desarrollado
    angulo: float = Field(120.0, ge=30, le=300)     # arco
    contorno: Literal["rectangulo", "redondeado", "circulo", "ovalo", "corazon", "estrella", "poligono",
                      "propia"] = "rectangulo"      # plana
    mascara_id: str | None = None                   # plana con contorno «propia»
    puntas: int = Field(5, ge=3, le=20)             # estrella
    interior: float = Field(50.0, ge=20, le=90)     # estrella: hondura de los valles, % del radio de las puntas
    lados: int = Field(6, ge=3, le=12)              # polígono
    base_plana: float = Field(0.0, ge=0, le=40)     # corazón: % de la punta que se corta para apoyar plano
    colgar: bool = False                            # plana: pestaña con agujero arriba para colgarla
    colgar_ancho: float = Field(14.0, ge=8, le=40)
    colgar_agujero: float = Field(5.0, ge=2, le=30)
    collage: list[CollageItem] = Field(default_factory=list, max_length=MAX_PHOTOS)   # varias fotos (2 o más)
    collage_filas: int = Field(1, ge=1, le=4)       # plana: filas del collage
    separacion: float = Field(2.0, ge=0, le=20)     # borde entre las fotos del collage
    zoom: float = Field(1.0, ge=0.2, le=8)            # plana: encuadre de la foto dentro de la pieza
    centro_x: float = Field(0.5, ge=0, le=1)
    centro_y: float = Field(0.5, ge=0, le=1)
    diametro: float = Field(80.0, ge=30, le=210)    # cilindro, esfera y cúpula: diámetro exterior; cono: el de abajo
    diametro_arriba: float = Field(60.0, ge=30, le=210)   # cono: diámetro exterior de arriba
    caras: int = Field(0, ge=0, le=8)                # cilindro: caja de 3 a 8 caras planas, una foto por cara (0 = redondo)
    ondas: int = Field(0, ge=0, le=24)              # cilindro y cono: ondas en la vuelta (0 = pared lisa)
    onda_mm: float = Field(2.0, ge=0.5, le=10)      # amplitud de las ondas
    agujero: float = Field(40.0, ge=10, le=200)     # esfera: diámetro de la abertura de abajo
    agujero_arriba: float = Field(0.0, ge=0, le=150)   # esfera y cúpula: agujero arriba (0 = cerrada)
    cuello: float = Field(0.0, ge=0, le=40)         # esfera: alto del cilindro de encaje bajo la abertura
    alto_grados: float = Field(0.0, ge=0, le=180)   # esfera y cúpula centradas: alto de la foto (0 = su proporción)
    ajuste: Literal["centrada", "panoramica", "relleno"] = "centrada"   # esfera y cúpula; «relleno» = sin foto
    relleno: Literal["liso", "luna", "textura"] = "liso"   # plana, esfera y cúpula: lo que no tapa la foto
    textura_id: str | None = None                   # relleno «textura»
    textura_mm: float = Field(40.0, ge=5, le=300)   # ancho de cada repetición de la textura
    textura_relieve: float = Field(1.0, ge=0, le=3)  # 1 = como la imagen; más, más marcado
    textura_invertir: bool = False
    textura_bn: bool = False                        # blanco y negro en vez de grises
    cobertura: float = Field(150.0, ge=40, le=360)  # esfera y cúpula centradas: grados de ancho de la foto
    min: float = Field(0.8, ge=0.4, le=3.0)
    max: float = Field(3.0, ge=1.0, le=8.0)
    resolucion: float = Field(0.2, ge=0.05, le=1.0)
    marco: float = Field(3.0, ge=0, le=20)
    voladizo: float = Field(0.0, ge=0, le=80)       # grados máx. de voladizo del relieve al imprimir de pie (0 = sin límite)
    brillo: float = Field(1.0, ge=0.2, le=3.0)
    contraste: float = Field(1.0, ge=0.2, le=3.0)
    gamma: float = Field(1.0, ge=0.2, le=3.0)
    invertir: bool = False
    girar: Literal[0, 90, 180, 270] = 0             # giro de la foto en el sentido del reloj
    recorte: tuple[float, float, float, float] | None = None   # x, y, ancho, alto en fracciones (tras girar)
    relieve: Literal["dentro", "fuera"] = "dentro"   # curvas: cara del relieve (la otra queda lisa)
    texto: str = Field("", max_length=60)           # texto grabado (vacío = sin texto)
    texto_mm: float = Field(8.0, ge=3, le=40)       # alto de las letras


@app.get("/api/salud")
def health() -> dict:
    return {"ok": True, "app": "litofanias"}


@app.post("/api/apagar")
def shutdown() -> dict:
    if SERVER is None:
        raise HTTPException(409, "La app no se ha arrancado con run.py")
    threading.Timer(0.3, lambda: setattr(SERVER, "should_exit", True)).start()
    return {"ok": True}


async def _read_image(archivo: UploadFile) -> tuple[bytes, Image.Image]:
    data = await archivo.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "La imagen supera los 40 MB")
    try:
        img = Image.open(io.BytesIO(data))
        img.verify()
        return data, Image.open(io.BytesIO(data))
    except (UnidentifiedImageError, OSError):
        raise HTTPException(400, "El archivo no es una imagen válida")


@app.post("/api/imagenes")
async def upload_image(archivo: UploadFile) -> dict:
    data, img = await _read_image(archivo)

    image_id = storage.new_id()
    ext = (img.format or "png").lower().replace("jpeg", "jpg")
    (storage.IMAGES / f"{image_id}.{ext}").write_bytes(data)
    meta = {
        "id": image_id,
        "nombre": archivo.filename or f"imagen.{ext}",
        "ancho": img.width,
        "alto": img.height,
        "creada": time.time(),
    }
    storage.save_meta(image_id, meta)
    return meta


@app.get("/api/imagenes")
def list_images() -> list[dict]:
    return storage.list_images()


@app.get("/api/imagenes/{image_id}/archivo")
def get_image(image_id: str) -> FileResponse:
    path = storage.image_path(image_id)
    if path is None:
        raise HTTPException(404, "Imagen no encontrada")
    return FileResponse(path)


@app.post("/api/mascaras")
async def upload_mask(archivo: UploadFile) -> dict:
    """Máscara propia para recortar la plana: una silueta (oscura sobre claro, clara sobre oscuro o PNG con transparencia)."""
    _, img = await _read_image(archivo)
    try:
        mask = prepare_mask(img)
    except ValueError as e:
        raise HTTPException(400, str(e))
    mask_id = storage.new_id()
    mask.save(storage.MASKS / f"{mask_id}.png")
    meta = {"id": mask_id, "nombre": archivo.filename or "mascara.png", "ancho": mask.width, "alto": mask.height,
            "creada": time.time()}
    storage.save_asset_meta(storage.MASKS, mask_id, meta)
    return meta


@app.get("/api/mascaras")
def list_masks() -> list[dict]:
    return storage.list_assets(storage.MASKS)


@app.get("/api/mascaras/{mask_id}/archivo")
def get_mask(mask_id: str) -> FileResponse:
    path = storage.mask_path(mask_id)
    if path is None:
        raise HTTPException(404, "Máscara no encontrada")
    return FileResponse(path, media_type="image/png")


@app.post("/api/texturas")
async def upload_texture(archivo: UploadFile) -> dict:
    """Textura propia para el relleno: se guarda en gris, con el contraste estirado y como mucho 1024 px."""
    _, img = await _read_image(archivo)
    tex = prepare_texture(img)
    tex_id = storage.new_id()
    tex.save(storage.TEXTURES / f"{tex_id}.png")
    meta = {"id": tex_id, "nombre": archivo.filename or "textura.png", "ancho": tex.width, "alto": tex.height,
            "creada": time.time()}
    storage.save_asset_meta(storage.TEXTURES, tex_id, meta)
    return meta


@app.get("/api/texturas")
def list_textures() -> list[dict]:
    return storage.list_assets(storage.TEXTURES)


@app.get("/api/texturas/{tex_id}/archivo")
def get_texture(tex_id: str) -> FileResponse:
    path = storage.asset_path(storage.TEXTURES, tex_id)
    if path is None:
        raise HTTPException(404, "Textura no encontrada")
    return FileResponse(path, media_type="image/png")


def _fill(req: "LitoRequest | FillQuery") -> Fill:
    if req.relleno != "textura":
        return Fill(req.relleno)
    path = storage.asset_path(storage.TEXTURES, req.textura_id or "")
    if path is None:
        raise HTTPException(422, "Elige o sube una textura para el relleno")
    return Fill("textura", str(path), req.textura_mm, req.textura_relieve, req.textura_invertir, req.textura_bn)


class FillQuery(BaseModel):
    relleno: Literal["liso", "luna", "textura"] = "luna"
    textura_id: str | None = None
    textura_mm: float = Field(40.0, ge=5, le=300)
    textura_relieve: float = Field(1.0, ge=0, le=3)
    textura_invertir: bool = False
    textura_bn: bool = False
    ancho: int = Field(400, ge=2, le=1000)          # píxeles de la vista previa
    alto: int = Field(300, ge=2, le=1000)
    mm_px: float = Field(0.4, gt=0, le=10)          # milímetros de pieza por píxel de la vista previa


@app.get("/api/relleno.png")
def fill_preview(q: Annotated[FillQuery, Query()]) -> Response:
    """Relleno para la vista previa de la plana: el mismo que lleva el STL, a la medida pedida."""
    return Response(_fill_png(_fill(q), q.ancho, q.alto, round(q.mm_px, 4)), media_type="image/png",
                    headers={"Cache-Control": "max-age=3600"})


@lru_cache(maxsize=16)
def _fill_png(fill: Fill, cols: int, rows: int, mm_px: float) -> bytes:
    buf = io.BytesIO()
    Image.fromarray((flat_fill(fill, rows, cols, mm_px) * 255).round().astype(np.uint8)).save(buf, format="PNG")
    return buf.getvalue()


def _crop(c: tuple[float, float, float, float] | None) -> tuple[float, float, float, float] | None:
    if c is None:
        return None
    x, y, w, h = c
    if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 - x + 1e-6 and 0 < h <= 1 - y + 1e-6):
        raise HTTPException(422, "El recorte de la foto no es válido")
    return None if (x, y, w, h) == (0, 0, 1, 1) else (x, y, w, h)


@app.post("/api/litofanias")
def make_lithophane(req: LitoRequest) -> dict:
    path = storage.image_path(req.imagen_id)
    if path is None:
        raise HTTPException(404, "Imagen no encontrada")
    if req.min >= req.max:
        raise HTTPException(422, "El grosor mínimo debe ser menor que el máximo")
    round_shape = req.forma in ("cilindro", "cono", "esfera", "cupula")
    widest = max(req.diametro, req.diametro_arriba) if req.forma == "cono" else req.diametro
    prism = req.forma == "cilindro" and req.caras > 0
    if req.caras in (1, 2):
        raise HTTPException(422, "Una caja necesita al menos 3 caras")
    if prism and req.ondas:
        raise HTTPException(422, "La caja de caras no lleva ondas")
    width = req.caras * req.ancho if prism else math.pi * widest if round_shape else req.ancho
    if not round_shape and width <= 2 * req.marco + 5:
        raise HTTPException(422, "El marco es demasiado ancho para ese tamaño")
    if prism and req.ancho <= 2 * req.max + 10:
        raise HTTPException(422, "Las caras son demasiado estrechas para ese grosor")
    if round_shape and not prism and req.diametro <= 2 * req.max + 10:
        raise HTTPException(422, "El diámetro es demasiado pequeño para ese grosor")
    if req.forma == "cono" and req.diametro_arriba <= 2 * req.max + 10:
        raise HTTPException(422, "El diámetro de arriba es demasiado pequeño para ese grosor")
    if req.forma in ("cilindro", "cono") and req.ondas and req.onda_mm * 4 >= min(req.diametro, req.diametro_arriba
                                                                                   if req.forma == "cono" else req.diametro) / 2:
        raise HTTPException(422, "Las ondas son demasiado grandes para ese diámetro")
    if req.forma in ("esfera", "cupula") and req.agujero_arriba and req.agujero_arriba >= req.diametro - 10:
        raise HTTPException(422, "El agujero de arriba debe ser al menos 10 mm menor que el diámetro")
    if req.forma == "esfera" and req.agujero >= req.diametro - 10:
        raise HTTPException(422, "La abertura debe ser al menos 10 mm menor que el diámetro")
    mask = None
    if req.forma == "plana" and req.contorno == "propia":
        mask = storage.mask_path(req.mascara_id or "")
        if mask is None:
            raise HTTPException(422, "Elige o sube una máscara para el contorno propio")

    if req.forma == "plana" and req.colgar and req.colgar_agujero > req.colgar_ancho - 4:
        raise HTTPException(422, "El agujero para colgar debe ser al menos 4 mm más estrecho que la pestaña")
    photos = []
    if len(req.collage) >= 2:
        for item in req.collage:
            ph = storage.image_path(item.imagen_id)
            if ph is None:
                raise HTTPException(404, "Una de las fotos del collage ya no existe")
            photos.append(Photo(str(ph), item.girar, _crop(item.recorte), item.zoom, (item.centro_x, item.centro_y)))

    if prism:   # una foto por cara: sin collage se repite la misma en todas
        if not photos:
            photos = [Photo(str(path), req.girar, _crop(req.recorte), req.zoom, (req.centro_x, req.centro_y))] * req.caras
        if len(photos) != req.caras:
            raise HTTPException(422, f"Pon una foto por cara: la caja tiene {req.caras} caras y el collage {len(photos)} fotos")

    uses_fill = req.forma == "plana" or (req.forma in ("esfera", "cupula") and req.ajuste != "panoramica")
    fill = _fill(req) if uses_fill else Fill()
    p = FlatParams(
        width_mm=width, min_mm=req.min, max_mm=req.max, mm_per_px=req.resolucion,
        border_mm=req.marco, brightness=req.brillo, contrast=req.contraste,
        gamma=req.gamma, invert=req.invertir, rotate=req.girar, crop=_crop(req.recorte),
        overhang_deg=req.voladizo,
    )
    name = f"{req.imagen_id}-{req.forma}"

    contour_opts = {"points": req.puntas, "inner": req.interior / 100, "sides": req.lados, "flat": req.base_plana / 100}
    tab = (req.colgar_ancho, req.colgar_agujero) if req.colgar and req.forma == "plana" else None
    lamp = None
    if req.forma in ("cilindro", "cono"):
        cone = req.forma == "cono"
        lamp = Lamp(req.diametro / 2 if cone else None, req.diametro_arriba / 2 if cone else None,
                    req.ondas, req.onda_mm if req.ondas else 0.0, req.caras if prism else 0)

    def build(out: Path, params: FlatParams):
        if req.forma in ("esfera", "cupula"):
            return generate_sphere(str(path), str(out), params, req.forma, req.diametro, req.agujero, req.ajuste, req.cobertura,
                                   fill, req.texto, req.texto_mm, req.relieve == "fuera", photos, req.separacion,
                                   req.alto_grados, req.agujero_arriba, req.cuello)
        return generate(str(path), str(out), params, req.forma, req.angulo, req.contorno,
                        str(mask) if mask else None, req.zoom, (req.centro_x, req.centro_y), fill,
                        req.texto, req.texto_mm, req.relieve == "fuera", contour_opts, tab, photos,
                        req.collage_filas, req.separacion, lamp)

    try:
        r = build(storage.MODELS / f"{name}.stl", p)
    except ValueError as e:   # el collage no cabe o el cono es demasiado bajo
        raise HTTPException(422, str(e))
    # Copia más ligera para el visor 3D: misma pieza con menos triángulos si la completa es muy grande.
    preview_res = max(p.mm_per_px, math.sqrt(4 * width * (r.height_mm or width) / PREVIEW_TRIANGLES))
    build(storage.MODELS / f"{name}-vista.stl", replace(p, mm_per_px=preview_res))

    size = (r.width_mm, r.height_mm, r.depth_mm)
    (storage.MODELS / f"{name}-ajustes.txt").write_text(
        printing.settings(req.forma, size, p.min_mm, p.max_mm, r.volume_mm3, req.voladizo,
                         req.caras if prism else 0), encoding="utf-8")
    # Lo que necesita la caja de luz o la base de esta pieza.
    (storage.MODELS / f"{name}.json").write_text(json.dumps({
        "forma": req.forma, "medidas_mm": size, "grosor_max": p.max_mm, "marco": req.marco,
        "radio_mm": r.radius_mm, "angulo": req.angulo, "agujero": req.agujero, "contorno": r.outline,
        "pestana_mm": r.tab_mm, "radio_arriba_mm": r.radius_top_mm, "ondas": lamp.waves if lamp else 0,
        "onda_mm": lamp.wave_mm if lamp else 0.0, "cuello": req.cuello if req.forma == "esfera" else 0.0,
        "pared_mm": _wall(r, p.max_mm), "caras": req.caras if prism else 0,
    }), encoding="utf-8")

    base = f"/api/litofanias/{req.imagen_id}/{req.forma}"
    return {
        "forma": req.forma,
        "stl": f"{base}.stl",
        "vista": f"{base}-vista.stl?v={time.time_ns()}",
        "medidas_mm": [round(r.width_mm, 1), round(r.height_mm, 1), round(r.depth_mm, 1)],
        "triangulos": r.triangles,
        "grosor_mm": [p.min_mm, p.max_mm],
        "radio_mm": r.radius_mm,
        "gramos": round(printing.grams(r.volume_mm3)),
        "caras": req.caras if prism else 0,
        "relieve_fuera": req.relieve == "fuera" and req.forma != "plana",
        "ajustes": f"{base}-ajustes.txt",
        "tresmf": f"{base}.3mf",
        "conico": {"pendiente": _slope(r), "ondas": lamp.waves, "onda_mm": lamp.wave_mm, "pared_mm": _wall(r, p.max_mm)}
        if lamp else None,
    }


def _wall(r, t_max: float) -> float:
    """Grosor horizontal de la pared en el canto: en el cono es algo mayor que el grosor máximo."""
    if r.radius_top_mm is None or not r.height_mm:
        return t_max
    dr = r.radius_mm - r.radius_top_mm
    return t_max * math.hypot(r.height_mm, dr) / r.height_mm


def _slope(r) -> float:
    """Cuánto cambia el radio por mm de altura (cono), para la vista a contraluz."""
    return 0.0 if r.radius_top_mm is None else (r.radius_top_mm - r.radius_mm) / r.height_mm


class AccessoryRequest(BaseModel):
    imagen_id: str
    forma: Literal["plana", "arco", "cilindro", "cono", "esfera", "cupula"]
    tipo: Literal["base", "casquillo"] = "base"    # cilindro y cono: base con luz o aro para el casquillo
    casquillo: float = Field(40.5, ge=20, le=60)    # diámetro del agujero del aro (E27 40,5; E14 29)
    fondo: float = Field(30.0, ge=10, le=80)        # caja de luz: fondo de la cámara para la luz
    montaje: Literal["marco", "ranura"] = "marco"   # caja de luz: marco frontal extraíble o ranura con marco fijo
    escritorio: bool = False                        # caja de luz con peana para ponerla de pie
    inclinacion: float = Field(10.0, ge=0, le=25)   # inclinación hacia atrás en la peana
    alto: float = Field(25.0, ge=12, le=60)         # bases: altura
    holgura: float = Field(0.4, ge=0.1, le=1.0)
    imanes: bool = False                            # caja de luz: marco sujeto por imanes en las esquinas
    iman_diametro: float = Field(10.0, ge=4, le=20)
    iman_grosor: float = Field(2.0, ge=1, le=6)
    holgura_marco: float = Field(accessories.FIT, ge=0.0, le=0.5)   # caja de luz: holgura por lado del marco extraíble
    pilas: bool = False                             # bases y peana: hueco para el portapilas
    pilas_largo: float = Field(accessories.BATTERY[0], ge=20, le=150)
    pilas_ancho: float = Field(accessories.BATTERY[1], ge=10, le=150)
    pilas_alto: float = Field(accessories.BATTERY[2], ge=5, le=40)
    vela: bool = False                              # bases y peana: aro que centra una vela LED
    vela_mm: float = Field(accessories.TEA_LIGHT, ge=20, le=80)


@app.post("/api/accesorios")
def make_accessory(req: AccessoryRequest) -> dict:
    """Caja de luz o base para la última litofanía generada con esta imagen y forma."""
    meta_path = storage.MODELS / f"{req.imagen_id}-{req.forma}.json"
    if not req.imagen_id.isalnum() or not meta_path.exists():
        raise HTTPException(404, "Genera primero la litofanía")
    m = json.loads(meta_path.read_text(encoding="utf-8"))
    w, h, _ = m["medidas_mm"]
    t, c = m["grosor_max"], req.holgura
    if req.forma == "plana" and m.get("pestana_mm"):
        raise HTTPException(422, "La pieza con pestaña para colgar no entra en la caja de luz: quítale la pestaña y vuelve a generarla")
    battery = (req.pilas_largo, req.pilas_ancho, req.pilas_alto) if req.pilas else None
    tea = req.vela_mm if req.vela else None
    waves = (m.get("ondas", 0), m.get("onda_mm", 0.0))
    wall = m.get("pared_mm", t)
    try:
        if req.forma == "plana":
            a = accessories.light_box(w, h, t, m["marco"], req.fondo, c, m.get("contorno"), req.escritorio, req.inclinacion, req.montaje, req.holgura_marco,
                                    (req.iman_diametro, req.iman_grosor) if req.imanes else None)
        elif req.forma == "arco":
            a = accessories.arc_base(m["radio_mm"], m["angulo"], t, req.alto, c)
        elif req.forma == "esfera":
            a = accessories.sphere_stand(m["agujero"], req.alto, c, t if m.get("cuello") else 0.0, battery, tea)
        elif req.tipo == "casquillo" and req.forma in ("cilindro", "cono"):
            if m.get("caras"):
                raise HTTPException(422, "La caja de caras no lleva aro para casquillo: usa la base con luz")
            top = m.get("radio_arriba_mm") or m["radio_mm"]
            a = accessories.socket_ring(top, wall, req.casquillo, c, *waves)
        else:
            a = accessories.round_base(m["radio_mm"], wall, req.alto, c, req.forma, *waves, battery, tea, m.get("caras", 0))
    except ValueError as e:
        raise HTTPException(422, str(e))
    name = f"{req.imagen_id}-{req.forma}"
    write_stl(str(storage.MODELS / f"{name}-accesorio.stl"), a.verts, a.faces)
    parts = a.parts or [(a.name, a.verts, a.faces)]
    np.savez(storage.MODELS / f"{name}-accesorio.npz", nombres=np.array([p[0] for p in parts]),
             **{f"v{i}": p[1] for i, p in enumerate(parts)}, **{f"f{i}": p[2] for i, p in enumerate(parts)})
    (storage.MODELS / f"{name}-accesorio-ajustes.txt").write_text(
        printing.accessory_settings(a.notes, a.size_mm, accessories_grams(a), req.forma == "plana",
                                    req.forma == "plana" and req.montaje == "ranura"), encoding="utf-8")
    base = f"/api/litofanias/{req.imagen_id}/{req.forma}"
    return {
        "nombre": {"caja": "Caja de luz", "base": "Base", "peana": "Peana", "aro": "Aro para el casquillo"}[a.name],
        "stl": f"{base}-accesorio.stl",
        "vista": f"{base}-accesorio.stl?v={time.time_ns()}",
        "medidas_mm": [round(v, 1) for v in a.size_mm],
        "triangulos": len(a.faces),
        "gramos": round(accessories_grams(a)),
        "ajustes": f"{base}-accesorio-ajustes.txt",
        "tresmf": f"{base}-accesorio.3mf",
        "piezas": len(parts),
    }


def accessories_grams(a) -> float:
    return printing.grams(signed_volume(a.verts, a.faces)) * printing.ACCESSORY_FILL


@app.post("/api/litofanias/plana")
def make_flat(req: LitoRequest) -> dict:
    return make_lithophane(req.model_copy(update={"forma": "plana"}))


def _model_path(image_id: str, shape: str, suffix: str = "") -> Path:
    path = storage.MODELS / f"{image_id}-{shape}{suffix}.stl"
    if not image_id.isalnum() or shape not in SHAPES or not path.exists():
        raise HTTPException(404, "Todavía no se ha generado esa litofanía")
    return path


@app.get("/api/litofanias/{image_id}/{shape}.stl")
def download_model(image_id: str, shape: str) -> FileResponse:
    if shape.endswith("-vista"):
        return FileResponse(_model_path(image_id, shape.removesuffix("-vista"), "-vista"), media_type="model/stl")
    meta = storage.get_meta(image_id) or {}
    name = Path(meta.get("nombre", image_id)).stem
    if shape.endswith("-accesorio"):
        shape = shape.removesuffix("-accesorio")
        return FileResponse(_model_path(image_id, shape, "-accesorio"), media_type="model/stl",
                            filename=f"accesorio-{shape}-{name}.stl")
    return FileResponse(_model_path(image_id, shape), media_type="model/stl", filename=f"litofania-{shape}-{name}.stl")


PART_NAMES = {"caja": "caja de luz", "base": "base", "peana": "peana", "marco": "marco frontal", "aro": "aro casquillo"}


def _accessory_parts(image_id: str, shape: str, name: str) -> list:
    path = storage.MODELS / f"{image_id}-{shape}-accesorio.npz"
    if not path.exists():   # accesorio de antes de que hubiera 3MF: una sola pieza
        return [(f"accesorio {name}", *read_stl(str(_model_path(image_id, shape, "-accesorio"))))]
    data = np.load(path)
    return [(f"{PART_NAMES.get(str(n), str(n))} {name}", data[f"v{i}"], data[f"f{i}"]) for i, n in enumerate(data["nombres"])]


@app.get("/api/litofanias/{image_id}/{shape}.3mf")
def download_3mf(image_id: str, shape: str) -> FileResponse:
    """3MF con cada pieza como un objeto aparte. El de la litofanía lleva también su caja o base si se ha
    generado después de ella, colocada al lado."""
    meta = storage.get_meta(image_id) or {}
    name = Path(meta.get("nombre", image_id)).stem
    if shape.endswith("-accesorio"):
        shape = shape.removesuffix("-accesorio")
        _model_path(image_id, shape, "-accesorio")
        objects = _accessory_parts(image_id, shape, name)
        out, filename = storage.MODELS / f"{image_id}-{shape}-accesorio.3mf", f"accesorio-{shape}-{name}.3mf"
    else:
        stl = _model_path(image_id, shape)
        verts, faces = read_stl(str(stl))
        objects = [(f"litofania {shape} {name}", verts, faces)]
        acc = storage.MODELS / f"{image_id}-{shape}-accesorio.npz"
        if acc.exists() and acc.stat().st_mtime >= stl.stat().st_mtime:
            x = verts[:, 0].max() + accessories.GAP
            for label, v, f in _accessory_parts(image_id, shape, name):
                v = v - v.min(axis=0) + (x, verts[:, 1].min(), 0)
                x = v[:, 0].max() + accessories.GAP
                objects.append((label, v, f))
        out, filename = storage.MODELS / f"{image_id}-{shape}.3mf", f"litofania-{shape}-{name}.3mf"
    write_3mf(str(out), objects)
    return FileResponse(out, media_type="model/3mf", filename=filename)


@app.get("/api/litofanias/{image_id}/{shape}-ajustes.txt")
def download_settings(image_id: str, shape: str) -> FileResponse:
    path = storage.MODELS / f"{image_id}-{shape}-ajustes.txt"
    if not image_id.isalnum() or shape.removesuffix("-accesorio") not in SHAPES or not path.exists():
        raise HTTPException(404, "Todavía no se ha generado esa litofanía")
    meta = storage.get_meta(image_id) or {}
    name = Path(meta.get("nombre", image_id)).stem
    return FileResponse(path, media_type="text/plain; charset=utf-8", filename=f"ajustes-{shape}-{name}.txt")



# ───────── Mejorar foto (ampliar, limpiar, caras) ─────────

class EnhanceRequest(BaseModel):
    escala: Literal[0, 1, 2, 4] = 2          # 0 = sin ampliar ni limpiar, 1 = solo limpiar
    caras: bool = True
    fuerza: float = Field(0.7, ge=0.1, le=1.0)
    gpu: bool = True


@app.get("/api/mejorar/modelos")
def enhance_models() -> dict:
    return {"ort": models.ort_available(), "modelos": [models.state(k) for k in ("esrgan", "gfpgan", "yunet")]}


_ENHANCE_LOCK = threading.Lock()


@app.post("/api/imagenes/{image_id}/mejorar")
def enhance_image(image_id: str, req: EnhanceRequest) -> dict:
    """Crea una copia mejorada de la imagen (la original no se toca) y devuelve su ficha."""
    path, meta = storage.image_path(image_id), storage.get_meta(image_id)
    if path is None or meta is None:
        raise HTTPException(404, "Imagen no encontrada")
    if not req.escala and not req.caras:
        raise HTTPException(400, "Elige ampliar, limpiar o recuperar caras")
    if not models.ort_available():
        raise HTTPException(409, "Falta onnxruntime: ejecuta iniciar.bat de nuevo para instalarlo")
    faltan = [models.MODELOS[k].nombre for k in enhance.needed(req.escala, req.caras) if not models.installed(k)]
    if faltan:
        raise HTTPException(409, "Descarga antes: " + ", ".join(faltan))
    with _ENHANCE_LOCK, Image.open(path) as img:
        img.load()
        try:
            r = enhance.enhance(img, req.escala, req.caras, req.fuerza, req.gpu)
        except MemoryError:
            raise HTTPException(507, "No hay memoria suficiente: prueba con ×2 o sin ampliar")
    new_id = storage.new_id()
    r.imagen.save(storage.IMAGES / f"{new_id}.png", optimize=False, compress_level=3)
    base = meta["nombre"].rsplit(".", 1)[0]
    nuevo = {"id": new_id, "nombre": f"{base} (mejorada).png", "ancho": r.imagen.width, "alto": r.imagen.height,
             "creada": time.time(), "origen": image_id, "mejora": r.pasos}
    storage.save_meta(new_id, nuevo)
    return {**nuevo, "segundos": round(r.segundos, 1), "dispositivo": r.dispositivo, "caras": r.caras}


# ───────── Elegir el motivo con clics (SAM 2.1) ─────────

class SilhouetteRequest(BaseModel):
    puntos: list[tuple[float, float, int]] = Field(min_length=1, max_length=40)   # x, y en 0..1; 1 = sí, 0 = no
    gpu: bool = True


def _silhouette_paths(image_id: str) -> tuple[Path, Path]:
    if not image_id.isalnum():
        raise HTTPException(404, "Imagen no encontrada")
    return storage.SILHOUETTES / f"{image_id}.png", storage.SILHOUETTES / f"{image_id}.json"


@app.get("/api/siluetas/{image_id}.png")
def get_silhouette_png(image_id: str) -> FileResponse:
    png, _ = _silhouette_paths(image_id)
    if not png.exists():
        raise HTTPException(404, "Todavía no hay silueta")
    return FileResponse(png, media_type="image/png")


@app.get("/api/siluetas/{image_id}")
def get_silhouette(image_id: str) -> dict:
    png, js = _silhouette_paths(image_id)
    if not png.exists() or not js.exists():
        return {"puntos": [], "png": None}
    return {"puntos": json.loads(js.read_text(encoding="utf-8")), "png": f"/api/siluetas/{image_id}.png?v={png.stat().st_mtime_ns}"}


@app.post("/api/siluetas/{image_id}")
def make_silhouette(image_id: str, req: SilhouetteRequest) -> dict:
    """Calcula la silueta del motivo a partir de los clics y la guarda (la usa el bajorrelieve con fondo «silueta»)."""
    path = storage.image_path(image_id)
    if path is None:
        raise HTTPException(404, "Imagen no encontrada")
    if not models.ort_available() or not models.installed("sam2"):
        raise HTTPException(409, "Descarga antes SAM 2.1 en el panel de Bajorrelieve (una sola vez)")
    with Image.open(path) as im:
        rgb = ImageOps.exif_transpose(im).convert("RGB")
    t0 = time.perf_counter()
    prob, device = segment.mask(f"{image_id}:{path.stat().st_mtime_ns}", rgb, req.puntos, req.gpu)
    png, js = _silhouette_paths(image_id)
    Image.fromarray((prob * 255 + 0.5).astype(np.uint8)).save(png)
    js.write_text(json.dumps(req.puntos), encoding="utf-8")
    return {"puntos": req.puntos, "png": f"/api/siluetas/{image_id}.png?v={png.stat().st_mtime_ns}",
            "cobertura": round(float((prob > 0.5).mean()), 3), "segundos": round(time.perf_counter() - t0, 2), "dispositivo": device}


@app.delete("/api/siluetas/{image_id}")
def delete_silhouette(image_id: str) -> dict:
    for p in _silhouette_paths(image_id):
        p.unlink(missing_ok=True)
    return {"ok": True}


# ───────── Bajorrelieves (monedas, medallones) ─────────

@app.get("/api/modelos")
def list_models() -> dict:
    return {"ort": models.ort_available(), "predeterminado": relief.default_method(),
            "marigold": marigold.available(),
            "modelos": [models.state(k) for k in ("large", "da3", "da3l", "small", "birefnet_full", "birefnet", "sam2")]}


@app.post("/api/modelos/{clave}/instalar")
def install_model(clave: str) -> dict:
    if clave not in models.MODELOS or clave == "depthpro":
        raise HTTPException(404, "Modelo desconocido")
    if not models.ort_available():
        raise HTTPException(409, "Falta onnxruntime: ejecuta iniciar.bat de nuevo para instalarlo")
    models.install_async(clave)
    return models.state(clave)


class ReliefRequest(BaseModel):
    imagen_id: str
    metodo: Literal["marigold", "large", "da3", "da3l", "small", "sin-ia"] = "da3"
    fondo: Literal["auto", "si", "no", "silueta"] = "auto"
    forma: Literal["circulo", "ovalo", "redondeado", "escudo"] = "circulo"
    ancho: float = Field(50.0, ge=20, le=200)
    alto: float = Field(50.0, ge=20, le=200)
    base: float = Field(2.0, ge=0.8, le=10)
    relieve: float = Field(1.6, ge=0.2, le=8)
    aro: float = Field(0.0, ge=0.0, le=8)
    campo: float = Field(0.0, ge=0, le=3)
    compresion: float = Field(4.0, ge=0, le=20)
    textura: float = Field(0.15, ge=0, le=1)
    nitidez: float = Field(0.3, ge=0, le=1)
    volumen: float = Field(0.4, ge=0, le=1)
    girar: int = 0
    zoom: float = Field(1.0, ge=1, le=6)
    centro_x: float = Field(0.5, ge=0, le=1)
    centro_y: float = Field(0.5, ge=0, le=1)
    colgar: bool = False
    colgar_ancho: float = Field(10.0, ge=6, le=30)
    colgar_agujero: float = Field(4.0, ge=1, le=20)
    resolucion: float = Field(0.1, ge=0.03, le=0.5)


def _relief_name(image_id: str) -> str:
    return f"{image_id}-relieve"


@app.post("/api/bajorrelieves")
def make_relief(req: ReliefRequest) -> dict:
    path = storage.image_path(req.imagen_id)
    if path is None:
        raise HTTPException(404, "Imagen no encontrada")
    if req.colgar and req.colgar_agujero > req.colgar_ancho - 2:
        raise HTTPException(422, "El agujero para colgar debe ser al menos 2 mm más estrecho que la pestaña")
    height = req.ancho if req.forma == "circulo" else req.alto
    if req.aro > 0 and min(req.ancho, height) <= 2 * req.aro + 6:
        raise HTTPException(422, "El aro es demasiado ancho para ese tamaño")
    try:
        rm = relief.compute(path, relief.ReliefParams(
            method=req.metodo, background=req.fondo, silhouette=storage.SILHOUETTES / f"{req.imagen_id}.png", aspect=req.ancho / height, rotate=req.girar, zoom=req.zoom,
            center=(req.centro_x, req.centro_y), compress=req.compresion, detail=req.textura, sharpen=req.nitidez, volume=req.volumen),
            storage.ROOT / "cache")
    except FileNotFoundError as e:
        raise HTTPException(409, str(e))
    except RuntimeError as e:      # Marigold ha fallado en su proceso aparte
        raise HTTPException(500, str(e))
    tab = (req.colgar_ancho, req.colgar_agujero) if req.colgar else None
    name = _relief_name(req.imagen_id)
    # Resolución final (sin pasar de unos 2 millones de triángulos) y copia ligera para el visor.
    res = max(req.resolucion, math.sqrt(4 * req.ancho * height / 2_000_000))
    prev = max(res, math.sqrt(4 * req.ancho * height / PREVIEW_TRIANGLES))
    base = dict(shape=req.forma, width_mm=req.ancho, height_mm=height, base_mm=req.base, relief_mm=req.relieve,
                rim_mm=req.aro, dish_mm=req.campo, tab=tab)
    for suffix, step in (("", res), ("-vista", prev)):
        t, mask, extra = medal_build(rm.rel, MedalParams(mm_per_px=step, **base))
        solid = _masked_flat(t, step, mask)
        write_stl(str(storage.MODELS / f"{name}{suffix}.stl"), solid.verts, solid.faces)
    size = (req.ancho, height + extra, float(t.max()))
    volume = signed_volume(solid.verts, solid.faces)
    (storage.MODELS / f"{name}-ajustes.txt").write_text(
        printing.relief_settings(req.forma, size, req.base, req.relieve, volume, tab is not None), encoding="utf-8")
    shown = np.where(mask, t, 0.0)
    Image.fromarray(np.dstack([shade(shown, prev), mask.astype(np.uint8) * 255]), "RGBA").save(storage.MODELS / f"{name}-vista.png")
    Image.fromarray((rm.depth * 255).astype(np.uint8)).save(storage.MODELS / f"{name}-profundidad.png")
    root = f"/api/bajorrelieves/{req.imagen_id}"
    return {
        "stl": f"{root}.stl", "vista": f"{root}-vista.stl?v={time.time_ns()}", "tresmf": f"{root}.3mf",
        "ajustes": f"{root}-ajustes.txt", "luz": f"{root}-vista.png?v={time.time_ns()}",
        "profundidad": f"{root}-profundidad.png?v={time.time_ns()}",
        "medidas_mm": [round(v, 1) for v in size], "gramos": round(printing.grams(volume) * 0.8),
        "nota": rm.note, "dispositivo": rm.device, "segundos": round(rm.seconds, 1),
        "triangulos": len(solid.faces),
    }



def _relief_file(image_id: str, tail: str) -> Path:
    path = storage.MODELS / f"{_relief_name(image_id)}{tail}"
    if not image_id.isalnum() or not path.exists():
        raise HTTPException(404, "Todavía no se ha generado ese bajorrelieve")
    return path


def _relief_title(image_id: str) -> str:
    return Path((storage.get_meta(image_id) or {}).get("nombre", image_id)).stem


@app.get("/api/bajorrelieves/{image_id}.stl")
def download_relief(image_id: str) -> FileResponse:
    if image_id.endswith("-vista"):     # la copia ligera del visor
        return FileResponse(_relief_file(image_id.removesuffix("-vista"), "-vista.stl"), media_type="model/stl")
    return FileResponse(_relief_file(image_id, ".stl"), media_type="model/stl", filename=f"bajorrelieve-{_relief_title(image_id)}.stl")


@app.get("/api/bajorrelieves/{image_id}.3mf")
def download_relief_3mf(image_id: str) -> FileResponse:
    verts, faces = read_stl(str(_relief_file(image_id, ".stl")))
    out = storage.MODELS / f"{_relief_name(image_id)}.3mf"
    write_3mf(str(out), [(f"bajorrelieve {_relief_title(image_id)}", verts, faces)])
    return FileResponse(out, media_type="model/3mf", filename=f"bajorrelieve-{_relief_title(image_id)}.3mf")


@app.get("/api/bajorrelieves/{image_id}-ajustes.txt")
def download_relief_settings(image_id: str) -> FileResponse:
    return FileResponse(_relief_file(image_id, "-ajustes.txt"), media_type="text/plain; charset=utf-8",
                        filename=f"ajustes-bajorrelieve-{_relief_title(image_id)}.txt")


@app.get("/api/bajorrelieves/{image_id}-vista.png")
def relief_light_png(image_id: str) -> FileResponse:
    return FileResponse(_relief_file(image_id, "-vista.png"), media_type="image/png")


@app.get("/api/bajorrelieves/{image_id}-profundidad.png")
def relief_depth_png(image_id: str) -> FileResponse:
    return FileResponse(_relief_file(image_id, "-profundidad.png"), media_type="image/png")


@app.get("/api/fuente.ttf")
def engraving_font() -> FileResponse:
    """La fuente del texto grabado, para que la vista previa use la misma letra que el STL."""
    return FileResponse(engraving.FONT, media_type="font/ttf")


# ───────── Plantillas: ajustes guardados con un nombre ─────────

@app.get("/api/plantillas")
def list_presets() -> list[dict]:
    return [{"nombre": k, "ajustes": v} for k, v in sorted(storage.load_presets().items(), key=lambda kv: kv[0].lower())]


@app.put("/api/plantillas/{nombre}")
def save_preset(nombre: str, ajustes: dict) -> dict:
    nombre = nombre.strip()
    if not nombre or len(nombre) > 40:
        raise HTTPException(422, "El nombre de la plantilla debe tener entre 1 y 40 caracteres")
    allowed = set(LitoRequest.model_fields) - {"imagen_id", "mascara_id", "collage"}
    clean = {k: v for k, v in ajustes.items() if k in allowed}
    presets = storage.load_presets()
    presets[nombre] = clean
    storage.save_presets(presets)
    return {"nombre": nombre, "ajustes": clean}


@app.delete("/api/plantillas/{nombre}")
def delete_preset(nombre: str) -> dict:
    presets = storage.load_presets()
    if presets.pop(nombre, None) is None:
        raise HTTPException(404, "No existe esa plantilla")
    storage.save_presets(presets)
    return {"ok": True}


@app.middleware("http")
async def no_cache(request, call_next):
    # Que el navegador vuelva a pedir la interfaz tras actualizar la app en vez de usar una copia vieja.
    response = await call_next(request)
    if not request.url.path.startswith("/api/") and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
