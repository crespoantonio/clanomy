"""Bilingual morphological and fuzzy concept matcher for encrypted ledger queries."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import snowballstemmer
from rapidfuzz import fuzz

BILINGUAL_STOPWORDS: frozenset[str] = frozenset(
    {
        "de",
        "del",
        "la",
        "el",
        "los",
        "las",
        "por",
        "para",
        "en",
        "mi",
        "mis",
        "the",
        "of",
        "for",
        "my",
        "a",
        "an",
    }
)

WEAK_HEAD_NOUN_STEMS: frozenset[str] = frozenset(
    {
        "cuot",
        "pag",
        "factur",
        "vencimient",
        "bill",
        "payment",
        "installment",
        "instal",
        "fee",
    }
)

MATCH_CUTOFF: float = 82.0
AMBIGUOUS_CUTOFF: float = 50.0
STRONG_TOKEN_SIMILARITY_FLOOR: float = 75.0

_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")

_ES_STEMMER = snowballstemmer.stemmer("spanish")
_EN_STEMMER = snowballstemmer.stemmer("english")


def _fold_accents(text: str) -> str:
    """Fold Unicode accents to ASCII equivalents using NFKD decomposition."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_exact_concept(text: str) -> str:
    """Normalize a concept string for exact matching (case and whitespace folded)."""
    if not text:
        return ""
    return _WHITESPACE_RE.sub(" ", text.strip().lower())


def normalize_tokens(text: str) -> List[str]:
    """
    Normalize text into stemmed, accent-folded tokens in strict order:
    1. Lowercase
    2. Strip punctuation
    3. Tokenize
    4. Remove bilingual stopwords
    5. Run Snowball Spanish + English stemmers BEFORE accent folding
    6. Unicode NFKD ASCII accent-fold
    """
    if not text or not isinstance(text, str):
        return []

    lowered = text.lower()
    cleaned = _PUNCT_RE.sub(" ", lowered)
    raw_tokens = [tok for tok in cleaned.split() if tok and tok not in BILINGUAL_STOPWORDS]

    stemmed_tokens: List[str] = []
    for tok in raw_tokens:
        stemmed = _ES_STEMMER.stemWord(tok)
        if stemmed == tok:
            stemmed = _EN_STEMMER.stemWord(tok)
        folded = _fold_accents(stemmed)
        if folded:
            stemmed_tokens.append(folded)

    return stemmed_tokens


def normalize_phrase(text: str) -> str:
    """Normalize text into a single space-joined string of stemmed tokens."""
    return " ".join(normalize_tokens(text))


@dataclass(frozen=True)
class ConceptMatchResult:
    """Scored match result for a single candidate concept against search_terms."""

    concept: str
    normalized_concept: str
    score: float
    is_match: bool
    is_ambiguous: bool


class ConceptMatcher:
    """
    Bilingual morphological + RapidFuzz concept matcher with weak-head-noun
    subset guard to prevent generic financial nouns from causing false positives.
    """

    def __init__(
        self,
        match_cutoff: float = MATCH_CUTOFF,
        ambiguous_cutoff: float = AMBIGUOUS_CUTOFF,
    ) -> None:
        self.match_cutoff = match_cutoff
        self.ambiguous_cutoff = ambiguous_cutoff

    def score_pair(self, query_term: str, candidate_concept: str) -> float:
        """Compute composite RapidFuzz score with weak-head-noun subset guard."""
        q_tokens = normalize_tokens(query_term)
        c_tokens = normalize_tokens(candidate_concept)
        if not q_tokens or not c_tokens:
            return 0.0

        q_norm = " ".join(q_tokens)
        c_norm = " ".join(c_tokens)

        composite = 0.6 * fuzz.token_set_ratio(q_norm, c_norm) + 0.4 * fuzz.WRatio(q_norm, c_norm)

        q_strong = [t for t in q_tokens if t not in WEAK_HEAD_NOUN_STEMS]
        c_strong = [t for t in c_tokens if t not in WEAK_HEAD_NOUN_STEMS]

        if q_strong:
            has_strong_overlap = any(
                qt == ct or fuzz.ratio(qt, ct) >= STRONG_TOKEN_SIMILARITY_FLOOR
                for qt in q_strong
                for ct in c_strong
            )
            if not has_strong_overlap:
                # Query has a strong modifier (e.g. "auto"), but candidate shares none.
                # If candidate has its own distinct strong modifier (e.g. "gimnasi"),
                # suppress below ambiguous cutoff; if candidate is purely weak (e.g. "Cuota"),
                # cap below match cutoff so it remains inspectable as ambiguous.
                cap = min(49.0, self.ambiguous_cutoff - 1.0) if c_strong else min(self.match_cutoff - 1.0, 79.0)
                composite = min(composite, cap)

        return round(float(composite), 2)

    def score_candidate(self, search_terms: Sequence[str], candidate_concept: str) -> ConceptMatchResult:
        """Score a candidate concept against one or more search terms, taking the max score."""
        best_score = 0.0
        for term in search_terms:
            s = self.score_pair(term, candidate_concept)
            if s > best_score:
                best_score = s

        return ConceptMatchResult(
            concept=candidate_concept,
            normalized_concept=normalize_phrase(candidate_concept),
            score=best_score,
            is_match=best_score >= self.match_cutoff,
            is_ambiguous=self.ambiguous_cutoff <= best_score < self.match_cutoff,
        )

    def match_concepts(
        self,
        search_terms: Sequence[str],
        concepts: Iterable[str],
    ) -> Tuple[Dict[str, ConceptMatchResult], Dict[str, ConceptMatchResult]]:
        """
        Evaluate unique concepts against search_terms and partition into:
        (matched_map, ambiguous_map) keyed by original concept string.
        """
        matched: Dict[str, ConceptMatchResult] = {}
        ambiguous: Dict[str, ConceptMatchResult] = {}
        seen: Dict[str, ConceptMatchResult] = {}

        for concept in concepts:
            if concept in seen:
                continue
            res = self.score_candidate(search_terms, concept)
            seen[concept] = res
            if res.is_match:
                matched[concept] = res
            elif res.is_ambiguous:
                ambiguous[concept] = res

        return matched, ambiguous
