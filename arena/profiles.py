"""公开选手资料。只选择可公开的模型和比赛字段。"""
from datetime import datetime, timezone

from . import competition as league, rules
from .errors import require

MATCHES = """
    SELECT f.id, e.id AS event_id, e.name AS event_name, res.recorded_at,
           CASE WHEN p.left_model=%s THEN 0 ELSE 1 END AS side,
           opponent.id AS opponent_id, opponent.name AS opponent_name,
           CASE WHEN revision.id IS NULL THEN res.winner ELSE revision.winner END AS winner,
           coalesce((rule.config->>'publish_replay')::boolean, false) AS replay
    FROM fixture f
    CROSS JOIN LATERAL (
        SELECT f.manifest->'bots'->0->>'model' AS left_model,
               f.manifest->'bots'->1->>'model' AS right_model
    ) p
    JOIN event e ON e.id=f.event_id
    JOIN result res ON res.fixture_id=f.id
    JOIN model opponent ON opponent.id=CASE WHEN p.left_model=%s THEN p.right_model ELSE p.left_model END
    LEFT JOIN rules rule ON rule.version=e.rules_version
    LEFT JOIN LATERAL (
        SELECT id,winner FROM result_revision rr
        WHERE rr.fixture_id=f.id ORDER BY id DESC LIMIT 1
    ) revision ON true
    WHERE f.status='completed' AND f.series_id IS NULL AND e.season=%s AND (p.left_model=%s OR p.right_model=%s)
"""

MULTI_MATCHES="""
    SELECT f.id,e.id AS event_id,e.name AS event_name,r.recorded_at,0 AS side,
      opponent.id AS opponent_id,opponent.name AS opponent_name,
      CASE WHEN (mine->>'rank')::int<>1 THEN 1 WHEN
          (SELECT count(*) FROM jsonb_array_elements(r.standings) s WHERE s->>'rank'='1')=1 THEN 0 END AS winner,
      coalesce((rule.config->>'publish_replay')::boolean,false) AS replay
    FROM result r JOIN fixture f ON f.id=r.fixture_id JOIN event e ON e.id=f.event_id
    JOIN rules rule ON rule.version=e.rules_version
    CROSS JOIN LATERAL (SELECT s AS mine FROM jsonb_array_elements(r.standings) s WHERE s->'members' ? %s LIMIT 1) m
    CROSS JOIN LATERAL (SELECT s->'members'->>0 AS id FROM jsonb_array_elements(r.standings) s
                      WHERE s->>'id'<>mine->>'id' LIMIT 1) other_side
    JOIN model opponent ON opponent.id=other_side.id
    WHERE r.standings @> jsonb_build_array(jsonb_build_object('members',jsonb_build_array(%s::text))) AND e.season=%s
"""


def public_profile(conn, model, season, half=None):
    require(half in (None,1,2),"半年度无效")
    require(season is None or 2000<=season<=2200,"赛季无效")
    row=conn.execute("""
        SELECT m.id,m.name,m.vendor,m.family,m.tier,m.bio,m.status,v.label AS version
        FROM model m JOIN model_version v ON v.id=m.current_version WHERE m.id=%s
    """,(model,)).fetchone()
    require(row,"模型资料不存在",404)
    available={item["season"] for item in conn.execute("""
        SELECT season FROM seat WHERE model_id=%s
        UNION SELECT season FROM challenger WHERE model_id=%s
        UNION SELECT season FROM score WHERE model_id=%s
        UNION SELECT e.season FROM event e
          JOIN fixture f ON f.event_id=e.id AND f.status='completed'
          WHERE f.manifest->'bots'->0->>'model'=%s OR f.manifest->'bots'->1->>'model'=%s
        UNION SELECT e.season FROM d12_stat s JOIN event e ON e.id=s.event_id
          WHERE s.kind='model' AND s.entity=%s
    """,(model,)*6)}
    current=datetime.now(timezone.utc).year
    season=season or (current if not available or current in available else max(available))
    half=half or league.default_seat_half(season,rules.active(conn)["config"])
    position=conn.execute("SELECT position FROM seat WHERE season=%s AND half=%s AND model_id=%s",
                          (season,half,model)).fetchone()
    challenger=conn.execute("SELECT ranking FROM challenger WHERE season=%s AND model_id=%s",(season,model)).fetchone()
    rank=next(item for item in league.ranking(conn,season) if item["id"]==model)
    args=(model,model,season,model,model)
    totals=conn.execute(f"""
        SELECT count(*) AS played,
               count(*) FILTER(WHERE winner=side) AS wins,
               count(*) FILTER(WHERE winner IS NULL) AS draws,
               count(*) FILTER(WHERE winner<>side) AS losses
        FROM ({MATCHES}) matches
    """,args).fetchone()
    multi=conn.execute("""SELECT coalesce(sum(matches),0) AS played,coalesce(sum(wins),0) AS wins,
          coalesce(sum(draws),0) AS draws,coalesce(sum(matches-wins-draws),0) AS losses
        FROM d12_stat s JOIN event e ON e.id=s.event_id WHERE s.kind='model' AND s.entity=%s AND e.season=%s""",
        (model,season)).fetchone()
    totals={k:totals[k]+multi[k] for k in totals}
    recent=list(conn.execute(f"""SELECT id,event_id,event_name,recorded_at,opponent_id,opponent_name,replay,
                CASE WHEN winner IS NULL THEN 'draw' WHEN winner=side THEN 'win' ELSE 'loss' END AS outcome
        FROM ({MATCHES} UNION ALL {MULTI_MATCHES}) matches ORDER BY recorded_at DESC,id LIMIT 20
    """,(*args,model,model,season)))
    return {"model":row,"season":season,"seat_half":half,"seasons":sorted(available|{season},reverse=True),
            "seat":position["position"] if position else None,
            "challenger_rank":challenger["ranking"] if challenger else None,
            "points":rank["points"],"rank":rank["rank"],"record":totals,"recent":recent}
