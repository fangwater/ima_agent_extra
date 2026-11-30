#!/usr/bin/env node
'use strict';
const fs=require('fs'),path=require('path'),net=require('net'),crypto=require('crypto');
const {BrowserSession,SessionError}=require('./ima_browser_session.cjs');
const {runSync}=require('./ima_sync_job.cjs');
const MESSAGES={AUTH_REQUIRED:'请先扫码登录，再检查状态并拉取更新',EXPIRED:'官方登录状态已失效，请重新扫码',BUSY:'同步或登录操作正在执行，请稍后再试',NOT_READY:'登录服务尚未就绪',NETWORK_ERROR:'官网暂时无法连接，尚不能判断登录是否有效',PERMISSION_DENIED:'当前账号未获订阅库读取权限',SOURCE_ERROR:'官方读取未成功，请检查登录和订阅权限',QR_UNAVAILABLE:'暂未取得二维码，请稍后刷新',FAILED:'操作未完成，历史文件已保留',INVALID_REQUEST:'不支持的操作或参数'};
const DEFAULT_KEEPALIVE_MS=45*60*1000;
const DEFAULT_PAGE_REFRESH_MS=6*60*60*1000;
const DEFAULT_AUTO_SYNC_TIMES=['17:30','20:30'];

function parseAutoSyncTimes(raw){
 if(raw===undefined||raw===null)return DEFAULT_AUTO_SYNC_TIMES;
 if(Array.isArray(raw))return raw.filter(x=>/^\d{2}:\d{2}$/.test(String(x)));
 const s=String(raw).trim();
 if(!s||s.toLowerCase()==='off'||s==='0')return [];
 return s.split(',').map(x=>x.trim()).filter(x=>/^\d{2}:\d{2}$/.test(x));
}

function shanghaiDateParts(now=new Date()){
 // Fixed UTC+8 (Asia/Shanghai has no DST)
 const d=new Date(now.getTime()+8*60*60*1000);
 const yyyy=d.getUTCFullYear();
 const mm=String(d.getUTCMonth()+1).padStart(2,'0');
 const dd=String(d.getUTCDate()).padStart(2,'0');
 const hh=String(d.getUTCHours()).padStart(2,'0');
 const mi=String(d.getUTCMinutes()).padStart(2,'0');
 return {date:`${yyyy}-${mm}-${dd}`,hm:`${hh}:${mi}`};
}

function writeJson(file,value){fs.mkdirSync(path.dirname(file),{recursive:true,mode:0o700});const temporary=file+'.tmp';fs.writeFileSync(temporary,JSON.stringify(value,null,2)+'\n',{mode:0o600});fs.renameSync(temporary,file);}

