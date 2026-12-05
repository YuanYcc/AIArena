"""仅为本机空测试库准备浏览器验收数据。"""
import os
from urllib.parse import urlsplit
from arena import admin, db


def main():
    url=urlsplit(os.environ["ARENA_DATABASE_URL"])
    if url.hostname not in ("127.0.0.1","localhost") or not url.path.startswith("/arena_d12_browser"):
        raise SystemExit("仅允许本机 arena_d12_browser 测试数据库")
    db.open_pool()
    with db.connect() as conn:
        admin.initialize_password_admin(conn,"AdminAA",os.environ["D12_BROWSER_PASSWORD"],"",totp_required=False)
        for number in range(1,5):
            ident="d12ui"+str(number)
            ver="ver"+ident
            conn.execute("""INSERT INTO model(id,name,vendor,family,tier,current_version,service,provider_model)
                VALUES (%s,%s,'模拟',%s,'test',%s,'mock','mock')""",(ident,"模拟参赛 "+str(number),ident,ver))
            conn.execute("INSERT INTO model_version(id,model_id,label) VALUES (%s,%s,'测试')",(ver,ident))
    db.pool.close()


if __name__=="__main__":
    main()
