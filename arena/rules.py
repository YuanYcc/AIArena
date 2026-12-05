"""校验并保存赛事规则。配置必须显式获批后才可锁定正式赛。"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import require

MAX_SEATS = 24
FORMATS = ("round_robin","knockout")
LEAGUE_DEFAULT = {"seats":24,"direct":18,"play_in":6,"dates":["01-01","07-01"],"play_in_format":None}
KINDS = ("monthly","quarterly","major","challenge","special","invitational")
DEFAULT = {
    "approved": False, "timezone": "UTC", "league": LEAGUE_DEFAULT,
    "calendar": {"monthly":[1,2,3,4,5,7,8,9,10,11],"quarterly":[1,4,7,10],"major":[6,12],
                 "day":{"monthly":10,"quarterly":23,"major":15},"hour":12,"half_boundary":7},
    "formats": {kind:"round_robin" for kind in KINDS},
    "turns":40, "turn_ms":500, "seeds":2,
    "eligible_ranking":"half", "quarter_basis":"pre_event", "tiebreak":"name",
    "major_entrants":24, "major_direct":10, "major_qualifying":6, "major_qualifying_format":"round_robin",
    "major_playoff_format":"knockout",
    "rank_points":[30,25,20,16,13,10,8,6,5,4,3,2,1,0,0]+[None]*9,
    "score_kinds":["monthly","quarterly","major"],
    "quarter_multipliers":["1","1","1","1.5","1.5","1.5","1.5","2","2","2","2","2","2","2","2"]+[None]*9,
    "upgrade_penalty":80, "upgrade_scope":"season",
    "challenge_promotions":1, "challenge_swap":False,
    "missing_policy":"block", "half_into_year":False, "publish_replay":True,
}


def number(value, low=-1_000_000, high=1_000_000):
    try:
        result = Decimal(str(value))
        require(result.is_finite() and low <= result <= high and result.as_tuple().exponent >= -3,
                "积分或倍率超范围，最多三位小数")
        return result
    except (InvalidOperation, ValueError):
        require(False,"无效数值")


def integer(value, low, high):
    require(type(value) is int and low <= value <= high, f"整数范围 {low}–{high}")
    return value


def field_integer(value,low,high,field):
    require(type(value) is int and low<=value<=high,
            f"{field} 当前值 {value!r}，允许 {low}–{high} 的整数")
    return value


def match_turns(value,field):
    from .game import MAX_TURNS
    return field_integer(value,4,MAX_TURNS,field)


def validate(config):
    require(isinstance(config,dict) and DEFAULT.keys()<=config.keys()<=DEFAULT.keys()|{"major_rank_points"}, "规则字段不完整或含未知项")
    for key in ("approved","challenge_swap","half_into_year","publish_replay"):
        require(type(config[key]) is bool, f"{key} 需要布尔值")
    try:
        ZoneInfo(config["timezone"])
    except (TypeError, ZoneInfoNotFoundError, ValueError):
        require(False,"时区无效")
    calendars = config["calendar"]
    require(isinstance(calendars,dict) and calendars.keys()==DEFAULT["calendar"].keys(),"赛历结构无效")
    require(isinstance(calendars["day"],dict) and calendars["day"].keys()=={"monthly","quarterly","major"},"日程日期无效")
    for kind in ("monthly","quarterly","major"):
        months = calendars[kind]
        require(isinstance(months,list) and 0 < len(months) <= 12,"月份列表无效")
        for month in months:
            integer(month,1,12)
        require(len(set(months))==len(months),"月份重复")
        integer(calendars["day"][kind],1,28)
    integer(calendars["hour"],0,23)
    integer(calendars["half_boundary"],2,12)
    policy=config["league"]
    require(isinstance(policy,dict) and policy.keys()==LEAGUE_DEFAULT.keys(),"半年度席位规则不完整")
    seats=integer(policy["seats"],2,MAX_SEATS)
    require(integer(policy["direct"],1,seats-1)+integer(policy["play_in"],1,seats-1)==seats,
            "直邀与 Play-In 名额之和须等于正式席位数")
    require(isinstance(policy["dates"],list) and len(policy["dates"])==2,"需要恰好两个分配日期")
    dates=[assignment_date(2001,item) for item in policy["dates"]]
    require(dates[0]<dates[1],"两次分配日期须按先后排序")
    require(policy["play_in_format"] is None or policy["play_in_format"] in FORMATS,"Play-In 赛制无效")
    formats = config["formats"]
    require(isinstance(formats,dict) and set(formats)==set(KINDS),"须配置各赛事赛制")
    for fmt in [*formats.values(),config["major_qualifying_format"],config["major_playoff_format"]]:
        require(fmt in FORMATS,"未知赛制")
    match_turns(config["turns"],"rules.turns（默认每局回合数）")
    for key, low, high in (("turn_ms",100,2500),("seeds",1,10),
                           ("major_entrants",2,seats),("major_direct",0,seats-1),("major_qualifying",1,seats),("challenge_promotions",1,seats)):
        integer(config[key],low,high)
    major_limits(config)
    require(config["eligible_ranking"] in ("half","year"),"Major 榜单无效")
    require(config["quarter_basis"] in ("pre_event","finish"),"季度倍率来源无效")
    require(config["tiebreak"] in ("name","id"),"同分规则无效")
    require(config["missing_policy"] in ("block","allow"),"缺席策略无效")
    require(config["upgrade_scope"] in ("season","half","year"),"升级扣分范围无效")
    require(isinstance(config["score_kinds"],list) and all(k in KINDS for k in config["score_kinds"]),"计分赛事类型无效")
    for key in ("rank_points","quarter_multipliers","major_rank_points"):
        if key not in config:
            continue
        require(isinstance(config[key],list) and len(config[key])<=MAX_SEATS,f"{key} 最多 {MAX_SEATS} 项")
        for index,value in enumerate(config[key]):
            if value is None:
                continue
            from .errors import ArenaError
            try:
                number(value,0 if key=="quarter_multipliers" else -1_000_000,100 if key=="quarter_multipliers" else 1_000_000)
            except ArenaError as error:
                raise ArenaError(f"{key} 第 {index+1} 名：{error}") from None
    number(config["upgrade_penalty"],0)
    return config


def points_for(config,kind):
    return config.get("major_rank_points",config["rank_points"]) if kind=="major" else config["rank_points"]


def require_ranks(values,count,label):
    missing=[str(i+1) for i in range(count) if i>=len(values) or values[i] is None]
    require(not missing,f"{label}：第 {', '.join(missing)} 名未配置，请在规则工作台填写后启用",409)


def active(conn):
    return conn.execute("SELECT r.* FROM active_rules a JOIN rules r USING(version)").fetchone()


def half(date, config):
    return 1 if date.astimezone(ZoneInfo(config["timezone"])).month < config["calendar"]["half_boundary"] else 2


def date_in_zone(season,month,kind,config):
    cal=config["calendar"]
    return datetime(season,month,cal["day"][kind],cal["hour"],tzinfo=ZoneInfo(config["timezone"]))


def assignment_date(year, value):
    try:
        require(isinstance(value,str) and len(value)==5,"分配日期使用 MM-DD")
        return date.fromisoformat(f"{year:04d}-{value}")
    except ValueError:
        require(False,"无效分配日期，日期需适用于每年")


def league_size(config):
    return config.get("league",{}).get("seats",15)


def major_limits(config,options=None):
    options=options or {}
    participants=options.get("entrant_count",config.get("major_entrants",league_size(config)))
    direct=options.get("major_direct",config["major_direct"])
    qualifying=options.get("major_qualifying",config["major_qualifying"])
    require(2<=participants<=league_size(config) and direct<participants
            and 1<=qualifying<=participants-direct and direct+qualifying>=2,"Major 参赛人数与晋级名额不一致")
    return participants


def season_seat_half(when,config):
    local=when.astimezone(ZoneInfo(config["timezone"]))
    dates=config.get("league",LEAGUE_DEFAULT)["dates"]
    return 2 if local.date()>=assignment_date(local.year,dates[1]) else 1


def seat_cutoff(year,period,config):
    day=assignment_date(year,config["league"]["dates"][period-1])
    return datetime(day.year,day.month,day.day,tzinfo=ZoneInfo(config["timezone"]))


def legacy_to_current(config):
    if "league" in config:
        return config
    return {**config,"league":LEAGUE_DEFAULT,"major_entrants":24,"major_direct":10,"major_qualifying":6,
            **{key:config[key]+[None]*(MAX_SEATS-len(config[key])) for key in ("rank_points","quarter_multipliers")}}
