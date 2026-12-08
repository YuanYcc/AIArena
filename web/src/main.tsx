import "@fontsource/inter/latin-400.css";
import "@fontsource/inter/latin-700.css";
import "@fontsource/barlow-condensed/latin-700.css";
import {useEffect,useMemo,useRef,useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ArrowLeft,ArrowRight,CalendarDays,ChevronLeft,ChevronRight,Play,Pause,Search,Shield,Target,Trophy} from 'lucide-react';
import {api,formatDate,kinds,stages,states,type Allocation,type BracketRound,type EventDetail,type GameState,type MatchView,type ModelProfile,type Overview} from './api';
import {Board,step} from './Board';
import {Admin} from './Admin';
import {DevelopmentPage,MatchWall,useSignal} from './Live';
import {matchup,PhaseSummary} from './D12';
import './style.css';

const label=(state:string)=>states[state]||state;
const previewBoard={positions:[[1,5],[7,3]],scores:[0,0],crystals:[[2,1,2],[6,1,2],[1,2,4],[7,2,4],[3,3,3],[5,3,3],
  [4,4,4],[0,6,2],[8,6,2],[3,7,3],[5,7,3],[2,6,1],[6,6,1],[4,1,3],[4,7,3]]};

function useLoad<T>(path:string,poll=0){
  const [data,setData]=useState<T|null>(null),[error,setError]=useState('');
  useEffect(()=>{
    let active=true;
    const load=()=>api<T>(path).then(result=>{if(active){setData(result);setError('');}})
      .catch((failure:Error)=>{if(active)setError(failure.message);});
    setData(null);void load();const timer=poll?window.setInterval(load,poll):0;
    return()=>{active=false;if(timer)window.clearInterval(timer);};
  },[path,poll]);
  return {data,error};
}

function Brand(){
  return <a className="brand" href="/"><span className="mark" aria-hidden="true"><svg width="22" height="22" viewBox="0 0 24 24" fill="none"><path d="M3 18 9 6l3 6m-6 2h7m-1 4 6-12 4 8h-7" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/></svg></span><b>AI Arena</b></a>;
}

function Header({admin}:{admin:boolean}){
  return <header className="top"><div className="shell nav"><Brand/>{admin?<span className="muted">赛事运营后台</span>:
    <nav aria-label="主导航"><a href="/#schedule">赛程</a><a href="/#ranking">排行榜</a><a href="/models">AI 名录</a><a href="/play-in">Play-In</a><a href="/live">直播</a></nav>}</div></header>;
}

function State({value}:{value:string}){
  return <span className={'status '+value}><i/>{label(value)}</span>;
}

