const test=require('node:test'),assert=require('node:assert/strict'),fs=require('fs'),path=require('path'),crypto=require('crypto');
const install=require('./subscribed_media_export.cjs');const ROOT=path.resolve(__dirname,'..');
function fixture(t,{http=200,text,bytes=Buffer.from('%PDF-1.4 fixture'),fileHttp=200,throwFile=false}={}){
 const root=fs.mkdtempSync(path.join(ROOT,'tmp/export-protocol-test-'));t.after(()=>fs.rmSync(root,{recursive:true,force:true}));let observed;
 const page={evaluate:async(fn,arg)=>{observed=arg.headers;return {status:http,text:text===undefined?JSON.stringify({code:0,jump_url_info:{url:'https://ima.qq.com/test-only-file'},file_size:bytes.length}):text}},context:()=>({request:{get:async()=>{if(throwFile)throw Error('https://signed-secret.example/?token=secret');return {status:()=>fileHttp,body:async()=>bytes}}}})};
 const api=install({page,headers:{'x-ima-cookie':'CLIENT-TYPE=web;WEB-VERSION=old','x-ima-bkn':'test-only-auth'},publicKey:fs.readFileSync(path.join(ROOT,'config/ima_media_public_key.pem'),'utf8'),sourceKb:'test-only',outputRoot:root,allowedMediaIds:['fixture']});
 return {api,job:{media_id:'fixture',title:'fixture.pdf',target:path.join(root,'fixture.pdf')},observed:()=>observed};
}
test('export explicitly restores successful protocol content type, preserves PDF bytes',async t=>{const f=fixture(t);const r=await f.api.exportPdf(f.job);assert.equal(r.success,true);assert.equal(f.observed()['content-type'],'application/json');assert.equal(f.observed().accept,'application/json');assert.equal(fs.readFileSync(f.job.target).subarray(0,5).toString(),'%PDF-');});
test('media non-200 does not attempt encrypted decode and returns safe stage/status',async t=>{const f=fixture(t,{http:415,text:'raw https://secret.example/?token=secret'});const r=await f.api.exportPdf(f.job);assert.equal(r.error_kind,'MEDIA_HTTP_ERROR');assert.equal(r.error_stage,'media_request');assert.equal(r.http_status,415);assert(!JSON.stringify(r).includes('secret'));});
test('malformed encrypted response leaves structured decode failure, never raw body',async t=>{const f=fixture(t,{text:'not-an-envelope'});const r=await f.api.exportPdf(f.job);assert.equal(r.error_kind,'MEDIA_DECODE_ERROR');assert(!JSON.stringify(r).includes('not-an-envelope'));});
test('file request exception retains safe phase without signed URL',async t=>{const f=fixture(t,{throwFile:true});const r=await f.api.exportPdf(f.job);assert.equal(r.error_kind,'FILE_REQUEST_ERROR');assert(!JSON.stringify(r).includes('secret'));});
test('PDF validation and archive conflict never overwrite old bytes',async t=>{const f=fixture(t,{bytes:Buffer.from('not a PDF')});assert.equal((await f.api.exportPdf(f.job)).error_kind,'PDF_VALIDATION_ERROR');const g=fixture(t);fs.writeFileSync(g.job.target,'%PDF-original');assert.equal((await g.api.exportPdf(g.job)).error_kind,'ARCHIVE_WRITE_OR_CONFLICT');assert.equal(fs.readFileSync(g.job.target,'utf8'),'%PDF-original');});
test('business error keeps only safe numeric code',async t=>{const f=fixture(t,{text:JSON.stringify({code:80001,msg:'https://secret.example/?token=secret'})});const r=await f.api.exportPdf(f.job);assert.equal(r.code,80001);assert.equal(r.error_kind,'SOURCE_BUSINESS_ERROR');assert(!JSON.stringify(r).includes('secret'));});
test('native streaming COS download writes verified PDF directly to disk without using browser request buffer',async t=>{
 const http=require('http');
 const pdfBytes=Buffer.from('%PDF-1.7 native-stream-fixture-content');
 let seenCookie=null;
 const srv=http.createServer((req,res)=>{seenCookie=req.headers.cookie||req.headers['x-ima-cookie']||null;res.writeHead(200,{'Content-Type':'application/pdf'});res.end(pdfBytes);});
 await new Promise(r=>srv.listen(0,'127.0.0.1',r));
 t.after(()=>srv.close());
 const port=srv.address().port;
 const root=fs.mkdtempSync(path.join(ROOT,'tmp/export-stream-test-'));t.after(()=>fs.rmSync(root,{recursive:true,force:true}));
 const page={evaluate:async()=>({status:200,text:JSON.stringify({code:0,jump_url_info:{url:`http://127.0.0.1:${port}/report.pdf`,headers:{'x-ima-cookie':'must-be-stripped','x-cos-meta':'ok'}},file_size:pdfBytes.length})}),context:()=>{throw Error('Browser request context must not be used in native stream mode');}};
 const api=install({page,headers:{'x-ima-cookie':'CLIENT-TYPE=web;WEB-VERSION=old','x-ima-bkn':'test'},publicKey:fs.readFileSync(path.join(ROOT,'config/ima_media_public_key.pem'),'utf8'),sourceKb:'test',outputRoot:root,allowedMediaIds:['s1'],useNativeStream:true,allowLocalhostForTest:true});
 const target=path.join(root,'streamed.pdf');
 const r=await api.exportPdf({media_id:'s1',title:'streamed.pdf',target});
 assert.equal(r.success,true);assert.equal(r.bytes,pdfBytes.length);assert.equal(seenCookie,null);
 assert(fs.readFileSync(target).equals(pdfBytes));
});
