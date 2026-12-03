'use strict';
const ROUTE_LAYOUT_ID='rbe201-sketch-20261202-v2';
const ROUTE_FRESH_SECONDS=1;
function validateRouteLayout(layout){
  const point=p=>p&&Number.isFinite(p.trace_x)&&Number.isFinite(p.trace_y);
  const line=points=>Array.isArray(points)&&points.length>=2&&points.every(p=>Array.isArray(p)&&p.length===2&&p.every(Number.isFinite));
  if(!layout||layout.layout_id!==ROUTE_LAYOUT_ID||!Array.isArray(layout.segments)||layout.segments.length!==16||
    !layout.segments.every((s,i)=>s.expected_turn_index===i&&line(s.trace_polyline)&&Array.isArray(s.station_ids))||
    !Array.isArray(layout.stations)||layout.stations.length!==34||!layout.stations.every(s=>point(s)&&/^S\d{2}$/.test(s.id))||
    !Array.isArray(layout.turns)||layout.turns.length!==15||!layout.turns.every((t,i)=>point(t)&&t.index===i+1)||
    !Array.isArray(layout.unused_branches)||!layout.unused_branches.every(b=>line(b.trace_polyline))||!point(layout.start)||!point(layout.finish))throw Error('invalid_route_layout');
  return layout;
}
function timedRouteMeasurements(layout,progress){
  const data=progress?.timed_measurements;
  if(!layout||progress?.layout_id!==layout.layout_id||typeof progress.run_key!=='string'||!progress.run_key||
    data?.run_key!==progress.run_key||typeof data.run_id!=='string'||!data.run_id||!Array.isArray(data.points))return null;
  const known=new Set(layout.stations.map(s=>s.id)),seen=new Set();
  const points=data.points.filter(p=>p&&known.has(p.station_id)&&!seen.has(p.station_id)&&seen.add(p.station_id)).map(p=>({...p,
    valid:p.status==='success'&&typeof p.temperature_c==='number'&&Number.isFinite(p.temperature_c)&&typeof p.humidity_pct==='number'&&Number.isFinite(p.humidity_pct)}));
  return {...data,points,recorded:points.length,successful:points.filter(p=>p.valid).length};
}
function timedPointText(point){
  if(!point)return '点击测点查看本次结果 · 位置按时间估计，非实测米坐标';
  const status={success:'有效',timeout:'超时',pending:'等待新结果',cancelled:'已取消',sensor_failure:'传感器失败',request_failure:'请求失败'};
  const sampled=typeof point.sampled_at==='string'&&Number.isFinite(Date.parse(point.sampled_at))
    ? ' · DHT11 发布时间 '+point.sampled_at : '';
  return point.station_id+' · '+(point.valid?point.temperature_c.toFixed(1)+' °C / '+point.humidity_pct.toFixed(1)+' %RH':(status[point.status]||'无有效读数')+' · — °C / — %RH')+
    (Number.isFinite(point.offset_s)?' · 计划 '+point.offset_s+' 秒':'')+sampled+' · 位置按时间估计';
}
function timedRunText(layout,measurement,state){
  if(!measurement)return '本次尚无已确认记录';
  const planned=layout.stations.length;
  const unrecorded=planned-measurement.recorded;
  const stale=state==='stale'||state==='unavailable';
  return (stale?'最后一次收到的记录 · ':'')+'RunID '+measurement.run_id+' · 计划 '+planned+' · 已记录 '+measurement.recorded+
    ' · 有效 '+measurement.successful+' · 未记录 '+unrecorded+
    (measurement.recording?(stale?' · 当时记录中':' · 记录中'):'')+(measurement.error?' · 保存异常':'');
}
function routeView(layout,progress,elapsed=0){
  const empty={state:'unavailable',label:'等待数据',leg:null,turn:null,station:null,detail:'草图参考 · 非米制地图 · 不代表车辆实时坐标'};
  if(!layout)return {...empty,label:'地图不可用'};
  if(!progress||progress.layout_id!==layout.layout_id)return {...empty,label:progress?'地图版本不匹配':'等待数据'};
  const labels={manual:'手动模式',waiting:'等待行驶',following:'路段估计',turning:'转弯估计',stopped:'已停止',stale:'数据过期',unavailable:'进度不可用'};
  const state=Object.hasOwn(labels,progress.state)?progress.state:'unavailable';
  const view={...empty,state,label:labels[state]};
  if(!['following','turning'].includes(state))return view;
  if(progress.mapping==='leg_mismatch')return {...view,label:'测点数量不匹配',detail:'路段测点不匹配，暂停位置估计 · 非连续坐标'};
  if(progress.mapping!=='provisional'||progress.enabled!==true)return {...view,label:'进度不可用'};
  if(!Number.isFinite(progress.sample_age_s)||progress.sample_age_s<0||progress.sample_age_s+elapsed>ROUTE_FRESH_SECONDS)return {...view,state:'stale',label:'数据过期'};
  const index=progress.turn_index;
  if(!Number.isInteger(index)||index<0||index>15||progress.turn_count!==15)return {...view,label:'路段未知'};
  if(state==='following')view.leg=index;
  // turn_index is the number of completed turns; the next corner is the active turn.
  if(state==='turning'&&index<15)view.turn=index+1;
  const marker=progress.last_marker;
  if(state==='following'&&marker&&Number.isFinite(marker.age_s)&&marker.age_s>=0&&marker.age_s+elapsed<=5&&marker.turn_index===index&&Number.isInteger(marker.sequence_in_leg)){
    const segment=layout.segments[index];
    const expectedId=segment.station_ids[marker.sequence_in_leg-1];
    const station=layout.stations.find(s=>s.id===marker.station_id&&s.expected_turn_index===index);
    if(station&&expectedId===marker.station_id)view.station=station.id;
  }
  view.detail=(view.station?'最近计划触发点 '+view.station+' · ':'')+'位置按时间估计 / 非连续坐标 · 不依赖全黑横线';
  return view;
}
class RouteProgress {
  constructor({fetch=globalThis.fetch.bind(globalThis),change=()=>{},interval=500,timeout=1500,now=()=>performance.now()}={}){
    this.fetch=fetch;this.change=change;this.interval=interval;this.timeout=timeout;this.now=now;
    this.token='';this.layout=null;this.progress=null;this.visible=true;this.closed=false;this.generation=0;this.pending=false;this.queued=false;
  }
  publish(){this.change({layout:this.layout,progress:this.progress,view:routeView(this.layout,this.progress)});}
  async get(url){
    const abort=new AbortController();this.abort=abort;
    const timer=setTimeout(()=>abort.abort(),this.timeout);
    try{
      const response=await this.fetch(url,{method:'GET',headers:this.token?{Authorization:'Bearer '+this.token}:{},credentials:'omit',cache:'no-store',redirect:'error',signal:abort.signal});
      if(!response.ok)throw Error('route_request_failed');
      return await response.json();
    }finally{clearTimeout(timer);if(this.abort===abort)this.abort=null;}
  }
  async refresh(){
    if(this.closed||!this.visible)return;
    if(this.pending){this.queued=true;return;}
    clearTimeout(this.timer);this.pending=true;const generation=this.generation;
    try{
      if(!this.layout){
        const layout=validateRouteLayout(await this.get('/route-layout.json'));
        if(generation!==this.generation)return;
        this.layout=layout;
      }
      const payload=await this.get('/api/v1/route-progress');
      if(generation!==this.generation)return;
      if(!payload||!payload.data||typeof payload.data!=='object')throw Error('invalid_route_progress');
      this.progress=payload.data;this.publish();
      clearTimeout(this.expiry);
      // Expire the observation, never move a point along a line as time passes.
      const age=this.progress.sample_age_s;
      if(Number.isFinite(age)&&age>=0&&age<=ROUTE_FRESH_SECONDS)this.expiry=setTimeout(()=>{
        if(generation===this.generation){this.progress={...this.progress,state:'stale'};this.publish();}
      },Math.max(0,(ROUTE_FRESH_SECONDS-age)*1000));
    }catch(_){if(generation===this.generation){this.progress=timedRouteMeasurements(this.layout,this.progress)?{...this.progress,state:'unavailable'}:null;clearTimeout(this.expiry);this.publish();}}
    finally{
      this.pending=false;
      if(!this.closed&&this.visible){
        if(this.queued){this.queued=false;void this.refresh();}
        else this.timer=setTimeout(()=>this.refresh(),this.interval);
      }
    }
  }
  invalidate(preserve=false){
    this.generation++;clearTimeout(this.timer);clearTimeout(this.expiry);this.abort?.abort();
    this.progress=preserve&&timedRouteMeasurements(this.layout,this.progress)?{...this.progress,state:'stale'}:null;this.queued=false;this.publish();
  }
  setVisible(visible){if(this.closed||visible===this.visible)return;this.visible=visible;this.invalidate(true);if(visible)void this.refresh();}
  setToken(token){if(this.closed)return;this.token=typeof token==='string'?token:'';this.invalidate();if(this.visible)void this.refresh();}
  close(){this.closed=true;this.visible=false;this.invalidate();}
}
function mountRouteMap(){
  const $=id=>document.getElementById(id),svg=$('route-svg');if(!svg)return;
  const ns='http://www.w3.org/2000/svg';let drawn=null;const legs=new Map(),turns=new Map(),stations=new Map();
  const add=(tag,attributes={},text=null,parent=svg)=>{
    const node=document.createElementNS(ns,tag);for(const [key,value] of Object.entries(attributes))node.setAttribute(key,String(value));
    if(text!==null)node.textContent=text;parent.appendChild(node);return node;
  };
  const title=(node,text)=>add('title',{},text,node);
  const points=line=>line.map(p=>p.join(',')).join(' ');
  let currentLabel,selected=null,runKey=null,measurement=null;
  const showPoint=()=>{
    const point=measurement?.points.find(p=>p.station_id===selected);
    $('route-point-detail').textContent=selected&&!point?selected+' · 本次尚无记录 · — °C / — %RH · 位置按时间估计':timedPointText(point||measurement?.points.at(-1));
  };
  const render=({layout,progress,view})=>{
    if(progress?.run_key!==runKey){runKey=progress?.run_key;selected=null;}
    measurement=timedRouteMeasurements(layout,progress);
    if(layout&&layout!==drawn){
      drawn=layout;svg.replaceChildren();legs.clear();turns.clear();stations.clear();
      add('title',{},'蛇形参考路线，34个测点与15个弯；草图顺序暂定，不是连续定位');
      for(const s of layout.segments)legs.set(s.expected_turn_index,add('polyline',{points:points(s.trace_polyline),class:'route-leg'}));
      for(const branch of layout.unused_branches)title(add('polyline',{points:points(branch.trace_polyline),class:'route-branch'}),'未走支线');
      for(const s of layout.stations){
        const diagonal=s.expected_turn_index===15&&s.trace_y<490;
        const dx=diagonal?35:45,dy=diagonal?-22:0;
        const group=add('g',{class:'route-point',role:'button',tabindex:0,'data-station-id':s.id,'aria-label':s.id+' · 尚无记录'});
        title(group,s.id+' · 时间计划点（非实测坐标）');
        add('circle',{cx:s.trace_x,cy:s.trace_y,r:56,class:'route-hit'},null,group);
        const node=add('line',{x1:s.trace_x-dx,y1:s.trace_y-dy,x2:s.trace_x+dx,y2:s.trace_y+dy,class:'route-station'},null,group);
        const choose=()=>{selected=s.id;showPoint();};group.addEventListener('click',choose);
        group.addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();choose();}});stations.set(s.id,node);
      }
      for(const turn of layout.turns){
        const node=add('circle',{cx:turn.trace_x,cy:turn.trace_y,r:36,class:'route-turn'});
        title(node,turn.id+' · '+turn.label+'转（暂定）');turns.set(turn.index,node);
      }
      for(const [point,label,dy] of [[layout.start,'起',-52],[layout.finish,'终',95]]){
        add('circle',{cx:point.trace_x,cy:point.trace_y,r:20,class:'route-endpoint'});
        add('text',{x:point.trace_x,y:point.trace_y+dy,'text-anchor':'middle',class:'route-label'},label);
      }
      currentLabel=add('text',{x:1150,y:1050,'text-anchor':'middle',class:'route-current-label'},'');
    }
    for(const [id,node] of legs)node.classList.toggle('is-current',id===view.leg);
    for(const [id,node] of turns)node.classList.toggle('is-current',id===view.turn);
    for(const [id,node] of stations){
      const point=measurement?.points.find(p=>p.station_id===id),group=node.parentNode;
      node.classList.toggle('is-recent',id===view.station);
      node.classList.toggle('is-measured',!!point?.valid);
      node.classList.toggle('is-failed',!!point&&!point.valid);
      const description=point?timedPointText(point):id+' · 本次尚无记录 · 位置按时间估计';
      group.setAttribute('aria-label',description);group.querySelector('title').textContent=description;
    }
    if(currentLabel)currentLabel.textContent=view.station?'计划触发 '+view.station+'（时间估计）':'';
    $('route-measurements').textContent=timedRunText(layout,measurement,view.state);
    showPoint();
    $('route-status').textContent=view.label;
    $('route-empty').hidden=view.leg!==null||view.turn!==null;
    $('route-empty').textContent=view.label+' · 无连续定位';
    $('route-progress').textContent=view.leg!==null?'路段 '+(view.leg+1)+' / 16':view.turn!==null?'转弯 '+view.turn+' / 15':'无当前位置';
    $('route-reference').textContent=view.detail;
  };
  const poller=new RouteProgress({change:render});
  document.addEventListener('rdk-token',event=>poller.setToken(event.detail));
  document.addEventListener('visibilitychange',()=>poller.setVisible(!document.hidden));
  window.addEventListener('pagehide',event=>{if(event.persisted)poller.setVisible(false);else poller.close();});
  window.addEventListener('pageshow',event=>{if(event.persisted)poller.setVisible(!document.hidden);});
  poller.visible=!document.hidden;poller.publish();void poller.refresh();
}
if(typeof module!=='undefined')module.exports={ROUTE_LAYOUT_ID,validateRouteLayout,routeView,RouteProgress,timedRouteMeasurements,timedPointText,timedRunText};
if(typeof document!=='undefined')mountRouteMap();
