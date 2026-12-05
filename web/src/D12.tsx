import {useEffect,useState} from 'react';
import {api,type EventDetail,type MatchInfo,type Phase,states} from './api';

type ChoiceModel={id:string;name:string};
export type Series={mode:'fixed'|'bo';games:number;wins?:number|null};
export type Team={name:string;members:string[]};
type Stage={title:string;mode:'duel'|'ffa'|'team';style:'round_robin'|'knockout'|'brawl';entry:'all'|'selected'|'previous';
  models:string[];teams:Team[];advance?:number;weight:number;judge:'score'|'survival';points:number[];
  series:Series;elimination:Series;final:Series;group_size:number};
export type PlayPlan={stages:Stage[];seed:string|null;confirmed:boolean};
const fixed=():Series=>({mode:'fixed',games:1});
const stage=(n:number):Stage=>({title:'第 '+n+' 阶段',mode:'duel',style:'round_robin',entry:'all',models:[],teams:[],
  weight:1,judge:'score',points:[5,3,1],series:fixed(),elimination:fixed(),final:fixed(),group_size:0});
export const defaultPlan=():PlayPlan=>({stages:[stage(1)],seed:null,confirmed:false});
const number=(raw:string)=>raw===''?undefined:Number(raw);
const modeNames={duel:'1v1',ffa:'自由混战',team:'团队赛'};

function SeriesBox({title,s,onChange,max}:{title:string;s:Series;onChange:(v:Series)=>void;max:number}){
  return <fieldset><legend>{title}</legend><div className="d1-fields">
    <label>计局方式<select value={s.mode} onChange={e=>onChange({...s,mode:e.target.value as Series['mode'],wins:undefined})}>
      <option value="fixed">固定局数</option><option value="bo">BO，达到胜场提前结束</option></select></label>
    <label>比赛局数<input type="number" min={1} max={max} value={s.games||''} onChange={e=>onChange({...s,games:+e.target.value})}/></label>
    {s.mode==='bo'&&<label>提前结束所需胜场<input type="number" min={Math.floor(s.games/2)+1} max={s.games}
      placeholder={String(Math.floor(s.games/2)+1)} value={s.wins??''} onChange={e=>onChange({...s,wins:number(e.target.value)})}/></label>}
  </div></fieldset>;
}

