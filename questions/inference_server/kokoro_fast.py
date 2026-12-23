"""Exact launch/sync reductions for the Kokoro fp32 CUDA path.

Every change keeps the per-element float32 op sequence of the eager model, so
seeded output stays sample-identical (verified by tests/test_kokoro_fast_parity
and the offline gate in the rollout note).

- AdaIN style projections (fc(s), 1 + gamma) are cached per voicepack row.
- AdaIN affine + Snake / LeakyReLU run as one jiterator elementwise kernel
  that rounds each multiply/add separately (no FMA contraction), replacing
  3-7 full-tensor passes per norm.
- iSTFT windows and SineGen harmonic multipliers live on the device.
- Batch-1 full-length encoders skip all-False masked_fill and LSTM
  pack/sort/unpack (an H2D sync each).
"""
import logging
import os
import threading
import weakref
from collections import OrderedDict

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

logger = logging.getLogger(__name__)

# Jiterator (NVRTC) kernels: no nvcc/extension build needed at service start.
# __fmul_rn/__fadd_rn forbid FMA contraction so each op rounds exactly like the
# separate eager kernels; sinf is the same precise CUDA math routine torch.sin uses.
_SNAKE_SRC = """
template <typename T> T adain_snake(T n, T g1, T b, T a, T inv) {
  T x = __fadd_rn(__fmul_rn(g1, n), b);
  T s = sinf(__fmul_rn(a, x));
  return __fadd_rn(x, __fmul_rn(inv, __fmul_rn(s, s)));
}
"""
_LRELU_SRC = """
template <typename T> T adain_lrelu(T n, T g1, T b, T slope) {
  T x = __fadd_rn(__fmul_rn(g1, n), b);
  return x > T(0) ? x : __fmul_rn(x, slope);
}
"""


class _Ext:
    def __init__(self):
        from torch.cuda.jiterator import _create_jit_fn

        self._snake = _create_jit_fn(_SNAKE_SRC)
        self._lrelu = _create_jit_fn(_LRELU_SRC, slope=0.2)

    def adain_snake(self, n, g1, b, a, inv):
        return self._snake(n, g1, b, a, inv)

    def adain_lrelu(self, n, g1, b, slope):
        return self._lrelu(n, g1, b, slope=slope)


_ext = None
_ext_lock = threading.Lock()


def _load_ext():
    global _ext
    with _ext_lock:
        if _ext is None:
            ext = _Ext()
            x = torch.randn(1, 4, 8, device="cuda")
            c = torch.rand(1, 4, 1, device="cuda") + 0.5
            y = c * x + c
            if not torch.equal(ext.adain_snake(x, c, c, c, 1 / c), y + (1 / c) * (torch.sin(c * y) ** 2)):
                raise RuntimeError("adain_snake self-check mismatch")
            if not torch.equal(ext.adain_lrelu(x, c, c, 0.2), F.leaky_relu(y, 0.2)):
                raise RuntimeError("adain_lrelu self-check mismatch")
            _ext = ext
    return _ext


_tls = threading.local()
_STYLE_CACHE_KEYS = int(os.environ.get("KOKORO_STYLE_CACHE", "32"))
_style_cache = OrderedDict()
_style_lock = threading.Lock()


class style_scope:
    """Marks ref_s as a persistent voicepack row so AdaIN projections can be cached."""

    def __init__(self, voicepack, row):
        self.voicepack = voicepack
        self.key = (id(voicepack), row)

    def __enter__(self):
        self.prev = getattr(_tls, "entry", None)
        # Weak references: a reloaded model or voicepack must not hit through a reused id.
        with _style_lock:
            owner, entry = _style_cache.get(self.key, (None, None))
            if owner is None or owner() is not self.voicepack:
                entry = weakref.WeakKeyDictionary()
                _style_cache[self.key] = (weakref.ref(self.voicepack), entry)
            _style_cache.move_to_end(self.key)
            while len(_style_cache) > _STYLE_CACHE_KEYS:
                _style_cache.popitem(last=False)
        _tls.entry = entry
        return self

    def __exit__(self, *exc):
        _tls.entry = self.prev


def _style(adain, s):
    entry = getattr(_tls, "entry", None)
    if entry is not None:
        hit = entry.get(adain)
        if hit is not None:
            return hit
    h = adain.fc(s)
    h = h.view(h.size(0), h.size(1), 1)
    gamma, beta = torch.chunk(h, chunks=2, dim=1)
    out = (1 + gamma, beta)
    if entry is not None:
        entry[adain] = out
    return out


def _inorm(adain, x):
    n = adain.norm
    return F.instance_norm(x, n.running_mean, n.running_var, n.weight, n.bias, not n.track_running_stats or n.training, n.momentum if n.momentum is not None else 0.0, n.eps)


def _fusable(x, s):
    return x.is_cuda and x.dtype == torch.float32 and s.dtype == torch.float32 and x.dim() == 3 and x.size(0) == 1 and s.size(0) == 1 and not torch.is_autocast_enabled()


def _adain_snake(adain, x, s, a, inv):
    g1, b = _style(adain, s)
    return _ext.adain_snake(_inorm(adain, x), g1, b, a, inv)


def _adain_lrelu(adain, x, s, slope):
    g1, b = _style(adain, s)
    return _ext.adain_lrelu(_inorm(adain, x), g1, b, slope)


def _snake_params(block):
    cached = block.__dict__.get("_kf_snake")
    if cached is None:
        with torch.no_grad():
            cached = [
                [(a.detach(), 1 / a.detach()) for a in alphas]
                for alphas in (block.alpha1, block.alpha2)
            ]
        block.__dict__["_kf_snake"] = cached
    return cached


