import {useEffect,useRef,useState,type ReactNode} from 'react';
import {Archive,Trash2} from 'lucide-react';
import {api,formatDate,kinds,states} from './api';
import type {AdminState} from './Admin';

type Outcome={id:string;name:string;outcome:'deleted'|'archived';reason?:string};
const failure=(e:unknown)=>e instanceof Error?e.message:'操作失败';

export function useManagement(onDone:()=>void){
  const [pending,setPending]=useState<{id:string;title:string;description?:ReactNode;items:Outcome[]}>();
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('');
  const panel=useRef<HTMLDivElement>(null);
  useEffect(()=>{if(pending)panel.current?.focus();},[pending]);
  async function review(action:string,title:string,data:Record<string,unknown>,description?:ReactNode){
    setPending(undefined);setError('');setNotice('');setBusy(true);
    try{
      const r=await api<{id:string;after:{items?:Outcome[]}}>('/api/admin/preview',{action,reason:title,data});
      setPending({id:r.id,title,description,items:r.after.items||[]});
    }catch(e){setError(failure(e));}finally{setBusy(false);}
  }
  async function commit(){
    if(!pending)return;
    setBusy(true);setError('');
    try{
      await api('/api/admin/commit/'+pending.id,{confirm:'确认'});
      setNotice(pending.items.length?'已处理 '+pending.items.length+' 项。':'操作已提交。');
      setPending(undefined);onDone();
    }catch(e){setError(failure(e));setPending(undefined);}finally{setBusy(false);}
  }
  return {review,busy,dialog:<>
    {notice&&<p role="status" className="notice">{notice}</p>}
    {error&&<p role="alert" className="notice error">{error}</p>}
    {pending&&<div role="alertdialog" aria-label={pending.title} tabIndex={-1}
      ref={panel} className="panel simple d1-confirm">
      <h3>{pending.title}</h3>{pending.description}
      {pending.items.length>0&&<ul>{pending.items.map(row=><li key={row.id}>{row.name} · {row.outcome==='deleted'?'彻底删除':'归档'}
        {row.reason?'（'+row.reason+'）':''}</li>)}</ul>}
      {pending.items.some(row=>row.outcome==='deleted')&&<p>彻底删除后无法在后台恢复赛事。</p>}
      <div className="actions"><button className="primary" disabled={busy} onClick={()=>void commit()}>确认提交</button>
        <button disabled={busy} onClick={()=>setPending(undefined)}>返回</button></div>
    </div>}
  </>};
}

export function useSearch(value:string){
  const [query,setQuery]=useState(value);
  useEffect(()=>{const timer=window.setTimeout(()=>setQuery(value),250);return()=>window.clearTimeout(timer);},[value]);
  return query;
}

export function Pages({page,total,size,change}:{page:number;total:number;size:number;change:(page:number)=>void}){
  const max=Math.max(1,Math.ceil(total/size));
  if(max===1&&page===1)return null;
  return <nav className="pager" aria-label="分页">
    <button disabled={page<=1} onClick={()=>change(page-1)}>上一页</button>
    <span>{page} / {max} 页 · 共 {total} 项</span>
    <button disabled={page>=max} onClick={()=>change(page+1)}>下一页</button>
  </nav>;
}

export const toggleItem=(ids:string[],id:string)=>ids.includes(id)?ids.filter(x=>x!==id):[...ids,id];
type EventRow=AdminState['events'][number]&{archived_at:string|null;development_id:string|null;development_status:string|null};
type Events={items:EventRow[];total:number;page_size:number};

const canDelete=(e:EventRow)=>['draft','cancelled','terminated'].includes(e.status)||(e.status==='complete'&&Boolean(e.options.d1_test));
const canArchive=(e:EventRow)=>!e.archived_at&&(canDelete(e)||e.status==='complete');

