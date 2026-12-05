import {useCallback,useEffect,useMemo,useState,type FormEvent} from 'react';
import {ArrowRight,CalendarDays,ClipboardList,Code2,LogOut,Settings2,Shield,Trophy,Users} from 'lucide-react';
import {api,ApiError,formatDate,kinds,states,type EventInfo,type LeaguePolicy} from './api';
import {DevelopmentPage,MatchWall} from './Live';
import {EventWizard,RulesDesk} from './D1';
import {ModelPrices,type ModelPrice} from './ModelPrices';

type Item={id:string;name:string;status:string;version:string;vendor:string;family:string;tier:string;service:string|null;provider_model:string|null;provider_effort:string|null};
export type AdminState={actor:string;season:number;half:number;seasons:number[];revision:number;rules:{version:number;config:Record<string,unknown>};
  rule_versions:{version:number;actor:string;created_at:string}[];
  models:Item[];seats:{season:number;half:number;position:number;model_id:string}[];
  allocations:{half:number;status:string;event_id:string|null;snapshot:{direct:string[];candidates:string[];winners:string[]}}[];
  events:(EventInfo&{options:Record<string,unknown>;automatically_start:boolean})[];
  live_sessions:{id:string;event_id:string;name:string;status:string}[];
  event_history:{id:number;event_id:string;name:string;status:string;created_at:string}[];
  challengers:{model_id:string;ranking:number}[];
  releases:{id:string;model_id:string;label:string;activates_at:string;status:string}[];
  scores:{id:number;model_id:string;scope:string;half:number;delta:string;reason:string}[];
  builds:{id:string;model_id:string;status:string;diagnostic:string|null;source_hash:string}[];
  jobs:{id:string;kind:string;attempt:number;error:string}[];
  workers:{id:string;enabled:boolean;last_seen:string|null;environment:{d12?:boolean;d1?:boolean;projects?:boolean;resources?:{cpus:number;memory_mib:number;disk_mib:number;load100:number}}|null}[];
  cost:{config:Record<string,unknown>;jobs:{kind:string;seconds:number;usd:string|null}[];
        model_prices:ModelPrice[];providers:{service:string;model:string;input:number;output:number;usd:string|null;subscription_calls:number;unpriced:number}[]};
  batches:{id:string;name:string;opens_at:string;deadline:string}[];
  generation:{id:string;batch_id:string;model_id:string;status:string;calls:number;input_tokens:number;output_tokens:number;error:string|null}[];
  audit:{id:number;actor:string;operation:string;reason:string;created_at:string}[]};
type Choice=[string,string];
type Field={key:string;label:string;type?:'number'|'text'|'date'|'select'|'json'|'code'|'bool'|'list'|'longtext';options?:Choice[];default?:string;optional?:boolean};
type Command={key:string;label:string;fields:Field[];data?:(x:Record<string,unknown>)=>Record<string,unknown>};
type Preview={id:string;before:unknown;after:unknown;impact_before:unknown;impact_after:unknown};
const eventFields:Field[]=[
  {key:'name',label:'赛事名称'},{key:'kind',label:'类型',type:'select',options:Object.entries(kinds)},
  {key:'starts_at',label:'开始时间（本地）',type:'date'},
  {key:'options',label:'赛制与名单选项（JSON）',type:'json',default:'{}'},
  {key:'automatically_start',label:'锁定后到时自动开赛',type:'bool'},
];
const status=(v:string)=>states[v]||v;
const json=(value:unknown)=>JSON.stringify(value,null,2);
const groups=[
  {key:'schedule',label:'赛历',icon:CalendarDays},{key:'models',label:'模型与席位',icon:Users},
  {key:'codex',label:'ChatGPT 授权',icon:Shield},
  {key:'live',label:'开发与直播',icon:Code2},
  {key:'scoring',label:'积分',icon:Trophy},{key:'rules',label:'规则',icon:Settings2},
  {key:'builds',label:'构建与开发',icon:Code2},{key:'cost',label:'成本与模型报价',icon:Settings2},{key:'audit',label:'节点与审计',icon:ClipboardList}];

