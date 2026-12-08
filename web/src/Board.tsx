import {useEffect,useRef} from 'react';
import type {GameState} from './api';

const moves:Record<string,number[]>={north:[0,-1],south:[0,1],east:[1,0],west:[-1,0],wait:[0,0]};
export function step(state:GameState,actions:string[]):GameState {
  let positions=state.positions.map(([x,y],i)=>[x+moves[actions[i]][0],y+moves[actions[i]][1]]);
  const eq=(a:number[],b:number[])=>a[0]===b[0]&&a[1]===b[1];
  if(eq(positions[0],positions[1]) || eq(positions[0],state.positions[1])&&eq(positions[1],state.positions[0])){
    positions=state.positions;
  }
  const scores=[...state.scores];
  const crystals=state.crystals.filter(cell=>{
    const i=positions.findIndex(pos=>eq(pos,cell));
    if(i<0)return true;
    scores[i]+=cell[2];return false;
  });
  return {positions,scores,crystals};
}

export function Board({state,label='星域争夺棋盘',animate=false,tone='dark'}:{state:GameState;label?:string;animate?:boolean;tone?:'light'|'dark'}){
  const ref=useRef<HTMLCanvasElement>(null);
  const last=useRef<number[][]|null>(null);
  useEffect(()=>{
    const ctx=ref.current?.getContext('2d');
    if(!ctx)return;
    const before=last.current;
    last.current=state.positions;
    const draw=(phase:number)=>{
    const light=tone==='light';
    const count=state.size||9,cell=360/count,gap=cell/10,size=count*cell;
    ctx.fillStyle=light?'#f7f8ff':'#171922';ctx.fillRect(0,0,size,size);
    for(let y=0;y<count;y++)for(let x=0;x<count;x++){
      ctx.fillStyle=light?((x+y)%2===0?'#e8edfc':'#eef0fa'):((x+y)%2===0?'#1e2231':'#202637');
      ctx.fillRect(x*cell+gap,y*cell+gap,cell-gap*2,cell-gap*2);
    }
    for(const [x,y,n] of state.crystals){
      ctx.save();ctx.translate((x+.5)*cell,(y+.5)*cell);ctx.rotate(Math.PI/4);
      ctx.globalAlpha=light?.45+n*.12:.35+n*.15;ctx.fillStyle=light?'#a66900':'#f4c55d';
      const radius=2+n;ctx.fillRect(-radius,-radius,2*radius,2*radius);ctx.restore();
    }
    state.positions.forEach(([x,y],i)=>{
      if(state.out?.includes(i))return;
      if(before?.[i]&&phase<1){x=before[i][0]+(x-before[i][0])*phase;y=before[i][1]+(y-before[i][1])*phase;}
      const color=state.teams?`hsl(${(162+(state.teams[i]??i)*137.5)%360} 68% 68%)`:light?(i?'#b94e22':'#3649ca'):(i?'#9d9af4':'#58dbc0');
      ctx.beginPath();ctx.arc((x+.5)*cell,(y+.5)*cell,cell*.33,0,2*Math.PI);
      ctx.fillStyle=color;ctx.strokeStyle=light?'#fff':'#171922';ctx.lineWidth=2;ctx.fill();ctx.stroke();
      ctx.fillStyle=light?'#fff':'#171922';ctx.textAlign='center';ctx.textBaseline='middle';
      ctx.font=`bold ${Math.max(9,cell*.3)}px sans-serif`;ctx.fillText(state.teams?String(i+1):i?'B':'A',(x+.5)*cell,(y+.53)*cell);
    });
    };
    if(!animate||!before||window.matchMedia('(prefers-reduced-motion: reduce)').matches){draw(1);return;}
    const start=performance.now();
    let frame=0;
    const next=(now:number)=>{const phase=Math.min(1,(now-start)/120);draw(phase);if(phase<1)frame=requestAnimationFrame(next);};
    frame=requestAnimationFrame(next);
    return()=>cancelAnimationFrame(frame);
  },[state,animate,tone]);
  return <canvas className="board" width={360} height={360} ref={ref} role="img"
    aria-label={label+'，'+state.scores.map((score,i)=>(i+1)+' 号 '+score+' 分').join('，')}/>;
}
