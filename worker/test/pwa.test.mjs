import assert from "node:assert/strict";
import {test} from "node:test";
import {readFile} from "node:fs/promises";
import worker from "../src/index.js";

const NATIVE="n".repeat(64), CODE="c".repeat(64);
const ID="2026-12-31-0530", base="https://mercury.example";
const audio=Uint8Array.from({length:2048},(_,i)=>i%256);
const objects={
  [ID+".manifest.json"]:new TextEncoder().encode(JSON.stringify({briefing_id:ID,duration_ms:5000,turns:[{speaker:"A",text:"Synthetic briefing.",start_ms:0,end_ms:5000}],segments:[],sources:[]})),
  [ID+".m4a"]:audio,
};
function fixture(){
  const calls=[];
  const env={
    PWA_ACCESS_CODE:CODE,MERCURY_API_TOKEN:NATIVE,BRIEFINGS:{
      async list(){return {objects:Object.entries(objects).map(([key,value])=>({key,size:value.length})),truncated:false};},
      async head(key){calls.push(["head",key]);const bytes=objects[key];return bytes?{size:bytes.length,etag:"abc",httpEtag:'"abc"'}:null;},
      async get(key,opts){calls.push(["get",key,opts]);const bytes=objects[key];if(!bytes)return null;
        const obj={size:bytes.length,etag:"abc",httpEtag:'"abc"'};
        if(opts?.onlyIf?.etagMatches&&opts.onlyIf.etagMatches!==obj.etag)return obj;
        const range=opts?.range;
        return {...obj,body:range?bytes.slice(range.offset,range.offset+range.length):bytes,...(range?{range}:{}),};
      },
    },
    PWA_ASSETS:{async fetch(req){const path=new URL(req.url).pathname;return new Response(await readFile(new URL("../pwa"+path,import.meta.url)),{headers:{"content-type":path.endsWith(".html")?"text/html":"text/plain"}});}},
  };
  return {env,calls,request:(path,opts)=>worker.fetch(new Request(base+path,opts),env)};
}
function login(f,code=CODE,origin=base){
  return f.request("/app/session",{method:"POST",headers:{origin,"content-type":"application/x-www-form-urlencoded"},body:new URLSearchParams({access_code:code})});
}
async function cookie(f){
  const res=await login(f);assert.equal(res.status,303);
  const h=res.headers.get("set-cookie");assert.match(h,/HttpOnly; Secure; SameSite=Strict; Max-Age=2592000/);assert.match(h,/Path=\/app\//);
  return h.split(";")[0];
}
test("unconfigured app fails closed without affecting native health",async()=>{
  const f=fixture();delete f.env.PWA_ACCESS_CODE;
  assert.equal((await f.request("/app/")).status,503);
  assert.equal((await f.request("/health")).status,200);
  f.env.PWA_ACCESS_CODE=NATIVE;
  assert.equal((await f.request("/app/")).status,503);
});
test("anonymous shell contains only login; public assets contain no secret; no direct player file access",async()=>{
  const f=fixture();
  const response=await f.request("/app/");
  assert.match(await response.text(),/Browser access code/);
  assert.equal(response.headers.get("cache-control"),"private, no-store");
  assert.match(response.headers.get("content-security-policy"),/frame-ancestors 'none'/);
  // A no-referrer policy makes Chromium send Origin: null on form POSTs.
  // Preserve the same-origin Origin header without cross-origin referrers.
  assert.equal(response.headers.get("referrer-policy"),"same-origin");
  assert.equal((await f.request("/app/player.html")).status,401);
  for(const path of ["/app/manifest.webmanifest","/app/app.js","/app/sw.js"]){
    const body=await (await f.request(path)).text();
    assert.ok(!body.includes(CODE)&&!body.includes(NATIVE));
  }
  for(const path of ["/app/api/briefings","/app/api/briefing/"+ID,"/app/api/briefing/"+ID+"/audio"]){
    assert.equal((await f.request(path)).status,401);
    assert.equal((await f.request(path,{headers:{"X-Mercury-Token":NATIVE}})).status,401);
  }
  assert.deepEqual(f.calls,[]);
});
test("same-origin login only; reject wrong code and native token, cap body",async()=>{
  const f=fixture();
  assert.equal((await login(f,CODE,"https://other.example")).status,403);
  const bad=await login(f,NATIVE);assert.equal(bad.headers.get("location"),"/app/?error=1");
  assert.equal(bad.headers.get("set-cookie"),null);
  assert.equal((await login(f,"z".repeat(2000))).status,413);
});
test("session is read-only, time limited, private and independently revoked",async()=>{
  const f=fixture(), c=await cookie(f);
  const res=await f.request("/app/",{headers:{cookie:c}});assert.match(await res.text(),/Now playing/i);
  const list=await f.request("/app/api/briefings",{headers:{cookie:c}});
  assert.deepEqual((await list.json()).briefings,[ID]);
  assert.equal(list.headers.get("cache-control"),"private, no-store");
  const manifest=await f.request("/app/api/briefing/"+ID,{headers:{cookie:c}});
  assert.equal((await manifest.json()).briefing_id,ID);
  assert.equal(manifest.headers.get("cache-control"),"private, no-store");
  assert.equal((await f.request("/briefings",{headers:{cookie:c}})).status,401);
  assert.equal((await f.request("/regenerate",{method:"POST",headers:{cookie:c}})).status,401);
  assert.equal((await f.request("/app/api/settings",{method:"PUT",headers:{cookie:c}})).status,404);
  assert.equal((await f.request("/app/api/briefing/2026-99-99/audio",{headers:{cookie:c}})).status,400);
  const tampered=c.slice(0,-1)+(c.endsWith("a")?"b":"a");
  assert.equal((await f.request("/app/api/briefings",{headers:{cookie:tampered}})).status,401);
  const logout=await f.request("/app/logout",{method:"POST",headers:{cookie:c,origin:base}});
  assert.match(logout.headers.get("set-cookie"),/Max-Age=0/);
  f.env.PWA_ACCESS_CODE="r".repeat(64);
  assert.equal((await f.request("/app/api/briefings",{headers:{cookie:c}})).status,401);
  assert.equal((await f.request("/briefings",{headers:{"X-Mercury-Token":NATIVE}})).status,200);
});
test("Safari-style byte ranges, open/suffix ranges, HEAD and 416; no cache",async()=>{
  const f=fixture(), c=await cookie(f),path="/app/api/briefing/"+ID+"/audio";
  async function range(value){return f.request(path,{headers:{cookie:c,range:value}});}
  for(const [value,offset,length] of [["bytes=0-1",0,2],["bytes=100-",100,1948],["bytes=-12",2036,12],["bytes=2000-9000",2000,48]]){
    const r=await range(value);assert.equal(r.status,206);
    assert.equal(r.headers.get("content-range"),`bytes ${offset}-${offset+length-1}/2048`);
    assert.equal(r.headers.get("content-length"),String(length));
    assert.equal(r.headers.get("accept-ranges"),"bytes");
    assert.equal(r.headers.get("cache-control"),"private, no-store");
    assert.deepEqual(new Uint8Array(await r.arrayBuffer()),audio.slice(offset,offset+length));
  }
  for(const value of ["bytes=2048-","bytes=-0","bytes=30-20"]){
    const r=await range(value);assert.equal(r.status,416);assert.equal(r.headers.get("content-range"),"bytes */2048");
  }
  const head=await f.request(path,{method:"HEAD",headers:{cookie:c}});
  assert.equal(head.status,200);assert.equal(head.headers.get("content-length"),"2048");assert.equal((await head.arrayBuffer()).byteLength,0);
  const full=await range("bytes=0-1,6-9");assert.equal(full.status,200);assert.equal((await full.arrayBuffer()).byteLength,2048);
  const stale=await f.request(path,{headers:{cookie:c,range:"bytes=0-1","if-range":'"old"'}});
  assert.equal(stale.status,200);assert.equal((await stale.arrayBuffer()).byteLength,2048);
});
test("audio regeneration race returns retryable error without stale range metadata",async()=>{
  const f=fixture(),c=await cookie(f);
  f.env.BRIEFINGS.get=async()=>({etag:"different",httpEtag:'"different"',size:2048});
  const r=await f.request("/app/api/briefing/"+ID+"/audio",{headers:{cookie:c,range:"bytes=0-1"}});
  assert.equal(r.status,503);assert.equal(r.headers.get("content-range"),null);
});

test("valid signature cannot extend expired cookie",async()=>{
  const f=fixture(), now=Math.floor(Date.now()/1000);
  const enc=new TextEncoder();
  const key=await crypto.subtle.importKey("raw",enc.encode(CODE),{name:"HMAC",hash:"SHA-256"},false,["sign"]);
  for(const expiry of [now-1,now+2592060]){
    const data="v1."+expiry+"."+"a".repeat(32);
    const mac=Buffer.from(await crypto.subtle.sign("HMAC",key,enc.encode("mercury-pwa:"+data))).toString("hex");
    const r=await f.request("/app/api/briefings",{headers:{cookie:"__Secure-mercury_pwa="+data+"."+mac}});
    assert.equal(r.status,401);
  }
});
