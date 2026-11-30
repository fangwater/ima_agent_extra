#!/usr/bin/env node
// Local administration only. No arbitrary endpoint, code, or credentials accepted.
const net=require('net'),path=require('path');
const action=process.argv[2]||'status';
if(!['status','check','qr','sync_start','sync_resume','sync_probe','sync_status'].includes(action)){process.stderr.write('Unsupported operation\n');process.exit(2)}
const socket=net.createConnection(path.resolve(__dirname,'../run/ima-session.sock'));let data='';
socket.setTimeout(90000,()=>socket.destroy());
socket.on('connect',()=>socket.write(JSON.stringify({action,...(action==='qr'?{refresh:process.argv.includes('--refresh')}:{})})+'\n'));
socket.on('data',d=>{data+=d.toString();if(data.length>2*1024*1024)socket.destroy()});
socket.on('end',()=>{try{const r=JSON.parse(data);if(r.qr_base64){const target=path.resolve(__dirname,'../tmp/ima-controller-qr.png');require('fs').writeFileSync(target,Buffer.from(r.qr_base64,'base64'),{mode:0o600});delete r.qr_base64;r.qr_image_path=target;}process.stdout.write(JSON.stringify(r)+'\n')}catch{process.stderr.write('Invalid controller response\n');process.exitCode=1}});
socket.on('error',()=>{process.stderr.write('IMA controller unavailable\n');process.exitCode=1});