function commands(group:string,s:AdminState):Command[]{
  if(group==='codex'||group==='cost')return [];
  if(group==='live'){
    const id:Field={key:'id',label:'开发场次',type:'select',options:s.live_sessions.map(row=>[row.id,row.name+' · '+row.status])};
    const match:Field={key:'id',label:'比赛赛事',type:'select',options:s.events.filter(e=>['running','paused'].includes(e.status)).map(e=>[e.id,e.name])};
    const number=(key:string,label:string,value?:string):Field=>({key,label,type:'number',optional:value===undefined,default:value});
    const money=(key:string,label:string):Field=>({key,label,optional:true});
    return [
      {key:'live.create',label:'新建统一开发场次',fields:[
        {key:'event_id',label:'已有草稿赛事',type:'select',options:s.events.filter(row=>row.status==='draft'
            &&!s.live_sessions.some(dev=>dev.event_id===row.id)).map(e=>[e.id,e.name])},
        {key:'name',label:'开发场次名',optional:true},{key:'opens_at',label:'统一开始（本地）',type:'date'},
        number('minutes','开发时长（分钟）','30'),{key:'deadline',label:'统一截止（可覆盖时长）',type:'date',optional:true},
        {key:'models',label:'参赛模型 ID（留空使用赛事名单）',type:'list',optional:true},
        number('parallel','场次并发','24'),{key:'suppliers',label:'各连接并发上限（JSON）',type:'json',default:'{}'},
        number('calls','每模型调用次数','4'),number('output_tokens','每轮最大输出 Token','4096'),
        number('model_tokens','单模型 Token 预算'),number('event_tokens','整场 Token 预算'),
        money('model_dollars','单模型费用上限（USD）'),money('event_dollars','整场费用上限（USD）'),
        number('prepare_seconds','统一准备时限（秒）','180'),
        {key:'fallback',label:'最终构建失败处理',type:'select',default:'last_ready',options:[['last_ready','截止前最后通过检查版本'],['disqualify','标记无法参赛并复核']]},
        {key:'auto_start',label:'就绪后自动开赛',type:'bool'},{key:'public',label:'公开直播状态和用量摘要',type:'bool'},
        {key:'instructions',label:'统一开发要求',type:'longtext',optional:true},
      ]},
      ...([['arm','确认开始开发'],['pause','暂停开发'],['resume','恢复开发'],['freeze','立即冻结源码'],
        ['start','确认统一开赛'],['cancel','取消开发场次']] as const).map(([action,label])=>({key:'live.'+action,label,fields:[id]})),
      {key:'live.retry',label:'恢复异常模型调用',fields:[id,{key:'model',label:'模型',type:'select',options:s.models.map(m=>[m.id,m.name])}]},
      {key:'live.retry_build',label:'恢复冻结构建节点故障',fields:[id]},
      {key:'event.pause',label:'暂停比赛',fields:[match]}, {key:'event.resume',label:'恢复比赛',fields:[match]},
      {key:'live.control',label:'紧急停止全部推理',fields:[],data:()=>({stopped:true})},
      {key:'live.control',label:'解除紧急停止',fields:[],data:()=>({stopped:false})},
      {key:'live.control',label:'配置全局预算与并发',fields:[number('parallel','全局并发','24'),money('global_dollars','全局上限 USD（留空清除）')],
       data:data=>({...data,global_dollars:data.global_dollars||null})},
      {key:'live.reconcile',label:'登记供应商账单或取消确认',fields:[{key:'call_id',label:'请求 ID'},
        {key:'dollars',label:'账单金额（USD）'},{key:'cancelled',label:'已取得供应商取消确认',type:'bool'}]},
    ];
  }
  const year:Field={key:'season',label:'赛季',type:'number',default:String(s.season)};
  const half:Field={key:'half',label:'半年度',type:'number',default:String(s.half)};
  const policy=s.rules.config.league as LeaguePolicy;
  const models:Choice[]=s.models.map(m=>[m.id,m.name]);
  const directModel:Field={key:'id',label:'模型',type:'select',options:models};
  const matches:Choice[]=s.events.map(e=>[e.id,e.name+' · '+status(e.status)]);
  const event:Field={key:'id',label:'赛事',type:'select',options:matches};
  const opts:Field={key:'options',label:'赛制与名单选项（JSON）',type:'json',default:'{}',optional:true};
  if(group==='schedule')return [
    {key:'event.calendar',label:'生成年度赛历',fields:[year]},
    {key:'event.add',label:'新增赛事',fields:[year,...eventFields]},
    {key:'event.edit',label:'编辑赛事 / 调期',data:x=>x.automatically_start===undefined?x:{...x,automatically_start:x.automatically_start==='true'},fields:[event,...eventFields.filter(f=>f.key!=='automatically_start').map(f=>({...f,optional:true,default:undefined})),
      {key:'automatically_start',label:'自动开赛设置',type:'select',options:[['true','开启'],['false','关闭']],optional:true}]},
    ...([['lock','锁定赛事'],['unlock','解锁赛事'],['start','开赛'],['pause','暂停'],['resume','恢复'],
      ['cancel','取消赛事'],['terminate','终止赛事'],['delete','删除草稿']] as Choice[])
      .map(([key,label])=>({key:'event.'+key,label,fields:[event]})),
    {key:'event.restore',label:'恢复历史草稿设置',fields:[event,{key:'version',label:'历史修订号',type:'number'}]},
    {key:'event.rerun',label:'重新举办' ,fields:[event,{key:'starts_at',label:'新开始时间（本地）',type:'date'},opts]},
    {key:'qualification.override',label:'覆盖 Major 资格',fields:[event,{key:'direct',label:'直通模型 ID（逗号分隔）',type:'list'},
      {key:'qualifying',label:'资格赛模型 ID（逗号分隔）',type:'list'}]},
    {key:'qualification.override',label:'解除资格覆盖',fields:[event],data:x=>({...x,clear:true})},
    {key:'result.correct',label:'更正原始赛果',fields:[{key:'id',label:'对局 ID'},
      {key:'winner',label:'有效赛果',type:'select',options:[['draw','平局'],['0','左方获胜'],['1','右方获胜']]}],
      data:x=>({...x,winner:x.winner==='draw'?null:Number(x.winner)})},
  ];
  if(group==='models')return [
    {key:'model.add',label:'添加模型',fields:['id','name','vendor','family','tier','version'].map((key,i)=>({key,label:
      ['标识','名称','厂商','系列','等级','版本'][i]})).concat([{key:'service',label:'供应商连接标识'},{key:'provider_model',label:'供应商模型 ID'}])
      .map(f=>({...f,optional:['service','provider_model'].includes(f.key)}))},
    {key:'model.profile',label:'编辑公开资料简介',fields:[directModel,
      {key:'bio',label:'公开简介（留空清除）',type:'longtext',optional:true}]},
    {key:'model.status' ,label:'禁赛 / 恢复 / 退役',fields:[directModel,{key:'status',label:'状态',type:'select',
      options:[['active','恢复'],['banned','禁赛'],['retired','退役']]}]},
    {key:'model.upgrade',label:'升级模型',fields:[directModel,year,{key:'version',label:'新版本'},
      {key:'provider_model',label:'新供应商模型 ID',optional:true},{key:'waived',label:'豁免升级扣分',type:'bool'}]},
    {key:'model.release',label:'定时生效同系列升级',fields:[directModel,year,{key:'version',label:'新版本'},
      {key:'provider_model',label:'新供应商模型 ID',optional:true},{key:'activates_at',label:'生效时间（本地）',type:'date'},
      {key:'waived',label:'豁免升级扣分',type:'bool'}]},
    {key:'model.cancel_release',label:'取消待生效升级',fields:[{key:'id',label:'待生效升级',type:'select',
      options:s.releases.filter(r=>r.status==='scheduled'||r.status==='review').map(r=>[r.id,r.model_id+' · '+r.label])}]},
    {key:'model.provider',label:'编辑供应商连接' ,fields:[directModel,{key:'service',label:'连接标识（留空取消）',optional:true},
      {key:'provider_model',label:'供应商模型 ID',optional:true}]},
    {key:'seat.assign',label:'分配 / 移动 / 移除正式席位',fields:[year,half,{key:'position',label:`席位编号 1–${policy.seats}`,type:'number'},
      {key:'model_id',label:'参赛模型（留空移除）',type:'select',optional:true,options:models},
      {key:'protect',label:'保护席位，挑战赛须人工调整',type:'bool'}]},
    {key:'seat_allocation.manual',label:'手动分配整个半年度',fields:[year,half,
      {key:'models',label:'按席位顺序填写模型 ID',type:'list'}]},
    {key:'seat_allocation.reallocate',label:'预览并重新分配半年度席位',fields:[year,half,
      {key:'candidates',label:'Play-In 候选 ID（留空使用全部候选）',type:'list',optional:true}]},
    {key:'seat_allocation.undo',label:'撤销半年度席位分配',fields:[year,half]},
    {key:'seat.challenger',label:'分配挑战者排名' ,fields:[year,{...directModel,key:'model_id'},
      {key:'rank',label:'挑战者排序',type:'number'}]},
    {key:'seat.challenger',label:'移除挑战者',fields:[year,{...directModel,key:'model_id'}],data:x=>({...x,remove:true})},
  ];
  if(group==='scoring')return [
    {key:'score.adjust',label:'调整单个模型',fields:[year,{...directModel,key:'model_id'},
      {key:'scope',label:'范围',type:'select',options:[['event','历史赛事'],['half','半年度'],['year','年度'],['season','赛季']]},
      {key:'half',label:'半年度',type:'number',default:'1'},{key:'event_id',label:'关联历史赛事',type:'select',options:matches,optional:true},
      {key:'mode',label:'方式',type:'select',options:[['add','增加'],['subtract','扣除'],['set','设定']]},
      {key:'amount',label:'积分（最多三位小数）'}],data:x=>({entries:[x]})},
    {key:'score.adjust',label:'批量调整',fields:[{key:'entries',label:'批量调整项（JSON）',type:'json',
      default:json([{model_id:s.models[0]?.id||'',season:s.season,half:1,scope:'half',mode:'add',amount:'10'}])}]},
    {key:'score.reverse',label:'撤销积分流水',fields:[{key:'id',label:'原流水编号',type:'number'}]},
  ];
  if(group==='rules'){
    const config=s.rules.config;
    const formats:Choice[]=[['round_robin','循环赛'],['knockout','单败淘汰赛']];
    const scalar=(key:string,label:string,value:unknown):Field=>({key,label,type:'number',default:String(value)});
    const format=(key:string,label:string):Field=>({key,label,type:'select',options:formats,default:String(config[key])});
    return [
    {key:'rules.save',label:'设置正式席位、Play-In 和 Major',fields:[
      scalar('seats','正式席位数量',policy.seats),scalar('direct','半年度直邀',policy.direct),
      scalar('play_in','Play-In 晋级',policy.play_in),
      {key:'dates',label:'两次席位分配日期（JSON）',type:'json',default:json(policy.dates)},
      {key:'play_in_format',label:'Play-In 赛制',type:'select',options:[['pending','待确认'],...formats],default:policy.play_in_format||'pending'},
      scalar('major_entrants','Major 总参赛人数',config.major_entrants),
      scalar('major_direct','Major 直邀名额',config.major_direct),
      scalar('major_qualifying','Major 资格赛晋级名额',config.major_qualifying),
      format('major_qualifying_format','Major 资格赛赛制'),format('major_playoff_format','Major Playoffs 赛制'),
      {key:'approved',label:'赛制状态',type:'select',options:[['true','启用已批准规则'],['false','仅保存草案']],default:String(config.approved)},
    ],data:({seats,direct,play_in,dates,play_in_format,approved,...major})=>({config:{...config,...major,
      approved:approved==='true',league:{seats,direct,play_in,dates,play_in_format:play_in_format==='pending'?null:play_in_format}}})},
    {key:'rules.save',label:'设置积分、倍率和赛事日历',fields:[
      {key:'rank_points',label:'第 1–24 名积分（JSON）',type:'json',default:json(config.rank_points)},
      {key:'quarter_multipliers',label:'第 1–24 名季度倍率（JSON）',type:'json',default:json(config.quarter_multipliers)},
      {key:'calendar',label:'赛事日历（JSON）',type:'json',default:json(config.calendar)},
      {key:'timezone',label:'时区',default:String(config.timezone)}
    ],data:changes=>({config:{...config,...changes}})},
    {key:'rules.save',label:'保存完整规则版本',fields:[{key:'config',label:'规则设置（JSON）',type:'json',default:json(config)}]},
    {key:'rules.restore',label:'还原历史版本',fields:[{key:'version',label:'规则版本',type:'select',
      options:s.rule_versions.map(v=>[String(v.version),'版本 '+v.version+' · '+v.actor])}],
      data:x=>({version:Number(x.version)})},
    ];
  }
  if(group==='builds')return [
    {key:'bot.submit',label:'提交 C++ Bot',fields:[directModel,{key:'source',label:'单文件 C++20 源码',type:'code'}]},
    {key:'generation.add',label:'安排模型开发',fields:[{key:'name',label:'场次名称'},{key:'opens_at',label:'开放时间（本地，留空立即）',type:'date',optional:true},
      {key:'minutes',label:'开发分钟',type:'number',default:'60'},{key:'max_calls',label:'每模型最大调用次数',type:'number',default:'6'},
      {key:'max_tokens',label:'单次输出 token 上限',type:'number',default:'6000'},
      {key:'models',label:'模型 ID（逗号分隔）',type:'list',default:s.models.filter(m=>m.service&&m.status==='active').map(m=>m.id).slice(0,24).join(', ')},
      {key:'instructions',label:'统一开发任务'}]},
  ];
  return [{key:'cost.rates',label:'设置任务槽成本（美元）',fields:[{key:'config',label:'任务槽每小时及保留的旧配置',type:'json',default:json(s.cost.config)}]},
    {key:'worker.revoke',label:'撤销节点凭据',fields:[{key:'id',label:'在线节点',type:'select',options:s.workers.filter(w=>w.enabled).map(w=>[w.id,w.id])}]},
    {key:'job.retry',label:'重试待复核任务',fields:[{key:'id',label:'任务',type:'select',
    options:s.jobs.map(j=>[j.id,j.kind+' · '+j.id.slice(0,12)+' · '+j.error])}]}];
}

