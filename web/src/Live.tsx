import {useCallback,useEffect,useRef,useState} from 'react';
import {Archive,ArrowRight,ChevronDown,Code2,Radio} from 'lucide-react';
import {api,formatDate,type GameState,type Phase,type Side,type Standing} from './api';
import {Board} from './Board';
import {Pages,toggleItem,useManagement,useSearch} from './Management';
import {PhaseMatches,PhaseSummary} from './D12';

type Signal={id:number;kind:string;payload:Record<string,unknown>;created_at:string};
type Usage={calls:number;input:number;output:number;tokens:number;dollars:number|string;held:number|string;unpriced:number;
  estimated:number|string;reported:number|string;subscription_calls?:number};
type Development={id:string;event_id:string;name:string;status:string;opens_at:string;deadline:string;error?:string;armed:boolean};
type Model={id:string;name:string;vendor:string;state:string;attempts:number;error?:string;usage:Usage;
  successful_rounds:number;transient_retries:number;round_limit:number;can_retry?:boolean;
  billing_type:string;service?:string;provider_model?:string;price_unverified:boolean;files?:string[];file_count?:number;selected_build?:string;build_status?:string;warning?:number};
type Call={id:string;model_id:string;status:string;error?:string;dollars:string|null;provider_confirmed:boolean;
  service:string;provider_model:string;round_no?:number;number:number;accepted?:boolean;billing_type:string;
  usage_note?:string;error_code?:string;provider_request_id?:string;prompt_hash?:string};
type Detail={session:Development;models:Model[];now:string;usage:Usage;warning:number|null;
  providers:{service:string;provider_model:string;billing_type:string;input:number;output:number;dollars:string|null;calls:number}[];
  calls:Call[]};
type Workspace={files:Record<string,string>;diffs:Record<string,string>;
  revisions:{id:number;accepted_at:string;status:string;diagnostic?:string}[];
  final?:{status:string;diagnostic?:string;cutoff_hash:string;selected_build?:string}};
type PreviewMatch={id:string;event_id:string;name:string;event_status:string;left_model:string;right_model:string;
  winner:number|null;progress:GameState&{turn:number}|null;state:string;sides?:Side[];standings?:Standing[]};
type Summary={id:string;event_id:string;name:string;status:string;deadline:string;archived_at?:string;total:number;queued:number;
  competition?:Phase;
  developing:number;building:number;ready:number;failed:number;submitted:number;spent:string|number;budget?:string;
  held:string|number;unpriced:number;subscription_calls?:number;token_budget?:string;used_tokens:number};
type AdminIndex={sessions:Summary[];control:{stopped:boolean;global_dollars?:string;parallel:number};usage:Usage;
  warning:number|null;now:string;total:number;page_size:number};
type Group='active'|'history'|'archived';

const labels:Record<string,string>={
  WAITING:'等待开始',DEVELOPING:'开发中',FREEZING:'冻结源码',BUILDING:'构建检查',READY:'待开赛',RUNNING:'比赛中',
  FINISHED:'已完成',PAUSED:'已暂停',CANCELLED:'已取消',TERMINATED:'已终止',FAILED:'待复核',
  queued:'排队',running:'请求中',checking:'编译检查',exhausted:'调用停止',frozen:'源码已冻结',ready:'已就绪',
  failed:'失败',paused:'已暂停',leased:'观战中',done:'已结束',reserved:'进行中',completed:'已完成',
  local_cancelled:'本地已取消',provider_cancelled:'供应商确认取消',unknown:'待核对',
};

export function useSignal(path:string|null,callback:(signal:Signal)=>void){
  const handle=useRef(callback);
  handle.current=callback;
  useEffect(()=>{
    if(!path)return;
    // 浏览器重连时自动提交 Last-Event-ID，本地游标防止重复应用事件。
    let cursor=0;
    const events=new EventSource(path);
    events.onmessage=event=>{
      try{
        const data=JSON.parse(event.data) as Signal;
        if(data.id<=cursor)return;
        cursor=data.id;
        handle.current(data);
      }catch{ /* 丢弃不完整记录，下次由服务器补发。 */ }
    };
    return()=>events.close();
  },[path]);
}

