"""Shared domain constants loaded from `packages/shared/domain/constants.json`."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

CONSTANTS_JSON_PATH = Path(__file__).resolve().parents[1] / "domain" / "constants.json"


@lru_cache(maxsize=1)
def load_shared_constants() -> dict[str, Any]:
    """Load and cache the shared QuizMentor domain constants JSON."""
    return json.loads(CONSTANTS_JSON_PATH.read_text(encoding="utf-8"))


_CONSTANTS = load_shared_constants()

SUPPORTED_LANGUAGES: tuple[dict[str, str], ...] = tuple(_CONSTANTS["languages"])
DIFFICULTY_LEVELS: tuple[dict[str, Any], ...] = tuple(_CONSTANTS["difficultyLevels"])
SKILL_SCORING: dict[str, float] = dict(_CONSTANTS["skillScoring"])
SOURCE_TYPES: tuple[str, ...] = tuple(_CONSTANTS["sourceTypes"])
SOURCE_STATUSES: tuple[str, ...] = tuple(_CONSTANTS["sourceStatuses"])
SUMMARY_STATUSES: tuple[str, ...] = tuple(_CONSTANTS["summaryStatuses"])
