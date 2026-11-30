'use strict';
const fs=require('fs'),path=require('path'),{spawn}=require('child_process');
const {SOURCE_KB,SessionError}=require('./ima_browser_session.cjs');
const DEFAULT_MAX_CONSECUTIVE_KNOWN_DEAD_LINKS=30;
function maxConsecutiveKnownDeadLinks(){const raw=process.env.IMA_MAX_CONSECUTIVE_KNOWN_DEAD_LINKS;if(raw===undefined||!String(raw).trim())return DEFAULT_MAX_CONSECUTIVE_KNOWN_DEAD_LINKS;const parsed=Number.parseInt(String(raw).trim(),10);return Number.isFinite(parsed)&&parsed>=3?parsed:DEFAULT_MAX_CONSECUTIVE_KNOWN_DEAD_LINKS;}
function childJson(executable,args,root){return new Promise((resolve,reject)=>{
 const env={...process.env,TMPDIR:path.join(root,'tmp'),PIP_CACHE_DIR:path.join(root,'.cache/pip'),PGSERVICEFILE:path.join(root,'postgresql/pg_service.conf'),PGSERVICE:'ima_reports'};
 for(const key of ['IMA_RESEARCH_DATABASE_URL','PGHOST','PGHOSTADDR','PGPORT','PGDATABASE','PGUSER','PGPASSWORD'])delete env[key];
 const child=spawn(executable,args,{cwd:root,env,stdio:['ignore','pipe','pipe']});let output='',length=0;
 child.stdout.on('data',d=>{length+=d.length;if(length>20*1024*1024){child.kill();return;}output+=d.toString()});
 // Never log raw errors: network/driver/connection exceptions may contain credentials.
 child.stderr.on('data',()=>{});child.on('error',()=>reject(new SessionError('FAILED','本地同步工具启动失败')));
 child.on('close',code=>{if(code!==0)return reject(new SessionError('FAILED','本地同步校验或导入失败，历史文件已保留'));try{resolve(JSON.parse(output))}catch{reject(new SessionError('FAILED','本地同步工具回执格式错误'))}});
});}
async function runSync({root,session,directory,progress:emitProgress,resume=false,probeLimit=null,requestedMode='incremental'}){
 fs.mkdirSync(directory,{recursive:true,mode:0o700});
 if(resume&&fs.existsSync(path.join(directory,'sync_receipt.json'))){const history=path.join(directory,'attempt_receipts');fs.mkdirSync(history,{recursive:true,mode:0o700});fs.copyFileSync(path.join(directory,'sync_receipt.json'),path.join(history,new Date().toISOString().replace(/[:.]/g,'-')+'.json'));}
 let currentPhase=null,phaseStarted=null,totalBytes=0;
 function progress(stage,counts={},details={}){
  const now=new Date().toISOString();if(currentPhase!==stage){currentPhase=stage;phaseStarted=now;}
  const safeTitle=details.current_title?String(details.current_title).replace(/https?:\/\/\S+/g,'[链接已隐藏]').replace(/[\x00-\x1f]/g,'').slice(0,220):null;
  const value={version:1,phase:stage,phase_started_at:phaseStarted,last_activity_at:now,counts,current_title:safeTitle};
  const target=path.join(directory,'progress.json');fs.writeFileSync(target+'.tmp',JSON.stringify(value)+'\n',{mode:0o600});fs.renameSync(target+'.tmp',target);
  emitProgress(stage,counts);
 }
 const python=path.join(root,'.venv-db/bin/python');
 const receipt={started_at:new Date().toISOString(),remote_scope:'当前订阅可见完整目录；历史本地报告保留',classification_basis:'报告标题及品种关键词，非全文审阅',remote_writes:false,model_calls:0};
 const save=()=>{fs.writeFileSync(path.join(directory,'sync_receipt.json'),JSON.stringify(receipt,null,2)+'\n')};save();
 try{
  try{
   await session.openWikis();
  }catch(err){
   const page=session.page&&(!session.page.isClosed||!session.page.isClosed())?session.page:null;
   if(page&&typeof page.goto==='function'){
    if(typeof session.armHeaderCapture==='function')session.armHeaderCapture(180000);
    await page.goto('https://ima.qq.com/wikis',{waitUntil:'domcontentloaded',timeout:30000});
    if(typeof page.waitForTimeout==='function')await page.waitForTimeout(1500).catch(()=>{});
   }else{
    throw err;
   }
  }
  let collected;
  const catalogPath=path.join(directory,'catalog.json');
  if(resume&&fs.existsSync(catalogPath)){
   const catalog=JSON.parse(fs.readFileSync(catalogPath,'utf8'));
   if(!catalog.complete||!catalog.recursive||catalog.knowledge_base_id!==SOURCE_KB)throw new SessionError('FAILED','已保存目录未通过完整性检查');
   collected={complete:true,entries:catalog.knowledge_list.length,pages:catalog.pages,reused_complete_catalog:true,
    collection_mode:catalog.collection_mode,pages_saved_estimate:catalog.pages_saved_estimate};
   receipt.resume_only=true;receipt.catalog_source_checked_at=catalog.collected_at;
  }else{
   progress('catalog',{});
   let policy=null,baseline=null;
   const policyPath=path.join(__dirname,'ima_catalog_policy.cjs');
   if(fs.existsSync(policyPath)){
    const {plan,loadBaseline}=require(policyPath);
    policy=plan({root,requestedMode});
    if(policy.early_stop_enabled)baseline=loadBaseline(root,policy);
   }
   collected=await require('./collect_web_catalog.cjs')({post:session.postCatalog.bind(session),knowledgeBaseId:SOURCE_KB,output:catalogPath,policy,baseline,onProgress:p=>progress('catalog',{catalog_pages:p.pages,catalog_entries:p.entries,remaining_folders:p.remaining_folders,folders_completed:p.folders_completed||0,folders_discovered:p.folders_discovered||0})});
  }
  if(!collected.complete){
   const auth=await session.check();
   if(['expired','auth_required'].includes(auth.auth_state))throw new SessionError(auth.auth_state==='expired'?'EXPIRED':'AUTH_REQUIRED','目录读取中登录状态失效');
   if(['NETWORK_ERROR','PERMISSION_DENIED'].includes(auth.auth_error_code))throw new SessionError(auth.auth_error_code,'目录读取校验未完成');
   throw new SessionError('SOURCE_ERROR','目录尚未完整拉取，历史清单未替换');
  }
  if(collected.collection_mode==='incremental_merged')receipt.remote_scope='订阅目录实时分页与已跳过目录的历史可见条目合并；历史本地报告保留';
  progress('prepare',{});
  const manifestArgs=[path.join(root,'scripts/ima_daily_manifest.py'),path.join(directory,'catalog.json'),'--sync-directory',directory];
  receipt.catalog=collected;receipt.prepared=await childJson(python,manifestArgs,root);save();
  const jobs=JSON.parse(fs.readFileSync(path.join(directory,'download_jobs.json'),'utf8')).jobs;
  progress('download',{new_reports:receipt.prepared.new_reports,download_total:jobs.length,downloaded:0,download_failed:0,cooled_down_retry_reports:receipt.prepared.cooled_down_retry_reports||0});
  let downloaded=0,failed=0,consecutiveFailures=0,consecutiveKnownDeadLinks=0;
  const knownDeadLinkCap=maxConsecutiveKnownDeadLinks();
  if(probeLimit!==null&&probeLimit!==1)throw new SessionError('FAILED','不支持的单文件验证限制');
  receipt.probe_only=probeLimit===1;
  const completed=new Set();const ledger=path.join(directory,'download_ledger.jsonl');
  const saved=fs.existsSync(ledger)?fs.readFileSync(ledger,'utf8').split('\n').filter(line=>line.trim()).map(line=>JSON.parse(line)):[];
  const reusedPath=path.join(directory,'reused_downloads.json');
  if(fs.existsSync(reusedPath)){
   const successfulIds=new Set(saved.filter(row=>row.success).map(row=>row.media_id));
   for(const row of JSON.parse(fs.readFileSync(reusedPath,'utf8'))){
    if(!row.success||!row.reused_local_md5||successfulIds.has(row.media_id))continue;
    const {media_id,title,path:file,bytes,sha256,downloaded_at}=row;
    const safe={media_id,title,success:true,path:file,bytes,sha256,downloaded_at,reused_local_md5:true};
    fs.appendFileSync(ledger,JSON.stringify(safe)+'\n');
    successfulIds.add(media_id);
   }
  }
  if(resume){
   const latest=new Map(saved.filter(row=>!row.reused_local_md5).map(row=>[row.media_id,row]));
   for(const job of jobs){const prior=latest.get(job.media_id);if(!prior?.success)continue;const file=path.resolve(prior.path||'');const archive=path.resolve(root,'商品期货研报')+path.sep;if(!file.startsWith(archive)||file!==path.resolve(job.target))throw new SessionError('FAILED','恢复文件路径校验失败');const bytes=fs.readFileSync(file);if(bytes.length!==prior.bytes||require('crypto').createHash('sha256').update(bytes).digest('hex')!==prior.sha256||bytes.subarray(0,5).toString()!=='%PDF-')throw new SessionError('FAILED','恢复文件校验失败');completed.add(job.media_id);downloaded++;totalBytes+=bytes.length;}
  }
  const pendingJobs=jobs.filter(job=>!completed.has(job.media_id));
  if(probeLimit===1)pendingJobs.splice(1);
  const concurrency=probeLimit===null&&jobs.length>1?Math.min(3,pendingJobs.length):Math.min(1,pendingJobs.length);
  const exporter=concurrency?session.exporter(jobs.map(x=>x.media_id)):null;
  let nextJob=0,pendingChecks=0,stopRequested=false,fatalError=null;
  let decisions=Promise.resolve();
  function stop(error){
   fatalError??=error;
   stopRequested=true;
  }
  function assessResult(result,job){
   if(!result.success)pendingChecks++;
   decisions=decisions.then(async()=>{
    if(stopRequested)return;
    if(result.success){consecutiveFailures=0;consecutiveKnownDeadLinks=0;return;}
    const auth=await session.check();
    if(auth.auth_state==='expired'||auth.auth_state==='auth_required')throw new SessionError(auth.auth_state==='expired'?'EXPIRED':'AUTH_REQUIRED','需要重新登录，后续读取已停止');
    if(auth.auth_error_code==='NETWORK_ERROR')throw new SessionError('NETWORK_ERROR','网络校验失败，后续读取已停止');
    if(auth.auth_error_code==='PERMISSION_DENIED')throw new SessionError('PERMISSION_DENIED','订阅读取权限校验失败，后续读取已停止');
    const knownDeadLink=result.error_kind==='MISSING_FILE_URL'&&job?.prior_missing_file_url===true;
    if(knownDeadLink){
     consecutiveKnownDeadLinks++;
     if(consecutiveKnownDeadLinks>=knownDeadLinkCap)stopRequested=true;
     return;
    }
    consecutiveFailures++;
    const isolated=['SOURCE_BUSINESS_ERROR','FILE_HTTP_ERROR','MEDIA_HTTP_ERROR','MISSING_FILE_URL'].includes(result.error_kind);
    if(!isolated||consecutiveFailures>=3)stopRequested=true;
   }).catch(stop).finally(()=>{if(!result.success)pendingChecks--;});
   return decisions;
  }
  async function download(job){
   progress('download',{download_completed:downloaded+failed,download_total:jobs.length,downloaded,download_failed:failed,download_bytes:totalBytes},{current_title:job.title});
   let result;try{result=await exporter.exportPdf(job)}catch{result={success:false,message:'文件导出或下载失败；未保存临时请求详情'}};
   const decision=assessResult(result,job);
   // Persist only the explicit public/local receipt fields, never arbitrary server objects.
   const safe={media_id:job.media_id,title:job.title,success:!!result.success};
   if(result.success){Object.assign(safe,{path:result.path,bytes:result.bytes,sha256:result.sha256,downloaded_at:result.downloaded_at});downloaded++;totalBytes+=result.bytes;}
   else{safe.message='该报告暂未成功下载，原有报告已保留';safe.failed_at=new Date().toISOString();if(Number.isInteger(result.code))safe.code=result.code;for(const key of ['error_stage','error_kind'])if(typeof result[key]==='string'&&/^[A-Za-z_]{1,64}$/.test(result[key]))safe[key]=result[key];if(Number.isInteger(result.http_status))safe.http_status=result.http_status;failed++;}
   fs.appendFileSync(ledger,JSON.stringify(safe)+'\n');
   receipt.downloaded=downloaded;receipt.download_failed=failed;save();
   progress('download',{download_completed:downloaded+failed,download_total:jobs.length,downloaded,download_failed:failed,download_bytes:totalBytes});
   await decision;
  }
  async function worker(){
   try{
    while(!stopRequested){
     while(pendingChecks&&!stopRequested)await decisions;
     if(stopRequested||nextJob>=pendingJobs.length)return;
     await download(pendingJobs[nextJob++]);
    }
   }catch(error){
    stop(error);
   }
  }
  await Promise.all(Array.from({length:concurrency},worker));
  if(fatalError)throw fatalError;
  progress('finalize',{});receipt.manifest=await childJson(python,[...manifestArgs,'--finalize'],root);save();
  const categoryScript=path.join(root,'scripts/classify_report_catalog.py');
  if(fs.existsSync(categoryScript)){
   try{const refreshed=await childJson(python,[categoryScript,'--catalog',path.join(directory,'catalog.json')],root);if(typeof refreshed.version!=='string'||!refreshed.summary||refreshed.remote_requests!==0)throw Error('Invalid local classification receipt');receipt.classification_refresh={state:'succeeded',version:refreshed.version,summary:refreshed.summary,remote_requests:0};}
   catch{receipt.classification_refresh={state:'failed',error_code:'LOCAL_CATEGORY_REFRESH_FAILED',message:'本地四类索引刷新未完成，旧分类索引保留；主同步状态另行记录',remote_requests:0};}
   save();
  }
  const importer=path.join(root,'db/import_manifest.py');
  progress('pg_dry_run',{});receipt.pg_dry_run=await childJson(python,[importer,'--dry-run'],root);save();
  progress('pg_apply',{});receipt.pg_apply=await childJson(python,[importer,'--apply'],root);save();
  progress('pg_repeat',{});receipt.pg_repeat=await childJson(python,[importer,'--apply'],root);
  if(JSON.stringify(receipt.pg_apply.database_readback)!==JSON.stringify(receipt.pg_repeat.database_readback))throw new SessionError('FAILED','重复导入回读计数不一致');
  progress('verify',{});receipt.verification=await childJson(python,[path.join(root,'scripts/verify_ima_sync_db.py')],root);
  receipt.completed_at=new Date().toISOString();receipt.state=receipt.manifest.pending_selected_reports||receipt.manifest.pending_new_reports?'partial':'succeeded';
  receipt.downloaded=downloaded;receipt.download_failed=failed;receipt.database_import_performed=true;save();
  return {state:receipt.state,counts:{new_reports:receipt.prepared.new_reports,download_total:jobs.length,downloaded,download_failed:failed,pending:receipt.manifest.pending_selected_reports||receipt.manifest.pending_new_reports||0,cooled_down:receipt.manifest.cooled_down_retry_reports||0,pg_reports:receipt.verification.reports,pg_unique_sha256:receipt.verification.unique_content_sha256},receipt_path:path.relative(root,path.join(directory,'sync_receipt.json'))};
 }catch(error){const safe=error instanceof SessionError?error:new SessionError('FAILED','同步未完成');safe.partial=!!receipt.manifest||!!receipt.downloaded;receipt.state=safe.partial?'partial':'failed';receipt.finished_at=new Date().toISOString();receipt.error_code=safe.code;receipt.message=safe.partial?'PDF或清单已保留，数据库导入或验证尚未完成':'同步未完成，已有PDF和历史记录保留';save();throw safe;}
}
async function runResume(options){return runSync({...options,resume:true});}
module.exports={runSync,runResume,childJson};
