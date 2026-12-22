"""A family word finds the one person it stands for, whichever of the words was
typed and in whichever script the family wrote the name (utils/family_words.py,
api.py's phrase reading)."""

from __future__ import annotations

import pytest

from conftest import ADMIN, FAMILY, login
from ninaivu import build_services, create_home_app
from ninaivu.server import auth
from ninaivu.utils import family_words


# -- the tables ----------------------------------------------------------------

def test_a_family_word_stands_for_the_one_person_named_by_it():
    spelled = family_words.aliases([(1, "Amma"), (2, "Ravi")])
    assert (1, "அம்மா") in spelled and (1, "mom") in spelled
    assert all(pid == 1 for pid, _ in spelled), "nobody else gets a family word"


def test_two_people_named_by_one_family_word_get_no_alias():
    assert family_words.aliases([(1, "Amma"), (2, "Mom")]) == []


def test_an_alias_never_takes_another_persons_whole_name():
    spelled = family_words.aliases([(1, "Paati"), (2, "Granny")])
    assert spelled == [], "Granny is somebody else, so Paati's group has two owners"


# -- through the gallery ----------------------------------------------------------

@pytest.fixture()
def home(scanned):
    cfg, conn, _ = scanned
    cfg.watch = False
    admin = auth.bootstrap_admin(conn, ADMIN[0], ADMIN[1], "Dad")
    auth.create_user(conn, FAMILY[0], FAMILY[1], display_name="Maya",
                     role=auth.ROLE_FAMILY, created_by=admin.id)
    conn.execute("UPDATE assets SET visibility=2 WHERE folder='private'")
    conn.execute("UPDATE assets SET visibility=0 WHERE folder LIKE 'shared%'")
    ids = {r["filename"]: r["id"] for r in conn.execute("SELECT id, filename FROM assets")}

    def person(name):
        return conn.execute("INSERT INTO people_clusters(name, created_at) VALUES(?, 0)",
                            (name,)).lastrowid

    def face(asset, who):
        conn.execute("INSERT INTO faces(asset_id, person_id, source, bbox, embedding) "
                     "VALUES(?, ?, 'confirmed', '[0,0,10,10]', x'00')", (ids[asset], who))

    amma, paati = person("Amma"), person("பாட்டி")
    face("shot1.jpg", amma)
    face("shot2.jpg", amma)
    face("shot2.jpg", paati)
    conn.execute("UPDATE assets SET city='மதுரை', country='India' WHERE filename='shot2.jpg'")
    conn.commit()
    services = build_services(cfg)
    services.scanner.stop()
    app = create_home_app(services)
    yield {"ids": ids, "family": login(app.test_client(), *FAMILY),
           "admin": login(app.test_client(), *ADMIN)}
    services.stop(timeout=5.0)


def found(client, q, **extra):
    data = client.get("/api/segments", query_string={"q": q, **extra}).get_json()
    ids = {item[0] for seg in data["segments"] for item in seg["items"]}
    return ids, data


def chips(data):
    return {(c["type"], c["label"]) for c in data["understood"] or []}


@pytest.mark.parametrize("q", ["Amma", "அம்மா", "mom"])
def test_amma_is_found_however_she_is_written(home, q):
    ids, data = found(home["family"], q)
    assert ids == {home["ids"]["shot1.jpg"], home["ids"]["shot2.jpg"]}
    # The chip says the name the family gave, not the spelling typed.
    assert chips(data) == {("person", "Amma")}


def test_a_person_named_in_tamil_is_found_in_english_too(home):
    ids, data = found(home["family"], "grandma")
    assert ids == {home["ids"]["shot2.jpg"]}
    assert chips(data) == {("person", "பாட்டி")}


def test_names_and_places_kept_in_tamil_are_found_as_written(home):
    """The library's own names stay as the family wrote them."""
    ids, data = found(home["family"], "Amma, பாட்டி, மதுரை")
    assert chips(data) == {("person", "Amma"), ("person", "பாட்டி"), ("place", "மதுரை")}
    assert ids == {home["ids"]["shot2.jpg"]}


def test_a_name_and_a_year_in_one_search(home):
    _, data = found(home["family"], "Amma at the temple, 2019")
    assert chips(data) == {("person", "Amma")}
    assert data["dates"]["from"] == "2019-01-01"


def test_words_typed_as_words_are_left_alone(home):
    _, data = found(home["family"], "அம்மா", plain="1")
    assert data["understood"] is None
