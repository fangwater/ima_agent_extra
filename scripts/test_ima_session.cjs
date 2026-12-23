'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('fs'),path=require('path'),os=require('os'),crypto=require('crypto'),net=require('net');
const {Controller,serve}=require('./ima_session_controller.cjs');
const {BrowserSession,SOURCE_KB,openLoginDialog}=require('./ima_browser_session.cjs');
const {runSync}=require('./ima_sync_job.cjs');
const ROOT=path.resolve(__dirname,'..');
function directory(t){const root=fs.mkdtempSync(path.join(ROOT,'tmp/ima-session-test-'));t.after(()=>fs.rmSync(root,{recursive:true,force:true}));return root;}
function fakeSession(){return {qr:null,checks:0,start:async()=>{},check:async function(){this.checks++;return {auth_state:'authenticated',auth_error_code:null}},getQr:async function(){this.qr={qr_base64:'PNG_FIXTURE',generated_at:new Date().toISOString()};return this.qr}};}
function fixture(t,{failure,expiry=false,permission=false,extraJobs=0,reused=[]}={}){
 const root=directory(t);fs.mkdirSync(path.join(root,'.venv-db/bin'),{recursive:true});fs.writeFileSync(path.join(root,'scenario.json'),JSON.stringify({failure,extraJobs,reused}));
 const fakePython=`#!/home/fanghaizhou/.local/bin/node
const fs=require('fs'),path=require('path');const root=process.cwd();const args=process.argv.slice(2);const scenario=JSON.parse(fs.readFileSync(path.join(root,'scenario.json')));const stage=args[0].endsWith('ima_daily_manifest.py')?(args.includes('--finalize')?'finalize':'prepare'):args[0].endsWith('classify_report_catalog.py')?'categories':args[0].endsWith('verify_ima_sync_db.py')?'verify':args.includes('--dry-run')?'pg_dry_run':'pg_apply';fs.appendFileSync(path.join(root,'calls.jsonl'),JSON.stringify({stage})+'\\n');if(stage===scenario.failure)process.exit(3);if(stage==='prepare'){const out=args[args.indexOf('--sync-directory')+1];fs.writeFileSync(path.join(out,'reused_downloads.json'),JSON.stringify(scenario.reused));fs.writeFileSync(path.join(out,'download_jobs.json'),JSON.stringify({jobs:[{media_id:'fake1',title:'测试期货_铝库存日报.pdf',target:path.join(root,'商品期货研报','fake1.pdf')},{media_id:'fake2',title:'测试期货_碳酸锂日报.pdf',target:path.join(root,'商品期货研报','fake2.pdf')},...Array.from({length:scenario.extraJobs},(_,i)=>({media_id:'extra'+i,title:'fixture '+i,target:path.join(root,'商品期货研报','extra'+i+'.pdf')}))]}));console.log(JSON.stringify({new_reports:2}));}else if(stage==='finalize')console.log(JSON.stringify({pending_selected_reports:0,pending_new_reports:0}));else if(stage==='verify')console.log(JSON.stringify({reports:2,unique_content_sha256:2}));else console.log(JSON.stringify({database_readback:{reports:2}}));`;
 fs.writeFileSync(path.join(root,'.venv-db/bin/python'),fakePython,{mode:0o700});
 const session=fakeSession();let exports=0;
 session.openWikis=async()=>{};session.postCatalog=async()=>({code:0,is_end:true,next_cursor:'',knowledge_list:[]});
 session.exporter=()=>({exportPdf:async job=>{exports++;if(exports===2&&(expiry||permission))return {success:false,code:80001,message:'sensitive signed URL never saved'};const bytes=Buffer.from('%PDF-1.4 synthetic isolated fixture');fs.mkdirSync(path.dirname(job.target),{recursive:true});fs.writeFileSync(job.target,bytes);return {success:true,path:job.target,bytes:bytes.length,sha256:crypto.createHash('sha256').update(bytes).digest('hex'),downloaded_at:new Date().toISOString()}}});
 session.check=async function(){this.checks++;if(exports>=2&&expiry)return {auth_state:'expired',auth_error_code:'EXPIRED'};if(exports>=2&&permission)return {auth_state:'not_checked',auth_error_code:'PERMISSION_DENIED'};return {auth_state:'authenticated',auth_error_code:null};};
 const controller=new Controller({root,session,runner:runSync});return {root,session,controller,calls:()=>fs.readFileSync(path.join(root,'calls.jsonl'),'utf8').trim().split('\n').map(x=>JSON.parse(x).stage)};
}
test('single flight, QR blocked while pulling, safe persisted state, unique job directories',async t=>{
 const root=directory(t),session=fakeSession();let release,calls=0;const runner=()=>{calls++;return new Promise(r=>release=r)};const c=new Controller({root,session,runner});await c.start();
 assert.equal((await c.handle({action:'sync_start'})).ok,true);const first=c.job.id;
 assert.equal((await c.handle({action:'sync_start'})).already_running,true);assert.equal((await c.handle({action:'qr',refresh:true})).error_code,'BUSY');assert.equal(calls,1);
 release({state:'succeeded',counts:{downloaded:0},receipt_path:'fixture.json'});await c.runningPromise;
 const persisted=fs.readFileSync(c.statePath,'utf8');assert(!/headers|cookie|qr_base64|auth_state/.test(persisted));
 await c.handle({action:'sync_start'});assert.notEqual(c.job.id,first);release({state:'succeeded',counts:{},receipt_path:'fixture2.json'});await c.runningPromise;
});
test('read-only validation distinguishes network failure, permission denial and expiration',async()=>{
 const s=new BrowserSession(ROOT);s.headers={fake:'memory-only'};s.everAuthenticated=true;
 s.rawRead=async()=>({network:true});assert.deepEqual(await s.check(),{auth_state:'not_checked',auth_error_code:'NETWORK_ERROR'});
 s.rawRead=async()=>({permission_error:true,login_error:false,code:80001});assert.equal((await s.check()).auth_error_code,'PERMISSION_DENIED');
 s.rawRead=async()=>({login_error:true,code:1});assert.equal((await s.check()).auth_state,'expired');
 s.rawRead=async()=>({code:0,valid:true});assert.equal((await s.check()).auth_state,'authenticated');
});
test('unauthenticated pull refuses to create a job',async t=>{const session=fakeSession();session.check=async()=>({auth_state:'auth_required',auth_error_code:'AUTH_REQUIRED'});const c=new Controller({root:directory(t),session});await c.start();assert.equal((await c.handle({action:'sync_start'})).error_code,'AUTH_REQUIRED');assert.equal(c.job,null);});
test('restart forgets authentication, keeps last success and marks running job interrupted',async t=>{const root=directory(t);fs.mkdirSync(path.join(root,'data/ima_session'),{recursive:true});fs.writeFileSync(path.join(root,'data/ima_session/state.json'),JSON.stringify({job:{id:'fixture',state:'running'},last_success:{at:'fixture'}}));const c=new Controller({root,session:fakeSession()});assert.equal(c.auth.auth_state,'not_checked');assert.equal(c.job.state,'interrupted');assert.equal(c.lastSuccess.at,'fixture');});
test('unknown operations and extra paths cannot reach browser',async t=>{const c=new Controller({root:directory(t),session:fakeSession()});for(const input of [{action:'eval',code:'secret'},{action:'qr',output:'/tmp/x'},{action:'sync_start',kb_id:'other'},{action:'check',refresh:true}])assert.equal((await c.handle(input)).error_code,'INVALID_REQUEST');});
test('isolated full sync executes dry run, apply, repeat and verification with no production mutation',async t=>{const f=fixture(t);const manifest=path.join(ROOT,'商品期货研报/manifest.json');const before=fs.readFileSync(manifest);await f.controller.start();await f.controller.handle({action:'sync_start'});await f.controller.runningPromise;assert.equal(f.controller.job.state,'succeeded');assert.deepEqual(f.calls(),['prepare','finalize','pg_dry_run','pg_apply','pg_apply','verify']);assert(fs.readFileSync(manifest).equals(before));});
test('authentication expires after one PDF: stop dependencies, preserve ledger, never retain authenticated',async t=>{const f=fixture(t,{expiry:true});await f.controller.start();await f.controller.handle({action:'sync_start'});await f.controller.runningPromise;assert.equal(f.controller.auth.auth_state,'expired');assert.equal(f.controller.job.state,'partial');assert.equal(f.controller.job.error_code,'EXPIRED');assert.deepEqual(f.calls(),['prepare']);const jobdir=path.join(f.root,'data/ima_sync/jobs',f.controller.job.id);const ledger=fs.readFileSync(path.join(jobdir,'download_ledger.jsonl'),'utf8');assert.equal(ledger.trim().split('\n').length,2);assert(!ledger.includes('sensitive'));assert.equal(f.controller.lastSuccess,null);});
test('permission denial is separate from expiry and stops dependent stages',async t=>{const f=fixture(t,{permission:true});await f.controller.start();await f.controller.handle({action:'sync_start'});await f.controller.runningPromise;assert.equal(f.controller.auth.auth_state,'not_checked');assert.equal(f.controller.auth.auth_error_code,'PERMISSION_DENIED');assert.equal(f.controller.job.error_code,'PERMISSION_DENIED');assert.deepEqual(f.calls(),['prepare']);});
test('PG apply failure is partial, preserves files and does not report last success',async t=>{const f=fixture(t,{failure:'pg_apply'});await f.controller.start();await f.controller.handle({action:'sync_start'});await f.controller.runningPromise;assert.equal(f.controller.job.state,'partial');assert.equal(f.controller.job.stage,'pg_apply');assert.equal(f.controller.lastSuccess,null);assert(fs.existsSync(path.join(f.root,'商品期货研报/fake1.pdf')));assert.deepEqual(f.calls(),['prepare','finalize','pg_dry_run','pg_apply']);});
test('post-QR check bootstraps normal wiki requests before verifying official read',async()=>{const s=new BrowserSession(ROOT);let bootstrapped=false,reads=0;s.bootstrap=async()=>{bootstrapped=true;s.headers={fake:'normal-official-request'}};s.rawRead=async()=>{reads++;assert(bootstrapped);return {code:0,valid:true}};assert.equal((await s.check()).auth_state,'authenticated');assert.equal(reads,1);});
test('header capture alone never authenticates a failed official read',async()=>{const s=new BrowserSession(ROOT);s.headers={fake:'present'};s.rawRead=async()=>({code:1,login_error:true});assert.equal((await s.check()).auth_state,'auth_required');});
test('catalog auth loss is rechecked and prevents prepare/download/PG',async t=>{const f=fixture(t);let checked=0;f.session.check=async()=>++checked===1?{auth_state:'authenticated',auth_error_code:null}:{auth_state:'expired',auth_error_code:'EXPIRED'};f.session.postCatalog=async()=>{throw Error('never persist a signed URL')};await f.controller.start();await f.controller.handle({action:'sync_start'});await f.controller.runningPromise;assert.equal(f.controller.auth.auth_state,'expired');assert.equal(f.controller.job.error_code,'EXPIRED');assert(!fs.existsSync(path.join(f.root,'calls.jsonl')));});
test('delayed authentication check cannot race with QR navigation',async t=>{const s=fakeSession();let release,qrCalls=0;s.check=()=>new Promise(r=>release=r);s.getQr=async()=>{qrCalls++;return {}};const c=new Controller({root:directory(t),session:s});await c.start();const checking=c.handle({action:'check'});assert.equal((await c.handle({action:'qr',refresh:true})).error_code,'BUSY');assert.equal((await c.handle({action:'check'})).error_code,'BUSY');await c.handle({action:'status'});assert.equal(qrCalls,0);release({auth_state:'auth_required',auth_error_code:'AUTH_REQUIRED'});await checking;});
test('resume reuses complete local catalog and verifies completed PDF SHA without any catalog call',async t=>{const f=fixture(t);await f.controller.start();await f.controller.handle({action:'sync_start'});await f.controller.runningPromise;const directory=path.join(f.root,'data/ima_sync/jobs',f.controller.job.id);f.session.postCatalog=async()=>{throw Error('RESUME MUST NEVER LIST CATALOG')};f.session.exporter=()=>({exportPdf:async()=>{throw Error('RESUME MUST SKIP VERIFIED SUCCESSES')}});const {runResume}=require('./ima_sync_job.cjs');const r=await runResume({root:f.root,session:f.session,directory,progress:()=>{}});assert.equal(r.state,'succeeded');assert.equal(r.counts.downloaded,2);assert(fs.existsSync(path.join(directory,'attempt_receipts')));});
test('resume controller derives fixed server-side prior queue and rejects client job paths',async t=>{const root=directory(t),session=fakeSession();let called=0;const c=new Controller({root,session,resumeRunner:async({directory})=>{called++;assert(directory.endsWith('2026-11-12T06-05-29-649Z_46039b8f'));return {state:'succeeded',counts:{},receipt_path:'fixture'}}});await c.start();c.job={id:'2026-11-12T06-05-29-649Z_46039b8f',state:'partial'};assert.equal((await c.handle({action:'sync_resume',path:'/etc/passwd'})).error_code,'INVALID_REQUEST');assert.equal((await c.handle({action:'sync_resume'})).ok,true);await c.runningPromise;assert.equal(called,1);});
test('single-file probe uses saved queue and attempts at most one uncompleted PDF',async t=>{const f=fixture(t);await f.controller.start();await f.controller.handle({action:'sync_start'});await f.controller.runningPromise;const directory=path.join(f.root,'data/ima_sync/jobs',f.controller.job.id);fs.writeFileSync(path.join(directory,'download_ledger.jsonl'),'');let attempted=0;f.session.postCatalog=async()=>{throw Error('PROBE MUST NOT LIST')};f.session.exporter=()=>({exportPdf:async()=>{attempted++;return {success:false,error_stage:'media_request',error_kind:'MEDIA_HTTP_ERROR',http_status:415}}});const {runResume}=require('./ima_sync_job.cjs');await runResume({root:f.root,session:f.session,directory,probeLimit:1,progress:()=>{}});assert.equal(attempted,1);const row=JSON.parse(fs.readFileSync(path.join(directory,'download_ledger.jsonl'),'utf8').trim());assert.equal(row.error_stage,'media_request');assert.equal(row.http_status,415);});
test('local category refresh failure preserves main download/PG result and does not use remote requests',async t=>{const f=fixture(t,{failure:'categories'});fs.mkdirSync(path.join(f.root,'scripts'),{recursive:true});fs.writeFileSync(path.join(f.root,'scripts/classify_report_catalog.py'),'# isolated local fixture');await f.controller.start();await f.controller.handle({action:'sync_start'});await f.controller.runningPromise;assert.equal(f.controller.job.state,'succeeded');const directory=path.join(f.root,'data/ima_sync/jobs',f.controller.job.id);const receipt=JSON.parse(fs.readFileSync(path.join(directory,'sync_receipt.json')));assert.equal(receipt.classification_refresh.state,'failed');assert.equal(receipt.classification_refresh.remote_requests,0);assert.deepEqual(f.calls(),['prepare','finalize','categories','pg_dry_run','pg_apply','pg_apply','verify']);});
test('keepalive runs check, periodically refreshes auth page, prunes tabs, and auto-sync triggers once per Asia/Shanghai slot',async t=>{
 const root=directory(t);
 const s=fakeSession();
 let refreshed=0,pruned=0,syncRuns=0;
 s.refreshAuthPage=async()=>{refreshed++;return {auth_state:'authenticated',auth_error_code:null};};
 s.pruneTabs=async()=>{pruned++;};
 const c=new Controller({root,session:s,runner:async()=>{syncRuns++;return {state:'succeeded',counts:{downloaded:0},receipt_path:'ok.json'};},keepAliveMs:45*60*1000,pageRefreshMs:6*60*60*1000,autoSyncTimes:['17:30','20:30']});
 await c.start();
 // Not authenticated yet -> keepalive skips
 assert.equal((await c.runKeepAliveTick(Date.now())).skipped,'not_authenticated');
 await c.handle({action:'check'});
 // Normal idle keepalive tick -> check + pruneTabs
 const t0=c.lastPageRefreshMs+45*60*1000;
 assert.equal((await c.runKeepAliveTick(t0)).action,'check');
 assert.equal(pruned,1);assert.equal(refreshed,0);
 // After 6h -> refreshAuthPage()
 const t6h=c.lastPageRefreshMs+6*60*60*1000+1000;
 assert.equal((await c.runKeepAliveTick(t6h)).action,'refresh_page');
 assert.equal(refreshed,1);
 // Auto-sync at 17:30 Asia/Shanghai (= 09:30 UTC) runs once and deduplicates same slot
 const sh1730=new Date('2026-11-23T09:30:10Z');
 const r1=await c.runAutoSyncTick(sh1730);
 assert.equal(r1.action,'auto_sync');assert.equal(r1.ok,true);
 await c.runningPromise;
 assert.equal(syncRuns,1);
 assert.equal((await c.runAutoSyncTick(new Date('2026-11-23T09:30:45Z'))).skipped,'already_ran');
 assert.equal((await c.runAutoSyncTick(new Date('2026-11-23T09:31:00Z'))).skipped,'outside_window');
 assert.equal(pruned>=2,true);
});
test('pruneTabs preserves /wikis or loginPage over stale pre-login tab and openWikis falls back to direct /wikis navigation',async()=>{
 const s=new BrowserSession(ROOT);
 let closedStale=false,closedLogin=false,navigatedTo=null;
 const stalePage={isClosed:()=>false,url:()=>'https://ima.qq.com/',close:async()=>{closedStale=true;},evaluate:async()=>{},getByText:()=>({first:()=>({click:async()=>{throw new Error('Timeout 5000ms')}}) }),goto:async u=>{navigatedTo=u;stalePage._url=u;},waitForTimeout:async()=>{}};
 const loginPage={isClosed:()=>false,url:()=>'https://ima.qq.com/wikis',close:async()=>{closedLogin=true;},evaluate:async()=>{}};
 s.page=stalePage;s.loginPage=loginPage;s.everAuthenticated=true;
 s.context={pages:()=>[stalePage,loginPage],waitForEvent:async()=>null};
 await s.pruneTabs();
 assert.equal(s.page,loginPage);assert.equal(closedStale,true);assert.equal(closedLogin,false);
 // Fallback when only stale page remains and clicking 知识库 fails
 const s2=new BrowserSession(ROOT);
 stalePage._url='https://ima.qq.com/';
 stalePage.url=()=>stalePage._url;
 s2.page=stalePage;s2.context={pages:()=>[stalePage],waitForEvent:async()=>null};
 await s2.openWikis();
 assert.equal(navigatedTo,'https://ima.qq.com/wikis');
 assert.equal(s2.page.url(),'https://ima.qq.com/wikis');
});
test('runSync falls back to direct /wikis navigation when live openWikis times out and resume handles missing catalog.json',async t=>{
 const f=fixture(t);
 let gotoUrl=null;
 f.session.openWikis=async()=>{throw new Error('Timeout 10000ms');};
 f.session.page={isClosed:()=>false,goto:async u=>{gotoUrl=u;},waitForTimeout:async()=>{}};
 await f.controller.start();
 const {runResume}=require('./ima_sync_job.cjs');
 const dir=path.join(f.root,'data/ima_sync/jobs/2026-11-24T00-00-00-000Z_deadbeef');
 const res=await runResume({root:f.root,session:f.session,directory:dir,progress:()=>{}});
 assert.equal(gotoUrl,'https://ima.qq.com/wikis');
 assert.equal(res.state,'succeeded');
 assert.equal(res.counts.downloaded,2);
});

