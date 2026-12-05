import {useEffect,useMemo,useRef,useState,type ReactNode} from 'react';
import {LockKeyhole} from 'lucide-react';
import {api,formatDate,kinds,type Overview} from './api';
import type {AdminState} from './Admin';
import {defaultPlan,StageEditor,type PlayPlan} from './D12';
import {EventManagement} from './Management';

type Options=Record<string,unknown>;
type Format={format:string;best_of:number;advance_best_of:number;elimination_best_of:number;wins:number;losses:number;
  rounds:number;advance:number;eliminate:number;repeat:boolean;tie:string;bye:string;pairing:string;groups:number;per_group:number;promotion:string};
type Develop={minutes:number;prepare_seconds:number;calls:number;output_tokens:number;parallel:number;build_parallel:number;
  match_parallel:number;effort:string;iterate:boolean;early_submit:boolean;auto_start:boolean;public:boolean;tools:Record<string,boolean>;
  documents?:string[];opens_at:string;deadline:string;model_tokens?:number;event_tokens?:number;model_dollars?:number|string;event_dollars?:number|string};
type EventForm={id?:string;name:string;starts_at:string;kind:string;test:boolean;game:string;models:string[];format:Format;development:Develop;
  turns?:number;stage_plan?:PlayPlan|null;major?:{major_direct?:number;major_qualifying?:number;major_qualifying_format?:string}};
type Draft={id:string;status:string;base_version:number;active_version:number|null;updated_at:string;document:Options;note?:string};
type Meta={formats:Record<string,string>;format_defaults:Format;development_defaults:Develop;approval_mode:string;codex_service:string;
  d12:{engine:string;max_players:number;max_games:number};
  tools:{key:string;label:string;available:boolean;mode:'configurable'|'locked'|'unimplemented';reason?:string}[];
  documents:{id:string;title:string}[];games:{id:string;name:string;instructions:string}[];
  providers:{service:string;protocol:string;loaded:boolean;updated_at:string}[];drafts:Draft[];
  promotions:{id:string;name:string;count:number;ranking:string[];records:Record<string,{wins:number;losses:number;score:number}>}[]};
type Result={id?:string;status?:string;name?:string;active_version?:number;options?:Options;document?:Options};

const localTime=(value:string|number)=>{const d=new Date(value);return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16);};
const asISO=(value:string)=>value&&new Date(value).toISOString();
const message=(e:unknown)=>e instanceof Error?e.message:String(e);
const stages=['基础信息','游戏挑战','参赛模型','赛制与晋级','开发与工具','开赛检查','预览和保存','确认开发'];
const configs={
  '快速测试':{minutes:5,prepare_seconds:120,calls:1,output_tokens:2048,parallel:4,build_parallel:2,match_parallel:2},
  '普通赛事':{minutes:30,prepare_seconds:180,calls:4,output_tokens:4096,parallel:12,build_parallel:3,match_parallel:4},
  '正式赛事':{minutes:60,prepare_seconds:300,calls:6,output_tokens:8192,parallel:24,build_parallel:4,match_parallel:6},
  'Major 赛事':{minutes:90,prepare_seconds:600,calls:8,output_tokens:12000,parallel:24,build_parallel:6,match_parallel:8},
  '自定义':{},
};
const displayKind=(s:string)=>kinds[s]||s;
const selectedCount=(items:string[])=>items.length+' 个模型';
const label=(item:unknown)=>String(item??'');
const stable=(value:unknown)=>JSON.stringify(value,(_,child)=>child&&typeof child==='object'&&!Array.isArray(child)
  ?Object.fromEntries(Object.entries(child).sort(([a],[b])=>a.localeCompare(b))):child);

function NumberField({title,value,min,max,step=1,onChange}:{title:string;value:number|string|undefined;min:number;max:number;step?:number;onChange:(n:string)=>void}){
  return <label>{title}<input type="number" min={min} max={max} step={step} value={value??''} onChange={e=>onChange(e.target.value)}/></label>;
}
function Pick({title,value,items,change}:{title:string;value:string;items:[string,string][];change:(s:string)=>void}){
  return <label>{title}<select value={value} onChange={e=>change(e.target.value)}>{items.map(([key,name])=><option key={key} value={key}>{name}</option>)}</select></label>;
}
function Toggle({title,value,change,disabled=false}:{title:string;value:boolean;change:(s:boolean)=>void;disabled?:boolean}){
  return <label className="d1-switch"><input type="checkbox" checked={value} disabled={disabled} onChange={e=>change(e.target.checked)}/>{title}</label>;
}

