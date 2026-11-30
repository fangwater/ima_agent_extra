#!/usr/bin/env node
// Downloads only the explicitly selected incremental reports. No cloud writes.
const fs=require('fs'),path=require('path');
const Bridge=require('./ima_browser_bridge.cjs');
const ROOT=path.resolve(__dirname,'..');
(async()=>{
 const sync=path.resolve(process.argv[2]||'data/ima_sync/20261112');
 if(!sync.startsWith(ROOT+path.sep))throw Error('Sync directory leaves project');
 const jobs=JSON.parse(fs.readFileSync(path.join(sync,'download_jobs.json'),'utf8')).jobs;
 const bridge=await Bridge.connect();
 const publicKey=fs.readFileSync(path.join(ROOT,'config/ima_media_public_key.pem'),'utf8');
 await bridge.evaluate(`(()=>{
   const session=globalThis.__imaDailySession;
   if(!session)throw Error('Collect catalog in the current authenticated session first');
   globalThis.__imaDailyExporter=process.mainModule.require(${JSON.stringify(path.join(ROOT,'scripts/subscribed_media_export.cjs'))})({...session,publicKey:${JSON.stringify(publicKey)},sourceKb:'7314697732761447',outputRoot:${JSON.stringify(path.join(ROOT,'商品期货研报'))},allowedMediaIds:${JSON.stringify(jobs.map(x=>x.media_id))}});
   return true;
 })()`);
 const ledger=path.join(sync,'download_ledger.jsonl');
 const completed=new Set(fs.existsSync(ledger)?fs.readFileSync(ledger,'utf8').trim().split('\n').filter(Boolean).map(x=>JSON.parse(x)).filter(x=>x.success).map(x=>x.media_id):[]);
 let count=0;
 for(const job of jobs){
  if(completed.has(job.media_id))continue;
  const result=await bridge.evaluate(`globalThis.__imaDailyExporter.exportPdf(${JSON.stringify(job)})`);
  fs.appendFileSync(ledger,JSON.stringify({media_id:job.media_id,title:job.title,...result})+'\n');
  count++;
  console.log(JSON.stringify({processed:count,success:result.success}));
  if(!result.success){console.log(JSON.stringify({stopped:true,code:result.code,message:result.message}));break;}
 }
 bridge.ws.close();
})().catch(()=>{console.error(JSON.stringify({error:'Incremental download failed; no signed request details recorded'}));process.exitCode=1});