function pdfResult(job) {
 const bytes=Buffer.from('%PDF-1.4 for concurrency fixture');
 fs.mkdirSync(path.dirname(job.target),{recursive:true});
 fs.writeFileSync(job.target,bytes);
 return {success:true,path:job.target,bytes:bytes.length,sha256:crypto.createHash('sha256').update(bytes).digest('hex')};
}

test('network downloads share a queue with three in flight and keep a reused receipt once on resume',async t=>{
 const reused={media_id:'local',title:'fixture reuse',success:true,path:'/local/fixture.pdf',bytes:5,
  sha256:'a'.repeat(64),downloaded_at:'2026-11-24T10:00:00Z',reused_local_md5:true,unlisted:'exclude fixture field'};
 const f=fixture(t,{extraJobs:4,reused:[reused]});
 const jobdir=path.join(f.root,'sync');
 let active=0,peak=0;
 f.session.exporter=()=>({exportPdf:async job=>{
  active++;
  peak=Math.max(peak,active);
  await new Promise(resolve=>setImmediate(resolve));
  active--;
  return pdfResult(job);
 }});
 const options={root:f.root,session:f.session,directory:jobdir,progress:()=>{}};
 const result=await runSync(options);
 assert.equal(result.counts.downloaded,6);
 assert.equal(peak,3);
 const {runResume}=require('./ima_sync_job.cjs');
 await runResume(options);
 const ledger=fs.readFileSync(path.join(jobdir,'download_ledger.jsonl'),'utf8').trim().split('\n').map(line=>JSON.parse(line));
 assert.equal(ledger.length,7);
 const {unlisted,...safe}=reused;
 assert.deepEqual(ledger.filter(row=>row.reused_local_md5),[safe]);
});