function useDesk(onDone:()=>void){
  const [meta,setMeta]=useState<Meta>(),[error,setError]=useState(''),[busy,setBusy]=useState(false),
    [confirm,setConfirm]=useState<{id:string;title:string;summary:ReactNode;done:(r:Result)=>void}>();
  const dialog=useRef<HTMLDivElement>(null);
  const refresh=()=>api<Meta>('/api/admin/d1').then(setMeta).catch(e=>setError(message(e)));
  useEffect(()=>{void refresh();},[]);
  useEffect(()=>{if(confirm){dialog.current?.focus({preventScroll:true});dialog.current?.scrollIntoView({block:'nearest'});}},[confirm]);
  async function preview(action:string,title:string,data:Options,summary:ReactNode,done:(r:Result)=>void=()=>{},reason=title){
    setError('');setBusy(true);setConfirm(undefined);
    try{const response=await api<{id:string}>('/api/admin/preview',{action,reason,data});setConfirm({id:response.id,title,summary,done});}
    catch(e){setError(message(e));}finally{setBusy(false);}
  }
  async function submit(){
    if(!confirm)return;
    setError('');setBusy(true);
    try{const r=await api<{after:Result}>('/api/admin/commit/'+confirm.id,{confirm:'确认'});
      confirm.done(r.after);setConfirm(undefined);await refresh();onDone();
    }catch(e){setError(message(e));setConfirm(undefined);}finally{setBusy(false);}
  }
  return {meta,busy,error,setError,refresh,preview,dialog:<>
    {error&&<p className="notice error" role="alert">{error}</p>}
    {confirm&&<div className="d1-confirm panel simple" role="alertdialog" aria-label={confirm.title} ref={dialog} tabIndex={-1}>
      <h3>{confirm.title}</h3>{confirm.summary}<p>确认后提交，操作及修改会写入审计日志。</p>
      <div className="actions"><button className="primary" disabled={busy} onClick={()=>void submit()}>确认提交</button>
      <button disabled={busy} onClick={()=>setConfirm(undefined)}>返回修改</button></div>
    </div>}
  </>};
}

function FormatControls({f,change,count,choices}:{f:Format;change:(f:Format)=>void;count:number;choices:Record<string,string>}){
  const update=<K extends keyof Format>(k:K,v:Format[K])=>change({...f,[k]:v});
  const num=(key:keyof Format,title:string,min:number,max:number,step=1)=><NumberField title={title} value={Number(f[key])} min={min} max={max} step={step} onChange={v=>change({...f,[key]:+v})}/>;
  const rounds=f.format==='swiss'||f.format==='win_loss';
  return <><div className="d1-fields">
    <Pick title="赛事赛制" value={f.format} items={Object.entries(choices)} change={v=>update('format',v)}/>
    {num('best_of','常规系列赛（BO 奇数局）',1,19999,2)}
    {num('advance','晋级人数',1,Math.max(1,count))}
    {rounds&&<>{num('wins','几胜晋级',1,24)}{num('losses','几败淘汰',1,24)}{num('rounds','最多轮数',1,24)}
      {num('eliminate','淘汰人数（0 表示不设下限）',0,Math.max(0,count-f.advance))}
      {num('advance_best_of','晋级战（BO 奇数局）',1,19999,2)}{num('elimination_best_of','淘汰战（BO 奇数局）',1,19999,2)}
      <Pick title="轮空处理" value={f.bye} items={ [['win','轮空计一胜'],['none','轮空不计胜负']]} change={v=>update('bye',v)}/>
      <Pick title="配对策略" value={f.pairing} items={ [['record','按成绩就近'],['seed','按种子排序'],['spread','按排名高低配对']]} change={v=>update('pairing',v)}/>
      <Toggle title="允许重复交手" value={f.repeat} change={v=>update('repeat',v)}/>
    </>}
    {f.format==='groups'&&<>{num('groups','小组数',2,Math.max(2,Math.floor(count/2)))}{num('per_group','每组晋级数',1,Math.max(1,Math.floor(count/f.groups)))}</>}
    <Pick title="同分处理" value={f.tie} items={ [['buchholz','对手分，再比较种子'],['seed','比较种子'],['wins','胜场，再比较种子']]} change={v=>update('tie',v)}/>
    <Pick title="最终晋级方式" value={f.format==='manual'?'manual':f.promotion} items={f.format==='manual'?[['manual','管理员勾选']]:[['auto','按排名自动选择'],['manual','管理员勾选']]} change={v=>update('promotion',v)}/>
  </div>{rounds&&<p className="muted">达到胜负门槛的模型优先分组。达到轮限后按成绩补齐名额。禁止重复交手时，如果已无合法配对，将按当前成绩结算。</p>}</>;
}

