"""部署命令。直接在受信控制面运行，输出一次性凭据。"""
import argparse
import base64
from getpass import getpass
import secrets
import sys
from urllib.parse import quote

from . import admin, db, jobs, rules
from .errors import ArenaError


def run():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=("migrate","admin","init-password-admin","worker","revoke-worker","reset-leases"))
    parser.add_argument("id",nargs="?")
    parser.add_argument("--with-totp",action="store_true",help="初始化 AdminAA 时同时启用 TOTP")
    args=parser.parse_args()
    if args.command=="init-password-admin":
        if not sys.stdin.isatty():
            parser.error("请使用交互终端初始化管理员")
        ident=admin.identifier(args.id or "AdminAA")
        password=getpass("初始密码：")
        if password!=getpass("再次输入初始密码："):
            parser.error("两次密码不一致")
    db.open_pool()
    with db.connect() as conn:
        db.migrate(conn)
        db.revision(conn,write=True)
        if not rules.active(conn):
            admin.save_rules(conn,rules.DEFAULT,"bootstrap")
        if args.command=="migrate":
            return
        if args.command=="init-password-admin":
            totp_required=ident!="AdminAA" or args.with_totp
            otp=base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=") if totp_required else ""
            try:
                admin.initialize_password_admin(conn,ident,password,otp,totp_required=totp_required)
            except ArenaError as exc:
                raise SystemExit(exc.args[0]) from None
            db.bump(conn)
            print(f"已创建用户 {ident}")
            if totp_required:
                print(f"TOTP 种子 {otp}\notpauth://totp/AI%20Arena:{quote(ident)}?secret={otp}&issuer=AI%20Arena")
            return
        if args.command=="reset-leases":
            leased=list(conn.execute("SELECT id,owner,attempt FROM job WHERE state='leased' FOR UPDATE"))
            for row in leased:
                jobs.note(conn,row,row["owner"],"recovered")
            conn.execute("""UPDATE job SET state='queued',owner=NULL,lease_until=NULL,progress=NULL
                        WHERE state='leased'""")
            db.audit(conn,"operator","jobs.reset_leases","恢复后的租约作废",None,{"count":len(leased)})
            db.bump(conn)
            return
        ident=admin.identifier(args.id)
        if args.command=="revoke-worker":
            conn.execute("UPDATE worker SET enabled=false WHERE id=%s",(ident,))
            leased=list(conn.execute("""UPDATE job SET state='queued',owner=NULL,lease_until=NULL,progress=NULL
                         WHERE owner=%s AND state='leased' RETURNING id,attempt""",(ident,)))
            for row in leased:
                jobs.note(conn,row,ident,"revoked")
            db.audit(conn,"operator","worker.revoke","撤销节点",None,{"id":ident,"requeued":len(leased)})
            db.bump(conn)
            return
        key=secrets.token_urlsafe(32)
        if args.command=="admin":
            otp=base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
            conn.execute("""INSERT INTO admin_user(id,key_hash,totp_secret,enabled) VALUES (%s,%s,%s,true) ON CONFLICT(id)
                        DO UPDATE SET key_hash=excluded.key_hash,totp_secret=excluded.totp_secret,enabled=true,
                        totp_required=true,failed_otp=0,otp_window=NULL""",
                         (ident,admin.key(key),otp))
            conn.execute("DELETE FROM admin_session WHERE actor=%s",(ident,))
            db.audit(conn,"operator","admin.rotate","创建或轮换管理凭据",None,{"id":ident})
            print(f"用户 {ident}\n登录密钥 {key}\nTOTP 种子 {otp}\notpauth://totp/AI%20Arena:{quote(ident)}?secret={otp}&issuer=AI%20Arena")
        else:
            conn.execute("""INSERT INTO worker(id,token_hash) VALUES (%s,%s) ON CONFLICT(id)
                            DO UPDATE SET token_hash=excluded.token_hash,enabled=true""",(ident,admin.key(key)))
            db.audit(conn,"operator","worker.rotate","创建或轮换节点凭据",None,{"id":ident})
            print(f"ARENA_WORKER_ID={ident}\nARENA_WORKER_KEY={key}")
        db.bump(conn)


if __name__=="__main__":
    run()
