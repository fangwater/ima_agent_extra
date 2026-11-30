#!/usr/bin/env node
// Read-only catalog refresh via the user's live, authenticated browser.
const path=require('path');
const Bridge=require('./ima_browser_bridge.cjs');
const ROOT=path.resolve(__dirname,'..');
(async()=>{
 const bridge=await Bridge.connect();
 const output=path.resolve(process.argv[2]||'data/ima_sync/20261112/catalog.json');
 if(!output.startsWith(ROOT+path.sep))throw Error('Catalog output leaves project NVMe directory');
 const modulePath=path.join(ROOT,'tmp/frontend-check/node_modules/playwright-core');
 const result=await bridge.evaluate(`(async()=>{
   const objects=[...process.mainModule.require(${JSON.stringify(modulePath)}).chromium._connection._objects.values()];
   const page=objects.find(o=>o._type==='Page'&&o.url().includes('/wikis'));
   const requests=objects.filter(o=>o._type==='Request'&&o.url().startsWith('https://ima.qq.com/cgi-bin/'));
   let headers;
   for(const request of requests.reverse()) {
     const original=await request.allHeaders();
     if(original['x-ima-cookie']&&original['x-ima-bkn']) {
       headers=Object.fromEntries(['x-ima-cookie','x-ima-bkn','from_browser_ima'].filter(k=>original[k]).map(k=>[k,original[k]]));break;
     }
   }
   if(!page||!headers)throw Error('Authenticated ima knowledge-library page required');
   globalThis.__imaDailySession={page,headers};
   const post=async(endpoint,body)=>{
     const result=await page.evaluate(async({endpoint,body,headers})=>{
       const response=await fetch(endpoint,{method:'POST',credentials:'include',headers:{...headers,'content-type':'application/json'},body:JSON.stringify(body),signal:AbortSignal.timeout(60000)});
       return response.json();
     },{endpoint,body,headers});
     if(result.code!==0)throw Error('Catalog business error '+result.code+': '+(result.msg||result.toast_text||'Request failed'));
     return result;
   };
   return await process.mainModule.require(${JSON.stringify(path.join(ROOT,'scripts/collect_web_catalog.cjs'))})({post,knowledgeBaseId:'7314697732761447',output:${JSON.stringify(output)}});
 })()`);
 console.log(JSON.stringify(result));bridge.ws.close();
})().catch(e=>{console.error(JSON.stringify({error:e.message}));process.exitCode=1});
