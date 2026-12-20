"""Fetch pinned public research weights, check digests, load DINOv3 in Transformers."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

TIMM = "https://huggingface.co/timm/vit_base_patch16_dinov3.lvd1689m/resolve/c6a5fb7d12bbd3cf3b0079253141c3332aaed7da/"
ONNX = "https://huggingface.co/onnx-community/dinov3-vitb16-pretrain-lvd1689m-ONNX/resolve/d704d636f7b114347fd2a9d6fecac5e1ef464db3/"
DEPTH = "https://huggingface.co/depth-anything/Depth-Anything-V2-Small-hf/resolve/5426e4f0f36572d16453bbda7a8389317b1bef99/"
ANYUP = "https://github.com/wimmerth/anyup/releases/download/checkpoint/anyup_paper.pth"
FILES = {
    "dino3_timm/model.safetensors": (
        TIMM + "model.safetensors",
        "1f9ed8a2378d65e24bb710ba522ac9fa7be4e036d7aefb4384ce022833926332",
    ),
    "dino3_onnx/config.json": (
        ONNX + "config.json",
        "6e377b24e5764abb284951a1bef8067c5c062c40963912b08d461f7c113a6b76",
    ),
    "dino3_onnx/preprocessor_config.json": (
        ONNX + "preprocessor_config.json",
        "960c41d1f3a7778b936365769a2d90550b318a6c0a53a0296957adacfe5e0dd7",
    ),
    "depth/config.json": (
        DEPTH + "config.json",
        "c56698d3643dde1f83ea2212759e6b31a22b8f827246a36dd007ee8a22b3ff75",
    ),
    "depth/model.safetensors": (
        DEPTH + "model.safetensors",
        "3152477ce0d8d6978d76b995120de97cb5b928701fd0f817769f59e249a16b70",
    ),
    "depth/preprocessor_config.json": (
        DEPTH + "preprocessor_config.json",
        "d41175c0d889477ca8fc67191e540faef14baf6275157b3fdecf78469e6bbf84",
    ),
    "anyup_paper.pth": (
        ANYUP,
        "9d035c0f27114a6f32bdd3d8ed93b6cd39dad4b8f8bf94e69fddbfbf022901b2",
    ),
}
REFERENCE = {
    "dino3_onnx/model.onnx": (
        ONNX + "onnx/model.onnx",
        "0d68aa8f33d21a5616a468239dbe80608abe53619a2663f05e269785eaceb746",
    ),
    "dino3_onnx/model.onnx_data": (
        ONNX + "onnx/model.onnx_data",
        "6f292af27497d258257d256bf5eee4151edb67d92f586196beaa182767060353",
    ),
}


def check(path: Path, expected: str) -> None:
    with path.open("rb") as source:
        digest = hashlib.sha256()
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch for {path}")


def prepare(root: Path, *, download=False, reference=False) -> None:
    """Fetch only missing files. Never overwrite a cache entry on mismatch."""
    for relative, (url, digest) in (FILES | (REFERENCE if reference else {})).items():
        target = root / relative
        if target.is_file():
            check(target, digest)
            continue
        if not download:
            raise FileNotFoundError(
                f"Missing {target}. Run dino_weights.py with --download."
            )
        print(f"Downloading {relative}", flush=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=target.parent, delete=False) as f:
            tmp = Path(f.name)
            try:
                with urlopen(url, timeout=120) as response:
                    for data in iter(lambda: response.read(1024 * 1024), b""):
                        f.write(data)
                f.close()
                check(tmp, digest)
                os.link(tmp, target)
            finally:
                tmp.unlink(missing_ok=True)


def load_dino(root: Path):
    """Map the public fused Q,K,V projections to DINOv3ViTModel for unmasked inference."""
    import torch
    from safetensors.torch import load_file
    from transformers import AutoConfig, AutoImageProcessor, AutoModel

    config_dir = root / "dino3_onnx"
    cfg = AutoConfig.from_pretrained(config_dir, local_files_only=True)
    model = AutoModel.from_config(cfg).eval()
    source = load_file(str(root / "dino3_timm/model.safetensors"))
    dest = {}
    replacements = {
        "cls_token": "embeddings.cls_token",
        "reg_token": "embeddings.register_tokens",
        "patch_embed.proj": "embeddings.patch_embeddings",
        "blocks.": "model.layer.",
        "attn.proj.": "attention.o_proj.",
        "gamma_1": "layer_scale1.lambda1",
        "gamma_2": "layer_scale2.lambda1",
        "mlp.fc1": "mlp.up_proj",
        "mlp.fc2": "mlp.down_proj",
    }
    for name, tensor in source.items():
        key = name
        for before, after in replacements.items():
            key = key.replace(before, after)
        if key.endswith(".attn.qkv.weight"):
            stem = key.removesuffix("attn.qkv.weight")
            for letter, part in zip("qkv", tensor.chunk(3, dim=0), strict=True):
                prefix = f"{stem}attention.{letter}_proj."
                dest[prefix + "weight"] = part
                if letter != "k":
                    # timm omits the zero Q/V biases. The Transformers key projection has no bias.
                    dest[prefix + "bias"] = torch.zeros_like(part[0])
        else:
            dest[key] = tensor
    # No patch is masked for EmbroiderAnything. This parameter is never selected.
    dest["embeddings.mask_token"] = torch.zeros_like(model.embeddings.mask_token)
    model.load_state_dict(dest, strict=True)
    return model, AutoImageProcessor.from_pretrained(config_dir, local_files_only=True)


def compare(root: Path, photo: Path) -> None:
    """Check parameter values and the final patch representations independently."""
    import numpy as np
    import onnx
    import onnxruntime as ort
    import torch
    from PIL import Image

    model, proc = load_dino(root)
    path = root / "dino3_onnx" / "model.onnx"
    graph = onnx.load(path).graph
    arrays = {t.name: onnx.numpy_helper.to_array(t) for t in graph.initializer}
    matrices = {
        hashlib.sha256(v.T.tobytes()).digest(): v.T
        for v in arrays.values()
        if v.ndim == 2
    }
    count = 0
    for name, parameter in model.named_parameters():
        key = name.removeprefix("model.")
        val = parameter.detach().numpy()
        if key in arrays:
            np.testing.assert_array_equal(val, arrays[key])
        elif key == "embeddings.mask_token" or key.endswith(
            ("attention.q_proj.bias", "attention.v_proj.bias")
        ):
            np.testing.assert_equal(np.count_nonzero(val), 0)
            continue
        else:
            np.testing.assert_array_equal(
                val, matrices[hashlib.sha256(val.tobytes()).digest()]
            )
        count += 1
    np.testing.assert_equal(count, 186)
    print(f"Exact parameter tensors in both packages: {count}")
    del matrices, arrays, graph
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(
        str(path), sess_options=options, providers=["CPUExecutionProvider"]
    )
    with Image.open(photo) as img:
        rgb = img.convert("RGB")
    for size in [(224, 224), (448, 320), (1024, 736)]:
        x = proc(
            images=rgb.resize(size),
            return_tensors="pt",
            do_resize=False,
            do_center_crop=False,
        )["pixel_values"]
        with torch.inference_mode():
            out = model(pixel_values=x).last_hidden_state.cpu().numpy()
        ref = session.run(["last_hidden_state"], {"pixel_values": x.numpy()})[0]
        a, b = (
            v[0, 1 + model.config.num_register_tokens :, :].astype("float64")
            for v in (out, ref)
        )
        cosine = (a * b).sum(1) / np.linalg.norm(a, axis=1) / np.linalg.norm(b, axis=1)
        relative = np.linalg.norm(a - b) / np.linalg.norm(b)
        print(f"{size} min cosine {cosine.min():.12f}, relative L2 {relative:.9g}")
        if not (cosine.min() > 0.99999 and relative < 1e-4):
            raise ValueError(f"DINOv3 check failed at {size}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("weights", type=Path)
    parser.add_argument("--download", action="store_true")
    parser.add_argument(
        "--compare",
        type=Path,
        metavar="PHOTO",
        help="Verify against the independent ONNX FP32 graph",
    )
    args = parser.parse_args()
    prepare(args.weights, download=args.download, reference=args.compare is not None)
    print("SHA-256 checks passed")
    if args.compare:
        compare(args.weights, args.compare)
