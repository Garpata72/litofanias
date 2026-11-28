"""Marigold v1.1 (profundidad por difusión) como proceso aparte: la app lo lanza con el Python de .venv-marigold.

    python marigold_worker.py foto.png salida.npy [--pasos 10] [--conjunto 3] [--resolucion 768]
    python marigold_worker.py --descargar            (solo baja el modelo, unos 2,6 GB)
    python marigold_worker.py --comprobar            (dice si PyTorch puede usar la gráfica)

Escribe un mapa float32 con 1 = lo más cercano a la cámara. Solo necesita torch, diffusers, numpy y Pillow."""
from __future__ import annotations

import argparse
import sys

import numpy as np

REPO = "prs-eth/marigold-depth-v1-1"


def gpu_ok() -> tuple[bool, str]:
    """¿Puede PyTorch calcular en la gráfica? Una RTX 50 con un PyTorch para CUDA 12.6 o anterior aparece como
    disponible pero falla al primer cálculo («no kernel image»): por eso se prueba una operación de verdad."""
    import torch
    if not torch.cuda.is_available():
        return False, f"PyTorch {torch.__version__} no ve ninguna gráfica NVIDIA"
    name = torch.cuda.get_device_name(0)
    try:
        (torch.ones(8, device="cuda") * 2).sum().item()
    except Exception as e:  # noqa: BLE001
        return False, (f"{name}: PyTorch {torch.__version__} (CUDA {torch.version.cuda}) no tiene código para esta "
                       f"gráfica ({type(e).__name__}). Borra .venv-marigold y ejecuta instalar_marigold.bat otra vez.")
    major, minor = torch.cuda.get_device_capability(0)
    vram = torch.cuda.get_device_properties(0).total_memory / 2**30
    return True, f"{name} · {vram:.0f} GB · sm_{major}{minor} · PyTorch {torch.__version__} (CUDA {torch.version.cuda})"


def load(cpu: bool = False):
    import torch
    from diffusers import MarigoldDepthPipeline
    dev = "cpu" if cpu or not gpu_ok()[0] else "cuda"
    dtype = torch.float16 if dev == "cuda" else torch.float32
    kw = {"variant": "fp16"} if dtype == torch.float16 else {}
    pipe = MarigoldDepthPipeline.from_pretrained(REPO, torch_dtype=dtype, **kw).to(dev)
    pipe.set_progress_bar_config(disable=True)
    return pipe, dev


def predict(pipe, img, steps: int = 10, ensemble: int = 3, res: int = 768) -> np.ndarray:
    """Mapa del tamaño de `img` con 1 = cerca (Marigold da 0 = cerca)."""
    import torch
    with torch.no_grad():
        out = pipe(img, num_inference_steps=steps, ensemble_size=ensemble, processing_resolution=res,
                   match_input_resolution=True, output_type="np")
    return 1.0 - np.asarray(out.prediction[0, ..., 0], dtype=np.float32)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("foto", nargs="?")
    ap.add_argument("salida", nargs="?")
    ap.add_argument("--pasos", type=int, default=10)
    ap.add_argument("--conjunto", type=int, default=3)
    ap.add_argument("--resolucion", type=int, default=768)
    ap.add_argument("--cpu", action="store_true")
    ap.add_argument("--descargar", action="store_true")
    ap.add_argument("--comprobar", action="store_true", help="solo dice si PyTorch puede usar la gráfica")
    a = ap.parse_args()
    if a.comprobar:
        ok, info = gpu_ok()
        print(("Gráfica lista: " if ok else "AVISO, Marigold irá por el procesador: ") + info)
        return 0
    pipe, dev = load(a.cpu)
    if a.descargar:
        print(f"Marigold listo ({dev}).")
        return 0
    from PIL import Image
    d = predict(pipe, Image.open(a.foto).convert("RGB"), a.pasos, a.conjunto, a.resolucion)
    np.save(a.salida, d)
    print(dev)
    return 0


if __name__ == "__main__":
    sys.exit(main())