function DevelopmentControls({d,change,meta}:{d:Develop;change:(v:Develop)=>void;meta:Meta}){
  const [preset,setPreset]=useState('自定义');
  const set=<K extends keyof Develop>(key:K,value:Develop[K])=>{setPreset('自定义');change({...d,[key]:value});};
  const numeric=(key:keyof Develop,title:string,min:number,max:number,precision=1,optional=false)=>
    <NumberField title={title} value={d[key] as number|undefined} min={min} max={max} step={precision}
      onChange={v=>{if(key==='minutes'){setPreset('自定义');change({...d,minutes:+v,deadline:''});}
      else set(key,optional?(v||undefined) as Develop[typeof key]:+v);}}/>;
  return <>
    <Pick title="开发预设" value={preset} items={Object.keys(configs).map(v=>[v,v])} change={v=>{setPreset(v);change({...d,...configs[v as keyof typeof configs]});}}/>
    <div className="d1-fields">
      <label>开发开始（浏览器本地时区）<input type="datetime-local" value={d.opens_at} onChange={e=>set('opens_at',e.target.value)}/></label>
      <label>统一截止（留空按时长）<input type="datetime-local" value={d.deadline} onChange={e=>set('deadline',e.target.value)}/></label>
      {numeric('minutes','开发时长（分钟）',1,360)}{numeric('prepare_seconds','准备时间（秒）',1,3600)}
      {numeric('calls','每模型最大成功轮次',1,30)}{numeric('output_tokens','单次输出 Token 上限',128,30000)}
      {numeric('model_tokens','单模型 Token 预算（可选）',1,1000000000,1,true)}
      {numeric('event_tokens','场次 Token 预算（可选）',1,1000000000,1,true)}
      {numeric('model_dollars','单模型费用上限 USD（可选）',0.001,1000000,0.001,true)}
      {numeric('event_dollars','场次费用上限 USD（可选）',0.001,1000000,0.001,true)}
      {numeric('parallel','开发并发数',1,24)}{numeric('build_parallel','编译并发数',1,24)}
      {numeric('match_parallel','比赛并发数',1,1024)}
      <Pick title="推理等级" value={d.effort} items={ [['default','使用模型或连接默认值'],['minimal','极低'],['low','低'],['medium','中'],['high','高'],['xhigh','极高']]} change={v=>set('effort',v)}/>
    </div>
    <div className="d1-fields">
      <Toggle title="允许模型多轮修改" value={d.iterate} change={v=>set('iterate',v)}/>
      <Toggle title="允许模型提前提交终稿" value={d.early_submit} change={v=>set('early_submit',v)}/>
      <Toggle title="准备完成后自动开赛" value={d.auto_start} change={v=>set('auto_start',v)}/>
      <Toggle title="公开开发状态和用量摘要" value={d.public} change={v=>set('public',v)}/>
    </div>
    <h3>开发阶段工具权限</h3><p className="muted">配置适用于本场全体模型。冻结之后统一执行安全检查。</p>
    <div className="d1-fields">
      {meta.tools.filter(tool=>tool.available).map(tool=><div key={tool.key}>
        <Toggle title={tool.label} value={Boolean(d.tools[tool.key])}
          disabled={tool.key==='tests'&&!d.tools.compile}
          change={v=>{
            setPreset('自定义');
            change({...d,tools:{...d.tools,[tool.key]:v,...(tool.key==='compile'&&!v?{tests:false}:{})},
              documents:tool.key==='docs'&&v&&!(d.documents?.length)?meta.documents.map(doc=>doc.id):d.documents});
          }}/>
        {tool.key==='tests'&&!d.tools.compile&&<small>开启隔离编译后可配置接口测试。</small>}
      </div>)}
    </div>
    {d.tools.docs&&<fieldset><legend>本场允许查询的资料</legend><p>仅使用随系统发布的本地文本。关闭某份资料后，开发请求不会收到该资料。</p>
      <div className="d1-fields">{meta.documents.map(doc=><Toggle key={doc.id} title={doc.title} value={Boolean(d.documents?.includes(doc.id))}
        change={v=>set('documents',v?[...(d.documents||[]),doc.id]:(d.documents||[]).filter(id=>id!==doc.id))}/>)}</div>
      {!d.documents?.length&&<small role="status">请至少勾选一份资料。</small>}
    </fieldset>}
    <div className="d11-restricted"><h4>安全锁定与待接入功能</h4>
      <ul>{meta.tools.filter(tool=>!tool.available).map(tool=><li key={tool.key}>
        <strong>{tool.mode==='locked'&&<LockKeyhole size={14} aria-hidden="true"/>}{tool.label}</strong>
        <span className="status">{tool.mode==='locked'?'安全锁定':'未实现'}</span><small>{tool.reason}</small>
      </li>)}</ul>
    </div>
    <fieldset className="d11-match-policy"><legend>正式比赛阶段</legend>
      <strong><LockKeyhole size={15} aria-hidden="true"/> 网络隔离 · 安全锁定</strong>
      <small>正式 Bot 只通过裁判协议收发消息，无法使用开发工具或供应商连接。</small>
    </fieldset>
  </>;
}