function DataTable({headers,rows}:{headers:string[];rows:(string|number|React.ReactNode)[][]}){
  return rows.length?<div className="table-scroll"><table><thead><tr>{headers.map(h=><th key={h}>{h}</th>)}</tr></thead>
    <tbody>{rows.map((row,i)=><tr key={i}>{row.map((cell,j)=><td key={j}>{cell}</td>)}</tr>)}</tbody></table></div>:
    <div className="empty">暂无记录</div>;
}

function CommandForm({command,onDone,reason,submitLabel}:{command:Command;onDone:()=>void;reason?:string;submitLabel?:string}){
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[preview,setPreview]=useState<Preview|null>(null);
  async function submit(e:FormEvent<HTMLFormElement>){
    e.preventDefault();const form=new FormData(e.currentTarget);setBusy(true);setError('');
    try{
      if(preview){
        await api('/api/admin/commit/'+preview.id,{confirm:form.get('confirm')});
        setPreview(null);onDone();return;
      }
      const data:Record<string,unknown>={};
      for(const f of command.fields){
        const value=String(form.get(f.key)||'');
        if(f.optional&&!value)continue;
        data[f.key]=f.type==='number'?Number(value):f.type==='json'?JSON.parse(value):f.type==='date'?new Date(value).toISOString():
          f.type==='bool'?value==='on':f.type==='list'?value.split(/[,，\n]/).map(x=>x.trim()).filter(Boolean):value;
      }
      setPreview(await api<Preview>('/api/admin/preview',{action:command.key,reason:reason??form.get('reason'),data:command.data?command.data(data):data}));
    }catch(failure){setError(failure instanceof Error?failure.message:'操作失败');}
    finally{setBusy(false);}
  }
  return <form className="command" onSubmit={submit}>
    {!preview?(command.fields.length>0||!reason)&&<div className="form-grid">{command.fields.map(field=><label key={field.key} className={['json','code','longtext'].includes(field.type||'')?'wide':''}>
      {field.label}{field.type==='select'?<select name={field.key} required={!field.optional} defaultValue={field.default||''}>
        <option value="">请选择</option>{field.options?.map(([v,t])=><option key={v} value={v}>{t}</option>)}</select>:
      field.type==='json'||field.type==='code'||field.type==='longtext'?<textarea name={field.key} spellCheck={false}
        maxLength={field.type==='longtext'?1500:undefined} rows={field.type==='code'?10:6}
        required={!field.optional} defaultValue={field.default}/>:
      <input name={field.key} type={field.type==='number'?'number':field.type==='date'?'datetime-local':field.type==='bool'?'checkbox':'text'}
        required={!field.optional&&field.type!=='bool'&&field.type!=='list'} defaultValue={field.default}/>}</label>)}
      {!reason&&<label className="wide">操作原因<input name="reason" required maxLength={500}/></label>}</div>:<>
      <h3>影响预览</h3><div className="diff"><section><h4>修改前</h4><pre>{json(preview.before)}</pre></section>
        <section><h4>修改后</h4><pre>{json(preview.after)}</pre></section></div>
      {preview.impact_before!=null&&<details><summary>查看积分榜和 Major 资格变动</summary><div className="diff">
        <pre>{json(preview.impact_before)}</pre><pre>{json(preview.impact_after)}</pre></div></details>}
      <label>输入「确认」提交<input name="confirm" placeholder="确认" required autoComplete="off"/></label>
    </>}
    {error&&<p role="alert" className="notice error">{error}</p>}
    <div className="actions">{preview&&<button type="button" onClick={()=>{setPreview(null);setError('');}}>返回编辑</button>}
      <button type="submit" className="primary" disabled={busy}>{busy?'处理中':preview?'提交操作':submitLabel||'预览影响'} <ArrowRight size={16}/></button></div>
  </form>;
}

