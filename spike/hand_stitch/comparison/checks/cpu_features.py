"""Memory-bounded CPU inference for the audit. Requires the pinned AnyUp and EmbroiderAnything checkouts."""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import MethodType

import numpy as np
import torch
from torch.nn import functional as F

from dino_weights import load_dino, prepare


class CPUInference(torch.overrides.TorchFunctionMode):
    """Translate explicit CUDA placements inside the original inference calls."""

    def __torch_function__(self, func, types, args=(), kwargs=None):
        options = kwargs or {}
        if func is torch.Tensor.cuda:
            return args[0].cpu()
        if (
            func is torch.Tensor.to
            and len(args) > 1
            and isinstance(args[1], str)
            and args[1] == "cuda"
        ):
            args = (args[0], "cpu", *args[2:])
        if isinstance(options.get("device"), str) and options["device"] == "cuda":
            options = {**options, "device": "cpu"}
        return func(*args, **options)


def _output(shape, directory):
    """Keep the large feature volume pageable on disk."""
    if shape[0] < 500:
        return torch.empty(shape, dtype=torch.float32)
    with tempfile.TemporaryFile(dir=directory) as stream:
        stream.truncate(int(np.prod(shape)) * 4)
        return torch.from_numpy(
            np.memmap(stream, dtype=np.float32, mode="r+", shape=shape)
        )


def _flatten(tensor):
    return tensor.reshape(1, -1, tensor.shape[-1])


def _windowed(module, q, k, v, **options):
    """Only read the original unmasked keys in each output tile."""
    from anyup.layers.attention.attention_masking import window2d

    if options.get("vis_attn") or q.shape[0] != 1:
        raise ValueError("Expected a single image and no attention visualization")
    q = module.conv2d(q)
    height, width = q.shape[-2:]
    channels, kh, kw = v.shape[1:]
    bounds = window2d((kh, kw), (height, width), module.window_ratio)
    q, k, v = (t.permute(0, 2, 3, 1) for t in (q, k, v))
    pad, rows, cols = module.audit_crop
    result = _output((rows, cols, channels), module.audit_scratch)
    for top in range(0, rows, 24):
        bottom = min(top + 24, rows)
        for left in range(0, cols, 40):
            right = min(left + 40, cols)
            tile = np.s_[pad + top : pad + bottom, pad + left : pad + right]
            boxes = bounds[tile].reshape(-1, 4)
            y0, _, x0, _ = boxes[0].tolist()
            _, y1, _, x1 = boxes[-1].tolist()
            y, x = torch.arange(y0, y1), torch.arange(x0, x1)
            outside_y = (y < boxes[:, 0:1]) | (y >= boxes[:, 1:2])
            outside_x = (x < boxes[:, 2:3]) | (x >= boxes[:, 3:4])
            excluded = (outside_y[:, :, None] | outside_x[:, None, :]).reshape(
                len(boxes), -1
            )
            values, _ = module.cross_attn(
                _flatten(q[(slice(None), *tile)]),
                _flatten(k[:, y0:y1, x0:x1]),
                _flatten(v[:, y0:y1, x0:x1]),
                mask=excluded,
            )
            values = values / (
                torch.linalg.vector_norm(values, dim=-1, keepdim=True) + 1e-8
            )
            result[top:bottom, left:right] = values.view(
                bottom - top, right - left, channels
            )
    return result


def _unify(module, tensor):
    """Keep the convolution halo on both sides of each strip."""
    batch, channels, height, width = tensor.shape
    pad = module.kernel_size // 2
    result = tensor.new_empty((batch, module.out_channels, height, width))
    for start in range(0, height, 5):
        lo = max(0, start - pad)
        hi = min(height, start + 5 + pad)
        conv = module._depthwise_conv(
            tensor[:, :, lo:hi, :], module.basis, module.kernel_size
        )
        center = conv.view(batch, module.out_channels, channels, hi - lo, width)[
            :, :, :, start - lo : start - lo + 5
        ]
        result[:, :, start : start + 5, :] = F.softmax(center, dim=1).mean(dim=2)
    return result


def _residual(module, tensor):
    """Use the full-image normalization, and bound the intermediate 1x1 convolution buffers."""
    batch, channels, h, w = tensor.shape
    block = module.block
    storage = _output((tensor.numel(),), module.audit_scratch)
    result = torch.as_strided(storage, tensor.shape, tensor.stride())
    for start, source in [(0, tensor), (3, result)]:
        norm, activation, conv = block[start : start + 3]
        if (
            conv.kernel_size != (1, 1)
            or conv.padding != (0, 0)
            or conv.stride != (1, 1)
            or conv.in_channels != conv.out_channels
            or not isinstance(activation, torch.nn.SiLU)
        ):
            raise ValueError("Unexpected AnyUp residual block layout")
        torch.ops.aten.native_group_norm.out(
            source,
            norm.weight,
            norm.bias,
            batch,
            channels,
            h * w,
            norm.num_groups,
            norm.eps,
            out0=result,
            out1=tensor.new_empty((batch, norm.num_groups)),
            out2=tensor.new_empty((batch, norm.num_groups)),
        )
        F.silu(result, inplace=True)
        for top in range(0, h, 48):
            rows = result[:, :, top : top + 48]
            rows.copy_(conv(rows))
    return result.add_(module.shortcut(tensor))