function useOpen<T>(path:string|null,poll=0){
  const [data,setData]=useState<T|null>(null),[error,setError]=useState('');
  const pointer=useRef('');
  const request=useRef(0);
  const refresh=useCallback(async()=>{
    if(!path)return;
    const current=++request.current;
    try{
      const value=await api<T>(path);
      if(pointer.current===path&&request.current===current){setData(value);setError('');}
    }catch(err){if(pointer.current===path&&request.current===current)setError(err instanceof Error?err.message:'加载失败');}
  },[path]);
  useEffect(()=>{
    pointer.current=path||'';setData(null);setError('');void refresh();
    const timer=path&&poll?window.setInterval(()=>void refresh(),poll):undefined;
    return()=>{pointer.current='';window.clearInterval(timer);};
  },[path,poll,refresh]);
  return {data,error,refresh};
}

function Status({value}:{value:string}){
  return <span className="status"><i/>{labels[value]||value}</span>;
}
function UsageLine({usage}:{usage:Usage}){
  return <p className="muted">{usage.calls} 次请求 · {usage.input} 输入 / {usage.output} 输出 Token ·
    {' '}{usage.unpriced?'费用未定价、需人工核对 · ':''} USD {Number(usage.dollars).toFixed(6)}
    {!!usage.subscription_calls&&' · 订阅 '+usage.subscription_calls+' 次，不计美元'}
    {Number(usage.held)>0&&'（含待结算预留 '+Number(usage.held).toFixed(6)+'）'}</p>;
}

function WorkspaceView({base,model,signal}:{base:string;model:Model;signal:Signal[]}){
  const root=base+'/files/'+encodeURIComponent(model.id);
  const [revision,setRevision]=useState<number|null>(null);
  const {data,error,refresh}=useOpen<Workspace>(root+(revision?('?revision='+revision):''));
  const [selected,setSelected]=useState('');
  const found=signal.filter(item=>item.payload.model===model.id);
  const last=found.slice().reverse().find(item=>item.kind==='files'||item.kind==='prepared')?.id;
  useEffect(()=>{if(!revision)void refresh();},[last,refresh,revision,model.build_status]);
  const file=selected&&data&&selected in data.files?selected:Object.keys(data?.files||{})[0]||'';
  const lastRequest=found.slice().reverse().find(item=>item.kind==='request')?.id||0;
  const answer=found.filter(item=>item.kind==='delta'&&item.id>lastRequest).map(item=>String(item.payload.text||'')).join('');
  const changes=found.filter(item=>['file_changes','tool','usage'].includes(item.kind)).slice(-8).reverse();
  return <section className="panel simple live-workspace"><div className="section-head"><div><Code2 size={16}/><h3>{model.name}</h3></div>
    <Status value={model.state}/></div><UsageLine usage={model.usage}/>
    {error&&<p role="alert" className="notice error">{error}</p>}
    {model.state==='running'&&answer&&<><h4>流式输出</h4><pre className="live-code">{answer}</pre></>}
    {data&&<>
      <label>源码版本 <select aria-label={model.name+' 源码版本'} value={revision||''} onChange={event=>setRevision(+event.target.value||null)}>
        <option value="">最新快照</option>{data.revisions.map(item=><option value={item.id} key={item.id}>{item.id} · {formatDate(item.accepted_at)}</option>)}
      </select></label>
      <div className="live-file-toolbar">{Object.keys(data.files).map(path=><button key={path} onClick={()=>setSelected(path)}
        aria-pressed={file===path}>{path}</button>)}</div>
      {file&&<pre className="live-code">{data.files[file]}</pre>}
      {data.diffs[file]&&<details><summary>与上一版本比较</summary><pre className="live-code">{data.diffs[file]}</pre></details>}
      <details><summary>编译与检查记录</summary>{data.revisions.length===0?<p>暂无编译记录</p>:data.revisions.map(item=>
        <p key={item.id}>{item.id} · {labels[item.status]||item.status}{item.diagnostic&&' · '+item.diagnostic}</p>)}</details>
      {data.final&&<details><summary>冻结构建检查</summary><p>{data.final.diagnostic||labels[data.final.status]||data.final.status}</p>
        <p>冻结源码 <code>{data.final.cutoff_hash}</code></p>{data.final.selected_build&&<p>正式构建 <code>{data.final.selected_build}</code></p>}</details>}
    </>}
    {changes.length>0&&<details><summary>工具、文件及请求事件</summary>{changes.map(item=>
      <p key={item.id}>{formatDate(item.created_at)} · {item.kind==='tool'?String(item.payload.type):item.kind==='usage'
        ?String(item.payload.error||item.payload.status):JSON.stringify(item.payload.changes)}</p>)}</details>}
    {model.error&&<p className="notice">{model.error}</p>}
  </section>;
}

