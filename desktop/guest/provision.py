"""Install desktop credentials only in the distribution's own database."""
import asyncio
import os
import sys

from arena import admin, db, rules, sandbox

ACTOR = "desktop-admin"


def provision():
    db.open_pool()
    try:
        with db.connect() as conn:
            db.migrate(conn)
            db.revision(conn, write=True)
            if not rules.active(conn):
                admin.save_rules(conn, rules.DEFAULT, "desktop-bootstrap")
            password = os.environ["ARENA_DESKTOP_PASSWORD"]
            otp = os.environ["ARENA_DESKTOP_TOTP"]
            account = conn.execute("SELECT key_hash,totp_secret,totp_required FROM admin_user WHERE id=%s", (ACTOR,)).fetchone()
            if account is None:
                admin.initialize_password_admin(conn, ACTOR, password, otp, totp_required=True)
            elif not account["totp_required"] or account["totp_secret"] != otp or not admin.login_key_matches(password, account["key_hash"]):
                # A restored database has the previous workstation's credential.
                conn.execute("""UPDATE admin_user SET key_hash=%s,totp_secret=%s,enabled=true,totp_required=true,
                              failed_otp=0,otp_window=NULL WHERE id=%s""", (admin.password_hash(password), otp, ACTOR))
                conn.execute("DELETE FROM admin_session WHERE actor=%s", (ACTOR,))
                db.audit(conn, "desktop-bootstrap", "admin.desktop_rebind", "Rebound local desktop session", None, {"id": ACTOR})
            conn.execute("""INSERT INTO worker(id,token_hash) VALUES ('desktop-node',%s)
                         ON CONFLICT(id) DO UPDATE SET enabled=true,token_hash=excluded.token_hash""",
                         (admin.key(os.environ["ARENA_WORKER_KEY"]),))
    finally:
        db.pool.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["preflight"]:
        asyncio.run(sandbox.preflight())
    else:
        provision()
