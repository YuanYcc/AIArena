export class ApiError extends Error {
  constructor(public status: number, message: string){ super(message); }
}

export async function api<T>(path:string, data?:unknown):Promise<T> {
  const response=await fetch(path,data===undefined ? undefined : {
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data),
  });
  const result=await response.json();
  if(!response.ok){
    throw new ApiError(response.status,typeof result.detail==='string' ? result.detail : '请求失败');
  }
  return result as T;
}

export type EventInfo={id:string;name:string;kind:string;season:number;starts_at:string;status:string;sealed:boolean;test?:boolean};
export type MatchInfo={id:string;stage_name:string;status:string;left_model:string;right_model:string;
  winner:number|null;live:boolean;replay:boolean;sides?:Side[];standings?:Standing[]};
export type Side={id:string;name:string;members:string[]};
export type Standing=Side&{rank:number;score:number;active:number};
export type Phase={name:string;title:string;index:number;mode:string;completed:number;total:number;running:number;event_completed:number;event_total:number;
  queued:number;failed:number;unissued:number;eta_seconds:number|null;sides:Side[];
  statistics:{entity:string;label:string;kind:string;matches:number;wins:number;draws:number;points:string|number;score:number;
    win_rate:string|number;draw_rate:string|number;mean_rank:string|number;deviation:string|number}[]};
export type LeaguePolicy={seats:number;direct:number;play_in:number;dates:string[];play_in_format:string|null};
export type Allocation={
  season:number;half:number;status:string;starts_at:string;event_id:string|null;
  direct:string[];candidates:string[];winners:string[];policy:LeaguePolicy;note:string|null;
};
export type BracketRound={round:number;count:number;byes:string[];pairs:{models:string[];winner:string|null}[]};
export type Overview={season:number;seasons:number[];events:EventInfo[];ranking:{id:string;name:string;vendor:string;
  status:string;points:string;rank:number;seat_position:number|null}[];timezone:string;
  seat_limit:number;seat_half:number;allocations:Allocation[];seat_dates:string[];
  major:{event_id:string;direct:string[];sealed:boolean}|null};
export type EventDetail={event:EventInfo;qualification:{direct:string[];qualifying:string[]}|null;
  allocation:Allocation|null;stages:{name:string;complete:boolean;ranking:string[]|null;bracket:BracketRound[]|null;
  format:string;title?:string;entrants:string[];advanced?:string[];knocked_out?:string[];awaiting_selection?:boolean}[];
  matches:MatchInfo[];total:number;phase?:Phase;final_ranking?:string[]};
export type GameState={positions:number[][];scores:number[];crystals:number[][];size?:number;teams?:number[];out?:number[]};
export type MatchView={players:string[];state:string;progress:(GameState&{turn:number})|null;winner:number|null;
  event_id?:string;event_status?:string;started_at?:string;ended_at?:string;
  game?:string;seed?:string;sides?:Side[];versions?:string[];
  result_revision:number|null;replay:{initial:GameState;rounds:{actions:string[];hash:string;state?:GameState}[];
    winner:number|null;final?:GameState;standings?:Standing[]}|null};
export const states:Record<string,string>={draft:'筹备中',locked:'名单锁定',running:'进行中',paused:'已暂停',
  complete:'已完成',completed:'已完成',cancelled:'已取消',terminated:'已终止',queued:'等待执行',leased:'进行中',
  done:'已完成',failed:'待复核',ready:'已就绪',rejected:'构建拒绝',active:'可参赛',retired:'已退役',banned:'禁赛',manual_required:'待人工分配',awaiting_rules:'待确认赛制',
  awaiting_builds:'等待构建',playing:'资格赛进行中',review:'待复核',reverted:'已撤销'};
export const kinds:Record<string,string>={monthly:'月度赛',quarterly:'季度赛',major:'Major',challenge:'挑战赛',special:'特别赛',invitational:'邀请赛',play_in:'Play-In'};
export const stages:Record<string,string>={main:'正式赛',qualifying:'资格赛',playoffs:'Playoffs',play_in:'Play-In'};
export function formatDate(value:string,zone?:string){
  return new Intl.DateTimeFormat('zh-CN',{dateStyle:'medium',timeStyle:'short',timeZone:zone}).format(new Date(value));
}
export type ModelProfile={
  model:{id:string;name:string;vendor:string;family:string;tier:string;version:string;status:string;bio:string};
  season:number;seasons:number[];seat_half:number;seat:number|null;challenger_rank:number|null;points:string|number;rank:number;
  record:{played:number;wins:number;draws:number;losses:number};
  recent:{id:string;event_id:string;event_name:string;recorded_at:string;opponent_id:string;opponent_name:string;
    replay:boolean;outcome:'win'|'draw'|'loss'}[];
};
