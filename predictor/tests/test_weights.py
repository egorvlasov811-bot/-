import random

from footy import journal, weights


def _db(tmp_path, n, sharp_model):
    db = journal.connect(str(tmp_path / "j.db"))
    rnd = random.Random(1)
    for i in range(n):
        ph = rnd.uniform(0.2, 0.7)
        o = "home" if rnd.random() < ph else "away"
        hg, ag = (1, 0) if o == "home" else (0, 1)
        line = (0.5, 0.0, 0.5)                         # линия ничего не знает
        model = (ph, 0.0, 1 - ph) if sharp_model else line
        db.execute("INSERT INTO snapshots (id, fixture_id, f_home, f_draw, f_away, m_home, m_draw, "
                   "m_away, e_home, e_draw, e_away) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (i + 1, i + 1, *line, *model, *line))
        db.execute("INSERT INTO results (fixture_id, hg, ag) VALUES (?,?,?)", (i + 1, hg, ag))
    db.commit()
    return db


def test_fit_moves_towards_better_source_with_shrinkage(tmp_path):
    db = _db(tmp_path, 400, sharp_model=True)
    res = weights.save(db, str(tmp_path / "w.json"))
    assert res["fitted"]["model"] > 0.5                # модель на истории точнее
    assert weights.PRIOR["model"] < res["weights"]["model"] < res["fitted"]["model"]
    assert res["ll_eff"] < res["ll_prior"]


def test_few_matches_keep_prior(tmp_path):
    db = _db(tmp_path, 10, sharp_model=True)
    assert weights.fit(db)["weights"] == weights.PRIOR


def test_current_falls_back_to_prior(tmp_path):
    weights.current.cache_clear()
    assert weights.current(str(tmp_path / "none.json")) == weights.PRIOR
