'use strict';
// Optional real Chrome test. The only server is a new loopback fixture server;
// it serves checked-in SOFTWARE_FIXTURE exports and rejects all writes.
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const {createHash}=require('node:crypto');
const {once}=require('node:events');
const fs=require('node:fs');
const http=require('node:http');
const os=require('node:os');
const path=require('node:path');
const {setTimeout:pause}=require('node:timers/promises');

const web=path.resolve(__dirname,'..');
const data=path.join(web,'../docs/examples/timed-acquisition');
const report=JSON.parse(fs.readFileSync(path.join(data,'replay-report.json')));
assert.equal(report.evidence_class,'SOFTWARE_FIXTURE');
function load(name){
  const entry=report[name],csv=fs.readFileSync(path.join(data,entry.csv));
  const manifestBytes=fs.readFileSync(path.join(data,entry.manifest));
  const manifest=JSON.parse(manifestBytes), capture=manifest.timed_capture;
  assert.equal(manifest.RunID,entry.run_id);
  assert.equal(createHash('sha256').update(csv).digest('hex'),manifest.raw_csv_sha256);
  return {id:entry.run_id,layout:entry.layout_id, csv,manifestBytes,manifest,capture};
}
const first=load('interrupted'), next=load('normal');

function info(run){
  const {id,manifest,capture}=run;
  return {run_id:id,purpose:'room_moving',association_mode:'automatic_timed',
    closed_at:run===next?manifest.closed_at:null,event_count:capture.recorded,status_counts:manifest.status_counts,
    events:capture.points.map((p,i)=>({StationID:p.station_id,'Detection point':i+1,Status:p.status,
      'Trigger time':p.triggered_at,Sampled_at:p.sampled_at,'Temperature_°C':p.temperature_c,'Humidity_%RH':p.humidity_pct}))};
}
function progress(run){
  const moving=run===first;
  return {enabled:true, layout_id:run.layout,state:moving?'following':'stopped',run_key:run.id,turn_count:15,
    mapping:moving?'provisional':'unavailable',turn_index:moving?4:null,sample_age_s:moving ? 0.1 : null,
    timed_measurements:{run_key:run.id,run_id:run.id,recording:moving,points:run.capture.points}};
}
async function until(check,label){
  for(let i=0;i<100;i++){if(await check())return;await pause(100);}
  throw Error('Timed out: '+label);
}
const type={'.html':'text/html','.js':'text/javascript','.json':'application/json','.css':'text/css','.jpg':'image/jpeg'};

