'use strict';
// Only this in-memory, nonpersistent browser context holds authentication.
const path=require('path');
const ORIGIN='https://ima.qq.com';
const SOURCE_KB='7314697732761447';
// The home page re-renders while loading, so one click can hit a replaced button. Bounded retries.
async function openLoginDialog(page,{attempts=4,clickTimeout=5000,pause=1500}={}){
 const opened=async()=>page.frames().some(f=>f.url().includes('open.weixin.qq.com'))||await page.locator('.ant-modal-wrap').first().isVisible().catch(()=>false);
 let lastError=null;
 for(let n=0;n<attempts;n++){
  if(await opened())return;
  const login=page.getByText('登录',{exact:true}).first();
  if(await login.isVisible().catch(()=>false)){try{await login.click({timeout:clickTimeout});lastError=null;}catch(error){lastError=error;}}
  await page.waitForTimeout(pause);
 }
 if(!await opened()&&lastError)throw lastError;
}
class SessionError extends Error { constructor(code,message){super(message);this.code=code;} }
class BrowserSession {
 constructor(root){
  this.root=root;this.headers=null;this.exportHeaders={};this.browser=null;this.context=null;this.page=null;this.loginPage=null;this.qr=null;this.everAuthenticated=false;
  this._captureHeadersUntil=Date.now()+60*60*1000;
 }
 armHeaderCapture(ms=120000){this._captureHeadersUntil=Math.max(this._captureHeadersUntil,Date.now()+ms);}
 async start(){
  const {chromium}=require(process.env.IMA_PLAYWRIGHT_MODULE||path.join(this.root,'tmp/frontend-check/node_modules/playwright-core'));
  this.browser=await chromium.launch({headless:true,executablePath:process.env.IMA_BROWSER_EXECUTABLE});
  this.context=await this.browser.newContext({viewport:{width:1280,height:900},locale:'zh-CN',acceptDownloads:false});
  this.context.on('request',async req=>{
   try{
    if(this.headers&&Date.now()>this._captureHeadersUntil)return;
    const parsed=new URL(req.url());
    if(parsed.origin!==ORIGIN||!parsed.pathname.startsWith('/cgi-bin/'))return;
    const h=await req.allHeaders();
    if(h['x-ima-cookie']&&h['x-ima-bkn']&&!h['x-ima-cm']){
     this.headers=Object.fromEntries(['x-ima-cookie','x-ima-bkn','from_browser_ima'].filter(k=>h[k]).map(k=>[k,h[k]]));
     Object.assign(this.exportHeaders,Object.fromEntries(Object.entries(h).filter(([k])=>/^x-ima-/i.test(k)||['from_browser_ima','content-type','accept'].includes(k))));
    }
   }catch{}
  });
  this.page=await this.context.newPage();
  await this.page.goto(ORIGIN,{waitUntil:'domcontentloaded',timeout:60000});
 }
 async pruneTabs(){
  if(!this.context)return;
  const pages=this.context.pages().filter(p=>!p.isClosed());
  const wikiPage=pages.find(p=>{try{return new URL(p.url()).origin===ORIGIN&&p.url().includes('/wikis');}catch{return false;}});
  const keep=wikiPage||(this.loginPage&&!this.loginPage.isClosed()?this.loginPage:null)||(this.page&&!this.page.isClosed()?this.page:pages[0]||null);
  if(keep)this.page=keep;
  for(const p of pages){
   if(p===keep)continue;
   if(!this.everAuthenticated&&p===this.loginPage)continue;
   await p.close().catch(()=>{});
   if(p===this.loginPage)this.loginPage=null;
  }
  if(keep){
   await keep.evaluate(()=>{try{performance.clearResourceTimings();}catch{}}).catch(()=>{});
  }
 }
 async refreshAuthPage(){
  if(!this.page||this.page.isClosed())throw new SessionError('NOT_READY','登录进程尚未就绪');
  this.armHeaderCapture(180000);
  try{
   await this.page.reload({waitUntil:'domcontentloaded',timeout:45000});
   await this.page.waitForTimeout(1500);
  }catch{}
  await this.pruneTabs();
  return this.check();
 }
 async rawRead(limit=1){
  if(!this.page||this.page.isClosed())throw new SessionError('NOT_READY','登录进程尚未就绪');
  return this.page.evaluate(async({headers,kb,limit})=>{
   try{
    const response=await fetch('/cgi-bin/knowledge_tab_reader/get_knowledge_list',{method:'POST',credentials:'include',headers:{...headers,'content-type':'application/json'},body:JSON.stringify({knowledge_base_id:kb,folder_id:kb,cursor:'',limit,sort_type:9,need_default_cover:false,version:''}),signal:AbortSignal.timeout(20000)});
    let body;try{body=await response.json()}catch{return {network:false,http:response.status,invalid:true}};
    return {network:false,http:response.status,code:body.code,valid:Array.isArray(body.knowledge_list)&&typeof body.is_end==='boolean',login_error:/登录|过期|认证|login|expired/i.test(String(body.msg||body.toast_text||'')),permission_error:/权限|permission|forbidden/i.test(String(body.msg||body.toast_text||''))};
   }catch{return {network:true}};
  },{headers:this.headers||{},kb:SOURCE_KB,limit});
 }
 async check(){
  if(!this.headers)await this.bootstrap().catch(()=>{});
  let result;try{result=await this.rawRead()}catch{return {auth_state:'not_checked',auth_error_code:'NOT_READY'}};
  if(result.network)return {auth_state:'not_checked',auth_error_code:'NETWORK_ERROR'};
  if(result.code===0&&result.valid&&this.headers){
   this.everAuthenticated=true;
   await this.pruneTabs().catch(()=>{});
   return {auth_state:'authenticated',auth_error_code:null};
  }
  if(result.permission_error&&!result.login_error)return {auth_state:'not_checked',auth_error_code:'PERMISSION_DENIED'};
  if(!this.headers||result.login_error||result.http===401)return {auth_state:this.everAuthenticated?'expired':'auth_required',auth_error_code:this.everAuthenticated?'EXPIRED':'AUTH_REQUIRED'};
  return {auth_state:'not_checked',auth_error_code:'SOURCE_ERROR'};
 }
 async bootstrap(){
  // After QR login, enter the ordinary knowledge-library UI so the application
  // can issue its own authenticated requests. A header is still never proof by itself.
  this.armHeaderCapture(180000);
  const page=this.loginPage&&!this.loginPage.isClosed()?this.loginPage:this.page;
  if(!page||page.isClosed())return;
  if(await page.getByText('登录',{exact:true}).first().isVisible())return;
  await this.openWikis();
  await this.page.getByText('个人知识库',{exact:true}).first().waitFor({state:'visible',timeout:10000}).catch(()=>{});
 }
 async openWikis(){
  this.armHeaderCapture(180000);
  const existing=this.context.pages().find(p=>!p.isClosed()&&new URL(p.url()).origin===ORIGIN&&p.url().includes('/wikis'));
  if(existing){this.page=existing;return;}
  const opener=this.loginPage&&!this.loginPage.isClosed()?this.loginPage:this.page;
  try{
   const opened=this.context.waitForEvent('page',{timeout:8000}).catch(()=>null);
   await opener.getByText('知识库',{exact:true}).first().click({timeout:5000});
   const page=await opened;
   if(page){this.page=page;await page.waitForLoadState('domcontentloaded',{timeout:30000});}
  }catch{}
  if(!this.page||this.page.isClosed()||!this.page.url().includes('/wikis')){
   const target=this.page&&!this.page.isClosed()?this.page:await this.context.newPage();
   this.page=target;
   await this.page.goto(ORIGIN+'/wikis',{waitUntil:'domcontentloaded',timeout:30000});
   await this.page.waitForTimeout(1200).catch(()=>{});
  }
  if(!this.page.url().includes('/wikis'))throw new SessionError('NOT_READY','知识库页面尚未打开，请确认已完成扫码登录');
 }
 async getQr(refresh=false){
  this.qrStage='start';
  this.armHeaderCapture(600000);
  if(this.qr&&!refresh)return this.qr;
  // Use a dedicated page in the same nonpersistent context; never reload an export page.
  let page=this.context.pages().find(p=>!p.isClosed()&&p===this.loginPage);
  if(!page){this.qrStage='open_login_page';page=await this.context.newPage();this.loginPage=page;await page.goto(ORIGIN,{waitUntil:'domcontentloaded',timeout:60000});}
  else if(refresh)await page.reload({waitUntil:'domcontentloaded',timeout:60000});
  await page.waitForTimeout(1000);
  this.qrStage='open_login_dialog';
  await openLoginDialog(page);
  let frame;
  this.qrStage='wait_wechat_frame';
  for(let n=0;n<60;n++){frame=page.frames().find(f=>f.url().includes('open.weixin.qq.com'));if(frame)break;await page.waitForTimeout(250);}
  if(!frame)throw new SessionError('QR_UNAVAILABLE','暂未取得微信登录二维码，请稍后刷新');
  const img=frame.locator('img.qrcode').first();await img.waitFor({state:'attached',timeout:15000});
  this.qrStage='read_image_source';
  const url=new URL(await img.getAttribute('src'),frame.url());
  if(url.hostname!=='open.weixin.qq.com')throw new SessionError('QR_UNAVAILABLE','官方二维码来源校验失败');
  // WeChat serves JPEG; convert only this official login image in memory.
  // A blank canvas page avoids waiting for external fonts or iframe layout.
  this.qrStage='fetch_official_image';
  const response=await this.context.request.get(url.href,{timeout:20000});
  const original=await response.body();
  if(!response.ok()||original.length>1024*1024)throw new SessionError('QR_UNAVAILABLE','官方二维码响应无效');
  let bytes=original;
  if(!original.subarray(0,8).equals(Buffer.from([137,80,78,71,13,10,26,10]))){
   if(original[0]!==255||original[1]!==216)throw new SessionError('QR_UNAVAILABLE','官方二维码格式无效');
   this.qrStage='decode_image_in_memory';const converter=await this.context.newPage();
   try{const png=await converter.evaluate(async jpeg=>{const image=new Image();image.src='data:image/jpeg;base64,'+jpeg;await image.decode();const canvas=document.createElement('canvas');canvas.width=image.naturalWidth;canvas.height=image.naturalHeight;canvas.getContext('2d').drawImage(image,0,0);return canvas.toDataURL('image/png').split(',')[1];},original.toString('base64'));bytes=Buffer.from(png,'base64');}finally{await converter.close();}
  }
  if(bytes.length>1024*1024||!bytes.subarray(0,8).equals(Buffer.from([137,80,78,71,13,10,26,10])))throw new SessionError('QR_UNAVAILABLE','官方二维码响应无效');
  this.qrStage='complete';this.qr={qr_base64:bytes.toString('base64'),generated_at:new Date().toISOString()};return this.qr;
 }
 async postCatalog(endpoint,body){
  if(endpoint!=='/cgi-bin/knowledge_tab_reader/get_knowledge_list')throw new SessionError('FAILED','不支持的目录操作');
  const result=await this.page.evaluate(async({endpoint,body,headers})=>{
   try{const response=await fetch(endpoint,{method:'POST',credentials:'include',headers:{...headers,'content-type':'application/json'},body:JSON.stringify(body),signal:AbortSignal.timeout(60000)});return await response.json();}catch{return {transport_error:true}};
  },{endpoint,body,headers:this.headers||{}});
  if(result.transport_error)throw new SessionError('NETWORK_ERROR','目录请求失败，请稍后重试');
  if(result.code!==0)throw new SessionError('SOURCE_ERROR','官方目录读取未成功，请重新检查登录及订阅权限');
  return result;
 }
 exporter(ids){
  const fs=require('fs');
  return require('./subscribed_media_export.cjs')({page:this.page,headers:{...this.exportHeaders,...this.headers},publicKey:fs.readFileSync(path.join(this.root,'config/ima_media_public_key.pem'),'utf8'),sourceKb:SOURCE_KB,outputRoot:path.join(this.root,'商品期货研报'),allowedMediaIds:ids,useNativeStream:true});
 }
 async close(){if(this.browser)await this.browser.close();this.headers=null;this.qr=null;}
}
module.exports={BrowserSession,openLoginDialog,SessionError,SOURCE_KB};
