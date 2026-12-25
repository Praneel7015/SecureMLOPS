"""Looks for changes that were made to a photo to fool a model.

The detector reads fine pixel patterns in sections of the original photo at full
resolution. It depends neither on the subject nor on the model that classifies the photo.
The README lists what it finds and what it misses.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from math import isfinite
from pathlib import Path
from typing import Any

import torch
import torch.nn.functional as F
from PIL import Image
from torch import nn
from torchvision.transforms.functional import pil_to_tensor

logger = logging.getLogger("secureml.adversarial")

FOLDER = Path(__file__).resolve().parent / "security_models"
WEIGHTS = "photo_detector.pth"
SETTINGS = "photo_detector.json"

FOUND = "The photo may have been altered to fool the model."
STICKER = "Part of the photo may have been altered to fool the model."
UNAVAILABLE = "Not checked for alterations: the detector is unavailable."
TOO_SMALL = "Not checked for alterations: the photo is too small."
PHOTO_REASONS = (FOUND, STICKER, UNAVAILABLE, TOO_SMALL)


def filters() -> torch.Tensor:
    """What is left of a pixel after predicting it from its neighbours."""
    k = torch.zeros(6, 5, 5)
    k[0, 2, 1:4] = torch.tensor([1.0, -2, 1]) / 2
    k[1, 1:4, 2] = torch.tensor([1.0, -2, 1]) / 2
    k[2, 1:4, 1:4] = torch.tensor([[-1.0, 2, -1], [2, -4, 2], [-1, 2, -1]]) / 4
    rows = [[-1.0, 2, -2, 2, -1], [2, -6, 8, -6, 2], [-2, 8, -12, 8, -2]]
    k[3] = torch.tensor([*rows, rows[1], rows[0]]) / 12
    k[4, 2, 2], k[4, 2, 3] = -1, 1
    k[5, 2, 2], k[5, 3, 2] = -1, 1
    return k[:, None]


def block(inputs: int, outputs: int) -> nn.Sequential:
    return nn.Sequential(
        nn.Conv2d(inputs, outputs, 3, padding=1, bias=False),
        nn.BatchNorm2d(outputs),
        nn.ReLU(),
        nn.Conv2d(outputs, outputs, 3, padding=1, groups=outputs, bias=False),
        nn.Conv2d(outputs, outputs, 1, bias=False),
        nn.BatchNorm2d(outputs),
        nn.ReLU(),
    )


class Detector(nn.Module):
    def __init__(self, width: int = 32) -> None:
        super().__init__()
        self.register_buffer("k", filters())
        self.net = nn.Sequential(
            block(18, width),
            nn.AvgPool2d(2),
            block(width, width * 2),
            nn.AvgPool2d(2),
            block(width * 2, width * 3),
            nn.AvgPool2d(2),
            block(width * 3, width * 4),
        )
        self.head = nn.Sequential(
            nn.Dropout(0.2), nn.Linear(width * 8, 64), nn.ReLU(), nn.Linear(64, 2)
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """Score sections with pixel values from 0 to 255. Higher is more suspicious.

        The first score is for changes all over a photo, the second for stickers.
        """
        n, c, h, w = x.shape
        left = F.conv2d(x.reshape(n * c, 1, h, w), self.k)
        left = left.reshape(n, c * 6, h - 4, w - 4).clamp(-12, 12) / 4
        z = self.net(left)
        return self.head(torch.cat([z.mean((2, 3)), z.amax((2, 3))], 1))


def sections(pixels: torch.Tensor, side: int, most: int) -> torch.Tensor:
    """Cover the photo evenly at full resolution, in at most `most` squares."""
    h, w = pixels.shape[1:]
    spots = [
        (int(y), int(x))
        for y in torch.linspace(0, h - side, max(1, round(h / side)))
        for x in torch.linspace(0, w - side, max(1, round(w / side)))
    ]
    if len(spots) > most:
        spots = [spots[int(i)] for i in torch.linspace(0, len(spots) - 1, most)]
    return torch.stack([pixels[:, y : y + side, x : x + side] for y, x in spots])


@lru_cache(maxsize=1)
def load(folder: Path) -> tuple[Detector, dict[str, float]]:
    settings = json.loads((folder / SETTINGS).read_text(encoding="utf-8"))
    limits = [settings["threshold"], settings["sticker_threshold"]]
    if not all(isinstance(v, float) and abs(v) < 100 for v in limits):
        raise ValueError("Invalid alarm level")
    if not (32 <= settings["side"] <= 512 and 1 <= settings["sections"] <= 256):
        raise ValueError("Invalid section settings")
    # Never load without weights_only: a crafted file could run code.
    state = torch.load(folder / WEIGHTS, map_location="cpu", weights_only=True)
    model = Detector()
    model.load_state_dict(state)
    return model.eval(), settings


def report(
    found: bool, *reasons: str, available: bool = True, **scores: float
) -> dict[str, Any]:
    return {
        "flag": found,
        "available": available,
        "reasons": list(reasons),
        **scores,
        # The pipelines still report these two older probes.
        "fgsm": {"confidence_drop": 0.0},
        "transform": {"unstable_transforms": [], "largest_conf_drop": 0.0},
    }


def is_adversarial(image_file: Any) -> dict[str, Any]:
    """Check the original photo. A smaller copy would lose the pattern."""
    try:
        model, settings = load(FOLDER)
        if hasattr(image_file, "seek"):
            image_file.seek(0)
        with Image.open(image_file) as image:
            photo = image.convert("RGB")
        side = settings["side"]
        if min(photo.size) < side:
            return report(False, TOO_SMALL, available=False)
        parts = sections(pil_to_tensor(photo), side, settings["sections"])
        with torch.inference_mode():
            scores = model(parts.float())
        everywhere, sticker = scores[:, 0].mean().item(), scores[:, 1].max().item()
        if not (isfinite(everywhere) and isfinite(sticker)):
            raise ValueError("Invalid score")
    except Exception as exc:
        # The app goes on without this check and says so.
        logger.warning("The photo check could not run: %s", type(exc).__name__)
        return report(False, UNAVAILABLE, available=False)
    reasons = []
    if everywhere > settings["threshold"]:
        reasons.append(FOUND)
    elif sticker > settings["sticker_threshold"]:
        reasons.append(STICKER)
    return report(
        bool(reasons),
        *reasons,
        score=round(everywhere, 3),
        sticker_score=round(sticker, 3),
    )
