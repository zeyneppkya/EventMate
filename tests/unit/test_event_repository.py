from eventmate.database.repositories import event_repository as repo


def test_get_event_by_id_returns_dict_with_remaining(conn):
    event = repo.get_event_by_id(conn, 1)
    assert event["title"] == "Açık Atölye"
    assert event["remaining"] == 5


def test_get_event_by_id_unknown_returns_none(conn):
    assert repo.get_event_by_id(conn, 999) is None


def test_search_excludes_cancelled_and_past(conn):
    ids = {e["event_id"] for e in repo.search_events(conn)}
    assert 4 not in ids  # iptal
    assert 5 not in ids  # geçmiş tarih
    assert {1, 2, 3, 6, 7} <= ids


def test_search_by_category_and_city_is_case_insensitive_turkish(conn):
    results = repo.search_events(conn, category="atölyeler", city="istanbul")
    assert [e["event_id"] for e in results] == [1, 2]


def test_search_by_date_range_includes_whole_end_day(conn):
    results = repo.search_events(conn, date_from="2027-03-02", date_to="2027-03-03")
    assert [e["event_id"] for e in results] == [3, 2]


def test_search_by_max_price_and_only_available(conn):
    results = repo.search_events(conn, max_price=150, only_available=True)
    ids = [e["event_id"] for e in results]
    assert 2 not in ids  # dolu
    assert 3 not in ids  # 300 TL
    assert all(e["price"] <= 150 for e in results)


def test_search_limit(conn):
    assert len(repo.search_events(conn, limit=2)) == 2


def test_get_remaining_capacity(conn):
    assert repo.get_remaining_capacity(conn, 2)["remaining"] == 0
    assert repo.get_remaining_capacity(conn, 3)["remaining"] == 1
    assert repo.get_remaining_capacity(conn, 999) is None


def test_find_similar_prefers_same_category_and_city(conn):
    similar = repo.find_similar_events(conn, 2)
    assert similar[0]["event_id"] == 1
    assert similar[0]["same_category"] and similar[0]["same_city"]


def test_find_similar_excludes_full_cancelled_past_and_self(conn):
    ids = {e["event_id"] for e in repo.find_similar_events(conn, 2)}
    assert 2 not in ids and 4 not in ids and 5 not in ids


def test_find_similar_includes_near_date_other_category(conn):
    ids = {e["event_id"] for e in repo.find_similar_events(conn, 2, days_window=7)}
    assert 3 in ids and 7 in ids  # farklı kategori ama tarih yakın
    assert 6 not in ids  # farklı kategori ve tarih uzak


def test_find_similar_unknown_event_returns_none(conn):
    assert repo.find_similar_events(conn, 999) is None