test('an export failure gates dispatch while session validation is pending',async t=>{
 const f=fixture(t,{extraJobs:4});
 const jobdir=path.join(f.root,'sync');
 const started=[],releases=[];
 let startedThree,checked,releaseCheck;
 const ready=new Promise(resolve=>{startedThree=resolve;});
 const checking=new Promise(resolve=>{checked=resolve;});
 const auth=new Promise(resolve=>{releaseCheck=resolve;});
 f.session.check=async()=>{checked();return auth;};
 f.session.exporter=()=>({exportPdf:job=>new Promise(resolve=>{
  started.push(job);
  releases.push(resolve);
  if(started.length===3)startedThree();
 })});
 const promise=runSync({root:f.root,session:f.session,directory:jobdir,progress:()=>{}});
 const failure=assert.rejects(promise,{code:'EXPIRED'});
 await ready;
 releases[0]({success:false,error_kind:'FILE_HTTP_ERROR'});
 await checking;
 releases[1](pdfResult(started[1]));
 releases[2](pdfResult(started[2]));
 await new Promise(resolve=>setImmediate(resolve));
 const dispatched=started.length;
 releaseCheck({auth_state:'expired'});
 await failure;
 assert.equal(dispatched,3);
 assert.equal(started.length,3);
 assert.deepEqual(f.calls(),['prepare']);
 const receipt=JSON.parse(fs.readFileSync(path.join(jobdir,'sync_receipt.json'),'utf8'));
 assert.equal(receipt.state,'partial');
 assert.equal(receipt.downloaded,2);
 assert.equal(receipt.download_failed,1);
});

