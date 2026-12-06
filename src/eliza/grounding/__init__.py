"""Web grounding: Tanglish-aware query normalization, SSRF-safe fetch, dated citations."""

from __future__ import annotations

from eliza.core.audit import AuditLog
from eliza.core.config import ElizaConfig
from eliza.grounding.gemini import GeminiGrounding
from eliza.grounding.normalizer import NormalizedQuery, normalize_query
from eliza.grounding.pipeline import GroundingPipeline
from eliza.grounding.safe_fetch import SafeFetcher
from eliza.grounding.search import DdgsSearch
from eliza.privacy.wall import PrivacyWall


def build_pipeline(
    config: ElizaConfig, wall: PrivacyWall, audit: AuditLog, router
) -> GroundingPipeline:
    g = config.grounding
    return GroundingPipeline(
        g,
        wall,
        audit,
        router,
        DdgsSearch(g, wall),
        SafeFetcher(g, wall, audit),
        GeminiGrounding(g, wall) if g.gemini_fallback else None,
    )


__all__ = ["GroundingPipeline", "NormalizedQuery", "build_pipeline", "normalize_query"]