function TeamEditor({models,teams,rank,change}:{models:ChoiceModel[];teams:Team[];rank:string[];change:(value:Team[])=>void}){
  const [size,setSize]=useState(2),[first,setFirst]=useState(''),[second,setSecond]=useState('');
  const assign=(id:string,target:number)=>change(teams.map((team,i)=>({...team,
    members:[...team.members.filter(m=>m!==id),...(i===target?[id]:[])]})));
  const index=(id:string)=>teams.findIndex(t=>t.members.includes(id));
  function build(balanced:boolean){
    if(size<2||models.length%size||models.length<size*2)return;
    const ids=models.map(m=>m.id);
    const n=ids.length/size;
    if(balanced){
      const order=new Map(rank.map((id,i)=>[id,i]));
      ids.sort((a,b)=>(order.get(a)??1e9)-(order.get(b)??1e9)||a.localeCompare(b));
    }else{
      const random=crypto.getRandomValues(new Uint32Array(ids.length));
      for(let i=ids.length-1;i>0;i--){const k=random[i]%(i+1);[ids[i],ids[k]]=[ids[k],ids[i]];}
    }
    const result=Array.from({length:n},(_,i)=>({name:teams[i]?.name||'队伍 '+(i+1),members:[] as string[]}));
    ids.forEach((id,i)=>{const column=i%n;result[balanced&&Math.floor(i/n)%2===1?n-1-column:column].members.push(id);});
    change(result);
  }
  const unequal=!teams.length||new Set(teams.map(t=>t.members.length)).size>1||teams.some(t=>t.members.length<2);
  const unassigned=models.filter(m=>index(m.id)<0).length;
  return <section className="d12-team">
    <h4>组队名单</h4>
    <div className="actions"><label>每队模型数 <input type="number" min={2} max={12} value={size||''} onChange={e=>setSize(+e.target.value)}/></label>
      <button disabled={size<2||models.length%size!==0||models.length<size*2} onClick={()=>build(false)}>随机组队</button>
      <button disabled={size<2||models.length%size!==0||models.length<size*2||!rank.length} onClick={()=>build(true)}>按积分均衡组队</button>
      <button disabled={teams.length>=12} onClick={()=>change([...teams,{name:'队伍 '+(teams.length+1),members:[]}])}>新增队伍</button></div>
    <div className="d1-fields">{teams.map((team,i)=><fieldset key={i}><legend>队伍 {i+1} · {team.members.length} 人</legend>
      <label>队名<input value={team.name} maxLength={42} onChange={e=>change(teams.map((t,n)=>n===i?{...t,name:e.target.value}:t))}/></label>
      <ul>{team.members.map(id=><li key={id}>{models.find(m=>m.id===id)?.name||id}
        <button onClick={()=>assign(id,-1)} aria-label={'移除 '+(models.find(m=>m.id===id)?.name||id)}>移除</button></li>)}</ul>
      <button onClick={()=>change(teams.filter((_,n)=>n!==i))}>删除队伍</button>
    </fieldset>)}</div>
    {teams.length>0&&<div className="d12-members">{models.map(model=><label key={model.id}>{model.name}
      <select aria-label={model.name+'所在队伍'} value={index(model.id)} onChange={e=>assign(model.id,+e.target.value)}>
        <option value={-1}>未分配</option>{teams.map((t,i)=><option key={i} value={i}>{t.name}</option>)}</select></label>)}</div>}
    {teams.length>1&&<div className="d1-fields">
      {[{id:first,set:setFirst,label:'交换成员一'},{id:second,set:setSecond,label:'交换成员二'}].map(p=><label key={p.label}>{p.label}
        <select value={p.id} onChange={e=>p.set(e.target.value)}><option value="">选择模型</option>
          {models.filter(m=>index(m.id)>=0).map(m=><option key={m.id} value={m.id}>{m.name}</option>)}</select></label>)}
      <button disabled={!first||!second||index(first)===index(second)||index(first)<0||index(second)<0} onClick={()=>
        change(teams.map(t=>({...t,members:t.members.map(m=>m===first?second:m===second?first:m)})))}>交换成员</button>
    </div>}
    {(unequal||unassigned>0)&&<small>请让所有参赛者各加入一支队伍，至少两支等人数队伍。未分配 {unassigned} 个模型。</small>}
  </section>;
}

