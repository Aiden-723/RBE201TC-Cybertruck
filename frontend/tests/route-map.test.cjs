'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {ROUTE_LAYOUT_ID,validateRouteLayout,routeView,RouteProgress,timedRouteMeasurements,timedPointText,timedRunText}=require('../route-map.js');
const layout=JSON.parse(fs.readFileSync(path.resolve(__dirname,'../route-layout.json'),'utf8'));
const progress=overrides=>({enabled:true,layout_id:ROUTE_LAYOUT_ID,state:'following',turn_index:2,turn_count:15,phase:'following',marker_count:3,leg_marker_count:1,expected_in_leg:4,last_marker:{turn_index:2,sequence_in_leg:1,station_id:'S03',age_s:0.1},mapping:'provisional',sample_age_s:0.05,...overrides});
const response=data=>({ok:true,json:async()=>data});
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const turn=()=>new Promise(resolve=>setImmediate(resolve));
const deferred=()=>{let resolve;const promise=new Promise(done=>{resolve=done;});return {promise,resolve};};
function fixture(options={}){
  const calls=[];let handler;
  const poller=new RouteProgress({interval:10000,...options,fetch:async(url,request)=>{
    calls.push({url,request});if(handler){const custom=handler(url,request);if(custom!==undefined)return custom;}
    return response(url==='/route-layout.json'?layout:{data:progress()});
  }});
  return {poller,calls,handle:fn=>{handler=fn;}};
}
test('static layout preserves 34 points, 15 turns, 16 legs and post-T15 kink without inventing T16',()=>{
  assert.equal(validateRouteLayout(layout),layout);assert.equal(layout.stations.length,34);assert.equal(layout.turns.length,15);
  assert.equal(layout.segments.length,16);assert.equal(layout.segments[15].trace_polyline.length,3);
  assert.equal(layout.turns[14].kind,'sharp_right');assert.equal(layout.unused_branches.length,1);
  assert.throws(()=>validateRouteLayout({...layout,layout_id:'old'}));
  assert.throws(()=>validateRouteLayout({...layout,stations:[]}));
});
test('following highlights actual leg and only recent identified reference station, never a car position',()=>{
  const view=routeView(layout,progress());assert.equal(view.leg,2);assert.equal(view.station,'S03');assert.equal(view.turn,null);
  assert.match(view.detail,/最近计划触发点 S03/);assert.match(view.detail,/估计 \/ 非连续坐标/);
  assert.equal(Object.hasOwn(view,'x'),false);assert.equal(Object.hasOwn(view,'y'),false);
  assert.equal(routeView(layout,progress({last_marker:null})).station,null);
  for(const marker of [{station_id:null},{station_id:'S04'},{sequence_in_leg:2},{age_s:6},{turn_index:4}])
    assert.equal(routeView(layout,progress({last_marker:{...progress().last_marker,...marker}})).station,null);
});
test('all 16 completed-turn indices select matching following leg and all 15 turning corners use index+1',()=>{
  for(let index=0;index<=15;index++){
    assert.equal(routeView(layout,progress({turn_index:index})).leg,index);
    const view=routeView(layout,progress({state:'turning',turn_index:index}));
    assert.equal(view.turn,index<15?index+1:null);assert.equal(view.leg,null);assert.equal(view.station,null);
  }
});
test('manual, waiting, stopped, stale, unavailable, disabled, wrong layout and mismatches remove every current mark',()=>{
  for(const change of [{state:'manual'},{state:'waiting'},{state:'stopped'},{state:'stale'},{state:'unavailable'},
    {enabled:false},{layout_id:'wrong'},{mapping:'leg_mismatch'},{mapping:'unavailable'},
    {sample_age_s:2},{sample_age_s:null},{sample_age_s:-1},{turn_count:16},{turn_index:null},{turn_index:16}]){
    const view=routeView(layout,progress(change));assert.equal(view.leg,null,JSON.stringify(change));assert.equal(view.turn,null);assert.equal(view.station,null);
  }
  assert.equal(routeView(layout,progress(),1).leg,null);
});
test('timed records are kept after stop only for the matching run; blank failures never become zero',()=>{
  const m={run_key:'r1',run_id:'csv-id',expected:34,points:[{station_id:'S03',status:'success',temperature_c:22.5,humidity_pct:47,offset_s:4,sampled_at:'2026-12-02T10:00:04.250+00:00'},{station_id:'S04',status:'timeout',temperature_c:null,humidity_pct:null,offset_s:8}]};
  const base=progress({state:'stopped',run_key:'r1',timed_measurements:m});
  const view=timedRouteMeasurements(layout,base);assert.equal(view.recorded,2);assert.equal(view.successful,1);
  assert.match(timedPointText(view.points[0]),/22\.5 °C \/ 47\.0 %RH/);
  assert.match(timedPointText(view.points[0]),/DHT11 发布时间 2026-12-02T10:00:04.250/);
  assert.match(timedPointText(view.points[1]),/超时 · — °C \/ — %RH/);
  assert.doesNotMatch(timedPointText(view.points[1]),/发布时间/);
  assert.match(timedRunText(layout,view,'stale'),/最后一次收到的记录 · RunID csv-id · 计划 34 · 已记录 2 · 有效 1 · 未记录 32/);
  assert.doesNotMatch(timedRunText(layout,view,'following'),/最后一次/);
  assert.equal(timedRouteMeasurements(layout,{...base,run_key:'r2'}),null);
  assert.equal(timedRouteMeasurements(layout,{...base,layout_id:'old'}),null);
  assert.equal(routeView(layout,base).leg,null);
});