async function main(){
  const scratch=fs.mkdtempSync(path.join(os.tmpdir(),'acquisition-browser-'));
  const downloads=path.join(scratch,'downloads'), profile=path.join(scratch,'chrome');
  fs.mkdirSync(downloads);
  let current=first, failedWrites=0;
  const exportRequests=[];
  const server=http.createServer((req,res)=>{
    const send=(mime,body,status=200)=>{res.writeHead(status,{'Content-Type':mime,'Cache-Control':'no-store'});res.end(body);};
    const json=(value,status=200)=>send('application/json; charset=utf-8',JSON.stringify(value),status);
    if(req.method!=='GET'){failedWrites++;return json({error:{code:'fixture_read_only'}},405);}
    if(req.url==='/api/v1/route-progress')return json({data:progress(current)});
    const base='/api/v1/experiments';
    if(req.url===base)return json({data:{enabled:true,timed_enabled:true,active_run_id:current===first?first.id:null,
      timed_running:current===first,selected_run:info(current),runs:[info(current)],stations:[],experiment_key:'SOFTWARE_FIXTURE'}});
    for(const kind of ['csv','manifest'])if(req.url===`${base}/${current.id}/${kind}`&&current===next){
      exportRequests.push([current.id,kind]);
      return send(kind==='csv'?'text/csv; charset=utf-8':'application/json; charset=utf-8',kind==='csv'?current.csv:current.manifestBytes);
    }
    const name=req.url==='/'?'index.html':req.url.slice(1);
    if(/^[a-zA-Z0-9_-]+\.(html|js|json|css|jpg)$/.test(name)){
      const file=path.join(web,name);
      if(fs.existsSync(file))return send(type[path.extname(file)],fs.readFileSync(file));
    }
    return json({error:{code:'fixture_not_available'}},404);
  });
  server.listen(0,'127.0.0.1');await once(server,'listening');
  const browser=spawn(process.env.CHROME||'/usr/bin/google-chrome',[
    '--headless','--disable-gpu','--no-first-run','--disable-background-networking','--disable-component-update',
    '--remote-debugging-port=0',`--user-data-dir=${profile}`,'about:blank'],{stdio:'ignore'});
  let ws,launchError;
  browser.on('error',error=>{launchError=error;});
  try{
    const portFile=path.join(profile,'DevToolsActivePort');
    await until(()=>{if(launchError)throw launchError;return fs.existsSync(portFile);},'Chrome startup');
    const port=fs.readFileSync(portFile,'utf8').split(/\r?\n/)[0];
    const tab=await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`,{method:'PUT'})).json();
    ws=new WebSocket(tab.webSocketDebuggerUrl);await once(ws,'open');
    const pending=new Map(), errors=[];let seq=0;
    ws.addEventListener('message',event=>{
      const msg=JSON.parse(event.data),p=pending.get(msg.id);
      if(p){pending.delete(msg.id);clearTimeout(p.timer);msg.error?p.reject(Error(msg.error.message)):p.resolve(msg.result);}
      if(msg.method==='Runtime.exceptionThrown')errors.push(msg.params.exceptionDetails.text);
    });
    const call=(method,params={})=>new Promise((resolve,reject)=>{
      const id=++seq,timer=setTimeout(()=>{pending.delete(id);reject(Error('CDP timeout: '+method));},12000);
      pending.set(id,{resolve,reject,timer});ws.send(JSON.stringify({id,method,params}));
    });
    const dom=async expression=>{
      const r=await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
      if(r.exceptionDetails)throw Error(JSON.stringify(r.exceptionDetails));
      return r.result.value;
    };
    const ready=run=>until(()=>dom(`document.querySelector('#acq-run-info')?.textContent.includes(${JSON.stringify(run.id)}) && document.querySelector('#route-measurements')?.textContent.includes(${JSON.stringify(run.id)})`),'both panels on '+run.id);
    const network=offline=>call('Network.emulateNetworkConditions',{offline,latency:0,downloadThroughput:-1,uploadThroughput:-1});
    await call('Runtime.enable');await call('Network.enable');
    await call('Browser.setDownloadBehavior',{behavior:'allow',downloadPath:downloads});
    await call('Page.navigate',{url:`http://127.0.0.1:${server.address().port}/`});
    await ready(first);
    assert.match(await dom("document.querySelector('#route-measurements').textContent"),/计划 34 · 已记录 4 · 有效 2 · 未记录 30/);
    assert.equal(await dom("document.querySelector('#acq-csv').disabled"),true);
    await call('Page.reload',{ignoreCache:true});
    await ready(first);
    await network(true);
    await until(()=>dom("document.querySelector('#acq-run-info').textContent.startsWith('最后一次收到') && document.querySelector('#route-measurements').textContent.startsWith('最后一次收到')"),'both snapshots labeled stale');
    assert.equal(await dom("document.querySelector('#route-progress').textContent"),'无当前位置');
    assert.equal(await dom("['acq-csv','acq-manifest','acq-close'].every(id=>document.getElementById(id).disabled)"),true);
    current=next;
    await network(false);await ready(next);
    assert.match(await dom("document.querySelector('#acq-run-info').textContent"),/已封存/);
    assert.doesNotMatch(await dom("document.querySelector('#route-measurements').textContent"),/最后一次收到/);
    assert.match(await dom("document.querySelector('#acq-events').textContent"),/23\.0/);
    assert.ok(await dom(`document.querySelector('#acq-events').textContent.includes(${JSON.stringify(next.capture.points[0].sampled_at)})`));
    for(const [kind,name,bytes] of [['csv',`temperature_points_${next.id}.csv`,next.csv],
      ['manifest',`run_manifest_${next.id}.json`,next.manifestBytes]]){
      await dom(`document.querySelector('#acq-${kind}').click()`);
      const file=path.join(downloads,name);
      await until(()=>fs.existsSync(file)&&fs.statSync(file).size===bytes.length,'browser download '+kind);
      assert.deepEqual(fs.readFileSync(file),bytes);
    }
    assert.deepEqual(exportRequests,[[next.id,'csv'],[next.id,'manifest']]);
    assert.equal(failedWrites,0);assert.deepEqual(errors,[]);
    console.log('PASS SOFTWARE_FIXTURE: real Chrome reload, offline stale panels, next RunID after reconnect, matching sealed downloads byte-for-byte, zero writes.');
  }finally{
    if(ws?.readyState===WebSocket.OPEN){ws.send(JSON.stringify({id:99999,method:'Browser.close'}));ws.close();}
    if(browser.pid&&browser.exitCode===null)await Promise.race([once(browser,'exit'),pause(3000)]);
    if(browser.pid&&browser.exitCode===null)browser.kill();
    server.closeAllConnections();await new Promise(resolve=>server.close(resolve));
    // A fresh profile and downloads are isolated from the user's browser and runs.
    console.log('Temporary fixture files: '+scratch);
  }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