test('three isolated failures serialize their checks and stop the remaining queue',async t=>{
 const f=fixture(t,{extraJobs:4});
 let requests=0,checks=0,inCheck=false;
 f.session.exporter=()=>({exportPdf:async()=>{requests++;return {success:false,error_kind:'SOURCE_BUSINESS_ERROR'};}});
 f.session.check=async()=>{
  assert.equal(inCheck,false);
  inCheck=true;
  checks++;
  await new Promise(resolve=>setImmediate(resolve));
  inCheck=false;
  return {auth_state:'authenticated'};
 };
 await runSync({root:f.root,session:f.session,directory:path.join(f.root,'sync'),progress:()=>{}});
 assert.equal(requests,3);
 assert.equal(checks,3);
});

test('isolated MISSING_FILE_URL skips one broken item without halting sibling downloads',async t=>{
 const f=fixture(t,{extraJobs:3});
 const jobdir=path.join(f.root,'sync');
 const attempted=[];
 f.session.exporter=()=>({exportPdf:async job=>{
  attempted.push(job.media_id);
  if(job.media_id==='fake1')return {success:false,code:0,error_stage:'media_response',error_kind:'MISSING_FILE_URL',http_status:200};
  return pdfResult(job);
 }});
 const res=await runSync({root:f.root,session:f.session,directory:jobdir,progress:()=>{}});
 assert.equal(attempted.length,5);
 assert.equal(res.counts.downloaded,4);
 assert.equal(res.counts.download_failed,1);
 const ledger=fs.readFileSync(path.join(jobdir,'download_ledger.jsonl'),'utf8').trim().split('\n').map(l=>JSON.parse(l));
 const failedRows=ledger.filter(r=>!r.success);
 assert.equal(failedRows.length,1);
 assert.equal(failedRows[0].error_kind,'MISSING_FILE_URL');
 assert.deepEqual(f.calls(),['prepare','finalize','pg_dry_run','pg_apply','pg_apply','verify']);
});