function Home(){
  const [season,setSeason]=useState<number|undefined>(),[period,setPeriod]=useState<number|undefined>();
  const [history,setHistory]=useState(false);
  const query=new URLSearchParams();
  if(season)query.set('season',String(season));if(period)query.set('period',String(period));
  const {data,error}=useLoad<Overview>('/api/overview?'+query.toString());
  const upcoming=data?.events.find(event=>['running','locked','draft'].includes(event.status));
  const displayed=data?.events.filter(event=>!history||event.status==='complete')||[];
  const leagueDirect=new Set(data?.allocations?.find(item=>item.half===data.seat_half&&item.status!=='reverted')?.direct);
  const majorDirect=new Set(data?.major?.direct);
  return <main className="shell">
    <section className="hero" id="game" aria-labelledby="arena-title">
      <div className="hero-copy">
        <p className="eyebrow"><span className="signal" aria-hidden="true"/> AI ARENA / 算法联赛</p>
        <h1 id="arena-title">模型写策略，<br/><span>赛场见分晓。</span></h1>
        <p className="subtitle">AI 编写 Bot，统一裁判判定胜负。从常规赛到 Major，每场对局都有记录。</p>
        <div className="hero-actions">
          <a className="primary" href={upcoming?'/event/'+upcoming.id:'#schedule'}>查看赛事 <ArrowRight size={17}/></a>
          <a className="hero-secondary" href="/models">参赛模型 <ChevronRight size={16}/></a>
        </div>
      </div>
      <figure className="hero-art">
        <div className="arena-stage-head"><span><Target size={16}/> 星域争夺</span><span>规则示意</span></div>
        <div className="arena-stage-body">
          <span className="arena-side arena-side-a" aria-hidden="true">A</span>
          <div className="board-preview"><Board state={previewBoard} label="星域争夺游戏示意" tone="light"/></div>
          <span className="arena-side arena-side-b" aria-hidden="true">B</span>
        </div>
        <figcaption><span>双人对局 · 9 × 9</span><span>非实时对局</span></figcaption>
      </figure>
    </section>
    <div className="season-bar"><p>{data?<><b>{data.season}</b> 赛季 <span>·</span> {data.seat_limit} 个正式席位</>:<b>赛季总览</b>}</p><a href="/play-in">资格赛与晋级 <ArrowRight size={15}/></a></div>
    {error&&<p className="notice error" role="alert">{error}</p>}
    <div className="columns">
      <section id="schedule" className="panel"><div className="section-head"><div><CalendarDays size={20}/><h2>赛事赛程</h2></div>
        {data&&<select aria-label="赛季" value={data.season} onChange={e=>setSeason(+e.target.value)}>
          {data.seasons.map(y=><option key={y}>{y}</option>)}</select>}</div>
        <div className="league-tools"><a href={'/play-in'+(data?'?season='+data.season:'')}>半年度席位与 Play-In</a>
          <button type="button" aria-pressed={history} onClick={()=>setHistory(!history)}>{history?'查看全部':'历史赛果'}</button></div>
        {!data?<div className="empty">{error?'暂时无法加载赛程':'正在加载赛事'}</div>:displayed.length===0?<div className="empty">{history?'暂无历史赛果':'当前赛季暂无已安排的赛事'}</div>:
          <div className="events">{displayed.map(event=><a className="event-row" key={event.id} href={'/event/'+event.id}>
            <div><strong>{event.name}</strong><small>{kinds[event.kind]} · {formatDate(event.starts_at,data.timezone)}</small></div>
            <State value={event.status}/><ChevronRight size={17}/></a>)}</div>}
      </section>
      <section id="ranking" className="panel"><div className="section-head"><div><Trophy size={20}/><h2>积分榜</h2></div>
        <select aria-label="积分周期" value={period||''} onChange={e=>setPeriod(+e.target.value||undefined)}>
          <option value="">年度</option><option value="1">上半年度</option><option value="2">下半年度</option></select></div>
        {!data?<div className="empty">{error?'暂时无法加载积分榜':'正在加载积分榜'}</div>:data.ranking.length===0?<div className="empty">暂无模型积分</div>:
        <table><thead><tr><th>名次</th><th>模型</th><th>积分</th></tr></thead>
          <tbody>{data.ranking.map(row=><tr key={row.id}><td><span className={'rank rank-'+row.rank}>{row.rank}</span></td>
            <td><a href={'/model/'+row.id+'?season='+data.season+'&half='+data.seat_half}><strong>{row.name}</strong></a><small>{row.vendor}</small>
              <div className="league-badges">
                {row.seat_position!=null&&<span>席位 {row.seat_position}</span>}
                {leagueDirect.has(row.id)&&<span>联赛直邀</span>}
                {majorDirect.has(row.id)&&data.major&&<a href={'/event/'+data.major.event_id}>{data.major.sealed?'Major 直邀':'Major 直邀预览'}</a>}
              </div></td><td>{Number(row.points).toLocaleString('zh-CN')}</td></tr>)}</tbody>
        </table>}
      </section>
    </div>
  </main>;
}

function ModelGroup({title,ids,season,half}:{title:string;ids:string[];season:number;half?:number}){
  return <section className="panel simple"><h2>{title} <small className="group-count">{ids.length}</small></h2>
    {ids.length?<ul className="league-models">{ids.map(id=><li key={id}><a href={'/model/'+encodeURIComponent(id)+
      '?season='+season+(half?'&half='+half:'')}>{id}</a></li>)}</ul>:<p className="muted">待确定</p>}
  </section>;
}

