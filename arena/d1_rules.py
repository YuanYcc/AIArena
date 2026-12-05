"""规则草案工作流。启用时才生成不可修改的规则修订。"""
import os

from . import admin, db, rules
from .errors import ArenaError, require


def mode():
    value=os.getenv("ARENA_RULE_APPROVAL","single")
    require(value in ("single","dual"),"ARENA_RULE_APPROVAL 请配置为 single 或 dual",503)
    return value


def guard_legacy(actor):
    require(mode()=="single" or actor=="bootstrap","双人审批模式请通过规则工作台启用",403)


def item(conn,ident):
    row=conn.execute("SELECT * FROM rule_draft WHERE id=%s",(admin.identifier(ident),)).fetchone()
    require(row,"规则草案不存在",404)
    return row


def operate(conn,action,p,actor):
    active=rules.active(conn)
    if action in ("rule_draft.create","rule_draft.restore"):
        if action=="rule_draft.restore":
            base=conn.execute("SELECT * FROM rules WHERE version=%s",(rules.integer(p.get("version"),1,2**63-1),)).fetchone()
            require(base,"历史规则不存在",404)
            document=rules.legacy_to_current(base["config"])
        else:
            base=active
            document=p.get("config")
        require(isinstance(document,dict),"规则内容无效")
        document=rules.validate({**document,"approved":False})
        row=conn.execute("""INSERT INTO rule_draft(id,base_version,document,status,author)
             VALUES (%s,%s,%s,'draft',%s) RETURNING *""",(db.uid(),base["version"],db.jsonb(document),actor)).fetchone()
        return None,row
    before=item(conn,p.get("id"))
    status=before["status"]
    changed={}
    if action=="rule_draft.edit":
        require(status=="draft","只有草稿可编辑",409)
        config=p.get("config")
        require(isinstance(config,dict),"规则内容无效")
        changed={"document":db.jsonb(rules.validate({**config,"approved":False})),"author":actor}
    elif action=="rule_draft.submit" and status=="draft":
        changed={"status":"review","submitted_by":actor,"approved_by":None,"note":None}
    elif action in ("rule_draft.approve","rule_draft.reject") and status=="review":
        require(mode()=="single" or actor not in (before["author"],before["submitted_by"]),
                "正式审批需由另一位管理员确认",403)
        changed={"status":"approved" if action.endswith("approve") else "draft",
                 "approved_by":actor if action.endswith("approve") else None,
                 "note":admin.text(p.get("note"),500) if p.get("note") else None}
    elif action=="rule_draft.activate" and status=="approved":
        require(before["approved_by"],"需先完成审批",409)
        if mode()=="dual":
            require(before["approved_by"] not in (before["author"],before["submitted_by"]),"本草稿须通过独立审批",403)
        config=before["document"]
        if set(config["score_kinds"])-{"major"}:
            rules.require_ranks(config["rank_points"],config["league"]["seats"],"正式名次积分")
        if "quarterly" in config["score_kinds"]:
            rules.require_ranks(config["quarter_multipliers"],config["league"]["seats"],"季度倍率")
        if "major" in config["score_kinds"]:
            rules.require_ranks(rules.points_for(config,"major"),config["major_entrants"],"Major 名次积分")
        revision=admin.save_rules(conn,{**before["document"],"approved":True},actor)
        conn.execute("UPDATE rule_draft SET status='archived',updated_at=clock_timestamp() WHERE status='active'")
        changed={"status":"active","active_version":revision["version"]}
    if not changed:
        raise ArenaError("当前规则状态无法执行该操作",409)
    # 列名来自上述常量，值统一由 SQL 参数传递。
    assignments=",".join(f"{key}=%s" for key in changed)
    row=conn.execute(f"UPDATE rule_draft SET {assignments},updated_at=clock_timestamp() WHERE id=%s RETURNING *",
                     (*changed.values(),before["id"])).fetchone()
    return before,row