test('three consecutive MISSING_FILE_URL errors still stop the remaining queue',async t=>{
 const f=fixture(t,{extraJobs:4});
 let requests=0;
 f.session.exporter=()=>({exportPdf:async()=>{requests++;return {success:false,code:0,error_stage:'media_response',error_kind:'MISSING_FILE_URL',http_status:200};}});
 await runSync({root:f.root,session:f.session,directory:path.join(f.root,'sync'),progress:()=>{}});
 assert.equal(requests,3);
});

test('non-isolated MEDIA_DECODE_ERROR still halts remaining queue after first failure',async t=>{
 const f=fixture(t,{extraJobs:4});
 let requests=0;
 f.session.exporter=()=>({exportPdf:async job=>{
  requests++;
  if(job.media_id==='fake1')return {success:false,error_stage:'media_decode',error_kind:'MEDIA_DECODE_ERROR'};
  return pdfResult(job);
 }});
 await runSync({root:f.root,session:f.session,directory:path.join(f.root,'sync'),progress:()=>{}});
 assert.ok(requests<=3,'should stop dispatching once non-isolated error is assessed');
});

test('sync applies a verified child version baseline without adding subprocess stages',async t=>{
 const f=fixture(t);
 const child={media_id:'child',media_type:99,title:'child',parent_folder_id:SOURCE_KB};
 const doc={media_id:'source-doc',media_type:1,title:'report.pdf',parent_folder_id:'child'};
 const snapshot={records:{child:{metadata:child,visibility:'visible'},'source-doc':{metadata:doc,visibility:'visible'}},
  folders:{child:{folder_metadata:{version:'fixture-v',total_size:1}}}};
 const bytes=JSON.stringify(snapshot);
 const sha256=crypto.createHash('sha256').update(bytes).digest('hex');
 const index=path.join(f.root,'data/ima_catalog_index');
 fs.mkdirSync(path.join(index,'versions'),{recursive:true});
 fs.writeFileSync(path.join(index,'versions',sha256+'.json'),bytes);
 fs.writeFileSync(path.join(index,'latest.json'),JSON.stringify({sha256,baseline_at:new Date().toISOString(),
  summary:{early_stop_ready:true,watermark_max_update_time_ms:Date.now()}}));
 const versions=[];
 f.session.postCatalog=async(_,request)=>{
  versions.push(request.version);
  return request.folder_id===SOURCE_KB?{knowledge_list:[child],is_end:true}:{is_update:false,total_size:1};
 };
 const dir=path.join(f.root,'sync');
 await runSync({root:f.root,session:f.session,directory:dir,progress:()=>{}});
 const catalog=JSON.parse(fs.readFileSync(path.join(dir,'catalog.json'),'utf8'));
 assert.deepEqual(versions,['','fixture-v']);
 assert.equal(catalog.collection_mode,'incremental_merged');
 assert.deepEqual(catalog.knowledge_list.map(row=>row.media_id),['child','source-doc']);
 assert.deepEqual(f.calls(),['prepare','finalize','pg_dry_run','pg_apply','pg_apply','verify']);
});

