from app.token_log import TokenLog


def test_logged_speed_changes_survive_restart_and_paginate(tmp_path):
    path = tmp_path / "tokens.sqlite3"
    meter = TokenLog(path, total=100)
    for at, speed, total in [(1, 0, 100), (2, 1, 101), (3, 1, 102), (4, 50, 152), (5, 200, 352), (6, 0, 353)]:
        meter.observe(speed, total, at=at)
    meter.flush()

    reopened = TokenLog(path, total=353)
    newest = reopened.page(limit=2)
    older = reopened.page(before=newest["before"], limit=2)
    assert newest["peak"] == 200
    assert [(r["at"], r["speed"], r["total"]) for r in newest["rows"]] == [(6, 0, 353), (5, 200, 352)]
    assert [(r["speed"], r["total"]) for r in older["rows"]] == [(50, 152), (1, 101)]
    assert older["before"] is None