def _optimize(upsampler, scratch):
    from anyup.layers.convolutions import ResBlock

    for encoder in [
        upsampler.image_encoder,
        upsampler.key_encoder,
        upsampler.query_encoder,
    ]:
        for module in encoder:
            if isinstance(module, ResBlock):
                module.audit_scratch = scratch
                module.forward = MethodType(_residual, module)
    original = upsampler.rope.forward

    def rope(embedding, coordinates):
        for offset in range(0, embedding.shape[1], 32640):
            part = slice(offset, offset + 32640)
            embedding[:, part] = original(embedding[:, part], coordinates[:, part])
        return embedding

    def upsample(guide, features, out_size, vis_attn=False, q_chunk_size=None):
        # Pool keys before constructing the high-resolution query tensor.
        keys = F.adaptive_avg_pool2d(upsampler.key_encoder(guide), features.shape[-2:])
        encoded = upsampler.key_features_encoder(F.normalize(features, dim=1))
        keys = upsampler.aggregation(torch.cat([keys, encoded], dim=1))
        query = upsampler.query_encoder(guide)
        if tuple(out_size) != tuple(query.shape[-2:]):
            query = F.adaptive_avg_pool2d(query, out_size)
        return upsampler.cross_decode(
            query, keys, features, vis_attn=vis_attn, q_chunk_size=q_chunk_size
        )

    upsampler.rope.forward = rope
    upsampler.upsample = upsample
    for module in upsampler.modules():
        if isinstance(module, torch.nn.Conv2d) and module.padding == (0, 0):
            module.padding_mode = "zeros"
    unify = upsampler.key_features_encoder[0]
    unify.forward = MethodType(_unify, unify)
    decoder = upsampler.cross_decode
    decoder.audit_scratch = scratch
    decoder.forward = MethodType(_windowed, decoder)


def _features(image, shape, cfg):
    """Apply the authors' reflect padding and guide preprocessing before tiled decoding."""
    from embroidery import features, models

    height, width = image.shape[:2]
    ratio = max(shape) / max(height, width)
    pad = round(cfg.cells(features.FEATURE_PAD_MM))
    img_pad = round(pad / ratio)
    if not (0 < img_pad < min(height, width) and pad < min(shape)):
        raise ValueError("Image dimensions are too small for feature padding")
    padded = np.pad(
        image, ((img_pad, img_pad), (img_pad, img_pad), (0, 0)), mode="reflect"
    )
    with CPUInference():
        tokens = models.dino_tokens(
            padded, cfg.dino_res * max(padded.shape[:2]) / max(height, width)
        )
    net = models.anyup()
    net.cross_decode.audit_crop = (pad, *shape)
    guide = torch.as_tensor(image).permute(2, 0, 1)[None]
    size = (max(2, round(height * ratio)), max(2, round(width * ratio)))
    guide = F.interpolate(guide, size=size, mode="bilinear", align_corners=False)
    guide = F.pad(guide, (pad,) * 4, mode="reflect")
    mean = torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
    std = torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)
    feats = torch.as_tensor(tokens).permute(2, 0, 1)[None]
    with torch.inference_mode():
        return net(
            (guide - mean) / std,
            feats,
            output_size=(shape[0] + 2 * pad, shape[1] + 2 * pad),
            q_chunk_size=128,
        )


def install(weights: Path, scratch: Path, *, verify=False):
    """Configure the CPU backends in this process. No source files are edited."""
    from anyup.model import AnyUp
    from embroidery import features, models
    from embroidery.pipeline import Config
    from transformers import pipeline

    prepare(weights)
    net = AnyUp().eval()
    net.load_state_dict(
        torch.load(weights / "anyup_paper.pth", map_location="cpu", weights_only=True)
    )
    models._CACHE.update(dino=load_dino(weights), anyup=net)
    if verify:
        sample = np.random.default_rng(17).random((144, 211, 3), dtype=np.float32)
        cfg = Config(grid=123, dino_res=192)
        shape = (84, 123)
        with CPUInference():
            reference = features.features(sample, shape, cfg)
    _optimize(net, scratch)
    if verify:
        tiled = _features(sample, shape, cfg)
        torch.testing.assert_close(tiled, reference, atol=3e-6, rtol=2e-5)
        print("AnyUp max absolute error", float((tiled - reference).abs().max()))
    models._CACHE["depth"] = pipeline(
        "depth-estimation", model=str(weights / "depth"), device=-1
    )
    features.features = _features
    tensor = features.structure_tensor

    def strips(volume):
        parts = []
        for top in range(0, len(volume), 80):
            first = max(top - 16, 0)
            last = min(top + 80, len(volume))
            maps = tensor(volume[first : last + 16])
            parts.append([v[top - first : last - first] for v in maps])
        return tuple(np.concatenate(v) for v in zip(*parts, strict=True))

    features.structure_tensor = strips