def _resblock1_forward(orig):
    def forward(self, x, s):
        if not _fusable(x, s):
            return orig(self, x, s)
        p1, p2 = _snake_params(self)
        for c1, c2, n1, n2, (a1, i1), (a2, i2) in zip(self.convs1, self.convs2, self.adain1, self.adain2, p1, p2):
            # One statement per step so each input is released before the next
            # full-size allocation (nesting kept the c1 output alive across c2).
            xt = _adain_snake(n1, x, s, a1, i1)
            xt = c1(xt)
            xt = _adain_snake(n2, xt, s, a2, i2)
            xt = c2(xt)
            x = xt + x
        return x

    return forward


def _adainresblk_residual(orig):
    def _residual(self, x, s):
        if not (_fusable(x, s) and isinstance(self.actv, nn.LeakyReLU) and not self.dropout.p):
            return orig(self, x, s)
        slope = float(self.actv.negative_slope)
        x = _adain_lrelu(self.norm1, x, s, slope)
        x = self.pool(x)
        x = self.conv1(x)
        x = _adain_lrelu(self.norm2, x, s, slope)
        return self.conv2(x)

    return _residual


def _stft_window(self, device):
    w = self.__dict__.get("_kf_window")
    if w is None or w.device != device:
        w = self.window.to(device)
        self.__dict__["_kf_window"] = w
    return w


def _stft_transform(self, input_data):
    t = torch.stft(input_data, self.filter_length, self.hop_length, self.win_length, window=_stft_window(self, input_data.device), return_complex=True)
    return torch.abs(t), torch.angle(t)


def _stft_inverse(self, magnitude, phase):
    out = torch.istft(magnitude * torch.exp(phase * 1j), self.filter_length, self.hop_length, self.win_length, window=_stft_window(self, magnitude.device))
    return out.unsqueeze(-2)


def _sinegen_forward(self, f0):
    mult = self.__dict__.get("_kf_mult")
    if mult is None or mult.device != f0.device:
        mult = torch.FloatTensor([[range(1, self.harmonic_num + 2)]]).to(f0.device)
        self.__dict__["_kf_mult"] = mult
    fn = torch.multiply(f0, mult)
    sine_waves = self._f02sine(fn) * self.sine_amp
    uv = self._f02uv(f0)
    noise_amp = uv * self.noise_std + (1 - uv) * self.sine_amp / 3
    noise = noise_amp * torch.randn_like(sine_waves)
    sine_waves = sine_waves * uv + noise
    return sine_waves, uv, noise


def _single_full(input_lengths, m):
    # Batch 1 at full length: the mask is all False and pack/sort/unpack is an
    # identity (bitwise-equal cuDNN output, verified T=3..512), minus an H2D sync.
    return m.size(0) == 1 and input_lengths.numel() == 1 and not input_lengths.is_cuda and int(input_lengths[0]) == m.shape[-1]


def _text_encoder_forward(orig):
    def forward(self, x, input_lengths, m):
        if not _single_full(input_lengths, m):
            return orig(self, x, input_lengths, m)
        x = self.embedding(x).transpose(1, 2)
        for c in self.cnn:
            x = c(x)
        x, _ = self.lstm(x.transpose(1, 2))
        return x.transpose(-1, -2).float()

    return forward


def _duration_encoder_forward(orig):
    from questions.inference_server.models import AdaLayerNorm

    def forward(self, x, style, text_lengths, m):
        if self.training or not _single_full(text_lengths, m):
            return orig(self, x, style, text_lengths, m)
        x = x.permute(2, 0, 1)
        s = style.expand(x.shape[0], x.shape[1], -1)
        x = torch.cat([x, s], axis=-1).transpose(0, 1).transpose(-1, -2)
        for block in self.lstms:
            if isinstance(block, AdaLayerNorm):
                x = block(x.transpose(-1, -2), style).transpose(-1, -2)
                x = torch.cat([x, s.permute(1, -1, 0)], axis=1)
            else:
                x, _ = block(x.transpose(-1, -2))
                x = x.transpose(-1, -2).float()
        return x.transpose(-1, -2)

    return forward


_originals = {}


def _targets():
    from questions.inference_server import istftnet, models

    return [
        (istftnet.AdaINResBlock1, "forward", lambda o: _resblock1_forward(o)),
        (istftnet.AdainResBlk1d, "_residual", lambda o: _adainresblk_residual(o)),
        (models.AdainResBlk1d, "_residual", lambda o: _adainresblk_residual(o)),
        (istftnet.TorchSTFT, "transform", lambda o: _stft_transform),
        (istftnet.TorchSTFT, "inverse", lambda o: _stft_inverse),
        (istftnet.SineGen, "forward", lambda o: _sinegen_forward),
        (models.TextEncoder, "forward", lambda o: _text_encoder_forward(o)),
        (models.DurationEncoder, "forward", lambda o: _duration_encoder_forward(o)),
    ]


def install():
    """Patch model classes in place; returns False (eager path kept) if the extension cannot load."""
    if _originals:
        return True
    if not torch.cuda.is_available():
        return False
    try:
        _load_ext()
    except Exception as exc:
        logger.warning("kokoro_fast: CUDA extension unavailable, keeping eager path: %s", exc)
        return False
    for cls, name, make in _targets():
        orig = cls.__dict__[name]
        _originals[(cls, name)] = orig
        setattr(cls, name, make(orig))
    return True


def uninstall():
    for (cls, name), orig in list(_originals.items()):
        setattr(cls, name, orig)
    _originals.clear()
    with _style_lock:
        _style_cache.clear()
