"""Prueba de «Mejorar foto» con tus fotos: tiempos en tu gráfica y resultado de cada opción.

    python prueba_mejorar.py foto1.jpg foto2.jpg ...        (o una carpeta con fotos)
    python prueba_mejorar.py --cpu fotos/                    (sin la gráfica, para comparar)

En Windows basta con arrastrar las fotos (o una carpeta) sobre probar_mejorar.bat.

Por cada foto deja en «resultados_mejorar/<foto>/» las copias mejoradas (×2 y ×4, con caras recuperadas) y una
hoja comparativa.png con un trozo de la original ampliada a lo bruto junto al mismo trozo mejorado. Los modelos se
descargan una sola vez a la carpeta «modelos» (comprobando su SHA-256); después todo funciona sin internet.
"""
from __future__ import annotations

import argparse
import sys
import time
import traceback
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from litofania import enhance, models  # noqa: E402

FOTOS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
OUT = BASE / "resultados_mejorar"


def fotos(args: list[str]) -> list[Path]:
    out = []
    for a in args:
        p = Path(a)
        out += sorted(q for q in p.iterdir() if q.suffix.lower() in FOTOS) if p.is_dir() else [p]
    return out


def hoja(orig: Image.Image, mejoradas: list[tuple[str, Image.Image]]) -> Image.Image:
    """Trozo central de 1/3 de la foto, a 600 px de ancho: original ampliada a lo bruto y cada mejora."""
    w, h = orig.size
    box = (w // 3, h // 3, 2 * w // 3, 2 * h // 3)
    side = 600
    th = round(side * (box[3] - box[1]) / max(1, box[2] - box[0]))
    cols = [("Original (ampliada sin IA)", orig.crop(box).resize((side, th), Image.NEAREST))]
    for name, im in mejoradas:
        k = im.width / w
        cols.append((name, im.crop(tuple(round(v * k) for v in box)).resize((side, th), Image.LANCZOS)))
    sheet = Image.new("RGB", (side * len(cols) + 10 * (len(cols) + 1), th + 50), (28, 28, 30))
    d = ImageDraw.Draw(sheet)
    for i, (name, im) in enumerate(cols):
        x = 10 + i * (side + 10)
        sheet.paste(im.convert("RGB"), (x, 40))
        d.text((x, 14), name, fill=(240, 200, 120))
    return sheet


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fotos", nargs="+")
    ap.add_argument("--cpu", action="store_true", help="no usar la gráfica")
    ap.add_argument("--fuerza", type=float, default=0.7, help="fuerza en caras (0,1 a 1)")
    a = ap.parse_args()

    for k in ("esrgan", "yunet", "gfpgan"):
        if not models.installed(k):
            print(f"Descargando {models.MODELOS[k].nombre} ({models.MODELOS[k].mb} MB), solo la primera vez...")
            models.install(k)
    gpu = not a.cpu
    print("Dispositivo:", models.DEVICE_NAMES.get(models.session("esrgan", gpu)[1], "?"))

    OUT.mkdir(exist_ok=True)
    errores = []
    for p in fotos(a.fotos):
        try:
            orig = ImageOps.exif_transpose(Image.open(p)).convert("RGB")
            dest = OUT / p.stem
            dest.mkdir(exist_ok=True)
            print(f"\n{p.name}: {orig.width} × {orig.height} px")
            hechas = []
            for escala in (2, 4):
                t = time.perf_counter()
                r = enhance.enhance(orig, escala, True, a.fuerza, gpu)
                r.imagen.save(dest / f"mejorada_x{escala}.png")
                print(f"  ×{escala}: {r.imagen.width} × {r.imagen.height} px, {r.caras} caras, "
                      f"{time.perf_counter() - t:.1f} s en {r.dispositivo}")
                hechas.append((f"×{escala} + caras ({r.segundos:.1f} s)", r.imagen))
            hoja(orig, hechas).save(dest / "comparativa.png")
        except Exception:  # noqa: BLE001  se sigue con la siguiente foto
            errores.append(f"{p}:\n{traceback.format_exc()}")
            print(f"  ERROR con {p.name} (detalles en resultados_mejorar/errores.txt)")
    if errores:
        (OUT / "errores.txt").write_text("\n\n".join(errores), encoding="utf-8")
    print(f"\nResultados en {OUT}")
    return 1 if errores else 0


if __name__ == "__main__":
    sys.exit(main())