function CallLine({base,call}:{base:string;call:Call}){
  const [open,setOpen]=useState(false);
  const prompt=useOpen<{prompt:string}>(open?base+'/calls/'+encodeURIComponent(call.id)+'/prompt':null,0);
  return <div><small>{call.service} / {call.provider_model} · {call.model_id} · 成功轮次目标 {call.round_no??'—'} · 尝试 {call.number}
    {' · '}{call.accepted?'源码已接纳':(labels[call.status]||call.status)} · <code>{call.id}</code> ·
    {' '}{call.billing_type==='subscription'?'订阅，不计美元':call.dollars===null?'费用未定价、需人工核对':
      (call.provider_confirmed?'已报告 USD ':'估算 USD ')+call.dollars}
    {call.error&&' · '+call.error}{call.error_code&&' · '+call.error_code}{call.usage_note&&' · '+call.usage_note}
    {call.provider_request_id&&' · 供应商请求 '+call.provider_request_id}</small>
    {call.prompt_hash&&<details onToggle={e=>setOpen(e.currentTarget.open)}><summary>查看请求快照</summary>
      {open&&<pre className="live-code">{prompt.error||prompt.data?.prompt||'正在读取'}</pre>}</details>}
  </div>;
}

function Countdown({until,server}:{until:string;server:string}){
  const [now,setNow]=useState(Date.now);
  const skew=useRef(0);
  useEffect(()=>{skew.current=Date.parse(server)-Date.now();setNow(Date.now());},[server]);
  useEffect(()=>{const timer=window.setInterval(()=>setNow(Date.now()),500);return()=>clearInterval(timer);},[]);
  const seconds=Math.max(0,Math.ceil((Date.parse(until)-now-skew.current)/1000));
  return <span>{Math.floor(seconds/60)} 分 {seconds%60} 秒</span>;
}