export function EventManagement({state,copy,onLive,onDone}:{state:AdminState;copy:(e:EventRow,edit:boolean)=>void;
  onLive:()=>void;onDone:()=>void}){
  const [data,setData]=useState<Events>(),[error,setError]=useState(''),[status,setStatus]=useState('all'),
    [search,setSearch]=useState(''),[page,setPage]=useState(1),[selected,setSelected]=useState<string[]>([]),[revision,refresh]=useState(0);
  const query=useSearch(search);
  const actions=useManagement(()=>{setSelected([]);refresh(n=>n+1);onDone();});
  useEffect(()=>{
    let valid=true;
    api<Events>('/api/admin/events?'+new URLSearchParams({season:String(state.season),status,search:query,page:String(page)}))
      .then(value=>{if(valid){setData(value);setError('');setPage(p=>Math.min(p,Math.max(1,Math.ceil(value.total/value.page_size))));}})
      .catch(e=>{if(valid)setError(failure(e));});
    return()=>{valid=false;};
  },[state.season,state.revision,status,query,page,revision]);
  useEffect(()=>{setSelected([]);setPage(1);},[state.season]);
  const rows=data?.items||[];
  const checked=rows.filter(r=>selected.includes(r.id));
  const rowIds=rows.filter(r=>canArchive(r)||canDelete(r)).map(r=>r.id);
  function deleteRows(ids:string[]){
    void actions.review('event.delete','删除赛事',{ids},<p>预检会列出彻底删除的赛事，以及因积分、正式赛果或关联历史需要归档的赛事。</p>);
  }
  function archiveRows(ids:string[]){
    void actions.review('event.archive','归档赛事',{ids},<p>归档后会从默认列表和开发列表移除，保留赛事历史和积分。</p>);
  }
  return <section className="d1-section"><h3>赛季赛事与草稿</h3>
    <div className="d11-filters">
      <label>搜索赛事<input type="search" maxLength={120} value={search} onChange={e=>{setSearch(e.target.value);setPage(1);setSelected([]);}}/></label>
      <label>赛事状态<select value={status} onChange={e=>{setStatus(e.target.value);setPage(1);setSelected([]);}}>
        <option value="all">全部未归档</option>
        {['draft','locked','running','paused','complete','cancelled','terminated'].map(key=><option key={key} value={key}>{states[key]}</option>)}
        <option value="archived">已归档</option>
      </select></label>
    </div>
    {error&&<p role="alert" className="notice error">{error}</p>}
    {rows.length>0&&<div className="actions d11-bulk">
      <label><input type="checkbox" checked={rowIds.length>0&&rowIds.every(id=>selected.includes(id))} disabled={!rowIds.length}
        onChange={e=>setSelected(e.target.checked?rowIds:[])}/> 选择本页可处理赛事</label>
      {checked.length>0&&<span>已选 {checked.length} 项</span>}
      <button disabled={actions.busy||!checked.length||!checked.every(canDelete)} onClick={()=>deleteRows(checked.map(r=>r.id))}>批量删除</button>
      <button disabled={actions.busy||!checked.length||!checked.every(canArchive)} onClick={()=>archiveRows(checked.map(r=>r.id))}>批量归档</button>
    </div>}
    {actions.dialog}
    <div className="d1-event-list">{rows.map(e=><article key={e.id} className="d11-event-row">
      <div className="d11-row-name">
        {(canDelete(e)||canArchive(e))&&<input type="checkbox" aria-label={'选择 '+e.name}
          checked={selected.includes(e.id)} onChange={()=>setSelected(prev=>toggleItem(prev,e.id))}/>}
        <div><strong>{e.name}</strong><small>{kinds[e.kind]||e.kind} · {formatDate(e.starts_at)} · {e.archived_at?'已归档':states[e.status]}</small></div>
      </div>
      <div className="actions">
        {Boolean(e.options.d1_dev)&&e.status==='draft'&&!e.development_id&&<button onClick={()=>copy(e,true)}>编辑草稿</button>}
        {e.kind!=='play_in'&&<button onClick={()=>copy(e,false)}>复制配置</button>}
        {e.development_id&&!e.archived_at&&<button onClick={onLive}>开发与直播</button>}
        {['running','complete','paused','terminated'].includes(e.status)&&<a className="inline" href={'/event/'+e.id}>对局和结算</a>}
        {['draft','locked','running','paused'].includes(e.status)&&!e.archived_at&&
          <button disabled={actions.busy} onClick={()=>void actions.review('event.cancel','取消赛事',{id:e.id},
            <p>{e.name} · 相关未完成任务将停止，已产生的费用仍保留供核对。</p>)}>取消赛事</button>}
        {canArchive(e)&&<button disabled={actions.busy} onClick={()=>archiveRows([e.id])}><Archive size={15}/>归档</button>}
        {canDelete(e)&&<button disabled={actions.busy} onClick={()=>deleteRows([e.id])}><Trash2 size={15}/>删除</button>}
      </div>
    </article>)}</div>
    {rows.length===0&&<p className="muted">{data?'没有符合筛选条件的赛事。':'正在加载赛事。'}</p>}
    {data&&<Pages page={page} total={data.total} size={data.page_size} change={p=>{setPage(p);setSelected([]);}}/>}
  </section>;
}