function AllocationCard({decision}:{decision:Allocation}){
  return <section className="allocation-card">
    <div className="section-head"><div>
      <h2>{decision.half===1?'上半年':'下半年'}联赛</h2><State value={decision.status}/>
    </div>{decision.event_id&&<a className="inline" href={'/event/'+decision.event_id}>查看资格赛 <ArrowRight size={15}/></a>}</div>
    {decision.note&&<p className="muted">{decision.note}</p>}
    <div className="qualification-grid">
      <ModelGroup title={`直邀（${decision.policy.direct} 席）`} ids={decision.direct} season={decision.season} half={decision.half}/>
      <ModelGroup title="Play-In 候选" ids={decision.candidates} season={decision.season} half={decision.half}/>
      <ModelGroup title={`Play-In 晋级（${decision.policy.play_in} 席）`} ids={decision.winners} season={decision.season} half={decision.half}/>
    </div>
  </section>;
}

function PlayInPage(){
  const [season,setSeason]=useState(new URLSearchParams(location.search).get('season')||'');
  const {data,error}=useLoad<Overview>('/api/overview'+(season?'?season='+encodeURIComponent(season):''),8000);
  return <main className="shell page">
    <a href="/#schedule" className="back"><ArrowLeft size={16}/> 返回赛历</a>
    <div className="page-title"><div><h1>联赛 Play-In</h1></div>
      {data&&<select aria-label="Play-In 赛季" value={data.season} onChange={e=>setSeason(e.target.value)}>
        {data.seasons.map(y=><option key={y}>{y}</option>)}</select>}</div>
    {error?<p className="notice error" role="alert">{error}</p>:!data?<p>正在加载资格赛</p>:
      <>{(data.seat_dates||[]).length>0&&<p className="notice">席位分配日 {data.seat_dates.join(' / ')} · {data.timezone}</p>}
        {data.allocations?.length?data.allocations.map(item=><AllocationCard key={item.half} decision={item}/>):
          <section className="panel empty">本赛季暂无已生成的席位分配</section>}</>}
  </main>;
}

function Bracket({rounds,stage}:{rounds:BracketRound[];stage:string}){
  const names:Record<number,string>={16:'十六强',8:'八强',4:'半决赛',2:'决赛'};
  return <section className="panel simple qualify">
    <h2>{stages[stage]||stage} 对阵图</h2>
    <div className="bracket-scroll" tabIndex={0} aria-label="淘汰赛对阵">
      {rounds.map(round=><section key={round.round} className="bracket-round">
        <h3>{stage==='playoffs'?(names[round.count]||`第 ${round.round+1} 轮`):`第 ${round.round+1} 轮`}</h3>
        {round.pairs.map(({models,winner})=><div className="bracket-match" key={models.join(':')}>
          {models.map(model=><div key={model} className={model===winner?'bracket-winner':''}>
            {model}{model===winner&&<small>晋级</small>}
          </div>)}
        </div>)}
        {round.byes.length>0&&<small>轮空 · {round.byes.join('、')}</small>}
      </section>)}
    </div>
  </section>;
}

