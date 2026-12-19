import os
import time

import pytest

from wikidata_rdf_patch import actions_logging, mediawiki_api

actions_logging.setup()

WIKIDATA_USERNAME = os.environ.get("WIKIDATA_USERNAME", "")
WIKIDATA_PASSWORD = os.environ.get("WIKIDATA_PASSWORD", "")


def test_login_retries_and_gives_up_on_maxlag() -> None:
    start = time.monotonic()
    with pytest.raises(mediawiki_api.RetriesExhaustedError):
        _ = mediawiki_api.login(
            username="",
            password="",
            maxlag=-1,
            retries=3,
            retry_after=0.1,
        )
    assert time.monotonic() - start >= 0.2


def test_login_stops_at_deadline() -> None:
    start = time.monotonic()
    with pytest.raises(mediawiki_api.RetriesExhaustedError, match="deadline"):
        _ = mediawiki_api.login(username="", password="", maxlag=-1, deadline=start + 1)
    assert time.monotonic() - start < 5


@pytest.mark.skipif(WIKIDATA_USERNAME == "", reason="Missing WIKIDATA_USERNAME")
@pytest.mark.skipif(WIKIDATA_PASSWORD == "", reason="Missing WIKIDATA_PASSWORD")
def test_login() -> None:
    session = mediawiki_api.login(
        username=WIKIDATA_USERNAME,
        password=WIKIDATA_PASSWORD,
        user_agent=mediawiki_api.DEFAULT_USER_AGENT,
    )
    assert session.username == WIKIDATA_USERNAME
    assert len(session.login_token) == 42
    assert len(session.csrf_token) == 42
    mediawiki_api.logout(session)


def test_wbgetentities_property() -> None:
    entities = mediawiki_api.wbgetentities(
        ids=["P31"],
        user_agent=mediawiki_api.DEFAULT_USER_AGENT,
    )
    assert "P31" in entities
    assert entities["P31"]["type"] == "property"
    assert entities["P31"]["id"] == "P31"
    assert entities["P31"]["title"] == "Property:P31"
    assert entities["P31"]["lastrevid"] > 0
    assert entities["P31"]["datatype"] == "wikibase-item"


def test_wbgetentities_item() -> None:
    entities = mediawiki_api.wbgetentities(
        ids=["Q42"],
        user_agent=mediawiki_api.DEFAULT_USER_AGENT,
    )
    assert "Q42" in entities
    assert entities["Q42"]["type"] == "item"
    assert entities["Q42"]["id"] == "Q42"
    assert entities["Q42"]["title"] == "Q42"
    assert entities["Q42"]["lastrevid"] > 0
    assert entities["Q42"]["claims"]["P31"][0]["mainsnak"]["snaktype"] == "value"
    assert (
        entities["Q42"]["claims"]["P31"][0]["mainsnak"]["datatype"] == "wikibase-item"
    )
    assert (
        entities["Q42"]["claims"]["P31"][0]["mainsnak"]["datavalue"]["type"]
        == "wikibase-entityid"
    )
    assert (
        entities["Q42"]["claims"]["P31"][0]["mainsnak"]["datavalue"]["value"]["id"]
        == "Q5"
    )


def test_search_items() -> None:
    assert mediawiki_api.search_items(
        'haswbstatement:"P345=nm0010930"',
        user_agent=mediawiki_api.DEFAULT_USER_AGENT,
    ) == ["Q42"]


def test_search_items_without_match() -> None:
    assert (
        mediawiki_api.search_items(
            'haswbstatement:"P345=no-such-id"',
            user_agent=mediawiki_api.DEFAULT_USER_AGENT,
        )
        == []
    )


def test_search_items_rejects_invalid_query() -> None:
    with pytest.raises(mediawiki_api.Error, match="search-warning"):
        _ = mediawiki_api.search_items(
            "haswbstatement:foo",
            user_agent=mediawiki_api.DEFAULT_USER_AGENT,
        )
