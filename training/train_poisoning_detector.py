"""Train the image poisoning detector and save it as JSON.

python -m training.train_poisoning_detector DATASET PHOTOS [HELD_OUT_DATASET]

DATASET and HELD_OUT_DATASET hold class folders and a poisoning_report.json
list whose items have "image", "poisoned" and "poison_type". PHOTOS is a folder
of ordinary clean photos. Without them, the detector flags most real photos,
because it only learns what small images look like. Half of the examples get a
random synthetic trigger. Report the held-out numbers, never the training ones.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import torch
from PIL import Image, ImageDraw
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold, cross_val_predict
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

import Detection.poisoning as poisoning

# Share of clean training images that may be flagged.
FALSE_ALARMS = 0.01
PHOTO_SIZE = 160


def add_trigger(image: Image.Image, rng: np.random.Generator) -> Image.Image:
    """Paste one bright shape at a random edge, corner or center position."""
    image = image.copy()
    width, height = image.size
    size = int(min(width, height) * rng.uniform(0.15, 0.3))
    x, y = (int(rng.choice([0, (n - size) // 2, n - size])) for n in image.size)
    color = [255, rng.choice([0, 255]), rng.integers(0, 60)]
    fill = tuple(int(value) for value in rng.permutation(color))
    draw = ImageDraw.Draw(image)
    box = (x, y, x + size, y + size)
    shape = rng.integers(4)
    if shape == 0:
        draw.rectangle(box, fill=fill)
    elif shape == 1:
        draw.ellipse(box, fill=fill)
    elif shape == 2:
        draw.polygon([(x, y + size), (x + size, y + size), (x + size // 2, y)], fill=fill)
    else:
        draw.rectangle((x, y, min(width, x + 2 * size), y + max(1, size // 4)), fill=fill)
    return image


def features(images: list[Image.Image]) -> tuple[np.ndarray, np.ndarray]:
    """Return backbone embeddings and logits."""
    config = poisoning._load_config() or {}
    preprocess = poisoning._build_preprocess(config["input_size"])
    parts = [
        poisoning._extract_batch_features(
            torch.stack([preprocess(image) for image in images[i : i + 64]]),
            torch.device("cpu"),
            config,
        )
        for i in range(0, len(images), 64)
    ]
    logits, embeddings = zip(*parts, strict=True)
    return torch.cat(embeddings).numpy(), torch.cat(logits).numpy()


def read_report(root: Path) -> tuple[list[Image.Image], np.ndarray, np.ndarray]:
    """Return images, poison types and content hashes. Skip damaged files."""
    images, kinds, hashes = [], [], []
    for item in json.loads((root / "poisoning_report.json").read_text(encoding="utf-8")):
        path = root / item["image"]
        try:
            images.append(Image.open(path).convert("RGB"))
        except OSError:
            print(f"Skipped unreadable {item['image']}")
            continue
        kinds.append(item["poison_type"] if item["poisoned"] else "clean")
        hashes.append(hashlib.sha256(path.read_bytes()).hexdigest())
    return images, np.array(kinds), np.array(hashes)


def main(dataset: Path, photo_dir: Path, held_out: Path | None) -> None:
    rng = np.random.default_rng(0)
    images, kinds, hashes = read_report(dataset)
    poisoned = list(kinds != "clean")
    # An image and its triggered copy share a group, so folds never split them.
    groups = list(range(len(images)))
    for i in np.flatnonzero(kinds == "clean")[::3]:
        images.append(add_trigger(images[i], rng))
        poisoned.append(True)
        groups.append(int(i))
    for path in sorted(photo_dir.iterdir()):
        photo = Image.open(path).convert("RGB").resize((PHOTO_SIZE, PHOTO_SIZE))
        images += [photo, add_trigger(photo, rng)]
        poisoned += [False, True]
        groups += [groups[-1] + len(kinds)] * 2
    target = np.array(poisoned)

    embeddings, logits = features(images)
    scaler = StandardScaler().fit(embeddings)

    def table(values: np.ndarray, scores: np.ndarray) -> np.ndarray:
        scaled = torch.from_numpy(scaler.transform(values)).float()
        return poisoning._augment_features(scaled, torch.from_numpy(scores))

    model = make_pipeline(
        StandardScaler(),
        LogisticRegression(C=0.01, class_weight="balanced", max_iter=5000),
    )
    rows = table(embeddings, logits)
    scores = cross_val_predict(
        model, rows, target, groups=groups, cv=GroupKFold(4), method="predict_proba"
    )[:, 1]
    threshold = round(float(np.quantile(scores[~target], 1 - FALSE_ALARMS)), 4)

    model.fit(rows, target)
    inner, classifier = model[0], model[-1]
    # Fold the second scaling into the weights.
    weights = classifier.coef_[0] / inner.scale_
    bias = classifier.intercept_[0] - (weights * inner.mean_).sum()
    detector = {
        "format": 1,
        "mean": scaler.mean_.tolist(),
        "scale": scaler.scale_.tolist(),
        "weights": weights.tolist(),
        "bias": float(bias),
    }
    output = poisoning._MODELS_DIR / poisoning._DETECTOR_NAME
    output.write_text(json.dumps(detector) + "\n", encoding="utf-8")
    print(f"Saved {output.name}. Set threshold and sample_threshold to {threshold}.")

    if held_out:
        images, kinds, seen = read_report(held_out)
        flagged = model.predict_proba(table(*features(images)))[:, 1] >= threshold
        for kind in sorted(set(kinds)):
            mask = (kinds == kind) & ~np.isin(seen, hashes)
            print(f"  {kind}: flagged {flagged[mask].sum()} of {mask.sum()}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]) if len(sys.argv) > 3 else None)