const codexLabels:Record<string,string>={disabled:'未启用',not_connected:'待授权',ready:'已授权',quota:'额度已用完',
  quota_unknown:'已授权，额度暂无法确认',credits:'已授权，检测到可用付费额度，任务已暂停'};
type CodexStatus={state:string;plan?:string;login_pending?:boolean;windows:{used:number;resets_at:number|null}[]};
type CodexDevice={code:string;url:string};
type CodexModel={id:string;name:string};

function CodexAdmin({state,onDone}:{state:AdminState;onDone:()=>void}){
  const [connection,setConnection]=useState<CodexStatus|null>(null),[device,setDevice]=useState<CodexDevice|null>(null),
    [models,setModels]=useState<CodexModel[]>([]),[selection,setSelection]=useState(''),[busy,setBusy]=useState(false),
    [disconnect,setDisconnect]=useState(false),[error,setError]=useState('');
  const refresh=useCallback(async()=>{
    const result=await api<CodexStatus>('/api/admin/codex/status');
    setConnection(result);
    if(result.state!=='not_connected'||result.login_pending===false)setDevice(null);
  },[]);
  useEffect(()=>{
    const update=()=>{void refresh().catch((failure:Error)=>setError(failure.message));};
    update();
    const timer=device?window.setInterval(update,3000):undefined;
    return()=>window.clearInterval(timer);
  },[device,refresh]);
  async function action(name:'login'|'logout'|'models'|'status'){
    setBusy(true);setError('');
    try{
      if(name==='login')setDevice(await api<CodexDevice>('/api/admin/codex/login',{}));
      if(name==='logout'){
        await api('/api/admin/codex/logout',{confirm:'确认'});
        setDisconnect(false);setDevice(null);setModels([]);setSelection('');await refresh();
      }
      if(name==='models')setModels((await api<{models:CodexModel[]}>('/api/admin/codex/models')).models);
      if(name==='status')await refresh();
    }catch(failure){setError(failure instanceof Error?failure.message:'操作失败');}
    finally{setBusy(false);}
  }
  const authorized=Boolean(connection&&!['disabled','not_connected'].includes(connection.state));
  const model=models.find(m=>m.id===selection);
  const registered=model&&state.models.filter(entry=>entry.service==='codex_chatgpt'&&entry.provider_model===model.id);
  const paused=state.generation.filter(run=>run.status==='paused');
  return <section className="panel simple codex-admin"><h2>ChatGPT 私有授权</h2>
    <p role="status">{connection?codexLabels[connection.state]||connection.state:'正在检查授权'}</p>
    {connection?.plan&&<p>ChatGPT 方案 · {connection.plan}</p>}
    {connection?.windows.map((window,i)=><p key={i} className="muted">已用 {window.used}%{window.resets_at&&
      ' · 重置于 '+formatDate(new Date(window.resets_at*1000).toISOString())}</p>)}
    <div className="actions">
      {connection?.state==='not_connected'&&!device&&<button className="primary" disabled={busy} onClick={()=>void action('login')}>Continue with ChatGPT</button>}
      <button disabled={busy} onClick={()=>void action('status')}>刷新授权状态</button>
      {authorized&&<><button disabled={busy} onClick={()=>void action('models')}>获取可选模型</button>
        <button disabled={busy} onClick={()=>setDisconnect(true)}>解除授权</button></>}
    </div>
    {device&&<div className="notice"><p>在 OpenAI 授权页面输入设备代码 <code>{device.code}</code>。</p>
      <a className="primary" href={device.url} target="_blank" rel="noopener noreferrer">打开 OpenAI 授权页 <ArrowRight size={16}/></a>
      <button disabled={busy} onClick={()=>setDisconnect(true)}>取消授权</button></div>}
    {disconnect&&<div className="notice"><p>确认取消授权？之后的编程任务需要重新授权。</p>
      <button disabled={busy} onClick={()=>void action('logout')}>确认解除授权</button>{' '}
      <button onClick={()=>setDisconnect(false)}>返回</button></div>}
    {error&&<p role="alert" className="notice error">{error}</p>}
    {authorized&&models.length>0&&<div className="command"><h3>参赛注册</h3>
      <label>Codex 模型<select aria-label="Codex 模型" value={selection} onChange={event=>setSelection(event.target.value)}>
        <option value="">请选择</option>{models.map(option=><option key={option.id} value={option.id}>{option.name}</option>)}</select></label>
      {model&&(registered?.length?<p role="status">已在参赛列表 · {registered.map(entry=>entry.name).join('、')}</p>:
        <CommandForm key={model.id} submitLabel="加入参赛列表" reason="从 Codex 目录注册参赛模型"
          command={{key:'model.register_codex',label:'加入参赛列表',fields:[],
            data:()=>({provider_model:model.id,name:model.name})}} onDone={onDone}/>)}</div>}
    {paused.length>0&&<div className="command"><h3>恢复已暂停编程任务</h3>
      <CommandForm key={state.revision} command={{key:'generation.resume',label:'恢复编程任务',fields:[
        {key:'id',label:'任务',type:'select',options:paused.map(run=>[run.id,run.model_id+' · '+(run.error||'已暂停')])},
      ]}} onDone={onDone}/></div>}
  </section>;
}

