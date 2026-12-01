from src.services.query.concept_matcher import (
    ConceptMatcher,
    MATCH_CUTOFF,
    normalize_exact_concept,
    normalize_phrase,
    normalize_tokens,
)


def test_normalization_order_stemming_before_accent_folding():
    # Spanish Snowball stemmer runs before NFKD accent folding so -ción/-ía rules fire
    assert normalize_tokens("Educación de los hijos") == ["educ", "hij"]
    assert normalize_tokens("educacion") == ["educ"]
    assert normalize_tokens("Cafetería del centro") == ["cafet", "centr"]
    assert normalize_tokens("cafeteria") == ["cafeteri"]


def test_bilingual_plurals_cuotas_de_autos_matches_cuota_auto():
    matcher = ConceptMatcher()
    score = matcher.score_pair("cuotas de autos", "Cuota auto")
    assert score >= MATCH_CUTOFF

    matched, ambiguous = matcher.match_concepts(
        search_terms=["cuotas de autos"],
        concepts=["Cuota auto", "Cuota gimnasio", "Supermercado"],
    )
    assert "Cuota auto" in matched
    assert "Cuota gimnasio" not in matched
    assert "Cuota gimnasio" not in ambiguous
    assert "Supermercado" not in matched


def test_english_plurals_and_typos():
    matcher = ConceptMatcher()
    assert normalize_phrase("Car installments") == normalize_phrase("car installment")
    score = matcher.score_pair("car installments", "Car installment")
    assert score >= MATCH_CUTOFF


def test_weak_head_noun_subset_guard_blocks_false_positives():
    matcher = ConceptMatcher()
    # Query has strong modifier "auto", candidate has "gimnasio" -> must NOT match
    assert matcher.score_pair("cuota auto", "Cuota gimnasio") < MATCH_CUTOFF
    assert matcher.score_pair("factura luz", "Factura gas") < MATCH_CUTOFF
    assert matcher.score_pair("car payment", "Gym payment") < MATCH_CUTOFF

    # Candidate with only a weak head noun ("Cuota") stays below match cutoff
    res = matcher.score_candidate(["cuota auto"], "Cuota")
    assert not res.is_match
    assert res.score < MATCH_CUTOFF


def test_ambiguous_candidate_partitioning():
    matcher = ConceptMatcher()
    matched, ambiguous = matcher.match_concepts(
        search_terms=["seguro auto"],
        concepts=["Seguro de auto", "Seguro automotor", "Panadería"],
    )
    assert "Seguro de auto" in matched
    assert "Seguro automotor" in ambiguous
    assert "Panadería" not in matched
    assert "Panadería" not in ambiguous


def test_normalize_exact_concept():
    assert normalize_exact_concept("  Plan   Rombo  ") == "plan rombo"


def test_custom_low_ambiguous_cutoff_respected_by_guard():
    matcher = ConceptMatcher(match_cutoff=82.0, ambiguous_cutoff=40.0)
    res = matcher.score_candidate(["cuota auto"], "Cuota gimnasio")
    assert res.score <= 39.0
    assert not res.is_ambiguous
    assert not res.is_match