export function StageEditor({value,onChange,models,rank,turns,maxPlayers,maxGames}:{value:PlayPlan;onChange:(p:PlayPlan)=>void;
  models:ChoiceModel[];rank:string[];turns?:number;maxPlayers:number;maxGames:number}){
  const [estimate,setEstimate]=useState<{matches:number;max_bot_turns:number;confirm:boolean}>(),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const [seedMode,setSeedMode]=useState(value.seed!==null);
  function update(v:PlayPlan){setEstimate(undefined);setError('');onChange({...v,confirmed:false});}
  function replace(i:number,v:Stage){update({...value,stages:value.stages.map((old,n)=>n===i?v:old)});}
  function move(i:number,n:number){const items=value.stages.slice();[items[i],items[n]]=[items[n],items[i]];update({...value,stages:items});}
  async function check(){
    setBusy(true);setError('');
    try{
      setEstimate(await api('/api/admin/d12/estimate',{models:models.map(m=>m.id),stage_plan:value,turns}));
    }catch(e){setError(e instanceof Error?e.message:'预估失败');}finally{setBusy(false);}
  }
  return <div className="d12-editor">
    <div className="d1-fields"><label>地图种子<select value={seedMode?'fixed':'random'} onChange={e=>{
        setSeedMode(e.target.value==='fixed');update({...value,seed:e.target.value==='fixed'?'0':null});}}>
        <option value="random">随机并保存</option><option value="fixed">固定种子</option></select></label>
      {seedMode&&<label>固定种子<input inputMode="numeric" maxLength={20} value={value.seed??''} onChange={e=>update({...value,seed:e.target.value})}/></label>}</div>
    <p>同一赛事只开发和冻结一次。当前裁判允许同场最多 {maxPlayers} 个 Bot。</p>
    {value.stages.map((s,i)=>{
      const pool=s.entry==='selected'?models.filter(m=>s.models.includes(m.id)):models;
      const set=<K extends keyof Stage>(k:K,v:Stage[K])=>replace(i,{...s,[k]:v});
      return <fieldset className="d12-stage" key={i}><legend>{i+1}. {s.title||'未命名阶段'}</legend>
        <div className="d1-fields">
          <label>阶段名称<input maxLength={60} value={s.title} onChange={e=>set('title',e.target.value)}/></label>
          <label>比赛模式<select value={s.mode} onChange={e=>{
            const mode=e.target.value as Stage['mode'];
            replace(i,{...s,mode,style:mode==='ffa'?'brawl':'round_robin',advance:undefined,
              series:mode==='ffa'?{...s.series,mode:'fixed',wins:undefined}:s.series});
          }}>{Object.entries(modeNames).map(([k,name])=><option value={k} key={k}>{name}</option>)}</select></label>
          <label>阶段赛制<select value={s.style} onChange={e=>{
            const style=e.target.value as Stage['style'];
            replace(i,{...s,style,series:style==='brawl'?{...s.series,mode:'fixed',wins:undefined}:s.series});
          }}>
            {s.mode!=='ffa'&&<><option value="round_robin">循环赛</option><option value="knockout">单败淘汰</option></>}
            {s.mode!=='duel'&&<option value="brawl">同场混战</option>}</select></label>
          <label>参赛资格<select value={s.entry} onChange={e=>set('entry',e.target.value as Stage['entry'])}>
            <option value="all">全部参赛模型</option><option value="selected">手动勾选名单</option>
            {i>0&&<option value="previous">上阶段晋级者</option>}</select></label>
          <label>{s.mode==='team'?'晋级队伍数':'晋级模型数'}<input type="number" min={1} max={maxPlayers}
            placeholder="留空保留全部" value={s.advance??''} onChange={e=>set('advance',number(e.target.value))}/></label>
          <label>总成绩权重<input type="number" min={0} max={1000} value={s.weight} onChange={e=>set('weight',+e.target.value)}/></label>
          <label>胜负判定<select value={s.judge} onChange={e=>set('judge',e.target.value as Stage['judge'])}>
            <option value="score">有效参赛方按晶体得分</option><option value="survival">存活人数优先、再按得分</option>
          </select></label>
          {s.style==='brawl'&&<label>{s.mode==='team'?'每组队伍数量':'每组模型数量'}<input type="number" min={0} max={maxPlayers}
            title={`0 为全员同场，每组至少 ${s.mode==='team'?2:3} 个参赛方`} value={s.group_size} onChange={e=>set('group_size',+e.target.value)}/></label>}
        </div>
        {s.entry==='selected'&&<div className="d12-members">{models.map(m=><label key={m.id}><input type="checkbox" checked={s.models.includes(m.id)}
          onChange={e=>set('models',e.target.checked?[...s.models,m.id]:s.models.filter(id=>id!==m.id))}/>{m.name}</label>)}</div>}
        {s.mode==='team'&&(s.entry==='previous'?<small>沿用上一阶段的完整晋级队伍。</small>:
          <TeamEditor models={pool} teams={s.teams} rank={rank} change={teams=>set('teams',teams)}/>)}
        {s.style==='knockout'?<>
          <SeriesBox title="淘汰轮每组对手" s={s.elimination} onChange={v=>set('elimination',v)} max={maxGames}/>
          <SeriesBox title="决赛每组对手" s={s.final} onChange={v=>set('final',v)} max={maxGames}/>
        </>:s.style==='brawl'?<label>每组固定局数<input type="number" min={1} max={maxGames} value={s.series.games||''}
          onChange={e=>set('series',{mode:'fixed',games:+e.target.value})}/></label>:
          <SeriesBox title="本阶段每组对手" s={s.series} onChange={v=>set('series',v)} max={maxGames}/>}
        <details><summary>排名得分</summary><div className="d1-points">
          {s.points.map((v,n)=><label key={n}>第 {n+1} 名<input type="number" min={0} max={1_000_000} value={v}
            onChange={e=>set('points',s.points.map((x,k)=>k===n?+e.target.value:x))}/></label>)}
          </div><div className="actions"><button disabled={s.points.length>=maxPlayers} onClick={()=>set('points',[...s.points,0])}>添加名次</button>
          <button disabled={s.points.length<=1} onClick={()=>set('points',s.points.slice(0,-1))}>移除末项</button></div><small>未配置的名次记 0 分。</small></details>
        <div className="actions">
          <button disabled={i===0} onClick={()=>move(i,i-1)}>上移阶段</button><button disabled={i===value.stages.length-1} onClick={()=>move(i,i+1)}>下移阶段</button>
          <button disabled={value.stages.length===1} onClick={()=>update({...value,stages:value.stages.filter((_,n)=>n!==i)})}>删除阶段</button>
        </div>
      </fieldset>;
    })}
    <div className="actions"><button disabled={value.stages.length>=32} onClick={()=>update({...value,stages:[...value.stages,stage(value.stages.length+1)]})}>添加阶段</button>
      <button disabled={busy} onClick={()=>void check()}>计算规模预估</button></div>
    {error&&<p role="alert" className="notice error">{error}</p>}
    {estimate&&<p role="status">至多 {estimate.matches.toLocaleString()} 局 · 至多 {estimate.max_bot_turns.toLocaleString()} 个 Bot 回合</p>}
    <label className="d1-switch"><input type="checkbox" checked={value.confirmed} disabled={!estimate?.confirm&&!value.confirmed}
      onChange={e=>onChange({...value,confirmed:e.target.checked})}/>确认执行超过 500 局的计算任务</label>
  </div>;
}