function Listings({group,state:s}:{group:string;state:AdminState}){
  const [audit,setAudit]=useState<unknown>(null);
  if(group==='schedule')return <><DataTable headers={['赛事','开始时间','状态']} rows={s.events.map(e=>[
    <a href={'/event/'+e.id}>{e.name}</a>,formatDate(e.starts_at),status(e.status)+(e.sealed?' · 已锁定':'')])}/>
    <details><summary>查看历史修订号</summary><DataTable headers={['修订号','赛事','状态','时间']}
      rows={s.event_history.map(r=>[r.id,r.name,status(r.status),formatDate(r.created_at)])}/></details></>;
  if(group==='models')return <><DataTable headers={['模型 / 标识','厂商','版本','正式席位','状态','AI 连接配置']} rows={s.models.map(m=>[
    <><a href={'/model/'+m.id+'?season='+s.season}><strong>{m.name}</strong></a><small>{m.id}</small></>,
    m.vendor,m.version,s.seats.find(pos=>pos.model_id===m.id)?.position||'—',status(m.status),
    m.service&&m.provider_model?<><strong>{m.service}</strong><small>{m.provider_model}</small></>:<span className="muted">待配置</span>])}/>
    <h3>半年度分配</h3><DataTable headers={['半年度','进度','直邀','候选','晋级','赛事']}
      rows={s.allocations.map(a=>[a.half===1?'上半年':'下半年',status(a.status),a.snapshot.direct.length,
        a.snapshot.candidates.length,a.snapshot.winners.length,a.event_id?<a href={'/event/'+a.event_id}>查看</a>:'—'])}/>
    <h3>挑战者组</h3><DataTable headers={['排名','模型']} rows={s.challengers.map(x=>[x.ranking,x.model_id])}/>
    <h3>定时升级</h3><DataTable headers={['模型','版本','生效时间','状态']}
      rows={s.releases.map(x=>[x.model_id,x.label,formatDate(x.activates_at),
        ({scheduled:'待生效',applied:'已生效',cancelled:'已取消',review:'待复核'} as Record<string,string>)[x.status]])}/></>;
  if(group==='scoring')return <DataTable headers={['流水','模型','范围','变动','原因']} rows={s.scores.map(x=>[x.id,x.model_id,
    ({event:'赛事',half:'半年度',year:'年度',season:'赛季'} as Record<string,string>)[x.scope],x.delta,x.reason])}/>;
  if(group==='rules')return <><p className="notice">活动版本 {s.rules.version} · {s.rules.config.approved?'已审批':'草稿'}。正式赛事锁定时使用当时的规则版本。</p>
    <DataTable headers={['版本','操作人','时间']} rows={s.rule_versions.map(x=>[x.version,x.actor,formatDate(x.created_at)])}/></>;
  if(group==='builds')return <><h3>构建记录</h3><DataTable headers={['构建','模型','状态','诊断']} rows={s.builds.map(x=>[
    x.id.slice(0,12),x.model_id,status(x.status),x.diagnostic||'—'])}/>
    <h3>开发场次</h3><DataTable headers={['场次','开始','截止']} rows={s.batches.map(x=>[x.name,formatDate(x.opens_at),formatDate(x.deadline)])}/>
    <h3>模型调用</h3><DataTable headers={['模型','状态','调用次数','输入 / 输出 token','错误']} rows={s.generation.map(x=>[
      x.model_id,status(x.status),x.calls,x.input_tokens+' / '+x.output_tokens,x.error||'—'])}/></>;
  return <><h3>节点</h3><DataTable headers={['标识','认证状态','最近在线','负载 / 可用内存']} rows={s.workers.map(x=>[
    x.id,x.enabled?'已启用':'已撤销',x.last_seen?formatDate(x.last_seen):'—',
    x.environment?.resources?((x.environment.resources.load100/100).toFixed(2)+' / '+(x.environment.resources.memory_mib/1024).toFixed(1)+' GiB'):'—'])}/>
    <h3>任务成本估算</h3><DataTable headers={['任务','累计秒数','估算 USD']} rows={s.cost.jobs.map(x=>[x.kind,x.seconds,x.usd??'未配置'])}/>
    <h3>旧版单任务成本估算</h3><DataTable headers={['连接 / 模型','输入 / 输出 token','估算 USD']} rows={s.cost.providers.map(x=>[
      x.service+' / '+x.model,x.input+' / '+x.output,x.subscription_calls?'订阅，不计美元':
      (x.usd??'—')+(x.unpriced?' · '+x.unpriced+' 笔待核对':'')])}/>
    <h3>待复核任务</h3><DataTable headers={['任务','类型','代次','错误']} rows={s.jobs.map(j=>[j.id,j.kind,j.attempt,j.error])}/>
    <h3>管理审计</h3><DataTable headers={['操作','管理员','原因','时间']} rows={s.audit.map(x=>[
    <button onClick={()=>void api('/api/admin/audit/'+x.id).then(setAudit).catch(e=>setAudit(String(e)))}>{x.operation}</button>,
    x.actor,x.reason,formatDate(x.created_at)])}/>{audit!=null&&<pre>{json(audit)}</pre>}</>;
}