function DevelopmentDetails({row,onChange}:{row:Summary;onChange:()=>void}){
  const base='/api/admin/live/development/'+encodeURIComponent(row.id);
  const current=useOpen<Detail>(base,3800);
  const [panels,setPanels]=useState<string[]>([]),[signals,setSignals]=useState<Signal[]>([]);
  const management=useManagement(()=>{void current.refresh();onChange();});
  const open=panels.length>0;
  const [showGames,setShowGames]=useState(false);
  const timer=useRef<number|undefined>(undefined);
  useEffect(()=>()=>window.clearTimeout(timer.current),[]);
  useSignal(open?base+'/stream':null,signal=>{
    setSignals(prev=>[...prev.slice(-799),signal]);
    if(signal.kind!=='delta'&&signal.kind!=='tool'&&timer.current===undefined)
      timer.current=window.setTimeout(()=>{timer.current=undefined;void current.refresh();},300);
  });
  const detail=current.data;
  if(!detail)return <p className="muted">{current.error||'正在加载模型状态。'}</p>;
  return <div className="d11-live-detail">
    {row.competition&&<><PhaseSummary phase={row.competition} full/>
      <details onToggle={e=>setShowGames(e.currentTarget.open)}><summary>查看分局与回放</summary>
        {showGames&&<PhaseMatches id={row.event_id}/>}</details></>}
    {current.error&&<p className="notice error" role="alert">{current.error}</p>}
    {detail.session.error&&<p className="notice error">{detail.session.error}</p>}
    {detail.warning&&<p className="notice">预算使用已达到 {detail.warning}%</p>}
    {management.dialog}
    <ul className="d11-live-models" aria-label="模型开发详情">
      {detail.models.map(model=>{
        const ended=row.status==='CANCELLED'||row.status==='TERMINATED';
        const retry=model.can_retry;
        return <li key={model.id} className="d11-live-model">
          <div><strong>{model.name}</strong><small>{model.vendor} · 成功 {model.successful_rounds}/{model.round_limit} 轮 · 尝试 {model.attempts} · 瞬时重试 {model.transient_retries}{model.build_status?' · 构建 '+(labels[model.build_status]||model.build_status):''}</small></div>
          <Status value={ended?row.status:model.state}/>
          <div className="d11-model-usage">{model.usage.input} / {model.usage.output} Token · {model.billing_type==='subscription'?'订阅，不计美元':'USD '+Number(model.usage.dollars).toFixed(6)}
            {model.price_unverified&&<small>费用未定价、需人工核对 · {model.service} / {model.provider_model}</small>}
            {model.warning&&<small>预算达到 {model.warning}%</small>}
            {model.error&&<small>{model.error}</small>}</div>
          <div className="actions"><button aria-pressed={panels.includes(model.id)} aria-label={'工作区 '+model.name}
            onClick={()=>{if(!open)setSignals([]);setPanels(prev=>toggleItem(prev,model.id).slice(-4));}}>{panels.includes(model.id)?'关闭':'工作区'}</button>
            {retry&&<button disabled={management.busy} onClick={()=>void management.review('live.retry','重试 '+model.name,
              {id:row.id,model:model.id},<p>恢复模型开发可能产生新的供应商费用。</p>)}>重试</button>}</div>
        </li>;
      })}
    </ul>
    {detail.providers.length>0&&<details><summary>按连接与模型统计</summary>{detail.providers.map(p=>
      <div key={p.service+'/'+p.provider_model}><small>{p.service} / {p.provider_model} · {p.calls} 次 · {p.input??'—'} / {p.output??'—'} Token ·
        {' '}{p.billing_type==='subscription'?'订阅，不计美元':p.dollars===null?'费用未定价、需人工核对':'USD '+p.dollars}</small></div>)}</details>}
    {detail.calls.length>0&&<details><summary>请求与费用记录</summary>{detail.calls.map(call=>
      <CallLine key={call.id} base={base} call={call}/>)}</details>}
    <div className="live-workspaces">{panels.map(modelId=>{
      const model=detail.models.find(item=>item.id===modelId);
      return model&&<WorkspaceView key={modelId} model={model} base={base} signal={signals}/>;
    })}</div>
  </div>;
}