export function EventWizard({state,onDone,onLive}:{state:AdminState;onDone:()=>void;onLive:()=>void}){
  const desk=useDesk(onDone),{meta}=desk;
  const [form,setForm]=useState<EventForm>(),[step,setStep]=useState(0),[search,setSearch]=useState(''),[vendor,setVendor]=useState(''),
    [rank,setRank]=useState<Overview['ranking']>([]),[from,setFrom]=useState(1),[to,setTo]=useState(24),[promote,setPromote]=useState<Record<string,string[]>>({}),
    [opened,setOpened]=useState(''),[issues,setIssues]=useState<string[]|null>(null),
    [seatIds,setSeatIds]=useState<string[]>([]),[codex,setCodex]=useState(''),[localNote,setLocalNote]=useState('');
  const draftKey='arena.d1.wizard.'+state.actor;
  useEffect(()=>{
    if(!meta||form)return;
    try{
      const saved=localStorage.getItem(draftKey);
      if(saved){const draft=JSON.parse(saved) as {form:EventForm;step:number};setForm(draft.form);setStep(draft.step);return;}
    }catch{setLocalNote('浏览器中的填写进度暂不可读。');}
    setForm({name:'',starts_at:localTime(Date.now()+3600000),kind:'invitational',test:true,game:'starfield-1',models:[],
      format:meta.format_defaults,development:{...meta.development_defaults,opens_at:localTime(Date.now()+120000),deadline:''}});
  },[meta,form,draftKey]);
  useEffect(()=>{
    let done=false;
    const date=form?.starts_at;
    if(date)api<{ranking:Overview['ranking'];seats:{id:string}[]}>('/api/admin/d1/roster?starts_at='+encodeURIComponent(asISO(date)))
      .then(r=>{if(!done){setRank(r.ranking);setSeatIds(r.seats.map(m=>m.id));}})
      .catch(()=>{if(!done){setRank([]);setSeatIds([]);}});
    return()=>{done=true;};
  },[form?.starts_at,state.revision]);
  const eligible=state.models.filter(m=>m.status==='active');
  const provider=useMemo(()=>new Map(meta?.providers.map(p=>[p.service,p])),[meta]);
  if(!meta||!form)return <section className="panel simple"><h2>赛事创建向导</h2>{desk.error?<p role="alert">{desk.error}</p>:<p>正在读取赛事配置</p>}</section>;
  const update=<K extends keyof EventForm>(key:K,value:EventForm[K])=>setForm({...form,[key]:value,
    ...((key==='models'||key==='turns')&&form.stage_plan?{stage_plan:{...form.stage_plan,confirmed:false}}:{})});
  const chosen=eligible.filter(m=>form.models.includes(m.id));
  const visible=eligible.filter(m=>(!vendor||vendor===m.vendor)&&[m.name,m.vendor,m.version,m.service].join(' ').toLowerCase().includes(search.toLowerCase()));
  const setModels=(ids:string[])=>update('models',[...new Set(ids)]);
  const check=(id:string,enable:boolean)=>setModels(enable?[...form.models,id]:form.models.filter(m=>m!==id));
  const seats=new Set(seatIds);
  const connected=(m:AdminState['models'][number])=>m.service===meta.codex_service?(codex||'私有 Codex 授权状态待检查'):
    m.service&&m.provider_model&&provider.get(m.service)?.loaded?'服务已加载':m.service?'未检测到加载心跳':'未配置连接';
  const nodes=state.workers.filter(w=>w.enabled&&w.last_seen&&w.environment?.d1&&(!form.stage_plan||w.environment.d12)&&w.environment.projects&&Date.now()-new Date(w.last_seen).getTime()<120000);
  const dev=form.development;
  const payload=()=>({...form,starts_at:asISO(form.starts_at),development:{...dev,opens_at:asISO(dev.opens_at),
    deadline:asISO(dev.deadline)||undefined,model_tokens:dev.model_tokens?+dev.model_tokens:undefined,event_tokens:dev.event_tokens?+dev.event_tokens:undefined}});
  async function checkReadiness(){
    setIssues(null);desk.setError('');
    try{
      const r=await api<{issues:string[]}>('/api/admin/d1/readiness',payload());
      setIssues(r.issues);
      if(chosen.some(m=>m.service===meta?.codex_service)){
        await api<{status?:string;state?:string}>('/api/admin/codex/status')
          .then(result=>setCodex((result.status||result.state)==='ready'?'Codex 已授权':'Codex 状态 · '+(result.status||result.state||'待确认')))
          .catch(e=>setCodex('Codex 暂不可用 · '+message(e)));
      }
    }catch(e){desk.setError(message(e));}
  }
  function invalid(s:number){
    if(s===0&&(!form!.name.trim()||!form!.starts_at))return '请填写赛事名称和计划时间。';
    if(s===1&&form!.turns!==undefined&&(!Number.isInteger(form!.turns)||form!.turns<4||form!.turns>120))
      return '每局回合上限（turns）当前值 '+form!.turns+'，请输入 4 至 120 的整数。';
    if(s===2&&(form!.models.length<2||form!.models.length>24))return '请勾选 2 至 24 个不同模型。';
    if(s===3&&!form!.stage_plan){
      const f=form!.format;
      const n=form!.kind==='major'?Number(form!.major?.major_direct??state.rules.config.major_direct)+Number(form!.major?.major_qualifying??state.rules.config.major_qualifying):form!.models.length;
      if(f.advance+((f.format==='swiss'||f.format==='win_loss')?f.eliminate:0)>n)return '晋级人数与淘汰人数合计超过参赛人数。';
      const specs=['best_of','advance_best_of','elimination_best_of'] as const;
      const bad=specs.find(key=>!Number.isInteger(f[key])||f[key]<1||f[key]>19999||f[key]%2===0);
      if(bad)return '系列赛规格（'+bad+'）当前值 '+f[bad]+'，请输入 1 至 19999 的奇数。';
    }
    if(s===4&&dev.tools.docs&&!dev.documents?.length)return '开启资料查询后，请至少勾选一份资料。';
    if(s===4&&(!dev.opens_at||(dev.deadline&&dev.deadline<=dev.opens_at)))return '请选择开发开始时间，统一截止须晚于开始时间。';
    return '';
  }
  const summary=<ul><li>{form.name} · {form.test?'测试赛（不记正式积分）':displayKind(form.kind)}</li>
    <li>{selectedCount(form.models)} · {form.stage_plan?form.stage_plan.stages.map(p=>p.title).join(' → '):
      meta.formats[form.format.format]+' · 每组 '+form.format.best_of+' 局'}</li>
    <li>开发 {dev.minutes} 分钟{dev.deadline?'（使用明确的截止时间）':''} · 每模型最多 {dev.iterate?dev.calls:1} 个成功轮次</li>
    <li>开发 / 编译 / 比赛并发 {dev.parallel} / {dev.build_parallel} / {dev.match_parallel}</li>
    <li>单模型 / 整场费用上限 {dev.model_dollars??'未设置'} / {dev.event_dollars??'未设置'} USD</li></ul>;
  function save(){
    for(let s=0;s<5;s++){const e=invalid(s);if(e){desk.setError(e);setStep(s);return;}}
    void desk.preview(form!.id?'d1.edit':'d1.create','保存赛事草稿',payload(),summary, r=>{
      if(r.id){
        setForm({...form!,id:r.id});setStep(7);setLocalNote('');
        try{localStorage.removeItem(draftKey);}catch{/* 数据库草稿已经保存。 */}
      }
    });
  }
  function copy(e:AdminState['events'][number],edit:boolean){
    const o=e.options,d=o.d1_dev as Develop|undefined;
    const copied=o.d12 as PlayPlan|undefined;
    setOpened('');setIssues(null);desk.setError('');
    setForm({id:edit?e.id:undefined,name:e.name+(edit?'':' · 副本'),starts_at:edit?localTime(e.starts_at):localTime(Date.now()+3600000),
      kind:e.kind,test:Boolean(o.d1_test),game:'starfield-1',turns:o.turns as number|undefined,
      stage_plan:copied?{...copied,confirmed:edit&&copied.confirmed}:undefined,models:(o.entrants||o.d1_selected||[]) as string[],
      format:{...meta!.format_defaults,...(o.d1 as Format|undefined)},
      major:e.kind==='major'?{major_direct:o.major_direct as number,major_qualifying:o.major_qualifying as number,
        major_qualifying_format:o.major_qualifying_format as string}:undefined,
      development:{...meta!.development_defaults,...d,opens_at:edit&&d?.opens_at?localTime(d.opens_at):localTime(Date.now()+120000),
        deadline:edit&&d?.deadline?localTime(d.deadline):''}});setStep(0);
  }
  return <section className="panel simple d1-area"><h2>赛事创建向导</h2>
    <ol className="d1-steps">{stages.map((name,i)=><li key={name}><button aria-current={step===i?'step':undefined}
      disabled={i>step} className={i===step?'active':''} onClick={()=>setStep(i)}>{i+1}. {name}</button></li>)}</ol>
    {opened&&<p className="notice" role="status">开发场次已确认。<button onClick={onLive}>打开开发与直播</button></p>}
    <h3>{stages[step]}</h3>
    {step===0&&<div className="d1-fields"><label>赛事名称<input value={form.name} maxLength={120} onChange={e=>update('name',e.target.value)}/></label>
      <label>计划比赛时间（浏览器本地时区）<input type="datetime-local" value={form.starts_at} onChange={e=>update('starts_at',e.target.value)}/></label>
      <Pick title="赛事性质" value={form.test?'test':'official'} items={ [['test','测试赛'],['official','正式赛']]} change={v=>setForm({...form,test:v==='test',kind:v==='test'?'invitational':form.kind})}/>
      <Pick title="赛事类别" value={form.kind} items={Object.entries(kinds).filter(([k])=>k!=='play_in'&&(!form.test||k==='invitational'||k==='special'))}
        change={v=>setForm({...form,kind:v,stage_plan:['major','challenge'].includes(v)?null:form.stage_plan})}/>
    </div>}
    {step===1&&<><Pick title="游戏挑战" value={form.game} items={meta.games.map(g=>[g.id,g.name])} change={g=>update('game',g)}/>
      <NumberField title="每局回合上限（4–120，可选，与系列赛局数独立）" value={form.turns} min={4} max={120} onChange={v=>update('turns',v?+v:undefined)}/>
      <details><summary>查看游戏和 SDK 说明</summary><pre>{meta.games.find(g=>g.id===form.game)?.instructions}</pre></details></>}
    {step===2&&<><div className="d1-fields">
      <label>搜索模型<input type="search" value={search} onChange={e=>setSearch(e.target.value)} placeholder="名称、版本、厂商或连接"/></label>
      <Pick title="厂商筛选" value={vendor} items={ [['','全部厂商'],...Array.from(new Set(eligible.map(m=>m.vendor))).map(x=>[x,x] as [string,string])]} change={setVendor}/>
      <NumberField title="候选排名起点" value={from} min={1} max={Math.max(24,rank.length)} onChange={v=>setFrom(+v)}/>
      <NumberField title="候选排名终点" value={to} min={1} max={Math.max(24,rank.length)} onChange={v=>setTo(+v)}/></div>
      <div className="actions d1-actions">
        <button onClick={()=>setModels([...form.models,...visible.map(m=>m.id)])}>全选筛选结果</button>
        <button onClick={()=>setModels(eligible.filter(m=>seats.has(m.id)).map(m=>m.id))}>选择全部正式席位</button>
        <button onClick={()=>setModels(rank.filter(r=>r.rank>=from&&r.rank<=to&&r.status==='active').map(r=>r.id))}>按排名选择</button>
        <button onClick={()=>setModels([])}>取消全选</button>
      </div><p aria-live="polite">已选 {selectedCount(form.models)}</p>
      <div className="d1-models">{visible.map(m=><label className="d1-model" key={m.id}>
        <input type="checkbox" checked={form.models.includes(m.id)} onChange={e=>check(m.id,e.target.checked)}/>
        <span><strong>{m.name}</strong><small>{m.vendor} · {m.version} · {m.provider_effort||'默认推理等级'}</small></span>
        <span><strong>{m.service||'未配置'}</strong><small>{connected(m)}{seats.has(m.id)?' · 正式席位':''}</small></span>
      </label>)}{visible.length===0&&<p>暂无符合条件的可参赛模型。</p>}</div>
      {form.kind==='major'&&<p>Major 会在确认时校验当期正式席位、积分排名及已确认的资格名单。</p>}</>}
    {step===3&&<>{!['major','challenge'].includes(form.kind)&&<Toggle title="自定义局数、多人和混合阶段"
      value={Boolean(form.stage_plan)} change={v=>update('stage_plan',v?defaultPlan():null)}/>}
      {form.kind==='major'&&<fieldset><legend>本届 Major 资格赛</legend><div className="d1-fields">
      <NumberField title="直邀名额" value={form.major?.major_direct??Number(state.rules.config.major_direct)} min={0} max={23}
        onChange={v=>update('major',{...form.major,major_direct:+v})}/>
      <NumberField title="资格赛晋级名额" value={form.major?.major_qualifying??Number(state.rules.config.major_qualifying)} min={1} max={24}
        onChange={v=>update('major',{...form.major,major_qualifying:+v})}/>
      <Pick title="资格赛赛制" value={form.major?.major_qualifying_format??label(state.rules.config.major_qualifying_format)} items={ [['round_robin','循环赛'],['knockout','淘汰赛']]}
        change={v=>update('major',{...form.major,major_qualifying_format:v})}/></div></fieldset>}
      {form.stage_plan?<StageEditor value={form.stage_plan} onChange={p=>update('stage_plan',p)} models={chosen}
        rank={rank.map(m=>m.id)} turns={form.turns} maxPlayers={meta.d12.max_players} maxGames={meta.d12.max_games}/>:
        <FormatControls f={form.format} change={f=>update('format',f)} choices={meta.formats} count={form.models.length}/>}</>}
    {step===4&&<DevelopmentControls d={dev} meta={meta} change={d=>update('development',d)}/>}
    {step===5&&<><ul>
      <li>规则版本 v{state.rules.version} · {state.rules.config.approved?'已启用':form.test?'测试赛可运行，正式赛需先启用':'请先在规则工作台审批并启用'}</li>
      <li>支持多文件构建且最近在线的节点 {nodes.length} 个。{nodes.length===0?'无节点时可保存草稿，开赛前须启动支持 C++ 多文件构建的节点。':''}</li>
      {chosen.map(m=><li key={m.id}>{m.name} · {connected(m)}</li>)}
    </ul><p>规则与名单检查不会启动开发或消耗推理额度。</p>
      {issues!==null&&<p className={issues.length?'notice error':'notice'} role="status">{issues.length?issues.join('。'):'服务端规则及名单校验通过。'}</p>}
      <div className="actions"><button onClick={()=>void checkReadiness()}>运行开赛预检</button>
        <button onClick={()=>void desk.refresh()}>刷新供应商状态</button></div></>}
    {step===6&&<>{summary}<button className="primary" disabled={desk.busy} onClick={save}>预览并保存草稿</button></>}
    {step===7&&<>{summary}<p>保存草稿已完成。确认后统一开发可能产生供应商推理费用。</p>
      <button className="primary" disabled={desk.busy||!form.id||Boolean(opened)} onClick={()=>void desk.preview('d1.start_development','确认开始开发',
        {id:form.id},<>{summary}<p>这会按统一开始时间调度模型。如果已到开发开始时间，请求可立即发出。</p></>,
        r=>{setOpened(r.id||'已提交');})}>预览开始开发</button></>}
    <div className="d1-actions actions">
      <button disabled={!step||desk.busy||Boolean(opened)} onClick={()=>{setStep(step-1);desk.setError('');}}>上一步</button>
      {step<6&&<button className="primary" disabled={desk.busy} onClick={()=>{const issue=invalid(step);desk.setError(issue);if(!issue)setStep(step+1);}}>下一步</button>}
      {step<6&&<button disabled={desk.busy} onClick={()=>{
        try{localStorage.setItem(draftKey,JSON.stringify({form,step}));setLocalNote('填写进度已保存到当前浏览器。');}
        catch{setLocalNote('当前浏览器无法保存填写进度。');}
      }}>保存填写进度</button>}
    </div>{desk.dialog}
    {localNote&&<p className="muted" role="status">{localNote}</p>}
    {meta.promotions.map(p=><section className="d1-section" key={p.id}><h3>{p.name} · 确认晋级</h3>
      <p>按成绩列出全部参赛模型。请选择 {p.count} 个。</p>
      <div className="d1-models">{p.ranking.map((id,i)=>{const r=p.records[id];const ids=promote[p.id]||[];return <Toggle key={id}
        title={`${i+1}. ${state.models.find(m=>m.id===id)?.name||id} · 胜 ${r.wins} 负 ${r.losses} · ${r.score} 分`}
        value={ids.includes(id)} change={v=>setPromote({...promote,[p.id]:v?[...ids,id]:ids.filter(x=>x!==id)})}/>;})}</div>
      <button disabled={desk.busy||(promote[p.id]||[]).length!==p.count} onClick={()=>void desk.preview('d1.promote','确认晋级名单',
        {id:p.id,models:promote[p.id]},<p>{p.name} · {p.count} 个晋级名额。</p>)}>预览晋级名单</button></section>)}
    <EventManagement state={state} copy={copy} onLive={onLive} onDone={onDone}/>
  </section>;
}

