"""Резервные копии footy.db: версии, шифрование, проверка восстановлением.

Каждый запуск (`python -m footy backup`, таймер footy-backup):
  1. консистентная копия через SQLite backup API (бот и таймеры пишут
     параллельно — копировать файл нельзя), сжатие gzip;
  2. шифрование openssl AES-256-CBC (PBKDF2) ключом FOOTY_BACKUP_KEY из .env —
     файл можно хранить где угодно, без ключа он бесполезен;
  3. ПРОВЕРКА ВОССТАНОВЛЕНИЕМ: расшифровка, распаковка, PRAGMA integrity_check
     и число строк в главных таблицах против живой базы — копия, которую не
     удалось поднять, считается провалом (exit 1, сообщение в Telegram);
  4. ротация: последние KEEP_DAILY копий + по одной за неделю KEEP_WEEKLY недель.

Mac забирает свежую зашифрованную копию сам (deploy/pull_backup.sh, launchd)
и тоже проверяет её восстановлением.
"""

from __future__ import annotations

import gzip
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone
from typing import Dict, List, Optional

DIR = os.environ.get("FOOTY_BACKUP_DIR", "/opt/footy/backups")
KEEP_DAILY = 30
KEEP_WEEKLY = 12
# таблицы, по которым сверяем копию с живой базой (есть не везде — сверяем общие)
TABLES = ("picks", "coupons", "snapshots", "results", "nhl_snapshots", "nhl_results",
          "vbank_cands", "ru_snaps")
NAME = re.compile(r"^footy-(\d{8})-(\d{4})\.db\.gz\.enc$")


def _openssl(args: List[str], src: str, dst: str, key: str) -> None:
    env = dict(os.environ, FOOTY_BACKUP_KEY=key)
    subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", *args,
                    "-pass", "env:FOOTY_BACKUP_KEY", "-in", src, "-out", dst],
                   check=True, env=env, capture_output=True)


def counts(path: str) -> Dict[str, int]:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in TABLES if t in have}
    finally:
        db.close()


def make(db_path: str, out_dir: str, key: str, now: Optional[datetime] = None) -> str:
    """Зашифрованная копия; возвращает путь к .db.gz.enc."""
    now = now or datetime.now(timezone.utc)
    os.makedirs(out_dir, exist_ok=True)
    name = f"footy-{now:%Y%m%d-%H%M}.db.gz.enc"
    with tempfile.TemporaryDirectory() as tmp:
        raw, gz = os.path.join(tmp, "footy.db"), os.path.join(tmp, "footy.db.gz")
        src = sqlite3.connect(db_path, timeout=30)
        dst = sqlite3.connect(raw)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        with open(raw, "rb") as f, gzip.open(gz, "wb", compresslevel=6) as g:
            shutil.copyfileobj(f, g)
        out = os.path.join(out_dir, name)
        _openssl(["-salt"], gz, out + ".part", key)
        os.replace(out + ".part", out)
    os.chmod(out, 0o600)
    return out


def verify(path: str, key: str, live: Optional[str] = None) -> Dict[str, object]:
    """Поднимает копию во временный файл и проверяет. ok=False — копия негодна."""
    res: Dict[str, object] = {"path": path, "ok": False}
    with tempfile.TemporaryDirectory() as tmp:
        gz, raw = os.path.join(tmp, "f.db.gz"), os.path.join(tmp, "f.db")
        try:
            _openssl(["-d"], path, gz, key)
            with gzip.open(gz, "rb") as g, open(raw, "wb") as f:
                shutil.copyfileobj(g, f)
            db = sqlite3.connect(raw)
            res["integrity"] = db.execute("PRAGMA integrity_check").fetchone()[0]
            db.close()
            res["counts"] = counts(raw)
        except Exception as e:     # не расшифровалась / битый gzip / не база
            res["error"] = str(e).strip() or type(e).__name__
            return res
    problems = []
    if res["integrity"] != "ok":
        problems.append(f"integrity_check: {res['integrity']}")
    c = res["counts"]
    if not c or not c.get("picks"):
        problems.append("в копии нет архива ставок")
    if live:
        lc = counts(live)
        res["live"] = lc
        for t, n in c.items():   # копия старше живой базы: строк может быть меньше,
            if lc.get(t, 0) and n < 0.9 * lc[t] - 50:   # но не намного
                problems.append(f"{t}: в копии {n}, в базе {lc[t]}")
    res["problems"] = problems
    res["ok"] = not problems
    return res


def prune(out_dir: str, now: Optional[datetime] = None,
          keep_daily: int = KEEP_DAILY, keep_weekly: int = KEEP_WEEKLY) -> List[str]:
    """Удаляет лишние версии; возвращает удалённые имена."""
    files = sorted((f for f in os.listdir(out_dir) if NAME.match(f)), reverse=True)
    keep = set(files[:keep_daily])
    weeks = set()
    for f in files:
        d = datetime.strptime(NAME.match(f).group(1), "%Y%m%d")
        wk = d.isocalendar()[:2]
        if wk not in weeks and len(weeks) < keep_weekly:
            weeks.add(wk)
            keep.add(f)
    gone = [f for f in files if f not in keep]
    for f in gone:
        os.remove(os.path.join(out_dir, f))
    return gone


def render(res: Dict[str, object]) -> str:
    name = os.path.basename(str(res["path"]))
    if res.get("ok"):
        c = res.get("counts") or {}
        return (f"бэкап {name}: восстановлен и проверен (integrity ok; ставок {c.get('picks', 0)}, "
                f"купонов {c.get('coupons', 0)}, снимков {c.get('snapshots', 0)})")
    why = res.get("error") or "; ".join(res.get("problems") or [])
    return f"❌ бэкап {name} НЕ прошёл проверку восстановлением: {why}"


def run(db_path: str, out_dir: str = DIR, notify=None) -> int:
    key = os.environ.get("FOOTY_BACKUP_KEY", "")
    if len(key) < 16:
        msg = "❌ бэкап не сделан: нет FOOTY_BACKUP_KEY в .env"
        print(msg)
        if notify:
            notify(msg)
        return 1
    try:
        path = make(db_path, out_dir, key)
        res = verify(path, key, live=db_path)
    except Exception as e:
        res = {"path": "footy.db", "ok": False, "error": str(e)}
    print(render(res))
    if not res.get("ok"):
        if notify:
            notify(render(res))
        return 1
    gone = prune(out_dir)
    if gone:
        print(f"ротация: удалено {len(gone)}")
    return 0