function DevelopmentList({group,onChange,revision}:{group:Group;onChange:()=>void;revision:number}){
  const [status,setStatus]=useState('all'),[search,setSearch]=useState(''),[page,setPage]=useState(1),
    [expanded,setExpanded]=useState<string[]>([]),[selection,setSelection]=useState<string[]>([]);
  const query=useSearch(search);
  const path='/api/admin/live/development?'+new URLSearchParams({group,status,search:query,page:String(page)});
  const index=useOpen<AdminIndex>(path,group==='active'?4500:group==='history'?9000:0);
  const currentRevision=useRef(revision);
  useEffect(()=>{
    if(currentRevision.current!==revision){currentRevision.current=revision;void index.refresh();}
  },[revision,index.refresh]);
  useEffect(()=>{
    if(index.data)setPage(p=>Math.min(p,Math.max(1,Math.ceil(index.data!.total/index.data!.page_size))));
  },[index.data]);
  const management=useManagement(()=>{setSelection([]);onChange();});
  const rows=index.data?.sessions||[];
  const checked=rows.filter(row=>selection.includes(row.id));
  const visibleStatuses=group==='active'?['WAITING','DEVELOPING','PAUSED','FREEZING','BUILDING','READY','RUNNING']:
    ['FINISHED','FAILED','CANCELLED','TERMINATED'];
  const reset=()=>{setPage(1);setExpanded([]);setSelection([]);};
  return <section className="d11-live-list">
    {group==='active'&&<h2>当前开发场次</h2>}
    <div className="d11-filters">
      <label>搜索开发场次<input type="search" maxLength={120} value={search} onChange={e=>{setSearch(e.target.value);reset();}}/></label>
      <label>场次状态<select value={status} onChange={e=>{setStatus(e.target.value);reset();}}>
        <option value="all">全部</option>{visibleStatuses.map(key=><option key={key} value={key}>{labels[key]}</option>)}
      </select></label>
    </div>
    {index.error&&<p role="alert" className="notice error">{index.error}</p>}
    {group==='history'&&rows.length>0&&<div className="actions d11-bulk">
      <label><input type="checkbox" checked={checked.length===rows.length} onChange={e=>setSelection(e.target.checked?rows.map(r=>r.id):[])}/> 选择本页历史场次</label>
      <button disabled={management.busy||!checked.length} onClick={()=>void management.review('live.archive','归档历史开发场次',
        {ids:checked.map(row=>row.id)},<p>归档保留源码、用量和对局回放，可从「已归档开发场次」查看。</p>)}><Archive size={15}/>批量归档</button>
    </div>}
    {management.dialog}
    {rows.map(row=>{
      const isOpen=expanded.includes(row.id);
      const countdown=group==='active'&&['WAITING','DEVELOPING','PAUSED'].includes(row.status);
      return <article className="panel d11-live-card" key={row.id} data-testid="development-card">
        <div className="d11-live-card-head">
          {group==='history'&&<input type="checkbox" aria-label={'选择场次 '+row.name} checked={selection.includes(row.id)}
            onChange={()=>setSelection(prev=>toggleItem(prev,row.id))}/>}
          <h3><button className="d11-row-opener" aria-expanded={isOpen} aria-controls={'scene-'+row.id}
            onClick={()=>setExpanded(prev=>toggleItem(prev,row.id))}><ChevronDown size={17} aria-hidden="true"/>
            <span>{row.name}</span></button></h3>
          <Status value={row.status}/>
        </div>
        <div className="d11-card-summary">
          {row.competition&&<PhaseSummary phase={row.competition}/>}
          <ul className="d11-live-counts" aria-label="模型数量">
            <li><b>{row.total}</b> 参赛</li><li><b>{row.queued}</b> 排队</li><li><b>{row.developing}</b> 开发中</li>
            <li><b>{row.building}</b> 编译或测试</li><li><b>{row.ready}</b> 已就绪</li><li><b>{row.failed}</b> 失败或取消</li>
            {row.submitted>0&&<li><b>{row.submitted}</b> 已提交</li>}
          </ul>
          <div className="d11-progress"><progress aria-label="整体进度" value={row.ready} max={Math.max(row.total,1)}/>
            <span>{row.ready}/{row.total} 就绪</span></div>
          <small className="d11-live-foot">费用 USD {Number(row.spent).toFixed(6)} / {row.budget||'未设上限'}
            {Number(row.held)>0&&' · 预留 '+Number(row.held).toFixed(6)}
            {row.unpriced>0&&' · 部分费用需核对'}{!!row.subscription_calls&&' · 订阅 '+row.subscription_calls+' 次'}
            {row.token_budget&&' · Token '+row.used_tokens+'/'+row.token_budget}
            {countdown&&index.data&&<> · 截止剩余 <Countdown until={row.deadline} server={index.data.now}/></>}
          </small>
        </div>
        {isOpen&&<div id={'scene-'+row.id}><DevelopmentDetails row={row} onChange={()=>void index.refresh()}/></div>}
      </article>;
    })}
    {!rows.length&&<p className="muted">{index.data?'没有符合条件的开发场次。':'正在加载开发场次。'}</p>}
    {index.data&&<Pages page={page} total={index.data.total} size={index.data.page_size}
      change={n=>{setPage(n);setExpanded([]);setSelection([]);}}/>}
    {group==='active'&&index.data&&<section className="panel simple d11-cost"><h3>全局费用与并发</h3>
      <UsageLine usage={index.data.usage}/>
      <small>全局上限 {index.data.control.global_dollars||'未设置'} USD · 最高 {index.data.control.parallel} 路
        {index.data.control.stopped&&' · 已紧急停止'}{index.data.warning&&' · 已达到 '+index.data.warning+'%'}</small>
    </section>}
  </section>;
}

