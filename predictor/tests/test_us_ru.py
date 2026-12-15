from footy import us_ru
from footy import vbank


def _cand(db, sport, grp, prob, price, bet="x"):
    db.execute("INSERT INTO vbank_cands (day, kickoff, home, away, bet, grp, sport, "
               "prob, price) VALUES ('2026-12-15','2026-12-15T00:00:00Z','H','A',?,"
               "?,?,?,?)", (bet, grp, sport, prob, price))


def test_pari_shading_median_and_min_n(tmp_path):
    db = vbank.connect(str(tmp_path / "t.db"))
    for i in range(25):                      # маржа 4–5 п.п. на сегменте
        _cand(db, "hockey", "Тотал", 0.60, 1.55 + (i % 3) * 0.01, bet=f"t{i}")
    for i in range(5):                       # мало данных — ключа не будет
        _cand(db, "basketball", "Фора", 0.55, 1.90, bet=f"f{i}")
    sh = us_ru.pari_shading(db)
    assert ("hockey", "Тотал") in sh
    assert ("basketball", "Фора") not in sh
    gap = sh[("hockey", "Тотал")]
    # implied(1.55..1.57) ≈ 0.637–0.645; fair 0.60 → gap ≈ −0.042 ± 0.005
    assert -0.05 < gap < -0.035


def test_playable_band_caps():
    # полоса «можно» = типичная маржа Пари (|gap|), ограничена [2%, 7%]
    band = lambda m: -min(max(-m, 0.02), 0.07)
    assert band(-0.10) == -0.07      # огромная маржа — полоса максимум 7%
    assert band(-0.04) == -0.04      # типичная маржа — как есть
    assert band(-0.01) == -0.02      # крошечная — минимум 2%
