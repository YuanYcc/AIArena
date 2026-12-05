"""处理持久任务超时、赛程推进及自动开赛。Redis 仅用于通知。"""
import logging
import os
import time

from redis import Redis, RedisError

from . import admin, allocation, competition, db, jobs
from .errors import ArenaError

LOG=logging.getLogger("arena.scheduler")
TOPIC="arena-scheduler"


def redis_client():
    url=os.getenv("ARENA_REDIS_URL")
    return Redis.from_url(url,socket_connect_timeout=.4,socket_timeout=1) if url else None


def wake():
    client=redis_client()
    if client:
        try:
            client.publish(TOPIC,b"wake")
        except RedisError:
            pass
        finally:
            client.close()


def tick(now=None):
    from . import live
    live.tick()
    allocation.tick(now)
    with db.connect() as conn:
        jobs.reap(conn)
        conn.execute("DELETE FROM admin_preview WHERE expires_at<clock_timestamp()-interval '1 day'")
        candidates=list(conn.execute("""SELECT id FROM event WHERE status='running' OR
                 (status='locked' AND automatically_start AND starts_at<=clock_timestamp()) ORDER BY starts_at LIMIT 40"""))
    for candidate in candidates:
        with db.connect() as conn:
            db.revision(conn,write=True)
            event=competition.find_event(conn,candidate["id"])
            try:
                if event["status"]=="locked" and event["automatically_start"]:
                    after=competition.start(conn,event)
                    action="event.automatic_start"
                elif competition.advance_event(conn,event):
                    after=competition.find_event(conn,event["id"])
                    action="event.automatic_advance"
                else:
                    continue
            except ArenaError as exc:
                LOG.warning("赛事待复核 %s %s",event["id"],exc)
                continue
            admin.actor_event(conn,after,"scheduler")
            db.audit(conn,"scheduler",action,"赛历和已冻结规则",event,after)
            db.bump(conn)



def activate_releases():
    from . import rules
    from psycopg import IntegrityError
    with db.connect() as conn:
        ids=list(conn.execute("""SELECT id FROM model_release WHERE status='scheduled'
                 AND activates_at<=clock_timestamp() ORDER BY activates_at LIMIT 30"""))
    for item in ids:
        with db.connect() as conn:
            db.revision(conn,write=True)
            release=conn.execute("SELECT * FROM model_release WHERE id=%s FOR UPDATE",(item["id"],)).fetchone()
            if release["status"]!="scheduled":
                continue
            p={"id":release["model_id"],"version":release["label"],"provider_model":release["provider_model"],
               "season":release["season"],"waived":release["waived"],
               "half":rules.half(release["activates_at"],rules.active(conn)["config"])}
            try:
                with conn.transaction():
                    before,after=admin.model_action(conn,"model.upgrade",p,"scheduler","已核准版本生效")
                    conn.execute("UPDATE model_release SET status='applied' WHERE id=%s",(release["id"],))
                    db.audit(conn,"scheduler","model.automatic_upgrade","已核准版本生效",before,after)
            except (ArenaError, IntegrityError):
                conn.execute("UPDATE model_release SET status='review' WHERE id=%s",(release["id"],))
                db.audit(conn,"scheduler","model.release_review","版本与当前状态冲突",release,{"status":"review"})
            db.bump(conn)


def main():
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    db.open_pool()
    client=redis_client()
    pubsub=None
    with db.connect() as conn:
        db.migrate(conn)
    while True:
        try:
            tick()
            activate_releases()
        except Exception:
            LOG.exception("调度暂不可用，稍后重试")
        try:
            if client is None:
                time.sleep(2)
            else:
                if pubsub is None:
                    pubsub=client.pubsub(ignore_subscribe_messages=True)
                    pubsub.subscribe(TOPIC)
                pubsub.get_message(timeout=1)
                time.sleep(1)
        except RedisError:
            if pubsub:
                pubsub.close()
                pubsub=None
            time.sleep(2)


if __name__=="__main__":
    main()
