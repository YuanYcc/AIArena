import {useState,type FormEvent} from 'react';
import {formatDate} from './api';
import {useManagement} from './Management';

export type ModelPrice={service:string;model:string;billing_type:'api'|'subscription';currency:string;
  input?:string|null;output?:string|null;cache_read?:string|null;cache_write?:string|null;
  effective_at?:string;version?:number;source:string};
const fields=[['input','输入'],['output','输出'],['cache_read','缓存读取'],['cache_write','缓存写入']] as const;
const pair=(rate:ModelPrice)=>rate.service+'/'+rate.model;

export function ModelPrices({rates,onDone}:{rates:ModelPrice[];onDone:()=>void}){
  const [choice,setChoice]=useState(''),[error,setError]=useState('');
  const selected=rates.find(rate=>pair(rate)===choice);
  const actions=useManagement(onDone);
  function preview(e:FormEvent<HTMLFormElement>){
    e.preventDefault();
    setError('');
    const data=Object.fromEntries(new FormData(e.currentTarget));
    const effective=String(data.effective_at||'');
    if(effective&&Number.isNaN(Date.parse(effective))){
      setError('请选择有效的生效时间。');
      return;
    }
    if(Boolean(data.input)!==Boolean(data.output)){
      setError('请同时填写输入、输出单价。待核实的报价可将两项都留空。');
      return;
    }
    void actions.review('cost.model_price','发布模型报价',{
      ...data,service:selected?.service??data.service,model:selected?.model??data.model,currency:'USD',
      effective_at:effective?new Date(effective).toISOString():undefined,
    },<p>{selected?.service??data.service as string} / {selected?.model??data.model as string} · {data.input?fields.map(([name,label])=>
      label+' '+(data[name]||'未配置')).join(' · '):'待核实'} · {effective?'指定时间生效':'立即生效'}。新建赛事将使用届时的有效报价。</p>);
  }
  return <section className="panel simple"><h2>按模型计价</h2>
    <p>单价单位为美元／百万 Token。每场赛事创建时固定报价，Codex 订阅仅统计调用与 Token。</p>
    <div className="table-wrap"><table><thead><tr>
      {['连接','模型','状态',...fields.map(([,label])=>label),'版本及生效时间','来源'].map(label=><th key={label}>{label}</th>)}
    </tr></thead><tbody>{rates.map(rate=><tr key={pair(rate)}>
      <td>{rate.service}</td><td>{rate.model}</td><td>{rate.billing_type==='subscription'?'订阅，不计美元':rate.input==null?'待核实':'已定价'}</td>
      {fields.map(([key])=><td key={key}>{rate[key]??'—'}</td>)}
      <td>{rate.effective_at?'#'+rate.version+' · '+formatDate(rate.effective_at):'—'}</td>
      <td>{/^https:\/\//.test(rate.source)?<a href={rate.source} target="_blank" rel="noreferrer">报价来源</a>:rate.source}</td>
    </tr>)}</tbody></table></div>
    <h3>发布新报价版本</h3>
    <label>连接与模型 <select value={choice} onChange={e=>{setChoice(e.target.value);setError('');}}>
      <option value="">输入新连接与模型 ID</option>
      {rates.map(rate=><option key={pair(rate)} value={pair(rate)}>{rate.service} / {rate.model}</option>)}
    </select></label>
    {selected?.billing_type==='subscription'?<p>此模型走订阅授权，费用字段标记为订阅。</p>:
      <form key={choice+'@'+selected?.version} className="command" onSubmit={preview}>
        {!selected&&<><label>连接标识<input name="service" required maxLength={64}/></label>
          <label>供应商模型 ID<input name="model" required maxLength={200}/></label></>}
        {fields.map(([key,label])=><label key={key}>{label}单价<input name={key} type="number" min="0" max="100000"
          step="0.00000001" defaultValue={selected?.[key]??''}/></label>)}
        <label>报价来源（公开链接或证据说明）<input name="source" maxLength={500} defaultValue={selected?.source||''} required/></label>
        <label>生效时间（本地时间，留空立即生效）<input name="effective_at" type="datetime-local"/></label>
        {error&&<p role="alert" className="notice error">{error}</p>}
        <button disabled={actions.busy}>预览报价</button>
      </form>}
    <p><button disabled={actions.busy} onClick={()=>void actions.review('cost.backfill','回填历史用量费用',{},
      <p>按历史报价或场次快照补齐未结算的空值与估算零值。已确认的供应商费用保留。</p>)}>预览历史费用回填</button></p>
    {actions.dialog}
  </section>;
}
