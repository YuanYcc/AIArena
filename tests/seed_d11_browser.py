"""为本机 D1.1 浏览器验收准备模拟模型，禁止在其他数据库执行。"""
from datetime import datetime, timedelta, timezone
import os
from urllib.parse import urlsplit

from arena import admin, d1, db


def main():
    url=urlsplit(os.environ["ARENA_DATABASE_URL"])
    if url.hostname not in ("127.0.0.1","localhost") or not url.path.startswith("/arena_d11_browser"):
        raise SystemExit("仅允许本机 arena_d11_browser 测试数据库")
    db.open_pool()
    with db.connect() as conn:
        password=os.environ["D1_BROWSER_PASSWORD"]
        row=conn.execute("SELECT id FROM admin_user WHERE id='AdminAA'").fetchone()
        if not row:
            admin.initialize_password_admin(conn,"AdminAA",password,"",totp_required=False)
        else:
            conn.execute("UPDATE admin_user SET key_hash=%s WHERE id='AdminAA'",(admin.password_hash(password),))
        models=[f"testbot{i:02d}" for i in range(24)]
        for i,model in enumerate(models,1):
            version="v-"+model
            conn.execute("""INSERT INTO model(id,name,vendor,family,tier,current_version,service,provider_model)
                VALUES (%s,%s,'模拟',%s,'test',%s,'mock','mock') ON CONFLICT DO NOTHING""",
                (model,f"回归模拟模型 {i:02d}",model,version))
            conn.execute("INSERT INTO model_version(id,model_id,label) VALUES (%s,%s,'测试') ON CONFLICT DO NOTHING",
                         (version,model))
        now=datetime.now(timezone.utc)

        def create(name,number=2):
            starts=(now+timedelta(minutes=55)).isoformat()
            return d1.write(conn,{"name":name,"kind":"invitational","test":True,"starts_at":starts,
                "models":models[:number],"development":{"opens_at":starts,"minutes":50,"event_dollars":"2"}},"AdminAA")

        known=conn.execute("SELECT 1 FROM event WHERE name='排队验证 24 个模型'").fetchone()
        if known:
            return
        for number in (12,24):
            event=create(f"排队验证 {number} 个模型",number)
            d1.operate(conn,"d1.start_development",{"id":event["id"]},"AdminAA")
        for n in range(51):
            event=create(f"批量历史 {n:02d}")
            d1.operate(conn,"d1.start_development",{"id":event["id"]},"AdminAA")
            admin.operation(conn,"event.cancel",{"id":event["id"]},"AdminAA","测试数据")
        for w in (1440,768,390,320):
            create(f"删除草稿 {w}")
            create(f"取消待删 {w}")
            create(f"保留归档 {w}")
    db.pool.close()


if __name__=="__main__":
    main()