function RetainedCosts(){
  const [open,setOpen]=useState(false),[page,setPage]=useState(1);
  const {data,error}=useOpen<{items:{id:string;deleted_service:string;model_id:string;dollars:string|null}[]}>(
    open?'/api/admin/live/deleted-costs?page='+page:null);
  return <details className="panel simple" onToggle={e=>setOpen(e.currentTarget.open)}><summary>已删除场次的待对账调用</summary>
    {error&&<small role="alert">{error}</small>}
    {open&&data&&<>{data.items.length===0&&<small>本页无待对账调用。</small>}
      {data.items.map(c=><small key={c.id}>{c.deleted_service} · {c.model_id} · <code>{c.id}</code> · {c.dollars??'待核对'}</small>)}
      <div className="actions"><button disabled={page===1} onClick={()=>setPage(page-1)}>上一页</button>
        <button disabled={data.items.length<12} onClick={()=>setPage(page+1)}>下一页</button></div></>}
  </details>;
}

function AdminDevelopment({onChange}:{onChange:()=>void}){
  const [history,setHistory]=useState(false),[archived,setArchived]=useState(false);
  const [revision,setRevision]=useState(0);
  const updated=()=>{setRevision(n=>n+1);onChange();};
  return <div className="live-page d11-admin-live">
    <div className="page-title"><div><p className="eyebrow"><Radio size={15}/> AI ARENA LIVE</p><h1>编程直播</h1></div>
      <a className="inline" href="/live-matches">比赛观战 <ArrowRight size={15}/></a></div>
    <DevelopmentList group="active" onChange={updated} revision={revision}/>
    <details className="panel simple" onToggle={e=>setHistory(e.currentTarget.open)}><summary>历史开发场次</summary>
      {history&&<DevelopmentList group="history" onChange={updated} revision={revision}/>}</details>
    <details className="panel simple" onToggle={e=>setArchived(e.currentTarget.open)}><summary>已归档开发场次</summary>
      {archived&&<DevelopmentList group="archived" onChange={updated} revision={revision}/>}</details>
    <RetainedCosts/>
  </div>;
}

