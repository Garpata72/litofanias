import importlib
import io

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from litofania import models, segment


class _Named:
    def __init__(self, name):
        self.name = name


class FakeEncoder:
    def get_inputs(self):
        return [_Named("pixel_values")]

    def run(self, _, feeds):
        assert feeds["pixel_values"].shape == (1, 3, 1024, 1024)
        return [np.zeros((1, 32, 256, 256), np.float32), np.zeros((1, 64, 128, 128), np.float32),
                np.zeros((1, 256, 64, 64), np.float32)]


class FakeDecoder:
    """Marca como motivo la mitad izquierda; la tercera máscara es la de más confianza."""
    calls = 0

    def run(self, _, feeds):
        FakeDecoder.calls += 1
        assert feeds["input_points"].shape[-1] == 2 and feeds["input_labels"].dtype == np.int64
        m = np.full((1, 1, 3, 256, 256), -10, np.float32)
        m[0, 0, :, :, :128] = 10
        return [np.array([[[0.1, 0.2, 0.9]]], np.float32), m, np.zeros((1, 1, 1), np.float32)]


@pytest.fixture()
def fake_sam(monkeypatch):
    enc, dec = FakeEncoder(), FakeDecoder()
    monkeypatch.setattr(models, "session", lambda clave, gpu=True, evict=True, archivo=None:
                        ((dec if archivo else enc), "CPUExecutionProvider"))
    segment._EMB.clear()


def test_mask_points_and_cache(fake_sam):
    img = Image.new("RGB", (300, 200))
    m, dev = segment.mask("k", img, [(0.2, 0.5, 1)])
    assert m.shape == (200, 300) and dev == "procesador"
    assert m[:, :140].mean() > 0.99 and m[:, 160:].mean() < 0.01
    segment.mask("k", img, [(0.2, 0.5, 1), (0.8, 0.5, 0)])
    assert list(segment._EMB) == ["k"]          # el codificador solo se ha usado una vez
    with pytest.raises(ValueError):
        segment.mask("k", img, [])


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LITOFANIAS_DATOS", str(tmp_path / "datos"))
    monkeypatch.setattr(models, "MODELOS_DIR", tmp_path / "modelos")
    from app import main, storage
    importlib.reload(storage)
    importlib.reload(main)
    return TestClient(main.app)


def _upload(client, w=120, h=120):
    buf = io.BytesIO()
    arr = np.tile(np.linspace(0, 255, w, dtype=np.uint8), (h, 1))
    Image.fromarray(arr).save(buf, format="PNG")
    return client.post("/api/imagenes", files={"archivo": ("foto.png", buf.getvalue(), "image/png")}).json()


def test_api_silhouette_and_relief(client, fake_sam, monkeypatch):
    meta = _upload(client)
    assert client.get(f"/api/siluetas/{meta['id']}").json() == {"puntos": [], "png": None}
    r = client.post(f"/api/siluetas/{meta['id']}", json={"puntos": [[0.2, 0.5, 1]]})
    assert r.status_code == 409                     # SAM sin descargar
    monkeypatch.setattr(models, "installed", lambda clave: clave == "sam2")
    r = client.post(f"/api/siluetas/{meta['id']}", json={"puntos": [[0.2, 0.5, 1]]})
    assert r.status_code == 200, r.text
    assert r.json()["cobertura"] == pytest.approx(0.5, abs=0.02)
    got = client.get(f"/api/siluetas/{meta['id']}").json()
    assert got["puntos"] == [[0.2, 0.5, 1]]
    assert client.get(got["png"]).status_code == 200

    body = {"imagen_id": meta["id"], "metodo": "sin-ia", "fondo": "silueta", "ancho": 30, "resolucion": 0.3}
    info = client.post("/api/bajorrelieves", json=body).json()
    assert info["nota"] == "fondo quitado con tu selección"

    assert client.delete(f"/api/siluetas/{meta['id']}").json()["ok"]
    info = client.post("/api/bajorrelieves", json=body).json()
    assert info["nota"].startswith("no hay silueta")
    assert client.get(f"/api/siluetas/{meta['id']}.png").status_code == 404


def test_models_listed(client):
    claves = [m["clave"] for m in client.get("/api/modelos").json()["modelos"]]
    assert "birefnet_full" in claves and "sam2" in claves