test('cooled-down historical retries surface count and let 100%-new sync finish succeeded while recording failed_at',async t=>{
 const f=fixture(t);
 // Override fakePython so prepare/finalize report cooled_down_retry_reports=26 with 0 pending
 const fakePython=`#!/home/fanghaizhou/.local/bin/node
const fs=require('fs'),path=require('path');const root=process.cwd();const args=process.argv.slice(2);const stage=args[0].endsWith('ima_daily_manifest.py')?(args.includes('--finalize')?'finalize':'prepare'):args[0].endsWith('verify_ima_sync_db.py')?'verify':args.includes('--dry-run')?'pg_dry_run':'pg_apply';fs.appendFileSync(path.join(root,'calls.jsonl'),JSON.stringify({stage})+'\\n');if(stage==='prepare'){const out=args[args.indexOf('--sync-directory')+1];fs.writeFileSync(path.join(out,'reused_downloads.json'),'[]');fs.writeFileSync(path.join(out,'download_jobs.json'),JSON.stringify({jobs:[{media_id:'new1',title:'20261127_测试期货_铜日报.pdf',target:path.join(root,'商品期货研报','new1.pdf')}]}));console.log(JSON.stringify({new_reports:1,retry_existing_reports:0,cooled_down_retry_reports:26}));}else if(stage==='finalize')console.log(JSON.stringify({pending_selected_reports:0,pending_new_reports:0,cooled_down_retry_reports:26}));else if(stage==='verify')console.log(JSON.stringify({reports:27,unique_content_sha256:1}));else console.log(JSON.stringify({database_readback:{reports:27}}));`;
 fs.writeFileSync(path.join(f.root,'.venv-db/bin/python'),fakePython,{mode:0o700});
 const jobdir=path.join(f.root,'sync_cooled');
 const res=await runSync({root:f.root,session:f.session,directory:jobdir,progress:()=>{}});
 assert.equal(res.state,'succeeded');
 assert.equal(res.counts.cooled_down,26);
 assert.equal(res.counts.downloaded,1);
 assert.equal(res.counts.download_failed,0);

 // Also verify failed_at timestamp is persisted on failed download_ledger rows
 const jobdirFail=path.join(f.root,'sync_fail_ts');
 f.session.exporter=()=>({exportPdf:async()=>({success:false,code:0,error_stage:'media_response',error_kind:'MISSING_FILE_URL',http_status:200})});
 await runSync({root:f.root,session:f.session,directory:jobdirFail,progress:()=>{}});
 const row=JSON.parse(fs.readFileSync(path.join(jobdirFail,'download_ledger.jsonl'),'utf8').trim());
 assert.equal(row.error_kind,'MISSING_FILE_URL');
 assert.ok(typeof row.failed_at==='string'&&!Number.isNaN(Date.parse(row.failed_at)));
});

