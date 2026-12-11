from eventmate.database.repositories import ticket_repository, waitlist_repository as repo


def test_add_to_full_event_gets_increasing_positions(conn):
    first = repo.add_to_waiting_list(conn, 2, 1)
    second = repo.add_to_waiting_list(conn, 2, 2)
    assert first["success"] and first["position"] == 1
    assert second["success"] and second["position"] == 2
    assert repo.get_position(conn, 2, 2) == 2


def test_get_waiting_list_ordered_with_names(conn):
    repo.add_to_waiting_list(conn, 2, 3)
    repo.add_to_waiting_list(conn, 2, 1)
    waiting = repo.get_waiting_list(conn, 2)
    assert [(w["user_id"], w["position"]) for w in waiting] == [(3, 1), (1, 2)]
    assert waiting[0]["name"] == "Test Üç"


def test_cannot_join_same_list_twice(conn):
    repo.add_to_waiting_list(conn, 2, 1)
    result = repo.add_to_waiting_list(conn, 2, 1)
    assert result["error"] == "ALREADY_IN_WAITING_LIST"
    assert result["position"] == 1


def test_event_with_seats_is_rejected(conn):
    result = repo.add_to_waiting_list(conn, 1, 1)
    assert result["error"] == "SEATS_AVAILABLE"
    assert repo.get_position(conn, 1, 1) is None


def test_ticket_holder_cannot_join(conn):
    ticket_repository.buy_ticket(conn, 3, 1)  # son koltuk -> etkinlik doldu
    assert repo.add_to_waiting_list(conn, 3, 1)["error"] == "ALREADY_HAS_TICKET"
    assert repo.add_to_waiting_list(conn, 3, 2)["success"] is True


def test_waitlist_errors(conn):
    assert repo.add_to_waiting_list(conn, 999, 1)["error"] == "EVENT_NOT_FOUND"
    assert repo.add_to_waiting_list(conn, 2, 999)["error"] == "USER_NOT_FOUND"
    assert repo.add_to_waiting_list(conn, 4, 1)["error"] == "EVENT_NOT_ACTIVE"
    assert repo.add_to_waiting_list(conn, 5, 1)["error"] == "EVENT_IN_PAST"


def test_get_position_unknown_returns_none(conn):
    assert repo.get_position(conn, 2, 1) is None
