"""Terminal arayüzündeki araç sonucu özeti."""

from eventmate.main import summarize_result


def test_summary_of_error():
    text = summarize_result({"success": False, "error": "SOLD_OUT", "message": "Etkinlik dolu."})
    assert "SOLD_OUT" in text and "Etkinlik dolu." in text


def test_summary_of_search():
    events = [{"title": f"E{i}", "event_id": i} for i in range(1, 5)]
    text = summarize_result({"success": True, "count": 4, "events": events})
    assert text.startswith("4 etkinlik") and "E3 (ID 3)" in text and "E4" not in text and "..." in text
    assert summarize_result({"success": True, "count": 0, "events": []}) == "Sonuç yok"


def test_summary_of_ticket_waitlist_and_capacity():
    assert "EVM-1" in summarize_result({"success": True, "ticket_code": "EVM-1", "event_title": "X"})
    assert "sıra: 3" in summarize_result({"success": True, "position": 3, "event_title": "X"})
    capacity = {"success": True, "can_buy": False, "title": "X", "remaining": 0, "capacity": 10, "message": "Dolu."}
    assert "kalan yer 0 / 10" in summarize_result(capacity)
