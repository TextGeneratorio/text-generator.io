import os
from pathlib import Path

import numpy as np
import pytest

torch = pytest.importorskip("torch")

ROOT = Path(__file__).resolve().parents[2]
MODEL = Path(os.environ.get("KOKORO_MODEL_PATH", ROOT / "models" / "kokoro-v0_19.pth"))
VOICES = MODEL.parent / "voices"

pytestmark = pytest.mark.skipif(
    not torch.cuda.is_available() or not MODEL.exists(), reason="needs CUDA and Kokoro weights"
)

TEXTS = [
    "Hey there! I'm glad you stopped by, how has your day been?",
    "Dr. Smith said it costs $12.99 at 10:30, not 11:15.",
    "Wait, what?! No way...",
    "The old lighthouse keeper climbed the spiral stairs every evening at dusk. " * 12,
]


def test_kernels_bitwise():
    from questions.inference_server import kokoro_fast as kf

    ext = kf._load_ext()
    g = torch.Generator(device="cuda").manual_seed(0)
    for c, length in ((256, 4096), (128, 30000), (1090, 300)):
        x = torch.randn(1, c, length, device="cuda", generator=g) * 3
        g1, b = (torch.randn(1, c, 1, device="cuda", generator=g) for _ in range(2))
        a = torch.rand(1, c, 1, device="cuda", generator=g) * 2 + 0.1
        y = g1 * x + b
        assert torch.equal(ext.adain_snake(x, g1, b, a, 1 / a), y + (1 / a) * (torch.sin(a * y) ** 2))
        assert torch.equal(ext.adain_lrelu(x, g1, b, 0.2), torch.nn.functional.leaky_relu(y, 0.2))


def test_model_sample_identical():
    from questions.inference_server import kokoro
    from questions.inference_server import kokoro_fast as kf
    from questions.inference_server.models import build_model

    if not kokoro._FAST:
        pytest.skip("kokoro_fast disabled")
    model = build_model(str(MODEL), "cuda")
    for voice in ("af_nicole", "af_bella"):
        pack = torch.load(VOICES / f"{voice}.pt", weights_only=True).to("cuda")
        for i, text in enumerate(TEXTS):
            outs = []
            for on in (False, True):
                kf.install() if on else kf.uninstall()
                torch.manual_seed(i)
                outs.append(kokoro.generate_full(model, text, pack, lang="a")[0])
            assert np.array_equal(outs[0], outs[1]), (voice, i)
    kf.install()