export function Admin(){
  const [state,setState]=useState<AdminState|null>(null),[group,setGroup]=useState('schedule'),[selection,setSelection]=useState(0),
    [error,setError]=useState(''),[notice,setNotice]=useState(''),[loading,setLoading]=useState(true),
    [watching,setWatching]=useState(false);
  const load=useCallback(async(season?:number,half?:number)=>{
    try{setState(await api<AdminState>('/api/admin/state'+(season?'?season='+season+(half?'&half='+half:''):'')));setError('');}
    catch(failure){if(!(failure instanceof ApiError&&failure.status===401))setError(String(failure));setState(null);}
    finally{setLoading(false);}
  },[]);
  useEffect(()=>{void load();},[load]);
  const options=useMemo(()=>state?commands(group,state):[],[group,state]);
  async function login(e:FormEvent<HTMLFormElement>){
    e.preventDefault();setError('');const form=new FormData(e.currentTarget);
    try{await api('/api/admin/login',Object.fromEntries(form));await load();}
    catch(failure){setError(failure instanceof Error?failure.message:'登录失败');}
  }
  if(loading)return <main className="shell page"><p>正在检查管理会话</p></main>;
  if(!state)return <main className="shell login"><div className="panel simple"><Shield size={26}/><h1>超级管理员登录</h1>
    <form className="command" onSubmit={login}><label>管理员标识<input name="id" autoComplete="username" required/></label>
      <label>密码或登录密钥<input type="password" name="key" autoComplete="current-password" required/></label>
      <label>动态验证码（启用 TOTP 的账户）<input name="otp" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}"/></label>
      {error&&<p className="notice error" role="alert">{error}</p>}<button className="primary">登录 <ArrowRight size={16}/></button>
    </form></div></main>;
  const command=options[selection];
  const refresh=()=>{setNotice('操作已提交，审计记录已保存。');void load(state.season,state.half);};
  const advanced=group==='schedule'||group==='rules'||group==='live';
  return <main className="shell page admin"><div className="page-title"><div><p className="eyebrow"><Shield size={16}/> 超级管理员</p>
    <h1>赛事管理</h1></div><div className="actions"><label>赛季 <select value={state.season} onChange={e=>void load(+e.target.value)}>
      {state.seasons.map(y=><option key={y}>{y}</option>)}</select></label>
      <label>半年度 <select value={state.half} onChange={e=>void load(state.season,+e.target.value)}>
        <option value="1">上半年</option><option value="2">下半年</option></select></label><button onClick={()=>{
      void api('/api/admin/logout',{}).then(()=>{setState(null);setNotice('');}).catch(e=>setError(String(e)));}}><LogOut size={16}/>退出</button></div></div>
    <nav className="tabs">{groups.map(g=><button key={g.key} className={group===g.key?'active':''}
      onClick={()=>{setGroup(g.key);setSelection(0);setNotice('');}}><g.icon size={17}/>{g.label}</button>)}</nav>
    {notice&&<p className="notice" role="status">{notice}</p>}{error&&<p className="notice error" role="alert">{error}</p>}
    {group==='schedule'&&<EventWizard state={state} onDone={refresh} onLive={()=>{setGroup('live');setSelection(0);}}/>}
    {group==='rules'&&<RulesDesk state={state} onDone={refresh}/>}
    {group==='live'&&<><DevelopmentPage admin onChange={refresh}/><details className="panel simple" onToggle={e=>setWatching(e.currentTarget.open)}>
      <summary>正在直播的公开对局</summary>{watching&&<MatchWall embedded/>}</details></>}
    {group==='codex'?<CodexAdmin state={state} onDone={refresh}/>:group==='cost'?
      <ModelPrices rates={state.cost.model_prices} onDone={refresh}/>:<>
    {advanced&&<details className="d1-advanced"><summary>高级操作与历史记录</summary>{group!=='live'&&<Listings key={group} group={group} state={state}/>}
      <label>操作类型<select value={selection} onChange={e=>setSelection(+e.target.value)}>{options.map((o,i)=><option value={i} key={o.label}>{o.label}</option>)}</select></label>
      {command&&<CommandForm key={group+selection+state.revision} command={command} onDone={refresh}/>}</details>}
    {!advanced&&<div className="admin-grid"><section className="panel simple"><h2>{groups.find(g=>g.key===group)?.label}</h2>
      <Listings key={group} group={group} state={state}/></section>
    <section className="panel simple"><h2>管理操作</h2><label>操作类型<select value={selection} onChange={e=>{setSelection(+e.target.value);setNotice('');}}>
      {options.map((o,i)=><option value={i} key={o.label}>{o.label}</option>)}</select></label>
      {command&&<CommandForm key={group+selection+state.revision+state.season+state.half} command={command}
        onDone={()=>{setNotice('操作已提交，审计记录已保存。');void load(state.season,state.half);}}/>}</section></div>}</>}
  </main>;
}