test('prior_missing_file_url retries drain up to bounded cap while preserving auth and non-MISSING_FILE_URL safety',async t=>{
 function setupJobs(f,jobsList){
  const fakePython=`#!/home/fanghaizhou/.local/bin/node
const fs=require('fs'),path=require('path');const args=process.argv.slice(2);const stage=args[0].endsWith('ima_daily_manifest.py')?(args.includes('--finalize')?'finalize':'prepare'):args[0].endsWith('verify_ima_sync_db.py')?'verify':args.includes('--dry-run')?'pg_dry_run':'pg_apply';if(stage==='prepare'){const out=args[args.indexOf('--sync-directory')+1];fs.writeFileSync(path.join(out,'reused_downloads.json'),'[]');fs.writeFileSync(path.join(out,'download_jobs.json'),JSON.stringify({jobs:${JSON.stringify(jobsList)}}));console.log(JSON.stringify({new_reports:0,retry_existing_reports:${jobsList.length},cooled_down_retry_reports:0}));}else if(stage==='finalize')console.log(JSON.stringify({pending_selected_reports:${jobsList.length},pending_new_reports:0,cooled_down_retry_reports:0}));else if(stage==='verify')console.log(JSON.stringify({reports:${jobsList.length},unique_content_sha256:0}));else console.log(JSON.stringify({database_readback:{reports:${jobsList.length}}}));`;
  fs.writeFileSync(path.join(f.root,'.venv-db/bin/python'),fakePython,{mode:0o700});
 }

 // 1. 22 prior_missing_file_url items all drain in 1 pass (< default cap 30) with healthy session.check()
 const f1=fixture(t);
 const jobs22=Array.from({length:22},(_,i)=>({media_id:'dead'+i,title:'dead '+i+'.pdf',target:path.join(f1.root,'商品期货研报','dead'+i+'.pdf'),prior_missing_file_url:true}));
 setupJobs(f1,jobs22);
 let reqs1=0,checks1=0;
 f1.session.check=async()=>{checks1++;return {auth_state:'authenticated',auth_error_code:null};};
 f1.session.exporter=()=>({exportPdf:async()=>{reqs1++;return {success:false,code:0,error_stage:'media_response',error_kind:'MISSING_FILE_URL',http_status:200};}});
 await runSync({root:f1.root,session:f1.session,directory:path.join(f1.root,'sync_22'),progress:()=>{}});
 assert.equal(reqs1,22);
 assert.equal(checks1,22);

 // 2. Bounded cap (IMA_MAX_CONSECUTIVE_KNOWN_DEAD_LINKS=6) stops remaining queue of 12
 const f2=fixture(t);
 const jobs12=Array.from({length:12},(_,i)=>({media_id:'cap'+i,title:'cap '+i+'.pdf',target:path.join(f2.root,'商品期货研报','cap'+i+'.pdf'),prior_missing_file_url:true}));
 setupJobs(f2,jobs12);
 let reqs2=0;
 f2.session.exporter=()=>({exportPdf:async()=>{reqs2++;return {success:false,code:0,error_stage:'media_response',error_kind:'MISSING_FILE_URL',http_status:200};}});
 const prevCap=process.env.IMA_MAX_CONSECUTIVE_KNOWN_DEAD_LINKS;
 process.env.IMA_MAX_CONSECUTIVE_KNOWN_DEAD_LINKS='6';
 try{
  await runSync({root:f2.root,session:f2.session,directory:path.join(f2.root,'sync_cap'),progress:()=>{}});
 }finally{
  if(prevCap===undefined)delete process.env.IMA_MAX_CONSECUTIVE_KNOWN_DEAD_LINKS;
  else process.env.IMA_MAX_CONSECUTIVE_KNOWN_DEAD_LINKS=prevCap;
 }
 assert.ok(reqs2>=6&&reqs2<12,`expected bounded stop between 6 and 11, got ${reqs2}`);

 // 3. Auth expiry on a prior_missing_file_url job STILL throws EXPIRED immediately
 const f3=fixture(t);
 setupJobs(f3,jobs12.map(j=>({...j,target:path.join(f3.root,'商品期货研报',j.media_id+'.pdf')})));
 f3.session.check=async()=>({auth_state:'expired',auth_error_code:'EXPIRED'});
 f3.session.exporter=()=>({exportPdf:async()=>({success:false,code:0,error_stage:'media_response',error_kind:'MISSING_FILE_URL',http_status:200})});
 await assert.rejects(runSync({root:f3.root,session:f3.session,directory:path.join(f3.root,'sync_exp'),progress:()=>{}}),{code:'EXPIRED'});

 // 4. Non-MISSING_FILE_URL error (FILE_HTTP_ERROR) on prior_missing_file_url jobs STILL stops at 3
 const f4=fixture(t);
 setupJobs(f4,jobs12.map(j=>({...j,target:path.join(f4.root,'商品期货研报',j.media_id+'.pdf')})));
 let reqs4=0;
 f4.session.exporter=()=>({exportPdf:async()=>{reqs4++;return {success:false,error_stage:'file_request',error_kind:'FILE_HTTP_ERROR',http_status:503};}});
 await runSync({root:f4.root,session:f4.session,directory:path.join(f4.root,'sync_http'),progress:()=>{}});
 assert.equal(reqs4,3);
});
test('login dialog survives a replaced button and still fails after bounded attempts',async()=>{
 const fakePage=succeedOn=>{let clicks=0,open=false;return {clicks:()=>clicks,frames:()=>open?[{url:()=>'https://open.weixin.qq.com/connect/qrconnect'}]:[],waitForTimeout:async()=>{},locator:()=>({first:()=>({isVisible:async()=>false})}),getByText:()=>({first:()=>({isVisible:async()=>true,click:async()=>{clicks++;if(clicks<succeedOn)throw new Error('timeout');open=true;}})})};};
 const recovered=fakePage(3);await openLoginDialog(recovered);assert.equal(recovered.clicks(),3);
 const stuck=fakePage(99);await assert.rejects(openLoginDialog(stuck),/timeout/);assert.equal(stuck.clicks(),4);
});
