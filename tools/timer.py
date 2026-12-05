"""持久化工作计时。用法示例：python3 tools/timer.py status。"""
import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("时间必须包含时区")
    return parsed.astimezone(timezone.utc)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "status", "mark", "stop"])
    parser.add_argument("note", nargs="?", default="")
    parser.add_argument("--db", type=Path, default=Path(__file__).resolve().parents[1] / "timer.sqlite3")
    parser.add_argument("--at", type=timestamp, help="启动时已采集的 UTC 时刻")
    args = parser.parse_args()
    if args.at and args.action != "start":
        parser.error("--at 仅适用于 start")
    with sqlite3.connect(args.db, isolation_level="IMMEDIATE") as db:
        db.execute("CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, start TEXT NOT NULL, stop TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS marks (run INTEGER, time TEXT, note TEXT)")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT id,start,stop FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        now = datetime.now(timezone.utc).replace(microsecond=0)
        if args.action == "start" and (not row or row[2]):
            started = args.at or now
            if started > now:
                parser.error("起点不能晚于当前时间")
            run = db.execute("INSERT INTO runs(start) VALUES (?)", (started.isoformat(),)).lastrowid
            row = (run, started.isoformat(), None)
        if not row:
            parser.error("请先执行 start")
        run, start, stop = row
        if args.action == "mark":
            if stop or not args.note.strip():
                parser.error("记录节点需要正在计时和非空说明")
            db.execute("INSERT INTO marks VALUES (?,?,?)", (run, now.isoformat(), args.note))
        if args.action == "stop" and not stop:
            stop = now.isoformat()
            db.execute("UPDATE runs SET stop=? WHERE id=?", (stop, run))
        marks = db.execute("SELECT time,note FROM marks WHERE run=? ORDER BY rowid", (run,)).fetchall()
        end = timestamp(stop) if stop else now
        print(json.dumps({"轮次":run,"开始":start,"结束":stop,"查看时刻":now.isoformat(),
                          "经过秒数":int((end-timestamp(start)).total_seconds()),"节点":marks},
                         ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