class Controller {
 constructor({root=path.resolve(__dirname,'..'),session,runner=null,resumeRunner=null,keepAliveMs=null,pageRefreshMs=null,autoSyncTimes=null}={}){
  const business=name=>async options=>{for(const module of ['./ima_sync_job.cjs','./collect_web_catalog.cjs','./subscribed_media_export.cjs'])delete require.cache[require.resolve(module)];return require('./ima_sync_job.cjs')[name](options);};
  this.root=root;this.session=session||new BrowserSession(root);this.runner=runner||business('runSync');this.resumeRunner=resumeRunner||business('runResume');this.busy=false;this.active=false;this.ready=false;this.checkPromise=null;
  this.started=new Date().toISOString();this.instance=crypto.randomUUID();this.auth={auth_state:'not_checked',auth_error_code:null,auth_checked_at:null,auth_check_kind:'official_read_only'};
  this.keepAliveMs=Number(keepAliveMs??process.env.IMA_KEEPALIVE_INTERVAL_MS??DEFAULT_KEEPALIVE_MS);
  this.pageRefreshMs=Number(pageRefreshMs??process.env.IMA_REFRESH_PAGE_INTERVAL_MS??DEFAULT_PAGE_REFRESH_MS);
  this.autoSyncTimes=parseAutoSyncTimes(autoSyncTimes!==null?autoSyncTimes:process.env.IMA_AUTO_SYNC_TIMES);
  this.lastKeepAliveAt=null;this.lastPageRefreshMs=Date.now();this.lastPageRefreshAt=null;this.lastAutoSyncSlot=null;
  this._keepAliveTimer=null;this._autoSyncTimer=null;
  this.statePath=path.join(root,'data/ima_session/state.json');let prior={};try{prior=JSON.parse(fs.readFileSync(this.statePath,'utf8'))}catch{}
  this.job=prior.job||null;this.lastSuccess=prior.last_success||null;
  if(this.job?.state==='running'){this.job={...this.job,state:'interrupted',finished_at:this.started,updated_at:this.started,error_code:'NOT_READY',message:'登录进程已重启，上次任务中断；历史记录保留'};this.persist();}
 }
 persist(){writeJson(this.statePath,{job:this.job,last_success:this.lastSuccess});}
 snapshot(){return {process_running:true,process_state:this.ready?'ready':'starting',...this.auth,session_started_at:this.started,session_instance:this.instance,requires_login_on_restart:true,qr_available:!!this.session.qr,qr_generated_at:this.session.qr?.generated_at||null,job:this.job,last_success:this.lastSuccess,capabilities:{resume_only:true,business_hot_reload:true},maintenance:{keepalive_minutes:Math.round(this.keepAliveMs/60000),page_refresh_hours:Math.round(this.pageRefreshMs/3600000),auto_sync_times:this.autoSyncTimes,last_keepalive_at:this.lastKeepAliveAt,last_page_refresh_at:this.lastPageRefreshAt,last_auto_sync_slot:this.lastAutoSyncSlot}};}
 async start(){await this.session.start();this.ready=true;}
 startMaintenance(){
  this.stopMaintenance();
  if(this.keepAliveMs>=60000){
   this._keepAliveTimer=setInterval(()=>{this.runKeepAliveTick().catch(()=>{});},this.keepAliveMs);
   if(typeof this._keepAliveTimer.unref==='function')this._keepAliveTimer.unref();
  }
  if(this.autoSyncTimes.length){
   this._autoSyncTimer=setInterval(()=>{this.runAutoSyncTick(new Date()).catch(()=>{});},60000);
   if(typeof this._autoSyncTimer.unref==='function')this._autoSyncTimer.unref();
  }
 }
 stopMaintenance(){
  if(this._keepAliveTimer){clearInterval(this._keepAliveTimer);this._keepAliveTimer=null;}
  if(this._autoSyncTimer){clearInterval(this._autoSyncTimer);this._autoSyncTimer=null;}
 }
 async runKeepAliveTick(nowMs=Date.now()){
  if(!this.ready||this.active||this.busy||this.checkPromise)return {skipped:'busy_or_not_ready'};
  if(this.auth.auth_state!=='authenticated')return {skipped:'not_authenticated'};
  this.busy=true;
  try{
   const needsRefresh=typeof this.session.refreshAuthPage==='function'&&(nowMs-this.lastPageRefreshMs>=this.pageRefreshMs);
   if(needsRefresh){
    const result=await this.session.refreshAuthPage();
    this.auth={...result,auth_checked_at:new Date(nowMs).toISOString(),auth_check_kind:'official_read_only'};
    this.lastPageRefreshMs=nowMs;
    this.lastPageRefreshAt=new Date(nowMs).toISOString();
    this.lastKeepAliveAt=this.lastPageRefreshAt;
    return {action:'refresh_page',auth_state:this.auth.auth_state};
   }
   await this.check();
   if(typeof this.session.pruneTabs==='function')await this.session.pruneTabs().catch(()=>{});
   this.lastKeepAliveAt=new Date(nowMs).toISOString();
   return {action:'check',auth_state:this.auth.auth_state};
  }catch{
   return {action:'error'};
  }finally{this.busy=false;}
 }
 async runAutoSyncTick(now=new Date()){
  if(!this.ready||this.active||this.busy||this.checkPromise||!this.autoSyncTimes.length)return {skipped:'busy_or_disabled'};
  const {date,hm}=shanghaiDateParts(now);
  if(!this.autoSyncTimes.includes(hm))return {skipped:'outside_window'};
  const slot=`${date} ${hm}`;
  if(this.lastAutoSyncSlot===slot)return {skipped:'already_ran'};
  this.lastAutoSyncSlot=slot;
  try{
   await this.check();
  }catch{return {skipped:'check_failed'};}
  if(this.auth.auth_state!=='authenticated')return {skipped:'not_authenticated',auth_state:this.auth.auth_state};
  const res=await this.handle({action:'sync_start'});
  return {action:'auto_sync',slot,ok:res.ok};
 }
 async check(){
  if(!this.ready)throw new SessionError('NOT_READY',MESSAGES.NOT_READY);
  if(!this.checkPromise)this.checkPromise=(async()=>{let result;try{result=await this.session.check()}catch{result={auth_state:'not_checked',auth_error_code:'NETWORK_ERROR'}};this.auth={...result,auth_checked_at:new Date().toISOString(),auth_check_kind:'official_read_only'};return this.auth;})().finally(()=>{this.checkPromise=null});
  return this.checkPromise;
 }
 async handle(request){
  try{
   if(!request||typeof request!=='object'||Array.isArray(request)||!['status','check','qr','sync_start','sync_resume','sync_probe','sync_status'].includes(request.action)||Object.keys(request).some(k=>!['action','refresh'].includes(k))||('refresh' in request&&(request.action!=='qr'||typeof request.refresh!=='boolean')))throw new SessionError('INVALID_REQUEST',MESSAGES.INVALID_REQUEST);
   const action=request.action;
   if(action==='sync_status')return {ok:true,status:this.snapshot()};
   if(action==='status'){if(!this.active&&!this.busy&&(!this.auth.auth_checked_at||Date.now()-Date.parse(this.auth.auth_checked_at)>30000))await this.check();return {ok:true,status:this.snapshot()};}
   if(action==='check'){if(this.busy||this.checkPromise)throw new SessionError('BUSY',MESSAGES.BUSY);this.busy=true;try{await this.check();return {ok:true,status:this.snapshot()};}finally{this.busy=false;}}
   if(action==='qr'){
    if(this.active||this.busy||this.checkPromise)throw new SessionError('BUSY',MESSAGES.BUSY);
    if(!this.ready)throw new SessionError('NOT_READY',MESSAGES.NOT_READY);
    this.busy=true;try{const qr=await this.session.getQr(request.refresh||false);return {ok:true,status:this.snapshot(),...qr};}catch(error){console.error('IMA QR failed at '+(this.session.qrStage||'unknown')+'; '+(error.name==='TimeoutError'?'timeout':'failure'));throw new SessionError('QR_UNAVAILABLE',MESSAGES.QR_UNAVAILABLE);}finally{this.busy=false;}
   }
   if(action==='sync_start'||action==='sync_resume'||action==='sync_probe'){
    if(this.active)return {ok:true,already_running:true,status:this.snapshot()};
    if(this.busy)throw new SessionError('BUSY',MESSAGES.BUSY);
    this.busy=true;
    try{
     await this.check();if(this.auth.auth_state!=='authenticated')throw new SessionError(this.auth.auth_error_code||'AUTH_REQUIRED',MESSAGES[this.auth.auth_error_code]||MESSAGES.AUTH_REQUIRED);
     const resume=action==='sync_resume'||action==='sync_probe';
     if(resume&&(!this.job||!['partial','failed','interrupted'].includes(this.job.state)||!/^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-\d{3}Z_[0-9a-f]{8}$/.test(this.job.id)))throw new SessionError('FAILED','没有可恢复的已保存队列');
     const id=resume?this.job.id:new Date().toISOString().replace(/[:.]/g,'-')+'_'+crypto.randomBytes(4).toString('hex');const now=new Date().toISOString();
     this.job={id,state:'running',mode:resume?'resume':'full',stage:resume?'prepare':'catalog',started_at:now,updated_at:now,finished_at:null,counts:{},receipt_path:null,error_code:null,message:resume?'复用完整目录，仅恢复待下载报告与数据库导入':'正在读取当前可见商品期货研报'};this.active=true;this.persist();
     const directory=path.join(this.root,'data/ima_sync/jobs',id);
     this.runningPromise=Promise.resolve().then(()=>(resume?this.resumeRunner:this.runner)({root:this.root,session:this.session,directory,probeLimit:action==='sync_probe'?1:null,progress:(stage,counts)=>{this.job={...this.job,stage,counts:{...this.job.counts,...counts},updated_at:new Date().toISOString()};this.persist();}})).then(result=>{
      const now=new Date().toISOString();this.job={...this.job,...result,stage:'done',finished_at:now,updated_at:now,message:result.state==='succeeded'?'同步及数据库回读完成':'部分报告尚未成功下载，历史内容已保留'};
      if(result.state==='succeeded')this.lastSuccess={at:now,counts:result.counts,receipt_path:result.receipt_path};
     }).catch(error=>{const code=error instanceof SessionError&&MESSAGES[error.code]?error.code:'FAILED';if(['EXPIRED','AUTH_REQUIRED','NETWORK_ERROR','PERMISSION_DENIED'].includes(code))this.auth={...this.auth,auth_state:code==='EXPIRED'?'expired':code==='AUTH_REQUIRED'?'auth_required':'not_checked',auth_error_code:code,auth_checked_at:new Date().toISOString()};this.job={...this.job,state:error.partial?'partial':'failed',finished_at:new Date().toISOString(),updated_at:new Date().toISOString(),error_code:code,message:error.partial?'已完成文件及账本保留，同步尚未完成':MESSAGES[code],receipt_path:path.relative(this.root,path.join(directory,'sync_receipt.json'))};}).finally(async()=>{
      this.active=false;
      if(typeof this.session.pruneTabs==='function'){await this.session.pruneTabs().catch(()=>{});}
      this.persist();
     });
     return {ok:true,status:this.snapshot()};
    }finally{this.busy=false;}
   }
  }catch(error){const code=error instanceof SessionError&&MESSAGES[error.code]?error.code:'FAILED';return {ok:false,error_code:code,message:MESSAGES[code],status:this.snapshot()};}
 }
}
function serve(controller,socketPath){
 return new Promise((resolve,reject)=>{
  fs.mkdirSync(path.dirname(socketPath),{recursive:true,mode:0o700});
  if(fs.existsSync(socketPath)){
   const probe=net.createConnection(socketPath);probe.once('connect',()=>{probe.destroy();reject(new Error('Controller already running'))});probe.once('error',()=>{try{fs.unlinkSync(socketPath)}catch{};listen()});
  }else listen();
  function listen(){
   const server=net.createServer(socket=>{let input='',answered=false;socket.setTimeout(90000,()=>socket.destroy());socket.on('data',chunk=>{if(answered)return;input+=chunk.toString();if(input.length>8192){answered=true;socket.end(JSON.stringify({ok:false,error_code:'INVALID_REQUEST',message:MESSAGES.INVALID_REQUEST})+'\n');return;}if(input.includes('\n')){answered=true;(async()=>{let request;try{request=JSON.parse(input.slice(0,input.indexOf('\n')))}catch{return {ok:false,error_code:'INVALID_REQUEST',message:MESSAGES.INVALID_REQUEST}}return controller.handle(request);})().then(response=>{if(!socket.destroyed)socket.end(JSON.stringify(response)+'\n')}).catch(()=>socket.destroy());}});socket.on('error',()=>{});});
   server.once('error',reject);server.listen(socketPath,()=>{fs.chmodSync(socketPath,0o600);resolve(server)});
  }
 });
}
async function main(){
 const root=path.resolve(__dirname,'..');process.env.TMPDIR=path.join(root,'tmp');process.env.PIP_CACHE_DIR=path.join(root,'.cache/pip');process.umask(0o077);
 const controller=new Controller({root});const socketPath=path.join(root,'run/ima-session.sock');const server=await serve(controller,socketPath);
 let closing=false;async function shutdown(){if(closing)return;closing=true;controller.stopMaintenance();server.close();await controller.session.close().catch(()=>{});try{fs.unlinkSync(socketPath)}catch{};process.exit(0)}
 for(const signal of ['SIGTERM','SIGINT'])process.on(signal,shutdown);
 await controller.start();
 controller.startMaintenance();
 controller.session.browser.on('disconnected',()=>{if(!closing){console.error('IMA browser closed; restarting controller requires login');process.exit(1)}});
 console.log('IMA session controller ready; keepalive & post-close auto-sync active (auth remains in memory)');
}
if(require.main===module)main().catch(()=>{console.error('IMA session controller failed to start; no request details recorded');process.exit(1)});
module.exports={Controller,serve,MESSAGES,parseAutoSyncTimes,shanghaiDateParts};
