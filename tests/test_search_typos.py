"""Tests for typo-tolerant (fuzzy) title search fallback."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import normalize_title, edit_distance, title_similarity, fuzzy_rank


def test_normalize_title():
    assert normalize_title("  Pokémon: The Movie! ") == "pokemon the movie"
    assert normalize_title(None) == ""


def test_edit_distance_basics():
    assert edit_distance("interstellar", "intersteller") == 1
    assert edit_distance("teh", "the") == 1  # adjacent swap (Damerau)
    assert edit_distance("abc", "xyz") <= 3


def test_title_similarity_typos():
    assert title_similarity("intersteller", "Interstellar") >= 0.72
    assert title_similarity("breaking bda", "Breaking Bad") >= 0.72
    assert title_similarity("avengrs", "The Avengers") >= 0.72
    assert title_similarity("dragano bilal", "Dragon Ball") >= 0.62
    assert title_similarity("pokemon", "Pokémon") == 1.0


def test_title_similarity_rejects_gibberish():
    assert title_similarity("zzzzzzzz", "Interstellar") == 0.0
    assert title_similarity("qqqqq", "Breaking Bad") == 0.0
    assert fuzzy_rank([{"title": "Mad Max", "popularity": 1}], "ma") == []  # too short for fuzzy


def test_fuzzy_rank_orders_by_score_then_popularity():
    items = [
        {'title': 'Interstellar', 'popularity': 50},
        {'title': 'Interstella 5555', 'popularity': 90},
        {'title': 'Zodiac', 'popularity': 100},
    ]
    ranked = fuzzy_rank(items, 'intersteller')
    assert ranked[0]['title'] == 'Interstellar'
    assert all(item['title'] != 'Zodiac' for item in ranked)


def test_multiword_typo_still_finds_title():
    items = [
        {'title': 'Dragon Ball Z', 'popularity': 10},
        {'title': 'Dragon Ball', 'popularity': 8},
        {'title': 'Zodiac', 'popularity': 100},
    ]
    ranked = fuzzy_rank(items, 'dragano bilal')
    assert {item['title'] for item in ranked} == {'Dragon Ball', 'Dragon Ball Z'}