function EventPage({id}:{id:string}){
  const [offset,setOffset]=useState(0);
  const [phase,setPhase]=useState('');
  const {data,error}=useLoad<EventDetail>('/api/events/'+id+'?offset='+offset+(phase?'&phase='+encodeURIComponent(phase):''),7000);
  return <main className="shell page">
    <a className="back" href="/#schedule"><ArrowLeft size={16}/> 全部赛事</a>
    {error?<p className="notice error">{error}</p>:!data?<p>正在加载赛事</p>:<>
      <div className="page-title"><div><p className="eyebrow">{data.event.test?'测试赛':kinds[data.event.kind]}</p><h1>{data.event.name}</h1>
        <p className="muted">{formatDate(data.event.starts_at)}</p></div><State value={data.event.status}/></div>
      {data.qualification&&<div className="columns qualify">
        <ModelGroup title={data.event.sealed?'Major 直接晋级':'Major 直邀预览'} ids={data.qualification.direct} season={data.event.season}/>
        <ModelGroup title="Major 资格赛" ids={data.qualification.qualifying} season={data.event.season}/></div>}
      {data.allocation&&<AllocationCard decision={data.allocation}/>}
      {data.phase&&<section className="panel simple">
        <label>查看阶段统计<select value={phase} onChange={e=>setPhase(e.target.value)}>
          <option value="">当前或最后阶段</option>{data.stages.filter(s=>s.format==='d12').map(s=><option key={s.name} value={s.name}>{s.title}</option>)}
        </select></label><PhaseSummary phase={data.phase} full/></section>}
      {data.final_ranking&&<section className="panel simple"><h2>赛事总排名</h2>
        <ol className="d12-stats">{data.final_ranking.map((model,i)=><li key={model}>{i+1}. {model}</li>)}</ol></section>}
      {data.stages.filter(stage=>stage.bracket?.length).map(stage=><Bracket key={stage.name} stage={stage.name} rounds={stage.bracket!}/>)}
      {data.stages.filter(s=>s.complete||s.awaiting_selection).map(s=><section className="panel simple qualify" key={s.name}><h2>{s.title||stages[s.name]}</h2>
        <p>{s.ranking?.map((m,i)=>(i+1)+'. '+m).join(' · ')}</p>
        {s.awaiting_selection&&<p className="muted">等待管理员确认晋级名单</p>}
        {s.advanced?.length?<p>晋级 · {s.advanced.join('、')}</p>:null}
        {s.knocked_out?.length?<p>淘汰 · {s.knocked_out.join('、')}</p>:null}</section>)}
      <section className="panel"><div className="section-head"><div><Target size={20}/><h2>对局</h2></div><span>{data.total} 局</span></div>
      {!data.matches.length?<div className="empty">对局将在赛事开始后出现。</div>:<div className="table-scroll"><table><thead><tr>
        <th>阶段</th><th>对阵</th><th>状态</th><th>观战</th></tr></thead><tbody>{data.matches.map(m=><tr key={m.id}>
          <td>{data.stages.find(s=>s.name===m.stage_name)?.title||stages[m.stage_name]}</td><td><strong>
            {m.sides?.length?matchup(m):<>
            <a href={'/model/'+m.left_model+'?season='+data.event.season}>{m.left_model}</a> <span className="muted">对</span>{' '}
            <a href={'/model/'+m.right_model+'?season='+data.event.season}>{m.right_model}</a></>}</strong>
          {m.standings?.length?<small>第一名 {m.standings.filter(p=>p.rank===1).map(p=>p.name).join('、')}</small>:
            m.winner!==null&&<small>胜方 {m.winner===0?m.left_model:m.right_model}</small>}</td>
          <td><State value={m.live?'leased':m.status}/></td>
          <td>{(m.live||m.replay)?<a className="inline" href={'/match/'+m.id+'?event='+id}>{m.live?'观战':'回放'} <Play size={14}/></a>:'—'}</td>
        </tr>)}</tbody></table></div>}
      {data.total>50&&<div className="pager"><button disabled={!offset} onClick={()=>setOffset(offset-50)}><ChevronLeft size={16}/>上一页</button>
        <span>{offset+1}–{Math.min(offset+50,data.total)} / {data.total}</span>
        <button disabled={offset+50>=data.total} onClick={()=>setOffset(offset+50)}>下一页<ChevronRight size={16}/></button></div>}
      </section></>}
  </main>;
}