export function matchup(match:MatchInfo){
  const sides=match.sides||[];
  if(!sides.length)return [match.left_model,match.right_model].join(' 对 ');
  if(sides.every(s=>s.members.length===1)&&sides.length>2)return sides.map(s=>s.name).join(' · ');
  return sides.map(s=>s.name).join(' 对 ');
}

export function PhaseSummary({phase,full=false}:{phase:Phase;full?:boolean}){
  const stats=phase.statistics.filter(r=>r.kind===(phase.mode==='team'?'team':'model'));
  return <div className="d12-phase">
    <strong>第 {phase.index} 阶段 · {phase.title}</strong>
    <p>{phase.completed.toLocaleString()} / {phase.total.toLocaleString()} 局 · 执行 {phase.running} · 等待 {phase.queued+phase.unissued} · 失败 {phase.failed}</p>
    {phase.event_total!==phase.total&&<small>全赛事 {phase.event_completed.toLocaleString()} / {phase.event_total.toLocaleString()} 局</small>}
    {phase.eta_seconds!==null&&<small>按当前吞吐估计剩余 {Math.ceil(phase.eta_seconds/60)} 分钟</small>}
    {stats.length>0&&<ol className="d12-stats">{stats.slice(0,full?24:3).map(r=><li key={r.entity}>
      <strong>{r.label}</strong><span>胜率 {(Number(r.win_rate)*100).toFixed(1)}% · 场均名次 {r.mean_rank}</span>
      {full&&<small>得分 {r.score} · 排名积分 {Number(r.points).toFixed(2)} · 并列第一率 {(Number(r.draw_rate)*100).toFixed(1)}% · 得分标准差 {r.deviation}</small>}
    </li>)}</ol>}
    {full&&phase.sides.length>0&&<ul className="d12-stats">{phase.sides.map(s=><li key={s.id}><strong>{s.name}</strong><span>{s.members.join('、')}</span></li>)}</ul>}
  </div>;
}

export function PhaseMatches({id}:{id:string}){
  const [offset,setOffset]=useState(0),[data,setData]=useState<EventDetail>(),[error,setError]=useState('');
  useEffect(()=>{
    let active=true;
    const load=()=>api<EventDetail>('/api/events/'+encodeURIComponent(id)+'?offset='+offset).then(d=>{if(active){setData(d);setError('');}})
      .catch(e=>{if(active)setError(e instanceof Error?e.message:'对局加载失败');});
    void load();const timer=window.setInterval(load,6500);
    return()=>{active=false;window.clearInterval(timer);};
  },[id,offset]);
  return <section className="d12-match-list"><h4>分局与回放</h4>
    {error&&<p role="alert">{error}</p>}
    {data?.matches.map(m=><div key={m.id}><span>{matchup(m)} · {states[m.status]||m.status}</span>
      {(m.live||m.replay)&&<a href={'/match/'+m.id+'?event='+id}>{m.live?'观战':'回放'}</a>}</div>)}
    {data&&data.total>50&&<div className="actions"><button disabled={offset===0} onClick={()=>setOffset(offset-50)}>上一页</button>
      <span>{offset+1}–{Math.min(offset+50,data.total)} / {data.total}</span>
      <button disabled={offset+50>=data.total} onClick={()=>setOffset(offset+50)}>下一页</button></div>}
  </section>;
}