test('real backend non-live states retain labels even when mapping is unavailable',()=>{
  for(const [state,label] of Object.entries({manual:'手动模式',waiting:'等待行驶',stopped:'已停止',stale:'数据过期'})){
    const view=routeView(layout,progress({state,mapping:'unavailable',turn_index:null,last_marker:null}));
    assert.equal(view.label,label);assert.equal(view.leg,null);assert.equal(view.turn,null);assert.equal(view.station,null);
  }
});
test('only same-origin GET requests with header-only bearer; no write/control/camera endpoints',async()=>{
  const f=fixture();f.poller.token='secret';try{
    await f.poller.refresh();assert.equal(f.calls.length,2);
    assert.deepEqual(f.calls.map(c=>c.url),['/route-layout.json','/api/v1/route-progress']);
    for(const {request} of f.calls){assert.equal(request.method,'GET');assert.equal(request.body,undefined);assert.equal(request.headers.Authorization,'Bearer secret');assert.equal(request.credentials,'omit');assert.equal(request.redirect,'error');}
    assert.equal(f.poller.progress.state,'following');
  }finally{f.poller.close();}
});
test('singleflight coalesces repeated refreshes with no concurrent request',async()=>{
  const f=fixture();await f.poller.refresh();const pending=deferred();let active=0,max=0;
  f.handle(()=>{active++;max=Math.max(max,active);return pending.promise.finally(()=>active--);});
  try{
    const first=f.poller.refresh();await turn();f.poller.refresh();f.poller.refresh();assert.equal(active,1);
    pending.resolve(response({data:progress()}));await first;await turn();assert.equal(max,1);
  }finally{f.poller.close();}
});
test('GET network failure removes highlight without sending STOP or any POST',async()=>{
  const states=[],f=fixture({change:state=>states.push(state)});try{
    await f.poller.refresh();f.handle(()=>{throw Error('offline');});await f.poller.refresh();
    assert.equal(states.at(-1).view.leg,null);assert.equal(states.at(-1).progress,null);
    assert.ok(f.calls.every(c=>c.request.method==='GET'));
  }finally{f.poller.close();}
});
test('timeout aborts request and removes prior marks',async()=>{
  const f=fixture({timeout:5});await f.poller.refresh();let aborted=false;
  f.handle((_,req)=>new Promise((resolve,reject)=>req.signal.addEventListener('abort',()=>{aborted=true;reject(Error('abort'));})));
  try{await f.poller.refresh();assert.equal(aborted,true);assert.equal(f.poller.progress,null);}
  finally{f.poller.close();}
});
test('hidden abort fences a late response, and visible retry never overlaps an unresolved GET',async()=>{
  const f=fixture();await f.poller.refresh();const pending=deferred();let signal;
  f.handle((_,req)=>{signal=req.signal;return pending.promise;});
  const first=f.poller.refresh();await turn();f.poller.setVisible(false);assert.equal(signal.aborted,true);
  f.poller.setVisible(true);const count=f.calls.length;assert.equal(f.poller.progress,null);
  pending.resolve(response({data:progress()}));await first;await turn();
  assert.equal(f.calls.length,count+1);f.poller.close();
});
test('token replacement fences old responses, does not persist bearer and retries with new header',async()=>{
  const f=fixture();await f.poller.refresh();const pending=deferred();let first=true;
  f.handle(()=>{if(first){first=false;return pending.promise;}});
  const request=f.poller.refresh();await turn();f.poller.setToken('new-secret');assert.equal(f.poller.progress,null);
  pending.resolve(response({data:progress({turn_index:14})}));await request;await turn();
  assert.equal(f.calls.at(-1).request.headers.Authorization,'Bearer new-secret');assert.equal(f.poller.progress.turn_index,2);
  f.poller.close();
});
test('pagehide close aborts and never schedules a new GET or accepts late progress',async()=>{
  const f=fixture({interval:2});await f.poller.refresh();const pending=deferred();let signal;
  f.handle((_,request)=>{signal=request.signal;return pending.promise;});
  const first=f.poller.refresh();await turn();f.poller.close();const count=f.calls.length;
  pending.resolve(response({data:progress()}));await first;await pause(10);
  assert.equal(signal.aborted,true);assert.equal(f.poller.progress,null);assert.equal(f.calls.length,count);
});
test('stalled polling expires highlights without any elapsed-time interpolation',async()=>{
  const states=[],f=fixture({change:state=>states.push(state)});f.handle(url=>url==='/api/v1/route-progress'?response({data:progress({sample_age_s:0.99})}):undefined);
  try{await f.poller.refresh();assert.equal(states.at(-1).view.leg,2);await pause(25);
    assert.equal(states.at(-1).view.state,'stale');assert.equal(states.at(-1).view.leg,null);assert.equal(states.at(-1).view.station,null);
  }finally{f.poller.close();}
});
test('CSP-safe source and wrapper preserve existing camera IDs, names and controls',()=>{
  const source=fs.readFileSync(path.join(__dirname,'../route-map.js'),'utf8'),html=fs.readFileSync(path.join(__dirname,'../index.html'),'utf8');
  assert.doesNotMatch(source,/innerHTML|localStorage|sessionStorage|\.style\.|setAttribute\(['"]style/);
  assert.match(html,/class="vehicle-media"/);assert.match(html,/id="route-stage" class="camera-stage route-stage"/);
  for(const id of ['camera-title','camera-stage','camera-image','camera-overlay','camera-status','camera-footer','camera-interface','pause']){
    if(id!=='camera-footer')assert.equal(html.split('id="'+id+'"').length,2,id);
  }
  assert.match(html,/>驾驶实时画面<\/h2>/);assert.match(html,/value="620"/);assert.match(html,/value="700"/);assert.match(html,/value="800"/);
});