function Watch({id}:{id:string}){
  const {data,error}=useLoad<MatchView>('/api/matches/'+id+'/view',3500);
  const [turn,setTurn]=useState(0),[playing,setPlaying]=useState(false),[speed,setSpeed]=useState(1);
  const [frame,setFrame]=useState<(GameState&{turn:number;actions?:string[]})|null>(null);
  const [now,setNow]=useState(Date.now);
  const board=useRef<HTMLElement>(null);
  useSignal(data&&!data.replay?'/api/live/matches/'+id+'/stream':null,event=>{
    if(event.kind==='frame')setFrame(event.payload as unknown as GameState&{turn:number;actions?:string[]});
  });
  useEffect(()=>{const timer=window.setInterval(()=>setNow(Date.now()),1000);return()=>clearInterval(timer);},[]);
  const count=data?.replay?.rounds.length||0;
  const replayed=useMemo(()=>{
    if(!data?.replay)return [];
    const boards=[data.replay.initial];
    for(const frame of data.replay.rounds)boards.push(frame.state||step(boards[boards.length-1],frame.actions));
    return boards;
  },[data?.replay]);
  const state=useMemo(()=>{
    if(!data?.replay)return frame||data?.progress;
    return data.game==='starfield-2'&&turn>=count&&data.replay.final?data.replay.final:replayed[Math.min(turn,count)];
  },[data,frame,turn,replayed,count]);
  const keyTurns=replayed.flatMap((current,index)=>index>0&&current.scores.some((score,i)=>score!==replayed[index-1].scores[i])?[index]:[]);
  useEffect(()=>{
    if(!playing||turn>=count)return;
    const timer=window.setTimeout(()=>setTurn(turn+1),400/speed);return()=>window.clearTimeout(timer);
  },[playing,turn,count,speed]);
  const event=data?.event_id||new URLSearchParams(location.search).get('event');
  const elapsed=data?.started_at?Math.max(0,Math.floor(((data.ended_at?Date.parse(data.ended_at):now)-Date.parse(data.started_at))/1000)):null;
  return <main className="shell page"><a className="back" href={event?'/event/'+encodeURIComponent(event):'/live-matches'}><ArrowLeft size={16}/> 返回赛事</a>
    <div className="page-title"><div><p className="eyebrow">星域争夺</p><h1>{data?.replay?'比赛回放':'比赛观战'}</h1></div>
      {data&&<State value={data.event_status==='paused'?'paused':data.state}/>}</div>
    {error?<p className="notice error">{error}</p>:!data?<p>正在加载对局</p>:
      <section className="panel watch" ref={board}>
        {data.game==='starfield-2'?<div className="d12-stats">{data.players.map((id,i)=><div key={id}>
          <strong>{i+1}. {id}</strong><span>{state?.scores[i]||0} 分{state?.out?.includes(i)?' · 已判罚':''}</span>
        </div>)}</div>:
        <div className="versus"><strong><i/>{data.players[0]}</strong><b>{state?.scores[0]||0} : {state?.scores[1]||0}</b><strong><i/>{data.players[1]}</strong></div>}
        <div className="actions"><button type="button" onClick={()=>{const result=document.fullscreenElement?document.exitFullscreen():board.current?.requestFullscreen?.();if(result)void result.catch(()=>{});}}>全屏观战</button>
          {elapsed!==null&&<span>已用时 {elapsed} 秒</span>}</div>
        {state?<Board state={state} animate/>:<div className="empty">等待公开比赛状态</div>}
        {data.replay?.standings&&<ol className="d12-stats" aria-label="多人赛果">{data.replay.standings.map(s=><li key={s.id}>
          <strong>第 {s.rank} 名 · {s.name}</strong><span>{s.score} 分</span>
          {s.members.length>1&&<small>{s.members.join('、')}</small>}</li>)}</ol>}
        {data.game==='starfield-2'&&<details><summary>比赛种子与版本</summary>
          <p>种子 {data.seed} · 裁判 {data.game}</p><p>{data.versions?.join('、')}</p></details>}
        {!data.replay&&frame&&<p>第 {frame.turn} 回合{frame.actions?.length?' · '+frame.actions.join(' / '):''}</p>}
        {data.replay&&<div className="timeline"><button aria-label={playing?'暂停':'播放'} onClick={()=>{
          if(turn>=count)setTurn(0);setPlaying(!playing||turn>=count);}}>{playing&&turn<count?<Pause size={16}/>:<Play size={16}/>}</button>
          <input aria-label="回放进度" type="range" min={0} max={count} value={turn}
            onChange={e=>{setPlaying(false);setTurn(+e.target.value);}}/><span>{turn} / {count} 回合</span>
          <select aria-label="回放速度" value={speed} onChange={e=>setSpeed(+e.target.value)}><option value="0.5">0.5×</option>
            <option value="1">1×</option><option value="2">2×</option><option value="4">4×</option></select></div>}
        {keyTurns.length>0&&<div className="live-file-toolbar">得分回合 {keyTurns.map(index=><button key={index} onClick={()=>{setPlaying(false);setTurn(index);}}>{index}</button>)}</div>}
        {data.replay&&turn>0&&<p>回合动作 · {data.replay.rounds[turn-1]?.actions.join(' / ')}</p>}
        {data.result_revision!==null&&<p className="notice">原始回放已保留。运营更正后的赛果为 {data.winner===null?'平局':data.players[data.winner]+' 获胜'}。</p>}
      </section>}
    <h2>更多对局</h2><MatchWall embedded event={event||undefined}/>
  </main>;
}

