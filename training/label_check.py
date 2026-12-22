"""Find images whose label disagrees with the images that look most like them."""

from __future__ import annotations

from typing import Any

import numpy as np
from sklearn.metrics import cohen_kappa_score
from sklearn.neighbors import NearestNeighbors

NEIGHBORS = 15
# Suspect when at most this share of neighbors has the same label and one other
# label holds the rest.
AGREEMENT = 0.27
# Below this chance-corrected agreement, similar images say nothing about labels.
MINIMUM_KAPPA = 0.1


def find_label_suspects(
    embeddings: np.ndarray, labels: list[str]
) -> tuple[list[dict[str, Any]] | None, str]:
    """Return suspects with their index, or None and the reason for no result."""
    names, codes = np.unique(labels, return_inverse=True)
    if len(names) < 2:
        return None, "Label check needs at least two classes."
    # A smaller class cannot outvote its surroundings, so it always looks wrong.
    rows = np.flatnonzero(np.bincount(codes)[codes] > NEIGHBORS)
    if not len(rows):
        return None, f"Label check needs more than {NEIGHBORS} images in a class."

    spread = embeddings.std(axis=0)
    table = (embeddings - embeddings.mean(axis=0)) / np.where(spread > 0, spread, 1)
    found = (
        NearestNeighbors(n_neighbors=NEIGHBORS + 1)
        .fit(table)
        .kneighbors(table[rows], return_distance=False)
    )
    # Drop the image itself, or the farthest neighbor when copies hide it.
    drop = found == rows[:, None]
    drop[~drop.any(axis=1), -1] = True
    votes = codes[found[~drop].reshape(len(rows), NEIGHBORS)]
    shares = np.stack([(votes == code).mean(axis=1) for code in range(len(names))], 1)
    winner = shares.argmax(axis=1)
    if not cohen_kappa_score(codes[rows], winner) >= MINIMUM_KAPPA:
        return None, "Similar images do not share labels, so labels cannot be judged."

    own = shares[np.arange(len(rows)), codes[rows]]
    suspect = (own <= AGREEMENT) & (shares.max(axis=1) >= 1 - AGREEMENT)
    return [
        {
            "index": int(rows[i]),
            "suggested_class": str(names[winner[i]]),
            "neighbor_agreement": round(float(shares[i, winner[i]]), 4),
        }
        for i in np.flatnonzero(suspect)
    ], "Label check completed."
