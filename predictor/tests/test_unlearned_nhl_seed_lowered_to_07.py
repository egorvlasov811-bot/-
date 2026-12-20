"""Миграция сида NHL 1.0 → 0.7 (20.12): невыученные строки снижаются,
выученные (blend_n > 0) не сбрасываются."""
from footy import calibration as cal


def test_unlearned_nhl_seed_lowered_to_07(tmp_path):
    """Невыученная строка NHL 1.0 снижается до 0.7; выученная (blend_n>0) — нет."""
    db = cal.connect(str(tmp_path / "low.db"))
    assert cal.get_blend("NHL", db) == 0.7
    db.execute("UPDATE calibration_params SET blend=1.0, blend_n=12 WHERE sport='NHL' "
               "AND market IS NULL AND side IS NULL")
    db.commit()
    cal.connect(str(tmp_path / "low.db"))
    assert cal.get_blend("NHL", db) == 1.0          # выученную не сбрасываем
    db.close()