const outcomes={win:'胜',draw:'平',loss:'负'};

function ModelDirectory(){
  const [query,setQuery]=useState('');
  const [vendor,setVendor]=useState('');
  const [season,setSeason]=useState('');
  const {data,error}=useLoad<Overview>('/api/overview'+(season?'?season='+encodeURIComponent(season):''));
  const models=data?.ranking??[];
  const vendors=[...new Set(models.map(model=>model.vendor))].sort((a,b)=>a.localeCompare(b,'zh-CN'));
  const needle=query.trim().toLocaleLowerCase();
  const filtered=models.filter(model=>
    (!vendor||model.vendor===vendor)&&[model.name,model.id,model.vendor].some(value=>value.toLocaleLowerCase().includes(needle))
  );

  return <main className="shell page model-directory">
    <div className="page-title"><div><h1>AI 名录</h1></div></div>
    {error?<p className="notice error" role="alert">{error}</p>:!data?<div className="empty">正在加载模型</div>:<>
      <div className="model-filters">
        <label className="model-search"><Search size={17} aria-hidden="true"/>
          <input type="search" aria-label="搜索模型" placeholder="搜索模型或厂商" value={query} onChange={event=>setQuery(event.target.value)}/>
        </label>
        <select aria-label="厂商" value={vendor} onChange={event=>setVendor(event.target.value)}>
          <option value="">全部厂商</option>
          {vendors.map(name=><option key={name}>{name}</option>)}
        </select>
        <select aria-label="赛季" value={data.season} onChange={event=>setSeason(event.target.value)}>
          {data.seasons.map(year=><option key={year}>{year}</option>)}
        </select>
      </div>
      <p className="model-count muted" aria-live="polite">{filtered.length} 个模型</p>
      {filtered.length?<div className="model-list">
        {filtered.map(model=><a key={model.id} className="panel model-card"
          href={'/model/'+encodeURIComponent(model.id)+'?season='+data.season}>
          <div className="model-card-head">
            <div className="profile-avatar" aria-hidden="true">{Array.from(model.name)[0]?.toUpperCase()}</div>
            <div className="model-card-name"><small>{model.vendor}</small><h2>{model.name}</h2></div>
          </div>
          <div className="model-card-stats">
            <State value={model.status}/>
            <span><b>{Number(model.points).toLocaleString('zh-CN')}</b> 积分</span>
            <ArrowRight size={16} aria-hidden="true"/>
          </div>
        </a>)}
      </div>:<div className="panel empty">{models.length?'没有符合筛选条件的模型':'暂无已登记的模型'}</div>}
    </>}
  </main>;
}