type League={seats:number;direct:number;play_in:number;dates:string[];play_in_format:string|null};
const ruleStatus:Record<string,string>={draft:'草稿',review:'待审批',approved:'已审批',active:'已启用',archived:'历史归档'};
const rulesLabels:Record<string,string>={league:'联赛席位与分配',rank_points:'正式名次积分',quarter_multipliers:'季度倍率',
  major_rank_points:'Major 名次积分',major_entrants:'Major 参赛人数',major_direct:'Major 直邀数',
  major_qualifying:'Major 资格赛晋级数',major_playoff_format:'Major 决赛阶段赛制',major_qualifying_format:'Major 资格赛赛制',
  score_kinds:'计分赛事类别',timezone:'赛历时区',calendar:'赛历'};
const baseChoices:[string,string][]=[['round_robin','循环赛'],['knockout','单败淘汰赛']];

export function RulesDesk({state,onDone}:{state:AdminState;onDone:()=>void}){
  const desk=useDesk(onDone),{meta}=desk;
  const [selected,setSelected]=useState(''),[document,setDocument]=useState<Options>(state.rules.config),
    [prior,setPrior]=useState(String(state.rule_versions[0]?.version||'')),[note,setNote]=useState('');
  useEffect(()=>{if(!selected)setDocument(state.rules.config);},[state.rules.config,selected]);
  const draft=meta?.drafts.find(d=>d.id===selected);
  const working=Boolean(!draft||draft.status==='draft');
  const league=document.league as League;
  const config=state.rules.config;
  const diff=Object.entries(document).filter(([key,value])=>key!=='approved'&&stable(value)!==stable(config[key]));
  const change=(key:string,value:unknown)=>setDocument({...document,[key]:value});
  function size(seats:number){
    if(seats<2||seats>24)return;
    const direct=Math.min(Math.max(1,league.direct),seats-1);
    const major=Math.max(2,Math.min(seats,Number(document.major_entrants)));
    const majorDirect=Math.min(major-1,Number(document.major_direct));
    const majorQualifying=Math.min(major-majorDirect,Math.max(majorDirect===0?2:1,Number(document.major_qualifying)));
    setDocument({...document,league:{...league,seats,direct,play_in:seats-direct},major_entrants:major,
      major_direct:majorDirect,major_qualifying:majorQualifying,challenge_promotions:Math.min(seats,Number(document.challenge_promotions))});
  }
  const scoreKinds=document.score_kinds as string[];
  const required=[{key:'rank_points',title:'正式名次积分',use:scoreKinds.some(k=>k!=='major'),count:league.seats},
    {key:'quarter_multipliers',title:'季度倍率',use:scoreKinds.includes('quarterly'),count:league.seats},
    {key:'major_rank_points',title:'Major 名次积分',use:scoreKinds.includes('major'),count:Number(document.major_entrants)}];
  const table=(key:string)=>((document[key]??(key==='major_rank_points'?document.rank_points:[])) as (number|string|null)[]);
  const missing=required.filter(x=>x.use).map(x=>({...x,empty:Array.from({length:x.count},(_,i)=>i+1).filter(i=>table(x.key)[i-1]==null)})).filter(x=>x.empty.length);
  function action(type:string,title:string,data:Options,content:ReactNode){
    void desk.preview(type,title,data,content,r=>{
      if(r.id)setSelected(r.id);
      if(r.document)setDocument(r.document);
    },note.trim()||title);
  }
  return <section className="panel simple d1-area"><div className="d1-title"><div><h2>规则工作台</h2>
    <p>当前生效版本 v{state.rules.version} · {config.approved?'已启用':'未批准，正式赛事不能开始开发'}</p></div>
    <span className="badge">{meta?.approval_mode==='dual'?'双管理员审批':'单管理员确认'}</span></div>
    <div className="d1-fields"><Pick title="正在编辑或查看" value={selected}
      items={ [['','从当前版本新建草稿'],...(meta?.drafts||[]).map(d=>[d.id,`${ruleStatus[d.status]} · v${d.active_version||d.base_version} · ${formatDate(d.updated_at)}`] as [string,string])]}
      change={id=>{setSelected(id);setDocument(meta?.drafts.find(d=>d.id===id)?.document||state.rules.config);setNote('');desk.setError('');}}/>
      <Pick title="还原历史规则" value={prior} items={state.rule_versions.map(v=>[String(v.version),'版本 '+v.version+' · '+formatDate(v.created_at)])} change={setPrior}/></div>
    <button disabled={desk.busy||!prior} onClick={()=>action('rule_draft.restore','从历史版本新建草稿',{version:+prior},
      <p>复制 v{prior} 至新草稿。当前生效版本会继续运行，直到新版本获批并启用。</p>)}>预览历史规则还原</button>
    {draft?.note&&<p className="notice">审核意见 · {draft.note}</p>}
    <fieldset disabled={!working}><legend>联赛与 Major</legend><div className="d1-fields">
      <NumberField title="正式联赛席位" value={league.seats} min={2} max={24} onChange={v=>size(+v)}/>
      <NumberField title="半年度直邀人数" value={league.direct} min={1} max={league.seats-1}
        onChange={v=>change('league',{...league,direct:+v,play_in:league.seats-+v})}/>
      <NumberField title="Play-In 晋级人数" value={league.play_in} min={1} max={league.seats-1}
        onChange={v=>change('league',{...league,play_in:+v,direct:league.seats-+v})}/>
      <Pick title="Play-In 赛制" value={league.play_in_format||''} items={ [['','待配置'],...baseChoices]}
        change={v=>change('league',{...league,play_in_format:v||null})}/>
      <NumberField title="Major 参赛人数" value={Number(document.major_entrants)} min={2} max={league.seats} onChange={v=>change('major_entrants',+v)}/>
      <NumberField title="Major 直邀名额" value={Number(document.major_direct)} min={0} max={Number(document.major_entrants)-1} onChange={v=>change('major_direct',+v)}/>
      <NumberField title="Major 资格赛晋级名额" value={Number(document.major_qualifying)} min={1} max={Math.max(1,Number(document.major_entrants)-Number(document.major_direct))} onChange={v=>change('major_qualifying',+v)}/>
      <label>Major 决赛阶段参赛人数<input readOnly value={Number(document.major_direct)+Number(document.major_qualifying)}/></label>
      <Pick title="Major 资格赛赛制" value={label(document.major_qualifying_format)} items={baseChoices} change={v=>change('major_qualifying_format',v)}/>
      <Pick title="Major 决赛阶段赛制" value={label(document.major_playoff_format)} items={baseChoices} change={v=>change('major_playoff_format',v)}/>
    </div></fieldset>
    <fieldset disabled={!working}><legend>积分及倍率</legend>
      <div className="d1-fields">{Object.entries(kinds).filter(([k])=>k!=='play_in').map(([k,name])=>
        <Toggle key={k} title={name+'计入联赛积分'} value={scoreKinds.includes(k)}
          change={v=>change('score_kinds',v?[...scoreKinds,k]:scoreKinds.filter(x=>x!==k))}/>)}</div>
      {required.map(x=><details key={x.key} open={x.key==='rank_points'}>
        <summary>{x.title} · {x.count} 个排名{x.use?'':' · 未启用计分'}</summary>
        <div className="d1-points">{Array.from({length:x.count},(_,i)=><NumberField key={i} title={'第 '+(i+1)+' 名'}
          min={x.key==='quarter_multipliers'?0:-1000000} max={x.key==='quarter_multipliers'?100:1000000}
          step={0.001} value={table(x.key)[i]??undefined} onChange={v=>{
            const values=table(x.key).slice();while(values.length<=i)values.push(null);values[i]=v||null;change(x.key,values);
          }}/>)}</div>
      </details>)}
      <p className="muted">缩减席位会保留暂未使用的积分和倍率。扩充后，曾经保存的数值会重新显示。</p>
    </fieldset>
    <details><summary>赛历与时区</summary><fieldset disabled={!working}><div className="d1-fields">
      <label>赛历时区<input list="d1-zones" value={label(document.timezone)} onChange={e=>change('timezone',e.target.value)}/>
        <datalist id="d1-zones"><option value="UTC"/><option value="Asia/Shanghai"/><option value="America/Los_Angeles"/><option value="Europe/London"/></datalist></label>
      {league.dates.map((date,i)=><label key={i}>{i===0?'上半年':'下半年'}分配日期<input type="date" value={'2001-'+date}
        onChange={e=>{if(e.target.value)change('league',{...league,dates:league.dates.map((d,j)=>j===i?e.target.value.slice(5):d)});}}/></label>)}
      <NumberField title="积分下半年起始月" value={(document.calendar as {half_boundary:number}).half_boundary} min={2} max={12}
        onChange={v=>change('calendar',{...document.calendar as Options,half_boundary:+v})}/>
      </div></fieldset></details>
    {missing.length>0&&<p className="notice error" role="status">{missing.map(x=>`${x.title}：第 ${x.empty.join('、')} 名未配置`).join('。')}。可保存草稿，启用前请补充。</p>}
    <details><summary>查看与当前版本的差异（{diff.length} 项）</summary>
      {diff.length?<ul>{diff.map(([key,value])=><li key={key}><strong>{rulesLabels[key]||key}</strong>
        <div className="d1-diff"><span>原值　{JSON.stringify(config[key]??'随正式积分表')}</span><span>修改　{JSON.stringify(value)}</span></div></li>)}</ul>:<p>当前编辑内容与生效版本一致。</p>}
    </details>
    <label>操作原因或驳回说明（可选）<input maxLength={300} value={note} onChange={e=>setNote(e.target.value)}/></label>
    <div className="actions d1-actions">
      {working&&<button className="primary" disabled={desk.busy} onClick={()=>action(draft?'rule_draft.edit':'rule_draft.create','保存规则草稿',
        {id:draft?.id,config:document},<p>保留当前生效版本，保存 {league.seats} 个联赛席位与 {Number(document.major_entrants)} 个 Major 参赛名额的配置。</p>)}>保存草稿</button>}
      {draft?.status==='draft'&&<button disabled={desk.busy||stable(draft.document)!==stable(document)}
        onClick={()=>action('rule_draft.submit','提交规则审批',{id:draft.id},<p>提交已保存的配置。审批前可以继续使用原有生效版本。</p>)}>提交审批</button>}
      {draft?.status==='review'&&<><button className="primary" disabled={desk.busy}
        onClick={()=>action('rule_draft.approve','审批通过',{id:draft.id,note},<p>审批通过后，可单独启用此版本。</p>)}>审批通过</button>
        <button disabled={desk.busy} onClick={()=>action('rule_draft.reject','驳回规则草稿',{id:draft.id,note},<p>返回草稿状态并保留已填写的配置。</p>)}>驳回</button></>}
      {draft?.status==='approved'&&<button className="primary" disabled={desk.busy||Boolean(missing.length)}
        onClick={()=>action('rule_draft.activate','启用规则',{id:draft.id},<p>新规则供此后确认的赛事使用。已冻结赛事继续使用其原有版本。</p>)}>启用规则</button>}
    </div>{desk.dialog}
  </section>;
}