function PublicDevelopment({id}:{id?:string}){
  const rows=useOpen<Development[]>('/api/live/development',5000);
  const [choice,setChoice]=useState(id||'');
  const data=rows.data||[];
  const scene=choice||data[0]?.id;
  const base=scene?'/api/live/development/'+encodeURIComponent(scene):null;
  const current=useOpen<Detail>(base,3800);
  const timer=useRef<number|undefined>(undefined);
  useEffect(()=>()=>{window.clearTimeout(timer.current);timer.current=undefined;},[base]);
  useSignal(base?base+'/stream':null,signal=>{
    if(signal.kind!=='delta'&&signal.kind!=='tool'&&timer.current===undefined)
      timer.current=window.setTimeout(()=>{timer.current=undefined;void current.refresh();},300);
  });
  const detail=current.data;
  return <div className="shell page live-page">
    <div className="page-title"><div><p className="eyebrow"><Radio size={15}/> AI ARENA LIVE</p><h1>编程直播</h1></div>
      <a className="inline" href="/live-matches">比赛观战 <ArrowRight size={15}/></a></div>
    {(rows.error||current.error)&&<p role="alert" className="notice error">{rows.error||current.error}</p>}
    {data.length>0&&<label>开发场次 <select aria-label="开发场次" value={scene} onChange={e=>setChoice(e.target.value)}>
      {data.map(row=><option value={row.id} key={row.id}>{row.name} · {labels[row.status]}</option>)}</select></label>}
    {!detail?<p className="notice">{data.length?'正在加载场次':'暂无可观看的开发场次'}</p>:
      <section className="panel simple"><div className="section-head"><h2>{detail.session.name}</h2><Status value={detail.session.status}/></div>
        <p>统一截止 {formatDate(detail.session.deadline)} · 剩余 <Countdown until={detail.session.deadline} server={detail.now}/></p>
        <UsageLine usage={detail.usage}/><small>费用含估算或供应商报告值，以供应商账单为准。</small>
        {detail.warning&&<p className="notice">预算使用已达到 {detail.warning}%</p>}
        {detail.session.error&&<p className="notice error">{detail.session.error}</p>}
        <ul className="d11-live-models">{detail.models.map(model=><li className="d11-live-model" key={model.id}>
          <div><strong>{model.name}</strong><small>{model.vendor} · 成功 {model.successful_rounds}/{model.round_limit} 轮 · 尝试 {model.attempts} · 瞬时重试 {model.transient_retries} · {model.file_count??0} 个文件</small></div>
          <Status value={model.state}/><div><UsageLine usage={model.usage}/>
            {model.warning&&<small>预算使用已达到 {model.warning}%</small>}
            {model.error&&<small>{model.error}</small>}</div>
        </li>)}</ul>
      </section>}
  </div>;
}

export function DevelopmentPage({admin=false,id,onChange=()=>{}}:{admin?:boolean;id?:string;onChange?:()=>void}){
  return admin?<AdminDevelopment onChange={onChange}/>:<PublicDevelopment id={id}/>;
}

export function MatchWall({embedded=false,event}:{embedded?:boolean;event?:string}){
  const {data,error}=useOpen<PreviewMatch[]>('/api/live/matches'+(event?('?event_id='+encodeURIComponent(event)):''),2500);
  return <div className={embedded?'live-page':'shell page live-page'}>
    {!embedded&&<div className="page-title"><div><p className="eyebrow"><Radio size={15}/> AI ARENA LIVE</p><h1>实时观战</h1></div>
      <a className="inline" href="/live">编程直播 <ArrowRight size={15}/></a></div>}
    {error?<p className="notice error">{error}</p>:data?.length?<div className="live-grid">{data.map(match=>
      <article className="panel simple match-mini" key={match.id}><h3>{match.sides?.length?
        match.sides.map(s=>s.name).join(' · '):match.left_model+' 对 '+match.right_model}</h3>
        <p>{match.name} · <Status value={match.event_status==='paused'?'paused':match.state}/></p>
        {match.progress&&<><Board state={match.progress}/><small>第 {match.progress.turn} 回合 · {match.progress.scores.join(' : ')}</small></>}
        {match.state==='done'&&<p>{match.standings?.length?'第一名 · '+match.standings.filter(s=>s.rank===1).map(s=>s.name).join('、'):
          match.winner===null?'平局':(match.winner===0?match.left_model:match.right_model)+' 获胜'}</p>}
        <a className="inline" href={'/match/'+match.id+'?event='+match.event_id}>{match.state==='done'?'查看回放':'进入观战'} <ArrowRight size={15}/></a>
      </article>)}</div>:<p className="notice">暂无公开对局</p>}
  </div>;
}