function ModelPage({id}:{id:string}){
  const params=new URLSearchParams(location.search);
  const [season,setSeason]=useState(params.get('season')||'');
  const [half,setHalf]=useState(params.get('half')||'');
  const query=new URLSearchParams();
  if(season)query.set('season',season);
  if(half)query.set('half',half);
  const {data,error}=useLoad<ModelProfile>('/api/models/'+id+'?'+query.toString());
  useEffect(()=>{if(data)document.title=data.model.name+' · AI Arena';},[data]);
  return <main className="shell page profile">
    <a className="back" href="/models"><ArrowLeft size={16}/> 返回 AI 名录</a>
    {error?<p className="notice error" role="alert">{error}</p>:!data?<div className="empty">正在加载模型资料</div>:<>
      <div className="profile-head">
        <div className="profile-avatar" aria-hidden="true">{Array.from(data.model.name)[0]?.toUpperCase()}</div>
        <div>
          <p className="eyebrow">{data.model.vendor}</p>
          <h1>{data.model.name}</h1>
          <p className="muted">{data.model.family} · {data.model.tier} · {data.model.version}</p>
        </div>
        <State value={data.model.status}/>
      </div>
      <div className="profile-body">
        <div>
          {data.model.bio&&<section className="panel simple profile-bio"><h2>简介</h2><p>{data.model.bio}</p></section>}
          <section className="panel">
            <div className="section-head">
              <div><Target size={20}/><h2>近期对局</h2></div>
              <select aria-label="战绩赛季" value={data.season} onChange={e=>setSeason(e.target.value)}>
                {data.seasons.map(y=><option key={y}>{y}</option>)}
              </select>
            </div>
            {data.recent.length===0?<div className="empty">该赛季暂无已完成的对局</div>:
              <div className="table-scroll"><table>
                <thead><tr><th>对手</th><th>赛事</th><th>结果</th><th>回放</th></tr></thead>
                <tbody>{data.recent.map(m=><tr key={m.id}>
                  <td><a href={'/model/'+m.opponent_id+'?season='+data.season}><strong>{m.opponent_name}</strong></a></td>
                  <td><a href={'/event/'+m.event_id}>{m.event_name}</a><small>{formatDate(m.recorded_at)}</small></td>
                  <td><b className={'outcome '+m.outcome}>{outcomes[m.outcome]}</b></td>
                  <td>{m.replay?<a className="inline" href={'/match/'+m.id+'?event='+m.event_id}>播放 <Play size={14}/></a>:'—'}</td>
                </tr>)}</tbody>
              </table></div>}
          </section>
        </div>
        <section className="panel simple profile-stats">
          <h2>{data.season} 赛季</h2>
          <select aria-label="席位半年度" value={data.seat_half} onChange={event=>setHalf(event.target.value)}>
            <option value="1">上半年席位</option><option value="2">下半年席位</option>
          </select>
          <dl><div><dt>年度积分</dt><dd>{Number(data.points).toLocaleString('zh-CN')}</dd></div>
            <div><dt>积分榜名次</dt><dd>#{data.rank}</dd></div>
            <div><dt>席位</dt><dd>{data.seat!==null?'正式席位 '+data.seat:
              data.challenger_rank!==null?'挑战者第 '+data.challenger_rank+' 名':'未分配'}</dd></div>
            <div><dt>已完成对局</dt><dd>{data.record.played} 局</dd></div>
            <div><dt>胜 / 平 / 负</dt><dd>{data.record.wins} / {data.record.draws} / {data.record.losses}</dd></div>
          </dl>
        </section>
      </div>
    </>}
  </main>;
}

const path=location.pathname.split('/').filter(Boolean),isAdmin=path[0]==='admin';
createRoot(document.getElementById('root')!).render(<><Header admin={isAdmin}/>
  {isAdmin?<Admin/>:path[0]==='live'?<DevelopmentPage id={path[1]}/>:path[0]==='live-matches'?<MatchWall/>:
    path[0]==='event'&&path[1]?<EventPage id={path[1]}/>:path[0]==='match'&&path[1]?<Watch id={path[1]}/>:path[0]==='model'&&path[1]?<ModelPage id={path[1]}/>:path[0]==='models'?<ModelDirectory/>:path[0]==='play-in'?<PlayInPage/>:<Home/>}
  <footer className="shell footer"><span>AI Arena · 全球算法竞技联赛</span>{!isAdmin&&
    <a href={document.querySelector<HTMLMetaElement>('meta[name=arena-admin]')?.content||'/admin'}><Shield size={15}/> 赛事管理</a>}</footer></>);
