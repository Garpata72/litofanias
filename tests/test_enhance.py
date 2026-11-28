import importlib

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from litofania import enhance, models


class FakeESRGAN:
    """Hace de Real-ESRGAN: amplía ×4 repitiendo píxeles, para comprobar el mosaico sin el modelo."""
    class _In:
        name = "input"

    def get_inputs(self):
        return [self._In()]

    def run(self, _, feeds):
        x = feeds["input"]
        return [x.repeat(4, axis=2).repeat(4, axis=3)]


def test_tiles_match_whole_image():
    rgb = (np.random.default_rng(1).random((70, 93, 3)) * 255).astype(np.uint8)
    out = enhance._esrgan_tiles(FakeESRGAN(), rgb, tile=32)
    assert out.shape == (280, 372, 3)
    assert np.array_equal(out, rgb.repeat(4, 0).repeat(4, 1))


def test_upscale_sizes(monkeypatch):
    monkeypatch.setattr(models, "session", lambda clave, gpu=True: (FakeESRGAN(), "CPUExecutionProvider"))
    img = Image.new("RGB", (50, 30), (120, 60, 30))
    for escala, size in ((1, (50, 30)), (2, (100, 60)), (4, (200, 120))):
        big, dev = enhance.upscale(img, escala)
        assert big.size == size and dev == "procesador"


def test_similarity_recovers_transform():
    a, t = 0.8 * np.exp(0.3j), 40 + 25j
    z = enhance.FFHQ_512[:, 0] + 1j * enhance.FFHQ_512[:, 1]
    w = a * z + t
    a2, t2 = enhance._similarity(enhance.FFHQ_512, np.stack([w.real, w.imag], 1))
    assert abs(a2 - a) < 1e-6 and abs(t2 - t) < 1e-4


def test_nms_keeps_best_of_overlapping():
    boxes = np.array([[0, 0, 10, 10], [1, 1, 11, 11], [50, 50, 60, 60]], np.float32)
    keep = enhance._nms(boxes, np.array([0.8, 0.9, 0.7]), 0.3)
    assert sorted(keep) == [1, 2]


def test_gray_detection():
    assert enhance._is_gray(Image.new("RGB", (10, 10), (90, 90, 90)))
    assert not enhance._is_gray(Image.new("RGB", (10, 10), (200, 90, 30)))


def test_needed_models():
    assert enhance.needed(2, True) == ["esrgan", "yunet", "gfpgan"]
    assert enhance.needed(0, True) == ["yunet", "gfpgan"]
    assert enhance.needed(1, False) == ["esrgan"]


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LITOFANIAS_DATOS", str(tmp_path / "datos"))
    monkeypatch.setattr(models, "MODELOS_DIR", tmp_path / "modelos")
    from app import main, storage
    importlib.reload(storage)
    importlib.reload(main)
    return TestClient(main.app)


def _upload(client):
    import io
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (100, 100, 100)).save(buf, format="PNG")
    return client.post("/api/imagenes", files={"archivo": ("foto.png", buf.getvalue(), "image/png")}).json()


def test_api_needs_models(client):
    meta = _upload(client)
    st = client.get("/api/mejorar/modelos").json()
    assert [m["clave"] for m in st["modelos"]] == ["esrgan", "gfpgan", "yunet"]
    assert not any(m["instalado"] for m in st["modelos"])
    r = client.post(f"/api/imagenes/{meta['id']}/mejorar", json={"escala": 2, "caras": True})
    assert r.status_code == 409 and "Descarga antes" in r.json()["detail"]
    assert client.post(f"/api/imagenes/{meta['id']}/mejorar", json={"escala": 0, "caras": False}).status_code == 400
    assert client.post("/api/imagenes/nada/mejorar", json={}).status_code == 404


def test_api_makes_a_copy(client, monkeypatch):
    monkeypatch.setattr(models, "installed", lambda clave: True)
    monkeypatch.setattr(models, "session", lambda clave, gpu=True: (FakeESRGAN(), "DmlExecutionProvider"))
    meta = _upload(client)
    r = client.post(f"/api/imagenes/{meta['id']}/mejorar", json={"escala": 2, "caras": False})
    assert r.status_code == 200, r.text
    new = r.json()
    assert (new["ancho"], new["alto"]) == (80, 60)
    assert new["origen"] == meta["id"] and new["nombre"] == "foto (mejorada).png"
    assert new["dispositivo"] == "gráfica (DirectML)"
    ids = [m["id"] for m in client.get("/api/imagenes").json()]
    assert set(ids) == {meta["id"], new["id"]}
    assert client.get(f"/api/imagenes/{new['id']}/archivo").status_code == 200
